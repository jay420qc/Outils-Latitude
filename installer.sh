#!/bin/sh
set -eu
case "${1:-}" in
    ''|--avec-applet) ;;
    *)
        printf '%s\n' 'Utilisation : bash installer.sh [--avec-applet]' >&2
        exit 2
        ;;
esac
source_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
data_dir=${XDG_DATA_HOME:-"$HOME/.local/share"}
case "$data_dir" in
    /*) ;;
    *) data_dir="$HOME/.local/share" ;;
esac

if ! /usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk'; then
    printf '%s\n' 'GTK 3 et Python GI sont requis (paquets python3-gi et gir1.2-gtk-3.0).' >&2
    exit 1
fi

app_dir="$data_dir/outils-latitude"
install -d -- "$app_dir" "$data_dir/applications"
staging=$(mktemp -d "$app_dir/.installation.XXXXXX")
modules="moniteur nettoyeur stockage capture performances outils"
cleanup() {
    for module in $modules; do
        rm -f -- "$staging/$module.py"
    done
    rmdir -- "$staging"
}
trap cleanup EXIT
for module in $modules; do
    install -m 755 -- "$source_dir/$module.py" "$staging/$module.py"
done
for command in $modules; do
    mv -f -- "$staging/$command.py" "$app_dir/$command.py"
done
/usr/bin/python3 - "$data_dir" <<'PY'
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

data = Path(sys.argv[1])
app = data / "outils-latitude"
menu = data / "applications"
quoted = str(app / "outils.py").replace("%", "%%")
for char in ('\\', '"', '`', '$'):
    quoted = quoted.replace(char, '\\' + char)
quoted = quoted.replace('\\', '\\\\')
with NamedTemporaryFile(mode="w", encoding="utf-8", dir=menu, delete=False) as launcher:
    launcher.write(
        '[Desktop Entry]\nType=Application\nName=Outils Latitude\n'
        f'Exec=/usr/bin/python3 "{quoted}"\nIcon=utilities-system-monitor\n'
        'Terminal=false\nCategories=System;\n',
    )
new_launcher = Path(launcher.name)
new_launcher.chmod(0o644)
new_launcher.replace(menu / "local.latitude.Outils.desktop")

# Archive les anciens lanceurs pour garder une seule entrée dans Cinnamon.
for command in ("nettoyeur", "moniteur"):
    old = menu / f"outils-latitude-{command}.desktop"
    if old.exists():
        old.replace(app / old.name)
PY
/usr/bin/python3 "$app_dir/capture.py" "$app_dir/outils.py"
if ! command -v gst-launch-1.0 >/dev/null; then
    printf '%s\n' 'La vidéo nécessite gstreamer1.0-tools et gstreamer1.0-plugins-good.'
fi
if ! /usr/bin/python3 -c 'import gi; gi.require_version("Wnck", "3.0")' 2>/dev/null; then
    printf '%s\n' 'La fermeture des applications requiert gir1.2-wnck-3.0.'
fi
printf '%s\n' 'Outils Latitude est disponible dans le menu des applications.'
if [ "${1:-}" = "--avec-applet" ]; then
    if [ "${XDG_CURRENT_DESKTOP:-}" != "X-Cinnamon" ] && [ "${XDG_CURRENT_DESKTOP:-}" != "Cinnamon" ]; then
        printf "%s\n" "L’applet nécessite Cinnamon." >&2
        exit 1
    fi
    sh "$source_dir/installer-applet.sh"
fi
