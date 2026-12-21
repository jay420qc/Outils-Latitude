#!/usr/bin/python3
"""Moniteur système pour Cinnamon."""
import json
from pathlib import Path
import shutil
import subprocess
from threading import Thread

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


# Le service temporaire exécute ce code avec Python isolé et des chemins fixes.
FAN_DRIVER = """
from pathlib import Path

HWMON = Path("/sys/class/hwmon")

def chips(driver):
    for path in HWMON.glob("hwmon*"):
        try:
            if (path / "name").read_text().strip() == driver:
                yield path
        except OSError:
            continue

def controller():
    for path in chips("dell_smm"):
        if all((path / name).exists() for name in ("fan1_input", "pwm1_enable", "pwm1")):
            return path
    raise OSError("Pilote Dell compatible introuvable.")

def automatic(path):
    control = path / "pwm1_enable"
    control.write_text("2")
    if control.read_text().strip() != "2":
        raise OSError("Le pilote Dell n’a pas confirmé le mode automatique.")
"""

FAN_RESTORE = FAN_DRIVER + '\nautomatic(controller())'

FAN_MANUAL = FAN_DRIVER + """
import select
import sys
import time

def check_temperature():
    inputs = [sensor for path in chips("coretemp") for sensor in path.glob("temp*_input")]
    readings = [int(sensor.read_text()) for sensor in inputs]
    if not readings or min(readings) <= 0:
        raise OSError("Température du CPU indisponible.")
    if max(readings) >= 85000:
        raise OSError("Limite de 85 °C atteinte.")

def stopped(timeout):
    return bool(select.select([sys.stdin], [], [], timeout)[0])

def run():
    if stopped(0):
        return
    path = controller()
    level = int(sys.argv[1])
    if level not in (128, 255):
        raise ValueError("Niveau de ventilation invalide.")
    check_temperature()
    clock = lambda: time.clock_gettime(time.CLOCK_BOOTTIME)
    start = clock()
    try:
        (path / "pwm1_enable").write_text("1")
        (path / "pwm1").write_text(str(level))
        print("FAN_ACTIVE", flush=True)
        while clock() - start < 120 and not stopped(1):
            check_temperature()
            if (path / "pwm1_enable").read_text().strip() != "1":
                break
            if clock() - start >= 8 and int((path / "fan1_input").read_text()) <= 0:
                raise OSError("Le ventilateur n’a pas atteint une vitesse mesurable.")
    finally:
        automatic(path)

try:
    run()
except (OSError, ValueError) as error:
    sys.exit(str(error))
"""


def fan_command(level):
    if level is None:
        return ["/usr/bin/pkexec", "/usr/bin/python3", "-I", "-c", FAN_RESTORE]
    restore = f"/usr/bin/python3 -I -c {json.dumps(FAN_RESTORE, ensure_ascii=False)}"
    return [
        "/usr/bin/pkexec", "/usr/bin/systemd-run", "--quiet", "--collect",
        "--pipe", "--wait", "--expand-environment=no",
        "--unit=outils-latitude-ventilateur.service", "--property=Type=exec",
        "--property=RuntimeMaxSec=130s", "--property=TimeoutStopSec=5s",
        "--property=ExecStopPost=" + restore,
        "/usr/bin/python3", "-I", "-c", FAN_MANUAL, str(level),
    ]


def read_cpu():
    fields = [int(value) for value in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    return sum(fields), sum(fields[3:5])


def read_ram():
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable"):
            values[key] = int(value.split()[0])
    return values["MemTotal"] - values["MemAvailable"], values["MemTotal"]


def sensors():
    temperatures, fans = [], []
    for chip in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            driver = (chip / "name").read_text().strip()
        except OSError:
            continue
        for prefix, readings in (("temp", temperatures), ("fan", fans)):
            for path in sorted(chip.glob(f"{prefix}[0-9]*_input")):
                channel = path.name.removesuffix("_input")
                try:
                    value = int(path.read_text())
                except (OSError, ValueError):
                    continue
                try:
                    label = path.with_name(channel + "_label").read_text().strip()
                except OSError:
                    label = channel
                readings.append((f"{driver} · {label}", value))
    return temperatures, fans


class MonitorPanel(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=9, margin=16)
        self.previous_cpu = read_cpu()
        self.cpu = Gtk.ProgressBar(show_text=True, text="CPU · mesure en cours")
        self.ram = Gtk.ProgressBar(show_text=True)
        self.temperatures = Gtk.Label(xalign=0, selectable=True)
        self.fans = Gtk.Label(xalign=0, selectable=True)
        for widget in (self.cpu, self.ram, self.temperatures, self.fans):
            self.pack_start(widget, False, False, 0)
        self.add_fan_controls()
        controls = Gtk.Box(spacing=8)
        self.pack_start(controls, False, False, 0)
        self.pin = Gtk.CheckButton(label="Toujours au-dessus", active=True, no_show_all=True)
        self.pin.connect("toggled", self.pin_changed)
        controls.pack_start(self.pin, True, True, 0)
        interval = Gtk.ComboBoxText()
        for seconds in (1, 2, 5):
            interval.append(str(seconds), f"{seconds} s")
        interval.set_active(0)
        controls.pack_end(interval, False, False, 0)
        self.refresh()
        self.timer = GLib.timeout_add(1000, self.refresh)
        interval.connect("changed", self.change_interval)
        self.connect("destroy", self.close)

    def set_floating(self, floating):
        self.pin.set_visible(floating)
        if floating:
            self.pin_changed(self.pin)

    def pin_changed(self, button):
        self.get_toplevel().set_keep_above(button.get_active())

    def close(self, *_):
        self.fan_closed = True
        self.stop_fan()
        GLib.source_remove(self.timer)

    def add_fan_controls(self):
        self.fan_job = None
        self.fan_closed = False
        buttons = Gtk.Box(spacing=6)
        self.pack_start(buttons, False, False, 0)
        self.fan_buttons = []
        for name, level in (("Auto BIOS", None), ("Moyen", 128), ("Maximum", 255)):
            button = Gtk.Button(label=name)
            button.connect("clicked", self.set_fan, level, name)
            buttons.pack_start(button, True, True, 0)
            self.fan_buttons.append(button)
        self.fan_status = Gtk.Label(xalign=0, wrap=True, max_width_chars=42)
        self.pack_start(self.fan_status, False, False, 0)
        try:
            driver = next(path for path in Path("/sys/class/hwmon").glob("hwmon*")
                          if (path / "name").read_text().strip() == "dell_smm")
            # Une interface d’activation lisible permet de confirmer le retour en Auto.
            (driver / "pwm1_enable").read_text()
            available = (driver / "pwm1").is_file() and all(
                shutil.which(tool) for tool in ("pkexec", "systemd-run")
            )
        except (OSError, StopIteration):
            available = False
        for button in self.fan_buttons:
            button.set_sensitive(available)
        self.fan_status.set_text(
            "Réglage manuel temporaire · 2 min maximum" if available
            else "Réglage du ventilateur indisponible"
        )

    def stop_fan(self):
        if self.fan_job and self.fan_job.stdin and not self.fan_job.stdin.closed:
            self.fan_job.stdin.close()

    def set_fan(self, _, level, name):
        if self.fan_job:
            if level is None:
                self.stop_fan()
                self.fan_buttons[0].set_sensitive(False)
                self.fan_status.set_text("Retour en Auto BIOS…")
            return
        self.fan_status.set_text("Autorisation administrateur requise…")
        try:
            job = subprocess.Popen(
                fan_command(level), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
            )
        except OSError as error:
            self.fan_status.set_text(str(error))
            return
        self.fan_job = job
        for button in self.fan_buttons:
            button.set_sensitive(False)

        def watch():
            messages = []
            with job.stdout:
                for line in job.stdout:
                    line = line.strip()
                    if line == "FAN_ACTIVE":
                        GLib.idle_add(self.fan_active, name)
                    elif line:
                        messages.append(line)
            code = job.wait()
            GLib.idle_add(self.fan_finished, code, messages)

        Thread(target=watch, daemon=True).start()

    def fan_active(self, name):
        if not self.fan_closed:
            self.fan_status.set_text(f"{name} · retour automatique après 2 min ou à 85 °C")
            self.fan_buttons[0].set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def fan_finished(self, code, messages):
        self.stop_fan()
        self.fan_job = None
        if not self.fan_closed:
            for button in self.fan_buttons:
                button.set_sensitive(True)
            detail = messages[0] if messages else f"Code {code}."
            self.fan_status.set_text(f"Commande interrompue · {detail}" if code else "Auto BIOS")
        return GLib.SOURCE_REMOVE

    def change_interval(self, widget):
        GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(int(widget.get_active_id()) * 1000, self.refresh)

    def refresh(self):
        total, idle = read_cpu()
        old_total, old_idle = self.previous_cpu
        if total > old_total:
            usage = min(1, max(0, 1 - (idle - old_idle) / (total - old_total)))
            self.cpu.set_fraction(usage)
            self.cpu.set_text(f"CPU · {usage:.0%}")
        self.previous_cpu = total, idle
        used, capacity = read_ram()
        self.ram.set_fraction(used / capacity)
        self.ram.set_text(f"RAM · {used / 1048576:.1f} / {capacity / 1048576:.1f} Gio")
        temperatures, fans = sensors()
        self.temperatures.set_text("\n".join(
            f"{name}   {value / 1000:.1f} °C" for name, value in temperatures
        ) or "Températures indisponibles")
        self.fans.set_text("\n".join(
            f"{name}   {value} tr/min" for name, value in fans
        ) or "Vitesse du ventilateur indisponible")
        return GLib.SOURCE_CONTINUE


class Monitor(Gtk.Window):
    def __init__(self):
        super().__init__(title="Moniteur de ressources")
        self.set_default_size(325, -1)
        panel = MonitorPanel()
        self.add(panel)
        panel.set_floating(True)


if __name__ == "__main__":
    window = Monitor()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()
