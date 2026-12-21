#!/bin/sh
set -eu
source_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
data_dir=${XDG_DATA_HOME:-"$HOME/.local/share"}
case "$data_dir" in
    /*) ;;
    *) data_dir="$HOME/.local/share" ;;
esac
uuid='ressources-latitude@local'
destination="$data_dir/cinnamon/applets/$uuid"
install -d -- "$destination"
install -m 644 -- "$source_dir/$uuid/metadata.json" "$source_dir/$uuid/applet.js" \
    "$source_dir/$uuid/settings-schema.json" "$destination/"

/usr/bin/python3 - "$uuid" <<'PY'
import sys

from gi.repository import Gio, GLib

uuid = sys.argv[1]
source = Gio.SettingsSchemaSource.get_default()
if source is None or source.lookup("org.cinnamon", True) is None:
    sys.exit("Cinnamon est requis pour activer l’applet.")

settings = Gio.Settings.new("org.cinnamon")
entries = [entry.split(":") for entry in settings.get_strv("enabled-applets")]
if any(len(entry) >= 5 and entry[3] == uuid for entry in entries):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    bus.call_sync(
        "org.Cinnamon", "/org/Cinnamon", "org.Cinnamon", "ReloadXlet",
        GLib.Variant("(ss)", (uuid, "APPLET")), None, Gio.DBusCallFlags.NONE, 5000, None,
    )
else:
    panels = [panel.split(":") for panel in settings.get_strv("panels-enabled")]
    horizontal = [panel for panel in panels if len(panel) >= 3 and panel[2] in ("top", "bottom")]
    if not horizontal:
        sys.exit("Ajoute Ressources Latitude depuis le gestionnaire d’applets de Cinnamon.")
    target = next((panel for panel in horizontal if panel[2] == "bottom"), horizontal[0])
    panel_name = "panel" + target[0]

    right = [entry for entry in entries if len(entry) >= 5
             and entry[:2] == [panel_name, "right"] and entry[2].isdigit()]
    clock = next((entry for entry in right if entry[3] == "calendar@cinnamon.org"), None)
    if clock is not None:
        position = int(clock[2])
        for entry in right:
            if int(entry[2]) >= position:
                entry[2] = str(int(entry[2]) + 1)
    else:
        position = max((int(entry[2]) for entry in right), default=-1) + 1
    used_ids = [int(entry[4]) for entry in entries if len(entry) >= 5 and entry[4].isdigit()]
    instance_id = max(settings.get_int("next-applet-id"), max(used_ids, default=-1) + 1)
    entries.append([panel_name, "right", str(position), uuid, str(instance_id)])
    settings.delay()
    if not settings.set_int("next-applet-id", instance_id + 1) or not settings.set_strv(
        "enabled-applets", [":".join(entry) for entry in entries]
    ):
        settings.revert()
        sys.exit("Cinnamon a refusé la modification du panneau.")
    settings.apply()
    Gio.Settings.sync()

print("Ressources Latitude est activé dans la barre Cinnamon.")
PY
