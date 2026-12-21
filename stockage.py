"""Détection de doublons et mesure des vitesses USB."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import mmap
import os
from pathlib import Path
import stat
from threading import Event
import time
from uuid import uuid4

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango

from nettoyeur import UID, directory, human, mount_id, mounted_volumes, open_volume

MIB = 1024 * 1024


class OperationStopped(Exception):
    pass


def check_stop(cancel):
    if cancel.is_set():
        raise OperationStopped()


@dataclass(frozen=True)
class FileCopy:
    path: Path
    device: int
    inode: int
    size: int
    modified: int
    changed: int

    @classmethod
    def from_stat(cls, path, info):
        return cls(path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def matches(self, info):
        return (
            stat.S_ISREG(info.st_mode) and info.st_uid == UID and info.st_nlink == 1
            and self == FileCopy.from_stat(self.path, info)
        )


@dataclass(frozen=True)
class DuplicateGroup:
    digest: bytes
    copies: tuple[FileCopy, ...]


@contextmanager
def open_copy(copy):
    parent = directory(copy.path.parent)
    try:
        fd = os.open(
            copy.path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent,
        )
        try:
            if not copy.matches(os.fstat(fd)):
                raise OSError("Le fichier a changé depuis l’analyse.")
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def hash_copy(copy, cancel):
    digest = hashlib.sha256()
    with open_copy(copy) as fd:
        while block := os.read(fd, MIB):
            check_stop(cancel)
            digest.update(block)
        if not copy.matches(os.fstat(fd)):
            raise OSError("Le fichier a changé pendant la lecture.")
    return digest.digest()


def find_duplicates(root, cancel, progress):
    sizes = defaultdict(list)
    seen_dirs = set()
    seen_files = set()
    skipped = 0
    trash_home = Path(GLib.get_user_data_dir()) / "Trash"

    def record_error(_):
        nonlocal skipped
        skipped += 1

    progress("Recherche des fichiers…")
    root_fd = directory(root)
    try:
        device = os.fstat(root_fd).st_dev
        root_mount = mount_id(root_fd)
        for name, dirs, files, fd in os.fwalk(".", onerror=record_error, dir_fd=root_fd):
            check_stop(cancel)
            info = os.fstat(fd)
            inode = (info.st_dev, info.st_ino)
            if info.st_dev != device or inode in seen_dirs or mount_id(fd) != root_mount:
                dirs.clear()
                continue
            seen_dirs.add(inode)
            folder = root / name
            dirs[:] = [child for child in dirs
                       if child not in (".Trash", f".Trash-{UID}") and folder / child != trash_home]
            for filename in files:
                check_stop(cancel)
                try:
                    entry = os.stat(filename, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    skipped += 1
                    continue
                if (
                    entry.st_dev != device or entry.st_uid != UID or not stat.S_ISREG(entry.st_mode)
                    or entry.st_nlink != 1 or entry.st_size == 0 or entry.st_ino in seen_files
                ):
                    continue
                seen_files.add(entry.st_ino)
                sizes[entry.st_size].append(FileCopy.from_stat(folder / filename, entry))
    finally:
        os.close(root_fd)

    progress("Comparaison du contenu des fichiers de même taille…")
    groups = []
    for size in sorted(sizes, reverse=True):
        check_stop(cancel)
        candidates = sizes[size]
        if len(candidates) < 2:
            continue
        matching = defaultdict(list)
        for copy in candidates:
            try:
                matching[hash_copy(copy, cancel)].append(copy)
            except OSError:
                skipped += 1
        for digest, copies in matching.items():
            if len(copies) > 1:
                ordered = sorted(copies, key=lambda copy: os.fsencode(copy.path))
                groups.append(DuplicateGroup(digest, tuple(ordered)))
    return groups, skipped


def still_present(copy):
    try:
        with open_copy(copy):
            return True
    except OSError:
        return False


def display_path(path):
    return os.fsencode(path).decode("utf-8", errors="replace")


def trash_duplicates(selection, cancel):
    moved = 0
    failures = []
    try:
        for group, copies in selection:
            check_stop(cancel)
            chosen = set(copies)
            kept = None
            for copy in group.copies:
                if copy in chosen:
                    continue
                try:
                    if hash_copy(copy, cancel) == group.digest:
                        kept = copy
                        break
                except OSError:
                    continue
            for copy in copies:
                check_stop(cancel)
                try:
                    if kept is None:
                        raise OSError("La copie à conserver a changé ou a disparu.")
                    if hash_copy(copy, cancel) != group.digest or not still_present(copy):
                        raise OSError("Le contenu du fichier a changé.")
                    if not still_present(kept):
                        raise OSError("La copie à conserver a changé ou a disparu.")
                    check_stop(cancel)
                    if not Gio.File.new_for_path(os.fspath(copy.path)).trash(None):
                        raise OSError("La corbeille n’est pas accessible.")
                    moved += 1
                except (OSError, GLib.Error) as error:
                    reason = error.message if isinstance(error, GLib.Error) else str(error)
                    failures.append(f"{display_path(copy.path.name)} · {reason}")
    except OperationStopped:
        return moved, failures, True
    return moved, failures, False


@dataclass(frozen=True)
class UsbResult:
    write_rate: float
    read_rate: float
    direct_read: bool


def file_identity(info):
    return info.st_dev, info.st_ino


def read_test_file(parent, name, original, size, cancel, direct):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if direct:
        flags |= os.O_DIRECT
    fd = os.open(name, flags, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if file_identity(info) != original or info.st_size != size:
            raise OSError("Le fichier de test a changé.")
        if not direct:
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass
        with mmap.mmap(-1, MIB) as buffer:
            total = 0
            start = time.perf_counter()
            while total < size:
                check_stop(cancel)
                read = os.readv(fd, [buffer])
                if not read:
                    raise OSError("Le fichier de test est incomplet.")
                total += read
            return total / max(time.perf_counter() - start, 1e-9)
    finally:
        os.close(fd)


def test_usb(volume, size, cancel, progress):
    if not volume.is_usb or size < MIB or size % MIB:
        raise ValueError("Sélectionne un volume USB et une taille de test valide.")
    check_stop(cancel)
    with open_volume(volume) as parent:
        space = os.fstatvfs(parent)
        if space.f_flag & os.ST_RDONLY:
            raise OSError("Le volume USB est monté en lecture seule.")
        if space.f_bavail * space.f_frsize < size + 16 * MIB:
            raise OSError("Espace insuffisant pour le fichier temporaire et une marge de 16 Mio.")
        name = f".outils-latitude-usb-{uuid4().hex}.tmp"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=parent)
        original = file_identity(os.fstat(fd))
        try:
            data = memoryview(os.urandom(MIB))
            progress("Mesure de l’écriture et de sa synchronisation…")
            start = time.perf_counter()
            for _ in range(size // MIB):
                check_stop(cancel)
                offset = 0
                while offset < MIB:
                    written = os.write(fd, data[offset:])
                    if not written:
                        raise OSError("L’écriture du fichier temporaire a été interrompue.")
                    offset += written
            os.fsync(fd)
            write_rate = size / max(time.perf_counter() - start, 1e-9)

            check_stop(cancel)
            progress("Mesure de la lecture…")
            direct = True
            try:
                read_rate = read_test_file(parent, name, original, size, cancel, direct=True)
            except OSError as error:
                if error.errno not in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
                    raise
                direct = False
                read_rate = read_test_file(parent, name, original, size, cancel, direct=False)
            return UsbResult(write_rate, read_rate, direct)
        finally:
            try:
                entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if file_identity(entry) == original:
                    os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass
            finally:
                os.close(fd)


class StoragePanel(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=18)
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.cancel = None
        self.closed = False
        self.connect("destroy", self.on_destroy)
        self.status = Gtk.Label(xalign=0, wrap=True)
        self.cancel_button = Gtk.Button(label="Annuler")
        self.cancel_button.set_sensitive(False)
        self.cancel_button.connect("clicked", self.cancel_job)

    def cancel_job(self, *_):
        if self.cancel:
            self.cancel.set()
            self.cancel_button.set_sensitive(False)
            self.status.set_text("Annulation en cours…")

    def on_destroy(self, *_):
        self.closed = True
        if self.cancel:
            self.cancel.set()
        self.worker.shutdown(wait=False, cancel_futures=True)

    def start(self, message, work, done):
        self.cancel = Event()
        cancel = self.cancel
        self.update_controls()
        self.status.set_text(message)

        def progress(message):
            def show():
                if not self.closed and self.cancel is cancel and not cancel.is_set():
                    self.status.set_text(message)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(show)

        def finish(future):
            if self.closed:
                return GLib.SOURCE_REMOVE
            self.cancel = None
            self.update_controls()
            try:
                done(future.result())
            except OperationStopped:
                self.status.set_text("Opération annulée.")
            except (OSError, ValueError, GLib.Error) as error:
                self.status.set_text(str(error))
            return GLib.SOURCE_REMOVE

        self.worker.submit(work, cancel, progress).add_done_callback(
            lambda future: GLib.idle_add(finish, future),
        )

    def update_controls(self):
        self.cancel_button.set_sensitive(self.cancel is not None and not self.cancel.is_set())


class DuplicatesPanel(StoragePanel):
    def __init__(self):
        super().__init__()
        self.groups = []
        self.rows = Gtk.TreeStore(bool, bool, str, str, int, int)
        self.folder = Gtk.FileChooserButton(title="Choisir un dossier", action=Gtk.FileChooserAction.SELECT_FOLDER)
        self.folder.set_filename(os.fspath(Path.home()))
        self.folder.connect("file-set", self.changed_folder)
        picker = Gtk.Box(spacing=8)
        picker.pack_start(Gtk.Label(label="Dossier"), False, False, 0)
        picker.pack_start(self.folder, True, True, 0)
        self.pack_start(picker, False, False, 0)

        self.view = Gtk.TreeView(model=self.rows)
        toggle = Gtk.CellRendererToggle()
        toggle.connect("toggled", self.toggle)
        self.view.append_column(Gtk.TreeViewColumn("Choix", toggle, active=0, activatable=1, visible=1))
        path = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        location = Gtk.TreeViewColumn("Fichiers", path, text=2)
        location.set_expand(True)
        self.view.append_column(location)
        self.view.append_column(Gtk.TreeViewColumn("Taille", Gtk.CellRendererText(), text=3))
        self.view.set_tooltip_column(2)
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.view)
        self.pack_start(scroll, True, True, 0)
        self.pack_start(self.status, False, False, 0)
        self.status.set_text("Choisis un dossier et lance l’analyse. Déplie ensuite les groupes pour choisir les copies.")

        actions = Gtk.Box(spacing=8)
        self.scan_button = Gtk.Button(label="Rechercher les doublons")
        self.scan_button.connect("clicked", self.scan)
        self.trash_button = Gtk.Button(label="Mettre la sélection à la corbeille")
        self.trash_button.connect("clicked", self.trash)
        for button in (self.scan_button, self.trash_button, self.cancel_button):
            actions.pack_start(button, False, False, 0)
        self.pack_start(actions, False, False, 0)
        self.update_controls()

    def chosen(self):
        choices = []
        for group_row in self.rows:
            group = self.groups[group_row[4]]
            copies = [group.copies[row[5]] for row in group_row.iterchildren() if row[0]]
            if copies:
                choices.append((group, copies))
        return choices

    def update_controls(self):
        super().update_controls()
        available = self.cancel is None
        self.folder.set_sensitive(available)
        self.view.set_sensitive(available)
        self.scan_button.set_sensitive(available and bool(self.folder.get_filename()))
        self.trash_button.set_sensitive(available and bool(self.chosen()))

    def changed_folder(self, *_):
        self.groups = []
        self.rows.clear()
        self.status.set_text("Lance l’analyse du dossier sélectionné.")
        self.update_controls()

    def toggle(self, _, path):
        row = self.rows[path]
        if not row[1]:
            return
        group = row.parent
        if not row[0] and sum(not child[0] for child in group.iterchildren()) <= 1:
            self.status.set_text("Garde au moins un fichier dans chaque groupe.")
            return
        row[0] = not row[0]
        chosen = [copy for _, copies in self.chosen() for copy in copies]
        self.status.set_text(f"{len(chosen)} fichier(s) sélectionné(s) · {human(sum(copy.size for copy in chosen))}")
        self.update_controls()

    def scan(self, *_):
        folder = self.folder.get_filename()
        if not folder or self.cancel is not None:
            return
        root = Path(folder)
        self.groups = []
        self.rows.clear()

        def done(result):
            self.groups, skipped = result
            copies = 0
            for group_index, group in enumerate(self.groups):
                size = human(group.copies[0].size)
                filename = display_path(group.copies[0].path.name)
                label = f"{len(group.copies)} fichiers identiques · {filename}"
                parent = self.rows.append(None, [False, False, label, size, group_index, -1])
                for copy_index, copy in enumerate(group.copies):
                    self.rows.append(parent, [False, True, display_path(copy.path), size, group_index, copy_index])
                copies += len(group.copies) - 1
            if self.groups:
                self.view.expand_row(Gtk.TreePath.new_first(), False)
            status = f"{len(self.groups)} groupe(s) · {copies} copie(s) supplémentaire(s)"
            if skipped:
                status += f" · {skipped} lecture(s) ignorée(s)"
            self.status.set_text(status)
            self.update_controls()

        self.start("Analyse en cours…", lambda cancel, update: find_duplicates(root, cancel, update), done)

    def trash(self, *_):
        selection = self.chosen()
        if not selection or self.cancel is not None:
            return
        files = [copy for _, copies in selection for copy in copies]
        dialog = Gtk.MessageDialog(
            transient_for=self.get_toplevel(), modal=True,
            text=f"Mettre {len(files)} fichier(s) à la corbeille ?",
            buttons=Gtk.ButtonsType.CANCEL,
        )
        dialog.format_secondary_text(
            f"Taille totale des fichiers sélectionnés : {human(sum(copy.size for copy in files))}. "
            "Une copie de chaque groupe sera conservée. L’espace sera libéré en vidant la corbeille."
        )
        dialog.add_button("Mettre à la corbeille", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        def done(result):
            moved, failures, stopped = result
            self.clear_results()
            status = f"{moved} fichier(s) mis à la corbeille."
            if stopped:
                status += " Opération interrompue."
            if failures:
                status += f" {len(failures)} échec(s) · {failures[0]}"
            self.status.set_text(status)

        self.start("Vérification des copies avant la mise à la corbeille…",
                   lambda cancel, update: trash_duplicates(selection, cancel), done)

    def clear_results(self):
        self.groups = []
        self.rows.clear()
        self.update_controls()


class UsbPanel(StoragePanel):
    def __init__(self):
        super().__init__()
        self.devices = []
        self.device = Gtk.ComboBoxText()
        self.device.connect("changed", self.selection_changed)
        self.refresh_button = Gtk.Button(label="Actualiser les périphériques USB")
        self.refresh_button.connect("clicked", self.refresh)
        picker = Gtk.Box(spacing=8)
        picker.pack_start(Gtk.Label(label="Volume USB"), False, False, 0)
        picker.pack_start(self.device, True, True, 0)
        picker.pack_start(self.refresh_button, False, False, 0)
        self.pack_start(picker, False, False, 0)

        options = Gtk.Box(spacing=8)
        options.pack_start(Gtk.Label(label="Taille du fichier temporaire"), False, False, 0)
        self.size = Gtk.ComboBoxText()
        for size in (64, 128, 256):
            self.size.append(str(size), f"{size} Mio")
        self.size.set_active_id("128")
        options.pack_start(self.size, False, False, 0)
        self.pack_start(options, False, False, 0)

        self.rates = Gtk.Label(xalign=0, selectable=True)
        self.pack_start(self.rates, False, False, 0)
        self.pack_start(self.status, False, False, 0)
        actions = Gtk.Box(spacing=8)
        self.test_button = Gtk.Button(label="Mesurer la vitesse")
        self.test_button.connect("clicked", self.measure)
        actions.pack_start(self.test_button, False, False, 0)
        actions.pack_start(self.cancel_button, False, False, 0)
        self.pack_start(actions, False, False, 0)
        self.refresh()

    def selected(self):
        index = self.device.get_active()
        return self.devices[index] if 0 <= index < len(self.devices) else None

    def update_controls(self):
        super().update_controls()
        available = self.cancel is None
        self.device.set_sensitive(available and bool(self.devices))
        self.size.set_sensitive(available)
        self.refresh_button.set_sensitive(available)
        self.test_button.set_sensitive(available and self.selected() is not None)

    def selection_changed(self, *_):
        self.rates.set_text("")
        volume = self.selected()
        self.status.set_text(f"Point de montage · {volume.path}" if volume else "Aucun volume USB monté.")
        self.update_controls()

    def refresh(self, *_):
        previous = self.selected()

        def done(devices):
            self.devices = devices
            self.device.remove_all()
            for volume in devices:
                self.device.append_text(volume.label)
            self.device.set_active(devices.index(previous) if previous in devices else 0 if devices else -1)
            self.selection_changed()

        self.start("Recherche des volumes USB montés…",
                   lambda cancel, update: [volume for volume in mounted_volumes() if volume.is_usb], done)

    def measure(self, *_):
        volume = self.selected()
        if volume is None or self.cancel is not None:
            return
        size = int(self.size.get_active_id()) * MIB
        self.rates.set_text("")

        def done(result):
            self.rates.set_text(
                f"Écriture   {result.write_rate / MIB:.1f} Mio/s\nLecture   {result.read_rate / MIB:.1f} Mio/s"
            )
            mode = "Lecture directe." if result.direct_read else "Lecture tamponnée avec demande d’éviction du cache."
            self.status.set_text(f"{volume.label} · {human(size)}. {mode} Fichier temporaire supprimé.")

        self.start("Test USB en cours…", lambda cancel, update: test_usb(volume, size, cancel, update), done)
