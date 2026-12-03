# Raspberry Pi shutter camera — design and implementation plan

## 1. Scope and decisions

Development hardware is a Raspberry Pi 5 with Camera Module 3 (IMX708) on CAM0. The final target is a Raspberry Pi Zero 2 WH with a Camera Module 3 NoIR on its CSI connector. Use Raspberry Pi OS Lite for deployment, Python 3.11+, and apt-provided GPIO Zero, lgpio, and Picamera2/libcamera. Develop via VS Code Remote SSH from Windows in small reviewed increments. The app runs headless with an optional PiOLED status display. Deploy it under systemd for unattended boot after foreground acceptance on the Zero.

Each shutter press accepted in READY produces one RAW DNG or JPEG. Holding either button produces no repeats. RAW is the first-run default. The optional second button toggles the format, and the app restores the saved preference at startup. The camera keeps one configured session across both formats and stops streaming in Standby. Continuous autofocus runs while streaming, and auto exposure and auto white balance are enabled by default. The app discards button presses during wake, capture, or a format save.

## 2. Hardware and wiring

Shut down the Pi and disconnect power before wiring. Locate physical pin 1 using `pinout` and the board markings. Never feed 5 V into GPIO.

| Component | Terminal or signal | Physical header pin | BCM or supply |
|---|---|---:|---|
| Shutter button | COM | 9 | GND |
| Shutter button | NO | 11 | BCM 17 |
| Format selector button | COM | 14 | GND |
| Format selector button | NO | 13 | BCM 27 |
| Meter button | COM | 20 | GND |
| Meter button | NO | 15 | BCM 22 |
| Adafruit PiOLED | Power | 1 | 3.3 V |
| Adafruit PiOLED | SDA | 3 | BCM 2 |
| Adafruit PiOLED | SCL | 5 | BCM 3 |
| Adafruit PiOLED | Ground | 6 | GND |

Use passive, normally-open momentary switches. Connect COM and NO and leave NC and any illumination terminals disconnected. Both buttons use an internal pull-up and 50 ms debounce. Released reads HIGH (3.3 V), and pressed reads LOW (ground). The shutter takes a photo in the active format. The optional format selector toggles RAW and JPG.

Seat the 128×32 PiOLED on physical pins 1–6 with its pin 1 aligned to the Pi header's pin 1. The display uses I²C bus 1 at address `0x3c`. Enable I²C and set `display.enabled = true` in `config.toml` to use it. Set `display.rotation = 180` if the mounted display faces the viewer upside down. [PiOLED setup](../README.md#optional-pioled-setup)

![GPIO header and wiring for the shutter, format selector, wake/meter button, and PiOLED](gpio.svg)

![Debounce timing](debounce.svg)

## 3. Architecture

![JPEG capture path from the shutter button](architecture.svg)

- `button_controller.py` owns the shutter and optional format and meter inputs through GPIO Zero and a shared lgpio pin factory. It forwards debounced press events and detaches the callbacks at shutdown.
- `camera_controller.py` owns the Picamera2 session, configures both still streams, and serializes captures and hardware cleanup. It writes to the path supplied by the caller and returns frame metadata.
- `app_controller.py` owns lifecycle, button admission, temporary capture files, and error handling. One worker serializes captures, metering, and format saves.
- `capture_format.py` maps RAW and JPG to their file extensions and loads and atomically saves the selected format.
- `config.py` validates TOML and resolves relative capture paths from the configuration file's directory.
- `display_controller.py` formats status and storage information. When enabled, its own worker scans the capture directory and writes to the PiOLED.
- `main.py` parses CLI options, wires the controllers, configures logging, and handles SIGINT and SIGTERM in the main thread. Hardware opens during application startup.

## 4. Lifecycle and concurrency

![Lifecycle for a shutter capture while streaming](states.svg)

Startup loads the format preference, checks that the capture directory supports hard links, and starts the display worker if enabled. The camera controller enumerates cameras, validates the configured Picamera2 index, opens and configures the camera, then starts streaming and waits for the configured warmup (two seconds by default). The app then registers the button callbacks. A button held at startup must be released before a new press is accepted. Once ready, the app logs the active format, saved count, and shots-left estimate at INFO, even with the display disabled. A startup failure in a required component logs the error, releases acquired resources, and exits nonzero.

Both callbacks reserve the worker under the same lock, so only one capture, wake, or format change can be accepted while READY or in Standby. For capture, the worker writes the selected format to a temporary file in the capture directory and publishes it atomically with a hard link. Names use local capture-start time as `YYYYMMDD-HHMMSS` with a `.dng` or `.jpg` extension. If the destination exists, the worker tries `-02`, `-03`, and so on before the extension. Picamera2 uses `queue=False` to avoid reusing a buffered frame.

After the idle timeout (60 seconds by default), the worker stops the camera stream and shows `Standby`. The timeout starts when the app becomes ready and resets when an accepted operation finishes while streaming. The first shutter press reserves a wake. The worker shows `Waking up...`, reapplies the configured autofocus, exposure and white balance controls, restarts the same stream, then waits for warmup before returning to `Ready`. Both `Standby` and `Waking up...` use only the middle display row. A new shutter press in READY takes the photo. The `--warmup-seconds` launch option overrides the configured warmup for both startup and wake. A format change in Standby keeps the stream stopped. Stream stop or restart failures are fatal and trigger the normal resource cleanup.

The worker logs the saved path and elapsed time. At DEBUG level it also logs the time from press admission to final image publication. It cleans up the temporary file and returns to READY after success or an application-side storage error unless shutdown is requested. Errors raised by Picamera2 during capture are fatal because the stream may be unusable after a failed request. The application stops, releases hardware, and exits nonzero.

The worker atomically saves a format change before making it active. A failed save preserves the previous format and logs the error. An explicit `--format raw` or `--format jpg` saves the chosen format at startup. The preference lives beside the TOML file as `config.toml.preferences` for the default configuration.

The optional display shows status on the top left, with `RAW` or `JPG` on the top right while Ready. The middle row starts blank. A meter press samples frame metadata, waking the camera first if needed. A successful capture replaces the reading with the saved frame's shutter speed and estimated ISO. Standby clears the exposure reading. The bottom row shows `Photos <saved> [<left>]`. The saved count includes visible regular `.jpg`, `.jpeg`, and `.dng` files directly in the capture directory. The bracketed estimate divides available bytes on that filesystem by 23,888,608 for RAW or 2,500,000 for JPG and rounds down. The display refreshes on status updates and checks for external storage changes every five seconds. A display failure is logged and capture continues.

SIGINT and SIGTERM stop admission and wake the worker. The app detaches and closes the GPIO inputs, lets the worker finish any accepted capture or format save, then joins it before closing the camera. It then shuts down the optional display worker. Hardware I/O and thread joins run outside the state lock. A hung camera call can delay shutdown.

## 5. Camera policy

Camera Module 3 native still resolution is 4608 × 2592. Picamera2 configures a full-resolution main stream for JPEG encoding and a full-resolution unpacked Bayer stream for DNG. It saves JPEG with `capture_file` and DNG with `save_dng` on a captured request. The controller sets continuous autofocus through libcamera and uses the configured AE/AWB settings and JPEG quality (95 by default). Sensor HDR is off. Verify dimensions, sensor mode, memory use, temperature, latency, and focus on the target hardware. Consider triggered autofocus later if continuous focus proves unreliable.

## 6. Development milestones

| Milestone | Deliverable / exit criterion |
|---|---|
| 0. Hardware | `pinout`, camera enumeration, CLI photo and GPIO levels verified |
| 1. GPIO | Isolated press/release diagnostic in `tests/test_button.py`. Verify one press event, no hold repeat, and one release event on the Pi. |
| 2. Camera | Isolated Picamera2 diagnostic in `tests/test_camera.py`. Verify one persistent camera session, two native-resolution JPEGs, and near/far autofocus on the Pi. |
| 3. Components | Button and camera controllers, TOML validation, and tests using a fake camera and mock GPIO |
| 4. Integration | Worker, atomic admission, unique filenames, logging and lifecycle |
| 5. Reliability | Acceptance matrix below; measure latency and idle resources |
| 6. Deployment | Non-root systemd service and deployment guide. ZIP installation, startup at boot, and physical shutter capture verified on the Zero 2 WH. The Pi 5 service lifecycle was verified from the development checkout. |
| 7. Capture format | RAW DNG default, JPG toggle on BCM 27, and saved preferences. Verify both formats, CLI and physical input, and restart restoration on the Pi 5. |
| 8. I²C display | Three lines on the Adafruit 128×32 PiOLED showing status, active format, and saved and remaining photo counts. Verify readability and updates on the Pi 5. |
| 9. Camera Standby | Configurable idle timeout with a 60-second default. Verify separate wake and capture presses, first-shot quality, wake latency, and idle power on the Zero 2 WH. |
| 10. Exposure meter | Optional BCM 22 button wakes and meters from Standby or meters while Ready. Verify live and saved-frame exposure readings on the PiOLED. |

The remaining work includes the Pi 5 reliability checks, migrating the Pi 5 service to the ZIP-installed layout, and completing the remaining Zero 2 WH acceptance checks.

Later work includes a full-resolution exposure bracket for merging in post-processing. Built-in sensor HDR is out of scope.

For milestone 1, the user confirmed the expected press and release messages on the Pi. Unittest discovery uses GPIO Zero's mock pin factory to check configured debounce, event handling, and cleanup. The README documents the lgpio run and manual hold and shutdown checks.

For milestone 2, the user confirmed the camera diagnostic worked on the Pi. The simulated check verifies that the diagnostic configures and starts the camera once and saves two files. The README documents the on-Pi checks for camera selection, active sensor mode, JPEG dimensions, and near/far focus.

For milestone 3, the controllers and TOML validation are implemented. The simulated tests exercise configuration validation, mock GPIO, and the camera controller.

For milestone 4, the README documents application startup and on-Pi checks. Integration tests use fake controllers to exercise admission, file publication, and shutdown without accessing hardware.

For milestone 6, the user confirmed that the ZIP-deployed service started automatically after reboot on the Zero 2 WH and saved an image after a physical shutter press. Clean stop and restart, PiOLED behavior, capture performance, and memory use on the Zero remain to be recorded. The Pi 5 passed foreground capture, non-root systemd startup, service capture, clean shutdown, and restart. The user confirmed startup after reboot on the Pi 5. Those Pi 5 checks used the development checkout. The ZIP installer places the app in `/home/<username>/pi-cam` and installs the service template for that location. The [service template](../deploy/pi-cam@.service) runs under the deployment account and logs to the journal. It waits five seconds before restarting on failure, limits starts to three in 60 seconds, and allows up to 30 seconds after SIGTERM before forced termination. The [deployment guide](../README.md#milestone-6-deployment-on-raspberry-pi) covers ZIP installation and service verification.

For milestone 7, the user reported that RAW and JPG capture and preference restoration worked on the Pi 5. Two DNGs reported 4608 × 2592 and were 23,888,608 bytes each. The user also verified that the physical BCM 27 toggle works correctly. Milestone 7 is complete.

Milestone 8 is complete. The user verified that the final three-line PiOLED display works as intended on the Pi 5 with the upside-down mount. The checked-in configuration enables the display with 180° rotation. Simulated tests cover the three-line layout, startup status logs, counts, estimates, and display connection failure.

## 7. Acceptance matrix

| Test | Expected |
|---|---|
| Single deliberate press | Exactly one readable 4608 x 2592 image in the selected format |
| Format toggle and restart | The next capture uses the new format, and a restart restores it |
| PiOLED | The top-right format appears while Ready. The middle row shows live or saved-frame exposure after metering or capture. The saved count increments after capture and the bracketed estimate updates after a format toggle. |
| Missing PiOLED with display enabled | Display error logged and capture continues |
| Hold for 5 seconds | One image; release creates none |
| Repeated separate presses when READY | One image per accepted press; unique paths |
| Button press during capture or format save | Ignored with no delayed action |
| Held at startup | No capture until release and a new press |
| Startup with missing/busy camera | Clear error, nonzero exit, resources released |
| Startup with unusable capture directory | Clear error and nonzero exit before opening the camera |
| Storage error during staging or publication | Error logged, no partial final image, and the app returns to READY |
| Picamera2 capture or write failure | Error logged, partial file cleaned up, resources released, and nonzero exit |
| Failed format preference save from the button | Error logged, previous format stays active, and the app returns to READY |
| Ctrl+C / SIGTERM idle or busy | Stop accepting requests, finish accepted work, and release resources |
| Restart after shutdown | GPIO and camera available without reboot |
| Focus and exposure | Inspect near/far subjects and changing light |
| Press-to-publication latency | Record minimum, median, and maximum for ten captures per format |
| Idle resources | Record process CPU and resident memory in three five-second intervals after warmup |
| Pi 5 and Zero 2 WH service | On each board, capture in the foreground first, then verify service startup, capture, clean shutdown, restart, and startup after reboot |

Use dependency injection/fakes for deterministic state and failure tests; GPIO Zero mock pin factory may be used for GPIO-only tests. Actual camera and electrical timing require Pi hardware. Do not run competing camera applications simultaneously.

The milestone 5 simulated tests cover startup with a missing or busy camera and disk-full errors during staging or a Picamera2 write. Simulated storage tests verify both recovery after a staging error and cleanup after a failed camera write.

### Pi 5 JPEG baseline on November 29, 2026

These measurements predate the selectable RAW format and PiOLED. Repeat timing and resource checks with the current build before using the numbers for deployment.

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
