# Raspberry Pi shutter camera — design and implementation plan

## 1. Scope and decisions

Development hardware is a Raspberry Pi 5 with Camera Module 3 (IMX708) on CAM0. Final deployment is a Raspberry Pi Zero 2 W using its CSI camera connector and the same normally-open dry-contact button wiring. Use Raspberry Pi OS, Python 3.11+, GPIO Zero with lgpio, and Picamera2/libcamera. Develop via VS Code Remote SSH from Windows in small reviewed increments. The final deployment uses systemd for unattended boot. The app is headless.

One shutter press produces one RAW DNG or JPEG; holding the button does not repeat. RAW is the first-run default. A second button toggles the format, and the app restores the saved preference at startup. The camera is opened, configured and started once at startup and remains streaming until shutdown. Continuous autofocus, auto exposure and auto white balance are enabled. No per-press camera start/stop or subprocess. Capture requests during an active capture are discarded, not queued.

## 2. Hardware and wiring

Shut down the Pi and disconnect power before wiring. Locate physical pin 1 using `pinout` and the board markings. Never feed 5 V into GPIO.

| Component | Terminal or signal | Physical header pin | BCM or supply |
|---|---|---:|---|
| Shutter button | COM | 9 | GND |
| Shutter button | NO | 11 | BCM 17 |
| Format selector button | COM | 14 | GND |
| Format selector button | NO | 13 | BCM 27 |
| Adafruit PiOLED | Power | 1 | 3.3 V |
| Adafruit PiOLED | SDA | 3 | BCM 2 |
| Adafruit PiOLED | SCL | 5 | BCM 3 |
| Adafruit PiOLED | Ground | 6 | GND |

Use passive, normally-open momentary switches. Connect COM and NO and leave NC and any illumination terminals disconnected. Both buttons use an internal pull-up and 50 ms debounce. Released reads HIGH (3.3 V), and pressed reads LOW (ground). The shutter takes a photo in the active format. The optional format selector toggles RAW and JPG.

Seat the 128×32 PiOLED on physical pins 1–6 with its pin 1 aligned to the Pi header's pin 1. The display uses I²C bus 1 at address `0x3c`. Enable I²C and set `display.enabled = true` in `config.toml` to use it. [PiOLED setup](../README.md#milestone-8-pioled-status-display)

![GPIO header and wiring for the shutter, format selector, and PiOLED](gpio.svg)

![Debounce timing](debounce.svg)

## 3. Architecture

![Application architecture](architecture.svg)

- `button_controller.py`: owns GPIO Zero Button, configures pull-up and debounce, forwards press events only; detach callback and close input during shutdown. Never calls camera directly.
- `camera_controller.py`: owns Picamera2; discover/validate camera, configure full-resolution still stream, apply continuous AF and JPEG quality, start once, warm up, capture and close. No GPIO dependencies.
- `app_controller.py`: owns lifecycle, synchronization, one dedicated capture worker, capture paths and error handling. Callback admits a request only while READY and returns immediately. Atomically mark CAPTURING before signaling worker; do not rely on queue length alone. Worker serializes all capture operations. No pending backlog.
- `config.py`: validate TOML and resolve relative output paths from the configuration file's directory.
- `display_controller.py`: optionally show status, format, saved image count, and estimated shots left on the PiOLED. Its own worker handles directory scans and I²C.
- `main.py`: load settings through `config.py`, configure logging, wire components, handle SIGINT/SIGTERM in the main thread, and initiate orderly shutdown. No hardware acquisition at module import time.

## 4. Lifecycle and concurrency

![Lifecycle](states.svg)

Startup: validate config/output directory and dependencies; enumerate camera(s) and confirm software index (CAM0 does not necessarily mean index 0); initialize camera, configure, start, settle for a configurable initial 2 seconds; register GPIO callback only when ready. If held during startup, require release before accepting a new press. A startup failure logs context, releases any acquired resources and exits nonzero.

Capture: under lock, READY -> CAPTURING and signal the worker. The worker writes the selected format to a temporary file in the capture directory. It publishes the completed file atomically with a hard link, which preserves existing files even if another writer creates the destination concurrently. Names use local capture-start time as `YYYYMMDD-HHMMSS` with the selected `.dng` or `.jpg` extension and `-02`, `-03`, and higher suffixes on collision. Startup checks that the output directory supports hard links. Buffered-frame reuse is disabled with `queue=False`. Verify actual shutter timing and focus on the Pi.

The worker logs the saved path and elapsed time. At DEBUG level it also logs the time from press admission to final image publication. It cleans up the temporary file and returns to READY after success or an application-side storage error unless shutdown is requested. Errors raised by Picamera2 during capture are fatal because the stream may be unusable after a failed request. The application stops, releases hardware, and exits nonzero.

A format request uses the same worker and is admitted only while READY. The worker atomically saves the preference before changing the active format. The format remains fixed throughout each admitted capture. An explicit `--format raw` or `--format jpg` replaces the saved choice at startup. The preference lives beside the TOML configuration.

Shutdown: SIGINT and SIGTERM set the shutdown flag. Stop accepting presses, wake the worker, and detach and close GPIO. The worker finishes any accepted capture and exits. Join it before closing the camera. Hardware I/O and thread joins run outside the state lock. A hung camera call can delay shutdown.

## 5. Camera policy

Camera Module 3 native still resolution is 4608 x 2592. Use persistent full-resolution JPEG and unpacked RAW streams so the format can change without reopening the camera. Save JPEG with `capture_file` and DNG with `save_dng` on a captured request. Verify actual output dimensions, sensor mode, memory use, temperature, latency, and focus on the target hardware. Set `AfMode` to Continuous through libcamera controls, enable AE/AWB, and use JPEG quality 95. Warmup is a starting estimate. If focus reliability is inadequate, consider triggered autofocus as a later explicitly reviewed change.

## 6. Development milestones

| Milestone | Deliverable / exit criterion |
|---|---|
| 0. Hardware | `pinout`, camera enumeration, CLI photo and GPIO levels verified |
| 1. GPIO | Isolated press/release diagnostic in `tests/test_button.py`. Verify one press event, no hold repeat, and one release event on the Pi. |
| 2. Camera | Isolated Picamera2 diagnostic in `tests/test_camera.py`. Verify one persistent camera session, two native-resolution JPEGs, and near/far autofocus on the Pi. |
| 3. Components | Button and camera controllers, TOML validation, and tests using a fake camera and mock GPIO |
| 4. Integration | Worker, atomic admission, unique filenames, logging and lifecycle |
| 5. Reliability | Acceptance matrix below; measure latency and idle resources |
| 6. Deployment | Non-root systemd service and deployment guide. Verify manual acceptance, service capture and shutdown, and boot startup on the Pi Zero 2 W. |
| 7. Capture format | RAW DNG default, JPG toggle on BCM 27, and saved preferences. Verify both formats and restart restoration on Pi 5. |
| 8. I²C display | Four lines on the Adafruit 128×32 PiOLED in this order: status, active format, saved JPG/DNG count, and estimated shots remaining. Verify readability and updates on the Pi 5. |

TODO for a later milestone: capture a full-resolution exposure bracket for merging in post-processing. Built-in sensor HDR is out of scope.

After checking the four-line layout on hardware, revisit a larger-font three-line layout with `Photos <saved> [<left>]` if it fits.

For milestone 1, the user confirmed the expected press and release messages on the Pi. Unittest discovery uses GPIO Zero's mock pin factory to check configured debounce, event handling, and cleanup. The README documents the lgpio run and manual hold and shutdown checks.

For milestone 2, the user confirmed the camera diagnostic worked on the Pi. The simulated check verifies that the diagnostic configures and starts the camera once and saves two files. The README documents the on-Pi checks for camera selection, active sensor mode, JPEG dimensions, and near/far focus.

For milestone 3, caller-owned paths go to `CameraController.capture`, which writes JPEG data and returns frame metadata. The camera controller serializes its hardware operations.

For milestone 4, the README documents application startup and on-Pi checks. Integration tests use fake controllers to exercise admission, file publication, and shutdown without accessing hardware.

For milestone 6, the service template runs under the deployment account. It waits five seconds after failures and limits starts to three per 60 seconds. It sends SIGTERM on stop and allows up to 30 seconds for cleanup. The README covers device permissions, journal logs, and installation after manual acceptance. Zero 2 W startup, capture performance, memory use, and service lifecycle still require verification on that board.

For milestone 7, the user reported that RAW and JPG capture and preference restoration worked on the Pi 5. Two DNGs reported 4608 × 2592 and were 23,888,608 bytes each. The physical BCM 27 toggle remains to be checked.

For milestone 8, the PiOLED is opt-in via `display.enabled`. The display uses bus 1 and address `0x3c`. The estimate uses the capture filesystem's available space and the measured RAW size or a 2.5 MB JPG budget. Simulated tests cover status updates, counts, estimates, and display connection failure. Physical OLED verification is pending.

## 7. Acceptance matrix

| Test | Expected |
|---|---|
| Single deliberate press | Exactly one readable 4608 x 2592 image in the selected format |
| Format toggle and restart | The next capture uses the new format, and a restart restores it |
| Hold for 5 seconds | One image; release creates none |
| Repeated separate presses when READY | One image per accepted press; unique paths |
| Press during CAPTURING | Ignored; no delayed capture |
| Held at startup | No capture until release and a new press |
| Startup with missing/busy camera | Clear error, nonzero exit, resources released |
| Unwritable directory / disk full | Clear error; no misleading success or partial final image |
| Recoverable capture failure | Logged; state restored if camera healthy |
| Ctrl+C / SIGTERM idle or capturing | Stop accepting requests; finish active capture; release resources |
| Restart after shutdown | GPIO and camera available without reboot |
| Focus and exposure | Inspect near/far subjects and changing light |
| Press-to-publication latency | Record minimum, median, and maximum for ten captures per format |
| Idle resources | Record process CPU and resident memory in three five-second intervals after warmup |

Use dependency injection/fakes for deterministic state and failure tests; GPIO Zero mock pin factory may be used for GPIO-only tests. Actual camera and electrical timing require Pi hardware. Do not run competing camera applications simultaneously.

The milestone 5 simulated tests cover startup with a missing or busy camera and disk-full errors during staging or a Picamera2 write. Simulated storage tests verify both recovery after a staging error and cleanup after a failed camera write.

### Pi 5 measurements on November 29, 2026

The Pi enumerated the IMX708 at Picamera2 index 0 and selected its 4608 × 2592, 10-bit sensor mode. Ten software-triggered captures through the application worker decoded as 4608 × 2592 JPEGs. The last sample reported `AfState=Failed`. Visual near/far focus and exposure checks remain open.

| Measurement | Observed |
|---|---|
| Admission to JPEG publication, 10 software-triggered captures | 138.9 ms min, 139.3 ms median, 202.6 ms max |
| Idle process CPU, three five-second intervals | 3.4%, 3.1%, 4.0% of one core |
| Resident memory | 164.2 MiB in all three intervals |

The application released GPIO and the camera after idle SIGTERM and reopened both for the next run. During a software-triggered capture, SIGINT allowed the JPEG to finish before camera close. The next run reopened both devices again.

In a follow-up run with the physical button, one deliberate press and one five-second hold produced two readable 4608 × 2592 JPEGs at distinct paths. The operator confirmed the two presses and releases. No extra JPEG appeared during the hold or on either release. The app exited cleanly on SIGTERM and reopened both devices on the next run. The simulated concurrency test passed. A physical press timed to an active capture remains unverified.

On the second run, GPIO 17 read low immediately before launch. The app logged Ready at 12:32:21 and saved its first JPEG at 12:32:59, after the release-and-repress cue. The exact release and repress times were not recorded. Across the runs, JPEG EXIF showed exposure changing from about 3 ms at ISO 112 to 43 ms at ISO 200 in a different scene. One dim frame appeared soft. Controlled near/far focus and same-subject lighting checks remain open.

## 8. References

- Raspberry Pi hardware and GPIO: https://www.raspberrypi.com/documentation/computers/raspberry-pi.html
- Camera software: https://www.raspberrypi.com/documentation/accessories/camera-software.html
- Camera Module 3: https://www.raspberrypi.com/documentation/accessories/camera-module-3.html
- Picamera2 project: https://github.com/raspberrypi/picamera2
- GPIO Zero input API: https://gpiozero.readthedocs.io/en/stable/api_input.html

See the milestone notes above for reported Pi results. The acceptance matrix covers the integrated application.
