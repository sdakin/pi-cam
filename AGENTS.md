# Codex project instructions

Read `docs/PLAN.md` and `README.md` before editing. Target Raspberry Pi 5, Camera Module 3 on CAM0, Raspberry Pi OS, Python 3.11+, GPIO Zero/lgpio and Picamera2. User wants active involvement in implementation: work one milestone at a time, explain planned changes and wait for approval before editing or expanding scope. Keep changes small and reviewable. Do not implement all milestones at once.

- GPIO BCM 17, physical pin 11; COM to physical pin 9 GND. Active-low, internal pull-up, 50 ms initial debounce. One event per press, no hold repeat.
- Persistent camera initialization: configure/start once, capture while running, stop/close at shutdown. Continuous AF, AE/AWB, JPEG quality 95, native resolution. Verify enumeration and controls on the actual Pi.
- Maintain boundaries between button, camera and application controllers. No hardware access at import time. Prefer clear Python typing, standard library, dependency injection, and explicit ownership/cleanup.
- Callback must not block on camera I/O. Atomically admit one capture only while READY; discard requests during CAPTURING. Dedicated worker; never close camera while capture is running. Handle SIGINT/SIGTERM gracefully.
- Configuration in config.toml. Resolve relative capture path against project/config directory, not arbitrary current working directory. Validate configuration early. Unique filenames and atomic publication; no silent errors.
- Use apt-provided hardware bindings, not pip replacements; do not change OS config, install packages, alter permissions, start services or run hardware tests without user approval. Do not require sudo for application execution.
- Add focused unittest tests using fakes/mock GPIO; distinguish actual hardware verification from simulated tests. Report tests run, results and limitations. Never claim a hardware test passed unless observed.
- No GUI, systemd service, network API or additional hardware unless explicitly requested. Keep plan and README current with reviewed decisions.
