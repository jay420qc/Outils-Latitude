#!/usr/bin/python3
"""Nettoyage des caches personnels avec aperçu et confirmation."""
import errno
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

UID = os.getuid()
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
APT = "/usr/bin/apt-get"


@dataclass(frozen=True)
class Volume:
    path: Path
    label: str
    device: int
    mount_id: int
    is_usb: bool = False


def directory(path):
    """Ouvre le dossier en refusant les liens dans tous ses composants."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(path)
    fd = os.open("/", DIRECTORY)
    try:
        for component in path.parts[1:]:
            child = os.open(component, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def mount_id(fd):
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        name, value = line.split(":", 1)
        if name == "mnt_id":
            return int(value)
    raise OSError("Identifiant du volume indisponible.")


def mounted_volumes():
    result = subprocess.run(
        ["/usr/bin/lsblk", "--json", "--tree", "--paths", "--output", "NAME,LABEL,MOUNTPOINTS,TRAN"],
        capture_output=True, text=True, check=True, timeout=10,
    )
    volumes = {}

    def add(path, label, is_usb=False):
        fd = directory(path)
        try:
            device = os.fstat(fd).st_dev
            volumes.setdefault(device, Volume(path, label, device, mount_id(fd), is_usb))
        finally:
            os.close(fd)

    def add_node(node, parent_is_usb=False):
        is_usb = parent_is_usb or node["tran"] == "usb"
        paths = [Path(path) for path in node["mountpoints"] or [] if path and path.startswith("/")]
        for path in sorted(paths, key=lambda path: (len(path.parts), str(path))):
            if path.is_relative_to("/boot") or not path.is_mount():
                continue
            name = node["name"]
            label = node["label"] or ("Système" if path == Path("/") else path.name)
            try:
                add(path, f"{label} ({name})", is_usb)
            except OSError:
                continue
        for child in node.get("children", []):
            add_node(child, is_usb)

    for node in json.loads(result.stdout)["blockdevices"]:
        add_node(node)
    add(Path("/"), "Système")
    return sorted(volumes.values(), key=lambda volume: (volume.path != Path("/"), volume.label.casefold()))


@contextmanager
def open_volume(volume):
    try:
        fd = directory(volume.path)
    except OSError as error:
        raise OSError("Volume indisponible. Actualise la liste des volumes.") from error
    try:
        if os.fstat(fd).st_dev != volume.device or mount_id(fd) != volume.mount_id:
            raise OSError("Le volume a changé. Actualise la liste des volumes.")
        yield fd
    finally:
        os.close(fd)


def targets():
    home = Path.home()
    cache = Path(os.environ.get("XDG_CACHE_HOME", "") or home / ".cache")
    if not cache.is_absolute():
        cache = home / ".cache"
    browser_bases = (
        cache, home / ".var/app/org.mozilla.firefox/cache",
        home / ".var/app/com.google.Chrome/cache",
        home / ".var/app/org.chromium.Chromium/cache",
        home / ".var/app/com.brave.Browser/cache",
        home / "snap/firefox/common/.cache",
    )
    browsers = set()
    for base in browser_bases:
        browsers.update(base.glob("mozilla/firefox/*/cache2"))
        for browser in ("google-chrome", "chromium", "BraveSoftware/Brave-Browser", "microsoft-edge", "vivaldi"):
            for kind in ("Cache", "Code Cache", "GPUCache"):
                browsers.update((base / browser).glob(f"*/{kind}"))
    steam = set()
    for base in (home / ".local/share/Steam", home / ".steam/steam",
                 home / ".var/app/com.valvesoftware.Steam/data/Steam"):
        steam.add(base / "appcache/httpcache")
        steam.add(base / "steamapps/shadercache")
        try:
            libraries = (base / "steamapps/libraryfolders.vdf").read_text(errors="replace")
        except OSError:
            continue
        for value in re.findall(r'^\s*"path"\s*"((?:\\.|[^"\\])*)"', libraries, re.MULTILINE):
            library = Path(re.sub(r'\\(["\\])', r'\1', value))
            if library.is_absolute() and ".." not in library.parts:
                steam.add(library / "steamapps/shadercache")
    return {
        "Caches des navigateurs": sorted(browsers),
        "Steam · caches web et shaders": sorted(steam),
        "Miniatures": [cache / "thumbnails"],
        "Temporaires personnels de plus de 7 jours": [Path("/tmp")],
    }


def process(paths, cutoff=None, delete=False, device=None):
    size = count = errors = 0
    seen = set()

    def walk(fd, device):
        nonlocal size, count, errors
        for name in os.listdir(fd):
            try:
                item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if item.st_dev != device or item.st_uid != UID:
                    continue
                if stat.S_ISDIR(item.st_mode):
                    child = os.open(name, DIRECTORY, dir_fd=fd)
                    try:
                        opened = os.fstat(child)
                        if (opened.st_dev, opened.st_ino, opened.st_uid) != (item.st_dev, item.st_ino, UID):
                            continue
                        walk(child, device)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(item.st_mode) and (cutoff is None or item.st_mtime < cutoff):
                    if delete:
                        os.unlink(name, dir_fd=fd)
                    if item.st_nlink == 1:
                        size += item.st_blocks * 512
                    count += 1
            except FileNotFoundError:
                continue
            except OSError:
                errors += 1

    for path in paths:
        try:
            fd = directory(path)
            try:
                root = os.fstat(fd)
                if device is not None and root.st_dev != device:
                    continue
                key = (root.st_dev, root.st_ino)
                if key not in seen and (root.st_uid == UID or path == Path("/tmp")):
                    seen.add(key)
                    walk(fd, root.st_dev)
            finally:
                os.close(fd)
        except FileNotFoundError:
            continue
        except OSError as error:
            if error.errno not in (errno.ENOTDIR, errno.ELOOP):
                errors += 1
    return size, count, errors


def human(size):
    amount = float(size)
    for unit in ("o", "Kio", "Mio", "Gio", "Tio"):
        if amount < 1024 or unit == "Tio":
            return f"{amount:.1f} {unit}"
        amount /= 1024


def apt_preview():
    result = subprocess.run(
        [APT, "-s", "autoremove"], capture_output=True, text=True,
        env={**os.environ, "LC_ALL": "C"}, timeout=30,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return [line.split()[1] for line in result.stdout.splitlines() if line.startswith("Remv ")]


class CleanerPanel(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.closed = False
        self.connect("destroy", self.close)
        self.results = {}
        self.volumes = []
        self.writable = False
        picker = Gtk.Box(spacing=8)
        self.pack_start(picker, False, False, 0)
        volume_label = Gtk.Label(label="Volume")
        picker.pack_start(volume_label, False, False, 0)
        self.volume = Gtk.ComboBoxText()
        volume_label.set_mnemonic_widget(self.volume)
        self.volume_handler = self.volume.connect("changed", self.volume_changed)
        picker.pack_start(self.volume, True, True, 0)
        self.refresh_button = Gtk.Button(label="Actualiser les volumes")
        self.refresh_button.connect("clicked", self.refresh_volumes)
        picker.pack_start(self.refresh_button, False, False, 0)
        self.space = Gtk.Label(xalign=0)
        self.pack_start(self.space, False, False, 0)
        self.rows = Gtk.ListStore(bool, str, str, int)
        view = self.view = Gtk.TreeView(model=self.rows)
        toggle = Gtk.CellRendererToggle()
        toggle.connect("toggled", self.toggle)
        view.append_column(Gtk.TreeViewColumn("Choix", toggle, active=0))
        for title, column in (("Emplacement", 1), ("Espace estimé", 2), ("Fichiers", 3)):
            view.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=column))
        scroll = Gtk.ScrolledWindow()
        scroll.add(view)
        self.pack_start(scroll, True, True, 0)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.pack_start(self.status, False, False, 0)
        actions = Gtk.Box(spacing=8)
        self.pack_start(actions, False, False, 0)
        self.buttons = []
        for label, callback in (
            ("Analyser", self.scan), ("Nettoyer la sélection", self.clean),
            ("Paquets orphelins APT", self.orphans),
        ):
            button = Gtk.Button(label=label)
            button.connect("clicked", callback)
            actions.pack_start(button, False, False, 0)
            self.buttons.append(button)
        self.scan_button, self.clean_button, self.apt_button = self.buttons
        self.apt_button.set_tooltip_text("APT gère les paquets du système.")
        self.refresh_volumes()

    def close(self, *_):
        self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)

    def active_volume(self):
        index = self.volume.get_active()
        return self.volumes[index] if index >= 0 else None

    def refresh_volumes(self, *_):
        previous = self.active_volume()

        def done(volumes):
            home_device = Path.home().stat().st_dev
            default = previous if previous in volumes else next(
                (volume for volume in volumes if volume.device == home_device),
                volumes[0],
            )
            self.volumes = volumes
            with self.volume.handler_block(self.volume_handler):
                self.volume.remove_all()
                for volume in volumes:
                    self.volume.append_text(volume.label)
                self.volume.set_active(volumes.index(default))
            self.volume_changed()

        self.background("Recherche des volumes montés…", mounted_volumes, done)

    def volume_changed(self, *_):
        self.rows.clear()
        self.results = {}
        self.writable = False
        self.space.set_text("")
        self.scan()

    def dialog(self, title, detail, action=None):
        dialog = Gtk.MessageDialog(
            transient_for=self.get_toplevel(), modal=True, text=title,
            buttons=Gtk.ButtonsType.OK if action is None else Gtk.ButtonsType.CANCEL,
        )
        if len(detail) > 400:
            scroll = Gtk.ScrolledWindow(min_content_width=440, min_content_height=210)
            view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            view.get_buffer().set_text(detail)
            scroll.add(view)
            dialog.get_message_area().pack_start(scroll, True, True, 0)
            scroll.show_all()
        else:
            dialog.format_secondary_text(detail)
        if action:
            dialog.add_button(action, Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def toggle(self, _, path):
        row = self.rows[path]
        if row[3]:
            row[0] = not row[0]

    def set_busy(self, busy):
        volume = self.active_volume()
        self.volume.set_sensitive(not busy and bool(self.volumes))
        self.view.set_sensitive(not busy)
        self.refresh_button.set_sensitive(not busy)
        self.scan_button.set_sensitive(not busy and volume is not None)
        self.clean_button.set_sensitive(not busy and self.writable and any(row[3] for row in self.rows))
        self.apt_button.set_sensitive(not busy and volume is not None and volume.path == Path("/"))

    def background(self, message, work, done):
        self.set_busy(True)
        self.status.set_text(message)

        def finish(future):
            if self.closed:
                return GLib.SOURCE_REMOVE
            self.set_busy(False)
            try:
                done(future.result())
            except Exception as error:
                self.status.set_text("Opération interrompue.")
                self.dialog("Une erreur est survenue", str(error))
            return GLib.SOURCE_REMOVE

        self.pool.submit(work).add_done_callback(lambda future: GLib.idle_add(finish, future))

    def scan(self, *_, notice=""):
        volume = self.active_volume()
        if volume is None:
            return
        selected = {row[1]: row[0] for row in self.rows}
        self.rows.clear()
        self.results = {}
        self.writable = False

        def work():
            with open_volume(volume) as fd:
                results = {}
                for name, paths in targets().items():
                    cutoff = time.time() - 7 * 86400 if Path("/tmp") in paths else None
                    results[name] = (paths, cutoff, process(paths, cutoff, device=volume.device))
                return results, os.fstatvfs(fd)

        def done(summary):
            results, space = summary
            self.results = results
            for name, (_, cutoff, (size, count, _)) in results.items():
                self.rows.append([bool(count) and selected.get(name, cutoff is None), name, human(size), count])
            self.writable = not space.f_flag & os.ST_RDONLY
            free = human(space.f_bavail * space.f_frsize)
            total = human(space.f_blocks * space.f_frsize)
            self.space.set_text(f"{volume.path} · {free} libres sur {total}")
            errors = sum(result[2][2] for result in results.values())
            if not self.writable:
                status = "Ce volume est monté en lecture seule."
            elif any(row[3] for row in self.rows):
                status = "Sélectionne les catégories à nettoyer."
            else:
                status = "Aucun cache ou fichier temporaire reconnu sur ce volume."
            if errors:
                status += f" {errors} erreur(s) de lecture."
            self.status.set_text(f"{notice}\n{status}" if notice else status)
            self.set_busy(False)

        self.background("Analyse en cours…", work, done)

    def clean(self, *_):
        volume = self.active_volume()
        chosen = [(row[1], self.results[row[1]]) for row in self.rows if row[0] and row[3]]
        if volume is None or not self.writable or not chosen:
            self.status.set_text("Aucune catégorie contenant des fichiers n’est sélectionnée.")
            return
        detail = f"{volume.label} · {volume.path}\n\n"
        detail += "\n".join(f"{name} · {human(result[2][0])}" for name, result in chosen)
        detail += "\n\nFerme les navigateurs et Steam avant le nettoyage de leurs caches."
        if not self.dialog("Supprimer les fichiers sélectionnés ?", detail, "Supprimer"):
            return

        def work():
            with open_volume(volume):
                return [
                    process(paths, cutoff, delete=True, device=volume.device)
                    for _, (paths, cutoff, _) in chosen
                ]

        def done(results):
            size, count, errors = map(sum, zip(*results))
            self.scan(notice=f"{count} fichier(s) supprimé(s) · {human(size)} estimés · {errors} erreur(s).")

        self.background("Nettoyage en cours…", work, done)

    def orphans(self, *_):
        def done(packages):
            self.status.set_text(f"APT propose {len(packages)} paquet(s) orphelin(s).")
            if not packages:
                self.dialog("Aucun paquet orphelin", "APT ne propose aucune suppression.")
                return
            detail = "\n".join(packages) + "\n\nAPT recalculera la liste et demandera confirmation dans le terminal."
            if self.dialog("Paquets proposés par APT", detail, "Ouvrir le terminal"):
                terminal = shutil.which("x-terminal-emulator")
                if not terminal:
                    raise RuntimeError("Terminal introuvable.")
                subprocess.Popen([terminal, "-e", "/bin/sh", "-c",
                                  'sudo /usr/bin/apt-get autoremove; code=$?; printf "\\nCode de sortie : %s. Entrée pour fermer. " "$code"; read -r line'])

        self.background("Simulation des suppressions APT…", apt_preview, done)


class Cleaner(Gtk.Window):
    def __init__(self):
        super().__init__(title="Nettoyeur de disque")
        self.set_default_size(700, 430)
        self.add(CleanerPanel())


if __name__ == "__main__":
    window = Cleaner()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()
