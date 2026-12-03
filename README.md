# Raspberry Pi button-triggered camera

Button-triggered RAW DNG or JPEG capture with Camera Module 3. Development and initial hardware checks use a Pi 5 on CAM0. The final deployment target is a Raspberry Pi Zero 2 WH. Read [the design plan](docs/PLAN.md) and [AGENTS.md](AGENTS.md) first.

## Setup on the Pi

Clone the repository on the Pi:

```bash
git clone https://github.com/sdakin/pi-cam.git
cd pi-cam
```

Check Raspberry Pi OS and tools:

```bash
cat /etc/os-release
python3 --version
pinout
rpicam-hello --list-cameras
```

On current Raspberry Pi OS (Debian-based, Python 3.11+), install missing dependencies through apt; many are already installed:

```bash
sudo apt update
sudo apt install python3-picamera2 python3-gpiozero python3-lgpio python3-venv rpicam-apps
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -c 'import picamera2, gpiozero, lgpio, tomllib; print("Imports OK")'
```

Use system packages for camera/GPIO bindings rather than replacing them via pip. The virtual environment inherits those bindings. If a package is unavailable, inspect the OS version and package repository before proceeding. Do not use sudo to run the application; diagnose GPIO/camera permissions if necessary.

### Optional PiOLED setup

The checked-in `config.toml` enables the Adafruit 128×32 PiOLED with 180° rotation for an upside-down mount. Set `display.enabled = false` if you run without a display. If your build includes the PiOLED, complete these steps on the Pi where it is connected before testing the app or installing the systemd service.

1. **Connect the display.** Shut down the Pi and disconnect power. Seat the PiOLED on physical header pins 1–6, aligned with pin 1. It uses 3.3 V on pin 1, SDA on pin 3 (BCM 2), SCL on pin 5 (BCM 3), and ground on pin 6. Reconnect power and boot the Pi. [Wiring diagram](docs/gpio.svg) · [Adafruit PiOLED guide](https://learn.adafruit.com/adafruit-pioled-128x32-mini-oled-for-raspberry-pi)
2. **Enable I²C in Raspberry Pi OS.** Run `sudo raspi-config` in a terminal on the Pi. An SSH terminal works. Use the arrow keys and Enter to select **3 Interface Options → I5 I2C**. Select **Yes** to enable the ARM I2C interface, acknowledge **OK**, then use Tab to select **Finish** and press Enter. Reboot if prompted. [Raspberry Pi I²C configuration guide](https://www.raspberrypi.com/documentation/computers/configuration.html#enable-or-disable-i2c)
3. **Verify the bus.** Run `ls -l /dev/i2c-1` on the Pi. If the device is missing, reboot and check again. The device entry confirms Linux exposes bus 1. The app uses address `0x3c` on that bus.
4. **Install the display dependencies.**

   ```bash
   sudo apt install python3-luma.oled python3-pil fonts-dejavu-core
   ```

5. **Enable the display in the app.** In the existing `[display]` section of `config.toml`, set:

   ```toml
   [display]
   enabled = true
   rotation = 180
   ```

   Keep `rotation = 180` for an upside-down mount or set `rotation = 0` for an upright mount. Restart the app or service after changing the setting.

6. **Test as the deployment user.** From the project directory, run `.venv/bin/python main.py` without sudo. The OLED should show **Ready** and **RAW** or **JPG** on the top row, a blank middle row, and **Photos** on the bottom row. If the screen stays blank, look for `PiOLED display unavailable for this session` and the error beneath it. For a permission error, compare the group on `/dev/i2c-1` with the groups listed by `id` for the app's account.

## Hardware checks (before coding)

Unplug power; attach COM to physical pin 9, NO to physical pin 11 (BCM 17), then reconnect power. See [wiring diagram](docs/gpio.svg). With no other process owning GPIO 17:

```bash
pinctrl set 17 ip pu
pinctrl get 17
```

Run the get command again while holding the switch; expect `hi` released, `lo` pressed. Then check camera:

```bash
rpicam-hello --list-cameras
rpicam-still -n -t 2000 -o captures/hardware-test.jpg
```

Inspect the image using VNC or transfer it to Windows. Close any camera program before running Python.

## Milestone 1 GPIO diagnostic

From the project directory, run the simulated checks with Python and the system-provided GPIO Zero package:

```bash
python3 -m unittest discover -s tests -v
```

The simulated checks verify event handling, the configured debounce value, and cleanup. Electrical bounce and timing require testing on the Pi.

After approving hardware testing, run the diagnostic on the wired Pi as your regular user:

```bash
python3 -m tests.test_button --hardware
```

1. Start with the button released. Press once and expect one `pressed` line.
2. Hold for five seconds and expect no additional lines. Release and expect one `released` line.
3. Repeat several deliberate presses and releases. Expect one line per transition.
4. Press Ctrl+C and relaunch to verify GPIO 17 is available again. To check SIGTERM, send it from another terminal during a separate run and verify the diagnostic exits and can be relaunched.

## Milestone 2 camera diagnostic

After approving hardware testing, close other camera programs and run from the project directory as your regular user:

```bash
python3 -m tests.test_camera --hardware
```

The diagnostic lists each camera's Picamera2 number, model, and device ID. Confirm the camera is the IMX708 connected to CAM0. If several cameras are listed, rerun with `--camera N`, where `N` is its printed Picamera2 number.

1. Start with a near subject centered in frame. The diagnostic waits two seconds after the stream starts before taking the first photo.
2. At the far-subject prompt, re-aim at a distant subject. The diagnostic waits five seconds before taking the second photo in the same camera session.
3. Open the printed `near.jpg` and `far.jpg` paths under `captures/camera-diagnostic-*/`. Confirm both are readable 4608 × 2592 JPEGs and that the intended subject in each is sharp. Compare the printed autofocus state and lens position alongside the images.
4. Confirm the process exits and can be relaunched. Ctrl+C or SIGTERM requests shutdown and lets any capture already in progress finish.

The unittest command above also runs a simulated camera check with a fake camera. The on-Pi run verifies device enumeration, the active sensor mode and stream size, and real autofocus.

## Milestone 3 components

The same unittest command exercises the button and camera controllers independently using mock GPIO and a fake camera. It also checks TOML validation and capture path resolution. Unit tests do not open physical GPIO or a camera.

`config.py` validates `config.toml` without accessing hardware or creating the capture directory. Relative output paths resolve from the configuration file's directory. This milestone supports 4608 × 2592 photos in continuous autofocus mode with HDR off.

## Milestone 4 integrated application

After approving hardware testing, close other camera programs and run as your regular user:

```bash
python3 main.py
```

By default the application reads the `config.toml` beside `main.py`. Pass `--config PATH` to specify another file. Set `camera.index` to the Picamera2 number reported by the standalone diagnostic. The capture directory must support hard links, which the application checks before opening the camera.

Wait for the `Ready` log, then press the shutter. A successful capture logs its path and duration. Capture names use the Pi's local time in 24-hour format, such as `20261129-143205.dng` or `20261129-143205.jpg`. If the name is taken, the application tries `-02`, `-03`, and so on before the extension.

On the Pi, check that a deliberate press produces one readable 4608 × 2592 image in the selected format, holding the button produces no repeats, and presses during a capture produce no delayed image. Try starting with the button held and confirm that only a new press after release produces an image. Use Ctrl+C or SIGTERM during an idle run and during a capture. Confirm the application finishes any accepted capture and can be relaunched.

Storage setup failures stop startup. If staging or publication fails during a session, the application logs the error and returns to ready. An error reported by Picamera2 during capture stops the application with a nonzero exit status. A hung camera call can delay shutdown until the call returns.

## Camera Standby

After 60 seconds of inactivity, the app stops the frame stream and shows `Standby` on the middle row of the optional PiOLED, with the other rows blank. The Pi stays on and the camera stays configured. The first shutter press shows `Waking up...` on the middle row, restarts the stream, and waits for warmup. When all three `Ready` rows return, press the shutter again to take a photo. Extra presses during wake or capture are discarded. A format change while streaming resets the idle timer. In Standby, the format button still changes RAW/JPG and the stream stays stopped.

Set `camera.standby_seconds` in `config.toml` for a persistent setting. Pass `--standby-seconds SECONDS` to override it for one launch. The default is 60 if both settings are absent. Use 0 in either setting to keep streaming throughout the session.

```bash
.venv/bin/python main.py --standby-seconds 10 --warmup-seconds 2
```

Pass `--warmup-seconds SECONDS` to override `camera.warmup_seconds` for one launch. This applies at startup and when waking from Standby. The checked-in value is two seconds.

The journal logs `Entering standby mode: camera stopped` after the stream stops, `Camera waking up...` before restart, and `Camera ready` after warmup.

For the on-Pi comparison, use a short timeout and set `logging.level = "DEBUG"`. Take a shot while `Ready`, then wait for `Standby`, change the subject distance or lighting, and press once to wake. The `Standby wake` log reports stream restart, warmup, and time from press admission to readiness. Press again when `Ready` appears and compare the separate press-to-publication timing. Repeat for RAW and JPG and inspect the first shot's focus, exposure, and white balance. Compare steady battery draw in `Ready` and `Standby` using an inline power meter.

## Capture format and preference

The first launch defaults to RAW DNG. An explicit `--format raw` or `--format jpg` saves that choice at startup. Launching without `--format` restores the choice from the sibling preferences file, `config.toml.preferences` for the default TOML. The application account needs write access to the configuration directory to save changes. If the preferences file contains an invalid value, an explicit `--format` can replace it.

Test without a second button by running each line in turn. Wait for `Ready`, press the shutter, check the capture extension and startup format log, and stop with Ctrl+C before the next line.

```bash
.venv/bin/python main.py --format raw
.venv/bin/python main.py
.venv/bin/python main.py --format jpg
.venv/bin/python main.py
```

Expect DNG on the first two runs and JPG on the last two. Open a DNG in a RAW reader and verify 4608 × 2592 resolution. Record its file size and capture latency.

For the format button, power down before wiring NO to BCM 27 (physical pin 13) and COM to GND (physical pin 14). It uses the configured pull-up and 50 ms debounce. Press it while the app is Ready or in Standby. The log reports the selected format after it is saved. Presses during wake, capture, or a preference write are discarded. If saving fails, the previous format stays active. Leave the input unwired until the button is available, or omit `gpio.format_pin` to disable the input.

## Milestone 5 reliability checks

Set `logging.level` to `"DEBUG"` in the TOML configuration, start the application with `--standby-seconds 0`, and wait for `Ready`. Take ten deliberate photos with a pause between presses. Record the minimum, median, and maximum of the `Press to DNG publication` or `Press to JPEG publication` values for the selected format. This timing starts when the application accepts a press after GPIO debounce and ends when the finished image becomes visible under its final filename.

To measure idle CPU and resident memory, leave the application running after warmup with no button activity. Find its PID and collect three five-second samples, discarding the first `top` display:

```bash
pgrep -af 'python3 .*main\.py'
top -b -d 5 -n 4 -p PID
```

Replace `PID` with the application process ID. Record `%CPU` and `RES` for the three samples. For autofocus and exposure, inspect photos of centered near and far subjects under different lighting. Use the [acceptance matrix](docs/PLAN.md#7-acceptance-matrix) for the remaining checks. The simulated suite covers missing or busy cameras and disk-full failures.

## Milestone 6 deployment on Raspberry Pi

The service runs from the installed app at `/home/<username>/pi-cam`. Keep the development checkout in a separate directory. The earlier Pi 5 systemd checks used the development checkout. Repeat the foreground and service checks below after migrating the Pi 5 to the deployment directory. ZIP installation, automatic startup after reboot, and physical shutter capture were verified on the Zero 2 WH.

On the Zero 2 WH, power down before connecting Camera Module 3 with a Standard–Mini camera cable. Verify physical pins 9 and 11 with `pinout`. Check camera enumeration, native-resolution capture, focus, latency, and idle memory on that board. The deployment account needs access to the camera, GPIO, and optional I²C device. [Camera setup](https://www.raspberrypi.com/documentation/accessories/camera.html)

### Install target prerequisites

On the target Pi running Raspberry Pi OS, install `unzip` once if it is missing. It is needed to extract the installer from the ZIP.

```bash
sudo apt update
sudo apt install --no-install-recommends unzip
```

The installer checks for the apt packages needed to create the virtual environment and run the default PiOLED-enabled app. If any are missing, it uses `sudo` to refresh apt indexes and install those packages. Once the packages are installed, repeat runs skip apt. Install `rpicam-apps` separately if you want command-line camera checks such as `rpicam-hello --list-cameras` and `rpicam-still`. If you use the PiOLED, also connect it and enable I²C. [PiOLED setup](#optional-pioled-setup)

### Build and transfer the bundle

From the development checkout, run the builder with `zip` available. Replace `username@zero-host` with the target account and host.

```bash
./deploy/build.sh
scp picam.zip username@zero-host:~/
ssh username@zero-host
```

`picam.zip` contains the runtime Python files, default configuration, systemd template, and installer. The virtual environment is created on the target using the system packages. Captures, format preferences, tests, and Git metadata stay out of the bundle.

### Install on the target Pi

Use the deployment account, with `unzip` available. If the service is already running, stop it with `sudo systemctl stop "pi-cam@$(id -un).service"` first. Also exit any foreground copy of the app.

```bash
(
    set -e
    staging=$(mktemp -d)
    trap 'rm -rf -- "$staging"' EXIT
    unzip "$HOME/picam.zip" -d "$staging"
    bash "$staging/install.sh"
)
```

The trap removes the extraction directory on success or failure. The original ZIP remains available for a retry. The installer creates `~/pi-cam/captures`, sets up `~/pi-cam/.venv`, and validates the runtime dependencies and configuration. On updates it preserves the deployed `config.toml`, the format preference, and existing photos. The default configuration uses the deployment directory's `captures` subdirectory. If you set a different capture path, ensure the deployment account can write there and that its filesystem supports hard links.

The installer validates the service template, uses `sudo` to install it under `/etc/systemd/system`, and reloads systemd. It leaves service startup and boot enablement to the operator. For the Pi 5 migration, this replaces the unit that pointed into the development checkout. Any captures or preferences from that checkout can be copied separately if wanted.

### Verify the installed app and start the service

Run the installed app in the foreground as the deployment account.

```bash
cd "$HOME/pi-cam"
.venv/bin/python main.py
```

Wait for Ready, press the shutter, and confirm a readable photo is saved. If fitted, check the PiOLED. Use Ctrl+C to release the camera and GPIO, then start the service.

```bash
unit="pi-cam@$(id -un).service"
sudo systemctl start "$unit"
systemctl status "$unit" --no-pager
systemctl show "$unit" -p WorkingDirectory -p ExecStart
```

Confirm both paths point into `/home/<username>/pi-cam`.

### View service logs over SSH

The service writes to the systemd journal. From any SSH session on the deployment Pi, run:

```bash
sudo journalctl -u pi-cam@sdakin.service -b -n 50 -f
```

Replace `sdakin` with the username in the installed service name. This shows up to 50 recent entries from the current boot and follows new entries. Omit `-f` for a one-time view. Press Ctrl+C to exit the log viewer while the service keeps running.

### Verify capture and enable startup at boot

Wait for the application's `Ready` log and verify that a button press creates a readable image in the selected format. Test `sudo systemctl stop "$unit"` during a capture when practical and check the journal for a saved image followed by a clean shutdown. Start the unit again and confirm it restores the saved format and can capture.

As the deployment account, enable startup at boot and check that systemd reports `enabled`.

```bash
unit="pi-cam@$(id -un).service"
sudo systemctl enable "$unit"
systemctl is-enabled "$unit"
```

When ready to test boot startup, run `sudo reboot`. Reconnect over SSH, check for `active (running)`, and look for `Ready` in the current boot's journal.

```bash
unit="pi-cam@$(id -un).service"
systemctl status "$unit" --no-pager
journalctl -u "$unit" -b -n 25 --no-pager
```

Press the shutter and confirm a readable photo is saved. If the PiOLED is enabled, check that the photo count increments.

To disable startup on future boots while leaving the service running, use the commands below. The status should report `disabled`.

```bash
sudo systemctl disable "$unit"
systemctl is-enabled "$unit"
```

Use `sudo systemctl disable --now "$unit"` to disable boot startup and stop the service immediately.

On failure, systemd waits five seconds before restarting and allows three starts within 60 seconds. After fixing a fault that trips this limit, run `sudo systemctl reset-failed "$unit"` followed by `sudo systemctl start "$unit"`. On a normal stop, systemd sends SIGTERM so the worker can finish an accepted capture. It can force termination after 30 seconds if the app hangs. [systemd service lifecycle](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)

## PiOLED and exposure meter

Complete the [PiOLED setup](#optional-pioled-setup) before these display checks. If the app cannot open an enabled display, it logs the problem and continues capturing.

```text
Ready             RAW
1/125  ISO 240
Photos 127 [830]
```

With power disconnected, wire the optional meter switch NO to BCM 22 (physical pin 15) and COM to GND (physical pin 20). The checked-in configuration sets `gpio.meter_pin = 22` and applies the same internal pull-up and 50 ms debounce as the other switches. Omit `gpio.meter_pin` to disable the input.

Press the meter button while Ready to show shutter speed and estimated ISO from a live frame. In Standby, one press wakes the camera and takes the reading after warmup. The meter also writes its reading to the journal. A successful photo replaces the reading with exposure values from the saved frame. The middle row starts blank and clears when entering Standby. The top-right format label appears only while Ready.

The display uses 11 px text. The top line shows camera status. **Photos** shows the saved count followed by the estimated shots left in brackets. The saved count includes visible regular JPG, JPEG, and DNG files directly in the capture directory. The estimate uses free space on that filesystem and budgets 23,888,608 bytes per RAW and 2,500,000 bytes per JPG. The estimate is approximate, especially for JPG. The screen refreshes after capture or format changes and checks for external file or disk-space changes every five seconds.

The startup INFO logs include Ready, Format, Saved, and Left even when the OLED is disabled.

On the Pi, verify that metering in Ready and Standby leaves the photo count unchanged. Take a photo and compare the middle row with the saved frame's shutter time and ISO, allowing for display rounding and format-specific ISO encoding. Check that toggling RAW/JPG updates the top-right label and the bracketed estimate, and that the screen clears on shutdown.

## VS Code / Codex workflow

Connect to the Pi with VS Code Remote - SSH and open the `pi-cam` folder. Select `.venv/bin/python` with the Python extension. Open Codex in the remote workspace and verify its terminal runs on the Pi with `hostname` and `pwd`.

Suggested first Codex prompt:

> Read AGENTS.md and docs/PLAN.md. We are implementing milestone 1 only. First explain the proposed GPIO diagnostic and files you intend to change. Wait for my approval before editing. Do not implement camera capture or application integration yet.
