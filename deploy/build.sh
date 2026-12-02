#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"

staging=$(mktemp -d "$repo/.deploy.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT

zip -q -j "$staging/picam.zip" \
    main.py app_controller.py button_controller.py camera_controller.py \
    capture_format.py config.py display_controller.py config.toml \
    deploy/install.sh deploy/pi-cam@.service
mv -fT -- "$staging/picam.zip" "$repo/picam.zip"
printf 'Created %s\n' "$repo/picam.zip"
