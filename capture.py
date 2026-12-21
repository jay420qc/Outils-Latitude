"""Captures PNG, enregistrements WebM et raccourcis Cinnamon."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sys
from tempfile import NamedTemporaryFile

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk

SCREENSHOT = "--capture-ecran"
RECORD = "--filmer"
DURATIONS = {15: "15 secondes", 30: "30 secondes", 60: "1 minute",
             120: "2 minutes", 300: "5 minutes", 0: "Jusqu’à l’arrêt manuel"}
FPS = 20
KEYS = "org.cinnamon.desktop.keybindings"
CUSTOM = KEYS + ".custom-keybinding"
KEY_PATH = "/org/cinnamon/desktop/keybindings/custom-keybindings/"
BINDINGS = {
    RECORD: ("Outils Latitude · Démarrer ou arrêter la vidéo", (9, 11, 8)),
    SCREENSHOT: ("Outils Latitude · Capturer l’écran", (10, 12, 7)),
}


def key_settings():
    source = Gio.SettingsSchemaSource.get_default()
    if source and source.lookup(KEYS, True) and source.lookup(CUSTOM, True):
        return Gio.Settings.new(KEYS)
    return None


def custom_binding(identifier):
    return Gio.Settings.new_with_path(CUSTOM, f"{KEY_PATH}{identifier}/")


def command_option(command, script):
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if len(args) == 3 and args[1] == os.fspath(script) and args[2] in BINDINGS:
        return args[2]
    return None


def normalized_key(accelerator):
    parts = re.findall(r"<([^>]+)>", accelerator.lower())
    aliases = {"mod4": "super", "primary": "control", "ctrl": "control"}
    return re.sub(r"<[^>]+>", "", accelerator).lower(), frozenset(
        aliases.get(part, part) for part in parts
    )


def install_shortcuts(script):
    if "CINNAMON" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":"):
        print("Configure les raccourcis dans les réglages de ton bureau si nécessaire.")
        return
    settings = key_settings()
    if settings is None:
        print("Les raccourcis globaux sont disponibles dans une session Cinnamon.")
        return
    if not settings.is_writable("custom-list"):
        print("Cinnamon ne permet pas de modifier les raccourcis de cette session.")
        return

    active = settings.get_strv("custom-list")
    original = list(active)
    existing = set()
    occupied = set()
    for identifier in active:
        if identifier == "__dummy__":
            continue
        binding = custom_binding(identifier)
        occupied.update(normalized_key(key) for key in binding.get_strv("binding"))
        existing.add(command_option(binding.get_string("command"), script))

    source = Gio.SettingsSchemaSource.get_default()
    for name in (KEYS + ".wm", KEYS + ".media-keys", "org.cinnamon.muffin.keybindings"):
        schema = source.lookup(name, True)
        if schema:
            current = Gio.Settings.new_full(schema, None, None)
            occupied.update(
                normalized_key(key) for setting in schema.list_keys()
                if current.get_value(setting).get_type_string() == "as"
                for key in current.get_strv(setting)
            )

    for option, (label, preferred) in BINDINGS.items():
        if option in existing:
            continue
        keys = (f"<Super>F{number}" for number in preferred)
        key = next((candidate for candidate in keys if normalized_key(candidate) not in occupied), None)
        if key is None:
            print(f"Aucune combinaison proposée disponible pour « {label} ».")
            continue
        index = 0
        while f"custom{index}" in active:
            index += 1
        identifier = f"custom{index}"
        binding = custom_binding(identifier)
        binding.delay()
        values = (
            binding.set_string("name", label),
            binding.set_string("command", shlex.join(("/usr/bin/python3", os.fspath(script), option))),
            binding.set_strv("binding", [key]),
        )
        if not all(values):
            binding.revert()
            print(f"Cinnamon a refusé le raccourci « {label} ».")
            continue
        binding.apply()
        active.append(identifier)
        occupied.add(normalized_key(key))

    if active != original:
        if not settings.set_strv("custom-list", active):
            print("Cinnamon n’a pas enregistré les nouveaux raccourcis.")
            return
        Gio.Settings.sync()


def shortcut_labels():
    settings = key_settings()
    labels = {}
    if settings is not None:
        script = Path(__file__).resolve().with_name("outils.py")
        for identifier in settings.get_strv("custom-list"):
            if identifier == "__dummy__":
                continue
            binding = custom_binding(identifier)
            option = command_option(binding.get_string("command"), script)
            for key in binding.get_strv("binding") if option else ():
                value, modifiers = Gtk.accelerator_parse(key)
                if value:
                    labels[option] = Gtk.accelerator_get_label(value, modifiers)
                    break
    return labels


def destination(video):
    special_dir = GLib.UserDirectory.DIRECTORY_VIDEOS if video else GLib.UserDirectory.DIRECTORY_PICTURES
    default_name = "Vidéos" if video else "Images"
    base = Path(GLib.get_user_special_dir(special_dir) or Path.home() / default_name)
    folder = base / "Captures Latitude"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def timestamp():
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")


def x11_root():
    display = Gdk.Display.get_default()
    if display is None or display.__gtype__.name != "GdkX11Display":
        raise RuntimeError("La capture intégrée requiert une session X11.")
    root = Gdk.get_default_root_window()
    if root is None:
        raise RuntimeError("L’écran principal est indisponible.")
    return root


def recording_command(executable, path, seconds):
    command = [executable, "-q", "-e", "ximagesrc"]
    if seconds:
        command.append(f"num-buffers={seconds * FPS}")
    command.extend((
        "!", f"video/x-raw,framerate={FPS}/1", "!", "queue", "!", "videoconvert",
        "!", "vp8enc", "deadline=1", "cpu-used=8", "threads=2",
        "!", "webmmux", "!", "filesink", "location=" + json.dumps(os.fspath(path), ensure_ascii=False),
    ))
    return command


class ScreenCapture(GObject.GObject):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.config = Path(GLib.get_user_config_dir()) / "outils-latitude" / "capture.json"
        self.duration = self.load_duration()
        self.message = "Prêt à capturer l’écran."
        self.last_file = None
        self.process = None
        self.pending = 0
        self.limit = 0
        self.stop_limit = 0
        self.stopping = False
        self.pending_screenshot = 0

    def load_duration(self):
        try:
            value = json.loads(self.config.read_text())
        except (OSError, ValueError):
            return 15
        return value if type(value) is int and value in DURATIONS else 15

    def set_duration(self, value):
        if value == self.duration or value not in DURATIONS:
            return
        self.duration = value
        try:
            self.config.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.config.parent, delete=False) as output:
                json.dump(value, output)
            Path(output.name).replace(self.config)
        except OSError as error:
            self.publish("Durée enregistrée pour cette session.", str(error))

    def publish(self, title, detail=None, notification=None):
        self.message = title if detail is None else f"{title}\n{detail}"
        if notification:
            alert = Gio.Notification.new(title)
            if detail:
                alert.set_body(detail)
            self.app.send_notification(notification, alert)
        self.emit("changed")

    def screenshot(self, delay=0):
        if self.pending_screenshot:
            return False
        self.app.hold()

        def take():
            self.pending_screenshot = 0
            try:
                root = x11_root()
                image = Gdk.pixbuf_get_from_window(root, 0, 0, root.get_width(), root.get_height())
                if image is None:
                    raise RuntimeError("La lecture de l’écran a échoué.")
                folder = destination(False)
                path = folder / f"Capture_{timestamp()}.png"
                with NamedTemporaryFile(prefix=".capture-", dir=folder, delete=False) as output:
                    temporary = Path(output.name)
                try:
                    if not image.savev(os.fspath(temporary), "png", [], []):
                        raise RuntimeError("L’image n’a pas pu être enregistrée.")
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
                self.last_file = path
                self.publish("Capture d’écran enregistrée", os.fspath(path), "capture-image")
            except (OSError, RuntimeError, GLib.Error) as error:
                self.publish("Capture d’écran impossible", str(error), "capture-image")
            finally:
                self.app.release()
            return GLib.SOURCE_REMOVE

        self.pending_screenshot = GLib.timeout_add(delay, take) if delay else GLib.idle_add(take)
        return True

    def toggle_recording(self, delay=0):
        if self.pending:
            GLib.source_remove(self.pending)
            self.pending = 0
            self.publish("Démarrage de la vidéo annulé.")
            self.app.release()
        elif self.process:
            self.stop_recording()
        else:
            self.app.hold()
            self.pending = GLib.timeout_add(delay, self.start_recording) if delay else GLib.idle_add(
                self.start_recording,
            )
            self.publish("Démarrage de la vidéo…")

    def start_recording(self):
        self.pending = 0
        temporary = None
        try:
            x11_root()
            executable = shutil.which("gst-launch-1.0")
            if not executable:
                raise RuntimeError("Installe gstreamer1.0-tools et gstreamer1.0-plugins-good pour la vidéo.")
            folder = destination(True)
            path = folder / f"Video_{timestamp()}.webm"
            with NamedTemporaryFile(prefix=".enregistrement-", suffix=".webm", dir=folder, delete=False) as output:
                temporary = Path(output.name)
            launcher = Gio.SubprocessLauncher.new(
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_PIPE,
            )
            launcher.setenv("GST_XINITTHREADS", "1", True)
            self.process = launcher.spawnv(recording_command(executable, temporary, self.duration))
            self.process.communicate_utf8_async(None, None, self.recording_finished, (temporary, path))
            if self.duration:
                self.limit = GLib.timeout_add_seconds(self.duration + 4, self.stop_recording)
            binding = shortcut_labels().get(RECORD)
            detail = f"Durée · {DURATIONS[self.duration]}"
            if binding:
                detail += f" · {binding} pour arrêter"
            self.publish("Enregistrement vidéo en cours", detail, "capture-video")
        except (OSError, RuntimeError, GLib.Error) as error:
            detail = str(error)
            try:
                if temporary:
                    temporary.unlink(missing_ok=True)
            except OSError as cleanup_error:
                detail = f"{detail}\n{cleanup_error}"
            finally:
                self.publish("Enregistrement impossible", detail, "capture-video")
                self.app.release()
        return GLib.SOURCE_REMOVE

    def stop_recording(self):
        if self.limit:
            GLib.source_remove(self.limit)
            self.limit = 0
        if self.process and not self.stopping:
            self.stopping = True
            self.process.send_signal(signal.SIGINT)
            self.stop_limit = GLib.timeout_add_seconds(6, self.force_stop)
            self.publish("Finalisation de la vidéo…")
        return GLib.SOURCE_REMOVE

    def force_stop(self):
        self.stop_limit = 0
        if self.process:
            self.process.force_exit()
        return GLib.SOURCE_REMOVE

    def recording_finished(self, process, result, files):
        temporary, path = files
        for source in (self.limit, self.stop_limit):
            if source:
                GLib.source_remove(source)
        self.limit = self.stop_limit = 0
        self.process = None
        self.stopping = False
        valid = False
        try:
            _, _, errors = process.communicate_utf8_finish(result)
            if not process.get_successful() or temporary.stat().st_size == 0:
                raise RuntimeError(errors.strip() if errors and errors.strip() else "Aucune image vidéo enregistrée.")
            valid = True
            temporary.replace(path)
            self.last_file = path
            self.publish("Vidéo enregistrée", os.fspath(path), "capture-video")
        except (OSError, RuntimeError, GLib.Error) as error:
            if valid:
                self.last_file = temporary
                self.publish("Vidéo enregistrée sous un nom temporaire", os.fspath(temporary), "capture-video")
            else:
                detail = str(error)
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    detail = f"{detail}\n{cleanup_error}"
                self.publish("Enregistrement interrompu", detail, "capture-video")
        finally:
            self.app.release()


class CapturePanel(Gtk.Box):
    def __init__(self, capture):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=18)
        self.capture = capture
        labels = shortcut_labels()
        for option, description in ((SCREENSHOT, "Capturer l’écran"), (RECORD, "Lancer ou arrêter la vidéo")):
            shortcut = labels.get(option)
            if shortcut:
                self.pack_start(Gtk.Label(label=f"{shortcut} · {description}", xalign=0), False, False, 0)

        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label="Durée de la vidéo"), False, False, 0)
        self.duration = Gtk.ComboBoxText()
        for value, label in DURATIONS.items():
            self.duration.append(str(value), label)
        self.duration.set_active_id(str(capture.duration))
        self.duration.connect("changed", self.change_duration)
        row.pack_start(self.duration, False, False, 0)
        self.pack_start(row, False, False, 0)

        buttons = Gtk.Box(spacing=8)
        screenshot = Gtk.Button(label="Capture d’écran")
        screenshot.connect("clicked", self.take_screenshot)
        self.record = Gtk.Button(label="Démarrer la vidéo")
        self.record.connect("clicked", self.toggle_recording)
        self.open_file = Gtk.Button(label="Ouvrir la dernière capture")
        self.open_file.connect("clicked", self.open_capture)
        for button in (screenshot, self.record, self.open_file):
            buttons.pack_start(button, False, False, 0)
        self.pack_start(buttons, False, False, 0)
        self.status = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.pack_start(self.status, False, False, 0)
        self.handler = capture.connect("changed", self.update)
        self.connect("destroy", self.disconnect_capture)
        self.update()

    def disconnect_capture(self, *_):
        self.capture.disconnect(self.handler)

    def update(self, *_):
        capture = self.capture
        recording = bool(capture.process or capture.pending)
        self.duration.set_sensitive(not recording)
        self.record.set_sensitive(not capture.stopping)
        self.record.set_label("Arrêter la vidéo" if recording else "Démarrer la vidéo")
        self.open_file.set_sensitive(capture.last_file is not None)
        self.status.set_text(capture.message)

    def change_duration(self, combo):
        self.capture.set_duration(int(combo.get_active_id()))

    def take_screenshot(self, *_):
        self.get_toplevel().iconify()
        self.capture.screenshot(delay=700)

    def toggle_recording(self, *_):
        if not (self.capture.process or self.capture.pending):
            self.get_toplevel().iconify()
            self.capture.toggle_recording(delay=700)
        else:
            self.capture.toggle_recording()

    def open_capture(self, *_):
        try:
            Gtk.show_uri_on_window(self.get_toplevel(), self.capture.last_file.as_uri(), Gdk.CURRENT_TIME)
        except GLib.Error as error:
            self.status.set_text(str(error))


if __name__ == "__main__":
    if len(sys.argv) == 2:
        install_shortcuts(Path(sys.argv[1]).resolve())
