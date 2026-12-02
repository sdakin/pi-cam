#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

(( EUID != 0 )) || fail "Run this installer as the deployment user, without sudo."
bundle=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
account=$(id -un)
unit="pi-cam@$account.service"
target="/home/$account/pi-cam"
[[ $HOME == "/home/$account" ]] || fail "The service template expects an account under /home/$account."

active_state=$(systemctl show "$unit" --property=ActiveState --value)
case "$active_state" in
    inactive|failed) ;;
    *) fail "Stop the service before installing: sudo systemctl stop $unit" ;;
esac

[[ ! -L $target && ! -e $target/.git && ! -L $target/.git ]] ||
    fail "Use a separate deployment directory at $target; move the checkout or symlink first."

command -v sudo >/dev/null || fail "sudo is required to install packages and the systemd unit."

packages=(
    python3-venv
    python3-libcamera python3-picamera2 python3-gpiozero python3-lgpio
    python3-luma.oled python3-pil python3-smbus2 fonts-dejavu-core
)
missing_packages=()
for package in "${packages[@]}"; do
    if [[ $(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null) != installed ]]; then
        missing_packages+=("$package")
    fi
done

if (( ${#missing_packages[@]} > 0 )); then
    printf 'Installing missing Raspberry Pi OS packages: %s\n' "${missing_packages[*]}"
    sudo apt-get update
    sudo apt-get install --no-install-recommends "${missing_packages[@]}"
fi

python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    fail "Python 3.11 or newer is required."

mkdir -p -- "$target/captures"
if [[ ! -x $target/.venv/bin/python ]]; then
    python3 -m venv --system-site-packages "$target/.venv" ||
        fail "Could not create the virtual environment. Check that python3-venv is installed."
fi
python="$target/.venv/bin/python"
"$python" -c 'import gpiozero, lgpio, libcamera, picamera2' ||
    fail "The virtual environment needs the apt-provided camera and GPIO packages from the README."

if [[ ! -e $target/config.toml && ! -L $target/config.toml ]]; then
    install -m 0644 -- "$bundle/config.toml" "$target/config.toml"
fi
(cd "$bundle" && "$python" -B - "$target/config.toml" <<'PYTHON'
import sys
from pathlib import Path

from config import load_config

if load_config(Path(sys.argv[1])).display_enabled:
    import luma.oled.device
    import PIL
    import smbus2
PYTHON
) || fail "Check the deployed config.toml and the PiOLED dependencies in the README."

systemd-analyze verify "$bundle/pi-cam@.service:$unit" || fail "Systemd could not verify $unit."
install -m 0644 -- "$bundle/"*.py "$target/"
sudo install -m 0644 -- "$bundle/pi-cam@.service" /etc/systemd/system/pi-cam@.service
sudo systemctl daemon-reload
printf 'Installed %s in %s. Start it with: sudo systemctl start %s\n' "$unit" "$target" "$unit"
