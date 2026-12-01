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

The OLED is disabled by default. If your build includes the Adafruit 128×32 PiOLED, complete these steps on the Pi where it is connected, before testing the app or installing the systemd service.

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
   rotation = 0
   ```

   Set `rotation = 180` for an upside-down mount. This raises all three rows by one pixel in reading orientation and uses 10 px for the status row to keep it fully visible. Restart the app or service after changing the setting.

6. **Test as the deployment user.** From the project directory, run `.venv/bin/python main.py` without sudo. When the app is ready, the OLED should show **Ready**, **Format**, and **Photos**. If the screen stays blank, look for `PiOLED display unavailable for this session` and the error beneath it. For a permission error, compare the group on `/dev/i2c-1` with the groups listed by `id` for the app's account.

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

For the format button, power down before wiring NO to BCM 27 (physical pin 13) and COM to GND (physical pin 14). It uses the configured pull-up and 50 ms debounce. Press it while the app is ready. The log reports the selected format after it is saved. The camera stays streaming. Presses during capture or a preference write are discarded. If saving fails, the previous format stays active. Leave the input unwired until the button is available, or omit `gpio.format_pin` to disable the input.

## Milestone 5 reliability checks

Set `logging.level` to `"DEBUG"` in the TOML configuration, start the application, and wait for `Ready`. Take ten deliberate photos with a pause between presses. Record the minimum, median, and maximum of the `Press to DNG publication` or `Press to JPEG publication` values for the selected format. This timing starts when the application accepts a press after GPIO debounce and ends when the finished image becomes visible under its final filename.

To measure idle CPU and resident memory, leave the application running after warmup with no button activity. Find its PID and collect three five-second samples, discarding the first `top` display:

```bash
pgrep -af 'python3 .*main\.py'
top -b -d 5 -n 4 -p PID
```

Replace `PID` with the application process ID. Record `%CPU` and `RES` for the three samples. For autofocus and exposure, inspect photos of centered near and far subjects under different lighting. Use the [acceptance matrix](docs/PLAN.md#7-acceptance-matrix) for the remaining checks. The simulated suite covers missing or busy cameras and disk-full failures.

## Milestone 6 deployment on Raspberry Pi Zero 2 W

Power down before connecting Camera Module 3 to the Zero 2 W's CSI camera connector using a Standard–Mini camera cable. Verify physical pins 9 and 11 with `pinout`. The Zero 2 W has 512 MB of RAM, so repeat the manual acceptance checks on that board. Confirm camera enumeration and the configured index, native-resolution capture, focus, latency, and idle memory with the persistent stream. Run the app directly as the account that will own the service before enabling boot startup. [Raspberry Pi camera hardware setup](https://www.raspberrypi.com/documentation/accessories/camera.html) · [Raspberry Pi Zero 2 W specifications](https://www.raspberrypi.com/products/raspberry-pi-zero-2-w/)

The [service template](deploy/pi-cam@.service) expects the project at `/home/<username>/pi-cam` and a project-local `.venv` created on the Zero 2 W using `--system-site-packages` as shown above. If you deploy elsewhere, update `WorkingDirectory` and all paths in `ExecStart` in the unit before installing it. Use an account that can access the camera and GPIO devices and write to the working directory and configured capture directory. If manual startup hits a permission error, check `id` and device ownership with `ls -l /dev/gpiochip* /dev/media* /dev/video*`. Raspberry Pi OS commonly uses the `gpio` and `video` groups. Use the actual device ownership to determine which groups the account needs. The capture directory must support hard links.

If deploying with the OLED, complete the [PiOLED setup](#optional-pioled-setup) on the target Pi and confirm the display works during the foreground run under the service account. The service reads the `config.toml` specified in `ExecStart`.

After manual acceptance, stop the foreground app and install and start the service from the project directory as the deployment account. Use `sudo` for systemd administration. The service process runs as the named account.

```bash
unit="pi-cam@$(id -un).service"
sudo install -m 0644 deploy/pi-cam@.service /etc/systemd/system/pi-cam@.service
sudo systemctl daemon-reload
sudo systemd-analyze verify "$unit"
sudo systemctl start "$unit"
sudo systemctl status "$unit"
```

### View service logs over SSH

The service writes to the systemd journal. From any SSH session on the deployment Pi, run:

```bash
sudo journalctl -u pi-cam@sdakin.service -b -n 50 -f
```

Replace `sdakin` with the username in the installed service name. This shows up to 50 recent entries from the current boot and follows new entries. Omit `-f` for a one-time view. Press Ctrl+C to exit the log viewer while the service keeps running.

### Verify capture and enable startup at boot

Wait for the application's `Ready` log and verify that a button press creates a readable image in the selected format. Test `sudo systemctl stop "$unit"` during a capture when practical and check the journal for a saved image followed by a clean shutdown. Start the unit again and confirm it restores the saved format and can capture. Then enable it with `sudo systemctl enable "$unit"`. After a planned reboot, verify startup and capture again. Use `sudo systemctl disable --now "$unit"` to stop the service and remove boot startup.

On failure, systemd waits five seconds before restarting and allows three starts within 60 seconds. After fixing a fault that trips this limit, run `sudo systemctl reset-failed "$unit"` followed by `sudo systemctl start "$unit"`. On a normal stop, systemd sends SIGTERM so the worker can finish an accepted capture. It can force termination after 30 seconds if the app hangs. [systemd service lifecycle](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)

## Milestone 8 PiOLED status display

Complete the [PiOLED setup](#optional-pioled-setup) before these display checks. If the app cannot open an enabled display, it logs the problem and continues capturing.

```text
Ready
Format  RAW
Photos 127 [830]
```

The display uses 11 px text. The top line shows camera status. **Photos** shows the saved count followed by the estimated shots left in brackets. The saved count includes visible regular JPG, JPEG, and DNG files directly in the capture directory. The estimate uses free space on that filesystem and budgets 23,888,608 bytes per RAW and 2,500,000 bytes per JPG. The estimate is approximate, especially for JPG. The screen refreshes after capture or format changes and checks for external file or disk-space changes every five seconds.

The startup INFO logs include Ready, Format, Saved, and Left even when the OLED is disabled.

On the Pi 5, check that all three lines are legible, taking a photo increments the saved count, and a format change updates **Format** and the bracketed estimate. Verify that the screen clears on shutdown. Repeat on the Zero 2 WH before enabling the service.

## VS Code / Codex workflow

Connect to the Pi with VS Code Remote - SSH and open the `pi-cam` folder. Select `.venv/bin/python` with the Python extension. Open Codex in the remote workspace and verify its terminal runs on the Pi with `hostname` and `pwd`.

Suggested first Codex prompt:

> Read AGENTS.md and docs/PLAN.md. We are implementing milestone 1 only. First explain the proposed GPIO diagnostic and files you intend to change. Wait for my approval before editing. Do not implement camera capture or application integration yet.
