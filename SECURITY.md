# Security and hardware checks

## Reporting a problem

For security concerns, choose **Report a vulnerability** on the repository's security tab if available. Otherwise, open an issue asking for a private contact method without posting details. Include the app version and any antivirus detection name in the private report.

For general bugs, include the steps to reproduce the problem, the expected behavior and what happened. Omit credentials, device identifiers, raw Bluetooth traces, picker screenshots and local paths from public issues.

## Motion and privacy

- The app opens disconnected. Each session begins with an explicit device selection. Enabling motion requires L mode, window focus and a separate action. Arming alone sends no joystick command.
- Advertised text is untrusted. The app filters control characters and checks the selected address, device name, service, characteristic capabilities and replies. These checks cannot authenticate the peripheral.
- Only one movement can run at a time. The controller bounds inputs, checks the mode and heartbeat, and expires stale commands. Losing focus disarms. After a movement it attempts two neutral updates while the link is available. Delivery is unacknowledged.
- After an unexpected link loss, the panel [tries to reconnect](docs/CONTROLS.md#automatic-reconnection) for up to 30 seconds. It prefers the previous address and can use an unambiguous matching name if the address changes. A different device could present the same identifiers. Check the rig before continuing.
- An expired input or a Bluetooth interruption of less than 2 seconds can leave motion enabled. The panel requires fresh input, a verified link, L mode and window focus. An interrupted movement never resumes automatically. At 2 seconds offline the panel disarms.
- The app has no listener, telemetry upload or saved pairing list. Optional [local CSVs](docs/CONTROLS.md#local-data) omit Bluetooth names and addresses. The interactive probe and device picker show candidate device IDs locally. The selection and reconnection details stay in memory for the session.

## Hardware checks

The owner tested the controller on one CRANE 3S running firmware **v1.83** before packaging.

- Bluetooth selection, operating mode and firmware readings worked. Initial angle checks recorded no numerical error range. A later report described a 45–50° tilt reading with the camera facing straight up from level.
- Nudges and joystick movement worked at multiple speeds. Esc stopped motion. The owner observed no unintended movement or drift.
- In version 1.0.0 the app made no automatic reconnection attempt. Motion remained disabled after a manual rescan and reconnection.

The owner also tested the changes for version 1.1.0 on a physical CRANE 3S and reported that the revised angle readings, local zero, rotation totals and sampling during motion appeared to work as expected. This was a functional check. No independent measurements of angle accuracy, turn counts or response times are available.

During an early 1.2.0 hardware test, motion stopped with a timeout and the gimbal disappeared from the picker until power cycling. After changes to timeout handling, reconnection, arming and session statistics, the owner reported that the updated app worked as expected when run from source. This was a functional check. Recovery times on hardware were not independently measured.

**Open checks.** Automated tests use simulated Bluetooth devices. The final packaged EXE has not been tested on hardware. Follow the [first hardware check](docs/CONTROLS.md#first-hardware-check) before use. Behavior during an unexpected Bluetooth dropout while moving is unverified. Once disconnected, software cannot send a stop command.

## Release checks

1. Use clean environments and the [development instructions](docs/DEVELOPMENT.md) for the mocked tests, package checks and one-file build. Test a browser download with the default protections enabled. Verify the SHA-256 against the local build and recheck Defender's Protection history after the download. A local scan alone cannot confirm how Windows will handle a downloaded file.
2. Review the files, history, tags and release attachments for secrets, device identifiers, traces and private paths. Keep build artifacts out of Git. Check the exact [bundled dependencies and licenses](NOTICE.md) before redistribution.
3. Review dependency advisories, including [Qt advisories](https://www.qt.io/security-advisories). Python package audits have limited coverage of native libraries, drivers and firmware. Run these checks in PowerShell with the audit tools installed separately.

```powershell
ruff check .
ruff format --check .
bandit -r crane3s
pip-audit --strict --path .\.venv\Lib\site-packages
pip-audit --strict --path .\.venv-build\Lib\site-packages
gitleaks git --redact --log-opts="--all" .
```

When updating dependencies, resolve wheels for CPython 3.13 x64 using `pip install --dry-run --ignore-installed --only-binary=:all: --report` with a local report filename. Verify the origin, version, SHA-256, license and advisories for every direct and transitive dependency. Update the appropriate runtime, test and build requirements files together. Keep reports out of Git and reinstall into clean environments. [Hash checks](https://pip.pypa.io/en/stable/topics/secure-installs/) apply to installation artifacts. Use a trusted interpreter and installer.
