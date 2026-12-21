#!/usr/bin/python3
"""Outils Latitude, une application Cinnamon pour le système et le stockage."""
import sys

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gio, Gtk

from capture import CapturePanel, RECORD, SCREENSHOT, ScreenCapture
from moniteur import MonitorPanel
from nettoyeur import CleanerPanel
from performances import PerformancePanel
from stockage import DuplicatesPanel, UsbPanel


class ToolsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Outils Latitude")
        self.set_default_size(820, 590)
        self.floating = None

        header = Gtk.HeaderBar(title="Outils Latitude", show_close_button=True)
        self.set_titlebar(header)
        self.float_button = Gtk.Button(label="Détacher le moniteur")
        self.float_button.connect("clicked", self.toggle_monitor)
        header.pack_end(self.float_button)

        notebook = Gtk.Notebook()
        self.add(notebook)
        self.monitor_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.monitor = MonitorPanel()
        self.monitor_page.pack_start(self.monitor, False, False, 0)
        self.detached_message = Gtk.Label(
            label="Le moniteur est ouvert dans une fenêtre flottante.",
            margin=20,
            no_show_all=True,
        )
        self.monitor_page.pack_start(self.detached_message, True, True, 0)
        notebook.append_page(self.monitor_page, Gtk.Label(label="Moniteur de ressources"))
        self.cleaner = CleanerPanel()
        notebook.append_page(self.cleaner, Gtk.Label(label="Nettoyeur de disque"))
        self.duplicates = DuplicatesPanel()
        notebook.append_page(self.duplicates, Gtk.Label(label="Doublons"))
        self.usb = UsbPanel()
        notebook.append_page(self.usb, Gtk.Label(label="Test USB"))
        self.capture_panel = CapturePanel(app.screen_capture)
        notebook.append_page(self.capture_panel, Gtk.Label(label="Capture"))
        self.performance = PerformancePanel()
        notebook.append_page(self.performance, Gtk.Label(label="Performances"))
        self.notebook = notebook

    def toggle_monitor(self, *_):
        if self.floating is not None:
            self.attach_monitor()
            return

        self.floating = Gtk.Window(
            title="Moniteur de ressources",
            transient_for=self,
            destroy_with_parent=True,
        )
        self.floating.set_default_size(340, -1)
        self.floating.connect("delete-event", self.attach_monitor)
        self.monitor_page.remove(self.monitor)
        self.floating.add(self.monitor)
        self.monitor.set_floating(True)
        self.detached_message.show()
        self.float_button.set_label("Rattacher le moniteur")
        self.floating.show_all()
        self.floating.present()

    def attach_monitor(self, *_):
        window = self.floating
        window.remove(self.monitor)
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
