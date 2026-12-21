#!/usr/bin/python3
"""Outils Latitude, une application GTK pour le système et le stockage."""
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, Gtk

from capture import CapturePanel, RECORD, SCREENSHOT, ScreenCapture
from moniteur import MonitorPanel
from nettoyeur import CleanerPanel
from performances import PerformancePanel
from stockage import DuplicatesPanel, UsbPanel


def screen_workarea(window=None):
    """Dimensions utilisables sur le moniteur courant."""
    display = Gdk.Display.get_default()
    if display is None:
        return None
    monitor = None
    if window is not None and window.get_window() is not None:
        monitor = display.get_monitor_at_window(window.get_window())
    if monitor is None:
        monitor = display.get_primary_monitor()
    if monitor is None and display.get_n_monitors():
        monitor = display.get_monitor(0)
    return monitor.get_workarea() if monitor is not None else None


def available_size(window=None):
    area = screen_workarea(window)
    if area is None:
        return 760, 500
    return max(1, area.width - 32), max(1, area.height - 72)


def fitted_size(width, height, window=None):
    available_width, available_height = available_size(window)
    return min(width, available_width), min(height, available_height)


class ToolsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Outils Latitude")
        self.set_default_size(*fitted_size(820, 590))
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_resizable(True)
        self.floating = None

        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add(layout)
        toolbar = Gtk.Box(spacing=8, margin=6)
        layout.pack_start(toolbar, False, False, 0)
        self.float_button = Gtk.Button(label="Détacher le moniteur")
        self.float_button.connect("clicked", self.toggle_monitor)
        toolbar.pack_end(self.float_button, False, False, 0)
        self.size_choice = Gtk.ComboBoxText()
        self.size_choice.append_text("Taille de fenêtre")
        for label in ("Compacte", "Normale", "Grande", "Plein écran", "Adapter à l’écran"):
            self.size_choice.append_text(label)
        self.size_choice.set_active(0)
        self.size_choice.connect("changed", self.change_size)
        toolbar.pack_start(self.size_choice, False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        layout.pack_start(notebook, True, True, 0)

        def add_page(widget, label):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scroll.add(widget)
            notebook.append_page(scroll, Gtk.Label(label=label))

        self.monitor_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.monitor = MonitorPanel()
        self.monitor_page.pack_start(self.monitor, False, False, 0)
        self.detached_message = Gtk.Label(
            label="Le moniteur est ouvert dans une fenêtre flottante.",
            margin=20,
            no_show_all=True,
        )
        self.monitor_page.pack_start(self.detached_message, True, True, 0)
        add_page(self.monitor_page, "Moniteur de ressources")
        self.cleaner = CleanerPanel()
        add_page(self.cleaner, "Nettoyeur de disque")
        self.duplicates = DuplicatesPanel()
        add_page(self.duplicates, "Doublons")
        self.usb = UsbPanel()
        add_page(self.usb, "Test USB")
        self.capture_panel = CapturePanel(app.screen_capture)
        add_page(self.capture_panel, "Capture")
        self.performance = PerformancePanel()
        add_page(self.performance, "Performances")
        self.notebook = notebook

    def change_size(self, choice):
        selected = choice.get_active()
        if selected == 4:
            self.fullscreen()
        elif selected == 5:
            self.unfullscreen()
            self.unmaximize()
            self.resize(*available_size(self))
            area = screen_workarea(self)
            if area is not None:
                self.move(area.x + 16, area.y + 32)
        elif selected in (1, 2, 3):
            self.unfullscreen()
            self.unmaximize()
            width, height = {1: (640, 480), 2: (820, 590), 3: (1100, 760)}[selected]
            self.resize(*fitted_size(width, height, self))
        choice.set_active(0)

    def toggle_monitor(self, *_):
        if self.floating is not None:
            self.attach_monitor()
            return

        self.floating = Gtk.Window(
            title="Moniteur de ressources",
            transient_for=self,
            destroy_with_parent=True,
        )
        self.floating.set_default_size(*fitted_size(340, 420, self))
        self.floating.set_resizable(True)
        self.floating.connect("delete-event", self.attach_monitor)
        self.monitor_page.remove(self.monitor)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.monitor)
        self.floating.add(scroll)
        self.monitor.set_floating(True)
        self.detached_message.show()
        self.float_button.set_label("Rattacher le moniteur")
        self.floating.show_all()
        self.floating.present()

    def attach_monitor(self, *_):
        window = self.floating
        self.monitor.get_parent().remove(self.monitor)
        self.monitor_page.pack_start(self.monitor, False, False, 0)
        self.monitor.set_floating(False)
        self.detached_message.hide()
        self.float_button.set_label("Détacher le moniteur")
        self.floating = None
        window.destroy()
        return True


class ToolsApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.latitude.Outils", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.screen_capture = ScreenCapture(self)

    def do_command_line(self, command_line):
        arguments = command_line.get_arguments()[1:]
        if not arguments:
            self.activate()
        elif arguments == [SCREENSHOT]:
            self.screen_capture.screenshot()
        elif arguments == [RECORD]:
            self.screen_capture.toggle_recording()
        else:
            return 2
        return 0

    def do_activate(self):
        window = self.get_active_window()
        if window is None:
            window = ToolsWindow(self)
            window.show_all()
        window.present()


if __name__ == "__main__":
    sys.exit(ToolsApp().run(sys.argv))
