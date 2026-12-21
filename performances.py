"""Utilisation et fermeture des applications reconnues de la session."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import os
import shutil
import signal

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk

try:
    gi.require_version("Wnck", "3.0")
    from gi.repository import Wnck
except (ImportError, ValueError):
    Wnck = None

UID = os.getuid()
PAGE = os.sysconf("SC_PAGE_SIZE")
MIB = 1024 * 1024
WRAPPERS = {"bash", "sh", "env", "flatpak", "bwrap", "sudo", "pkexec", "wine", "systemd-run"}
PROTECTED = {
    "nemo", "nemo-desktop", "caja", "nautilus", "thunar", "dolphin", "pcmanfm",
    "cinnamon", "cinnamon-settings", "muffin", "gnome-shell", "gnome-terminal",
    "gnome-terminal-server", "xfce4-terminal", "mate-terminal", "xterm", "konsole",
    "alacritty", "kitty", "tilix", "x-terminal-emulator", "chatgpt", "codex",
    "onboard", "orca", "mintupdate", "mintreport", "networkmanager", "nm-applet",
}
HELPER_ARGS = (b"--type=", b"-contentproc", b"-assetimportworker", b"-batchmode")


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    start: int
    ticks: int
    rss: int
    executable: str

    @property
    def identity(self):
        return self.pid, self.start, self.executable


@dataclass(frozen=True)
class AppUse:
    main: Process
    name: str
    members: tuple[Process, ...]
    memory: int
    cpu: float | None


def process_at(pid):
    path = Path("/proc") / str(pid)
    try:
        if path.stat().st_uid != UID:
            return None
        info = (path / "stat").read_bytes().rsplit(b")", 1)[1].split()
        if info[0] in (b"Z", b"X"):
            return None
        try:
            executable = os.readlink(path / "exe")
        except OSError:
            executable = ""
        return Process(pid, int(info[1]), int(info[19]), int(info[11]) + int(info[12]),
                       max(0, int(info[21])) * PAGE, executable)
    except (OSError, IndexError, ValueError):
        return None


def protected(executable):
    name = Path(executable).name.lower()
    return not name or name in PROTECTED or name in WRAPPERS or name.startswith(
        ("python", "perl", "ruby", "node", "cinnamon-", "csd-", "gsd-", "gvfs", "xdg-", "systemd", "dbus", "polkit"),
    )


def desktop_catalog():
    catalog = {}
    exact = {}
    for app in Gio.AppInfo.get_all():
        identifier = app.get_id() or ""
        if not app.should_show() or identifier == "local.latitude.Outils.desktop":
            continue
        executable = app.get_executable() or ""
        aliases = set()
        if not protected(executable):
            resolved = shutil.which(executable)
            if resolved:
                canonical = os.path.realpath(resolved)
                if not protected(canonical):
                    exact[canonical] = app.get_display_name(), identifier
            aliases.add(Path(executable).name.casefold())
        if identifier == "steam.desktop":
            aliases.add("steam")
        if identifier == "google-chrome.desktop":
            aliases.add("chrome")
        for alias in aliases:
            name = app.get_display_name()
            generic = alias in identifier.casefold()
            rank = (not generic, len(identifier), identifier)
            if alias not in catalog or rank < catalog[alias][2]:
                catalog[alias] = (name, identifier, rank)
    return exact, {executable: entry[:2] for executable, entry in catalog.items()}


def identify_app(process, catalog):
    if process.pid == os.getpid() or protected(process.executable):
        return None
    exact, aliases = catalog
    app = exact.get(process.executable) or aliases.get(Path(process.executable).name.casefold())
    if app:
        try:
            arguments = Path(f"/proc/{process.pid}/cmdline").read_bytes().lower().split(b"\0")
        except OSError:
            return None
        if any(arg.startswith(HELPER_ARGS) for arg in arguments[1:]):
            return None
    return app


def sample(catalog, before, previous_total):
    fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:9]
    total = sum(map(int, fields))
    processes = {}
    for path in Path("/proc").iterdir():
        if path.name.isdecimal():
            process = process_at(int(path.name))
            if process:
                processes[process.pid] = process

    app_roots = {}
    names = {}
    for pid, process in processes.items():
        identity = identify_app(process, catalog)
        if identity:
            app_roots[pid] = identity
            names[pid] = identity[0]

    def owner(pid):
        root = None
        seen = set()
        while pid in processes and pid not in seen:
            seen.add(pid)
            if pid in app_roots:
                if root is not None and app_roots[pid][1] != app_roots[root][1]:
                    break
                root = pid
            pid = processes[pid].parent
        return root

    groups = defaultdict(list)
    for pid, process in processes.items():
        root = owner(pid)
        if root is not None:
            groups[root].append(process)
    fresh = {process.identity: process.ticks for process in processes.values()}
    elapsed = total - previous_total if previous_total is not None else 0
    result = []
    for root, members in groups.items():
        delta = sum(max(0, process.ticks - before.get(process.identity, process.ticks)) for process in members)
        cpu = min(100.0, 100 * delta / elapsed) if elapsed > 0 else None
        result.append(AppUse(processes[root], names[root], tuple(members),
                             sum(process.rss for process in members), cpu))
    return result, fresh, total


def same_process(expected):
    current = process_at(expected.pid)
    return current is not None and current.identity == expected.identity


def end_background(expected):
    if expected.pid == os.getpid() or protected(expected.executable):
        raise PermissionError("Cette application ne peut pas être arrêtée ici.")
    fd = os.pidfd_open(expected.pid)
    try:
        if not same_process(expected):
            raise ProcessLookupError("L’application a changé ou s’est déjà arrêtée.")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)


class PerformancePanel(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.catalog = None
        self.previous = {}
        self.total = None
        self.apps = {}
        self.timer = 0
        self.loading = False
        self.closed = False
        self.screen = None
        display = Gdk.Display.get_default()
        if Wnck is not None and display and display.__gtype__.name == "GdkX11Display":
            self.screen = Wnck.Screen.get_default()

        self.background_only = Gtk.CheckButton(label="Afficher seulement les applications en arrière-plan")
        self.background_only.set_active(self.screen is not None)
        self.background_only.connect("toggled", self.redraw)
        self.pack_start(self.background_only, False, False, 0)
        self.rows = Gtk.ListStore(str, str, str, str, int, float, int)
        self.view = Gtk.TreeView(model=self.rows)
        for label, column, sort in (("Application", 0, 0), ("État", 1, 1), ("CPU", 2, 5), ("RAM estimée", 3, 6)):
            renderer = Gtk.CellRendererText()
            item = Gtk.TreeViewColumn(label, renderer, text=column)
            item.set_sort_column_id(sort)
            if column == 0:
                item.set_expand(True)
            self.view.append_column(item)
        self.rows.set_sort_column_id(6, Gtk.SortType.DESCENDING)
        self.view.get_selection().connect("changed", self.update_button)
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.view)
        self.pack_start(scroll, True, True, 0)

        self.status = Gtk.Label(xalign=0, wrap=True)
        self.status.set_text("Choisis une application que tu n’utilises plus." if self.screen else
                             "La fermeture guidée requiert Cinnamon sous X11 et la bibliothèque Wnck.")
        self.pack_start(self.status, False, False, 0)
        self.close_button = Gtk.Button(label="Fermer l’application sélectionnée")
        self.close_button.connect("clicked", self.close_selected)
        self.close_button.set_halign(Gtk.Align.START)
        self.close_button.set_sensitive(False)
        self.pack_start(self.close_button, False, False, 0)
        self.connect("map", self.start)
        self.connect("unmap", self.stop)
        self.connect("destroy", self.destroy_panel)

    def start(self, *_):
        self.catalog = desktop_catalog()
        if self.screen:
            self.screen.force_update()
        self.refresh()
        self.timer = GLib.timeout_add(2500, self.refresh)

    def stop(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def destroy_panel(self, *_):
        self.closed = True
        self.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def refresh(self):
        if self.loading or self.closed:
            return GLib.SOURCE_CONTINUE
        self.loading = True

        def finish(future):
            if self.closed:
                return GLib.SOURCE_REMOVE
            self.loading = False
            if not self.get_mapped():
                return GLib.SOURCE_REMOVE
            try:
                apps, self.previous, self.total = future.result()
                self.apps = {app.main.pid: app for app in apps}
                self.redraw()
            except OSError as error:
                self.status.set_text(str(error))
            return GLib.SOURCE_REMOVE

        self.executor.submit(sample, self.catalog, self.previous, self.total).add_done_callback(
            lambda future: GLib.idle_add(finish, future),
        )
        return GLib.SOURCE_CONTINUE

    def windows(self, app):
        if not self.screen:
            return []
        pids = {process.pid for process in app.members}
        return [window for window in self.screen.get_windows()
                if window.get_pid() in pids and not window.is_skip_tasklist()
                and window.get_window_type() in (Wnck.WindowType.NORMAL, Wnck.WindowType.DIALOG)]

    def selected(self):
        model, row = self.view.get_selection().get_selected()
        return self.apps.get(model.get_value(row, 4)) if row is not None else None

    def redraw(self, *_):
        previous, row = self.view.get_selection().get_selected()
        selected_pid = previous.get_value(row, 4) if row is not None else None
        self.rows.clear()
        for app in self.apps.values():
            windowed = bool(self.windows(app))
            if self.screen and self.background_only.get_active() and windowed:
                continue
            state = "Fenêtre ouverte" if windowed else "Arrière-plan" if self.screen else "Fenêtre inconnue"
            cpu = f"{app.cpu:.1f} %" if app.cpu is not None else "—"
            memory = f"{app.memory / MIB:.0f} Mio"
            item = self.rows.append([app.name, state, cpu, memory, app.main.pid, app.cpu or 0.0, app.memory])
            if selected_pid == app.main.pid:
                self.view.get_selection().select_iter(item)
        self.update_button()

    def update_button(self, *_):
        self.close_button.set_sensitive(self.screen is not None and self.selected() is not None)

    def close_selected(self, *_):
        app = self.selected()
        if app is None or not self.screen:
            return
        initially_windowed = bool(self.windows(app))
        dialog = Gtk.MessageDialog(
            transient_for=self.get_toplevel(), modal=True, buttons=Gtk.ButtonsType.CANCEL,
            text=f"Fermer {app.name} ?",
        )
        dialog.format_secondary_text(
            "L’application pourra te demander d’enregistrer ton travail."
            if initially_windowed else
            "L’application tourne en arrière-plan. Les opérations en cours dans cette application peuvent être interrompues."
        )
        dialog.add_button("Fermer", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        try:
            if not same_process(app.main):
                raise ProcessLookupError("L’application a changé ou s’est déjà arrêtée.")
            self.screen.force_update()
            windows = self.windows(app)
            if bool(windows) != initially_windowed:
                raise RuntimeError("L’état de l’application a changé. Sélectionne-la à nouveau.")
            if windows:
                members = {process.pid: process for process in app.members}
                for window in windows:
                    if same_process(members[window.get_pid()]):
                        window.close(Gdk.CURRENT_TIME)
                self.status.set_text(f"Demande de fermeture envoyée à {app.name}.")
            else:
                end_background(app.main)
                self.status.set_text(f"Signal d’arrêt envoyé à {app.name}.")
        except (OSError, RuntimeError) as error:
            self.status.set_text(str(error))
        self.refresh()
