# Developing Crane 3S Control

The [controls guide](CONTROLS.md) covers the packaged app. Use this page to experiment with the protocol, run the tests or rebuild the EXE.

## Start without a gimbal

The dependency locks target 64-bit CPython 3.13 on Windows 11 x64. Run these commands in PowerShell at the repository root.

```powershell
python -I -m venv .venv
.\.venv\Scripts\python.exe -I -m pip --isolated install --disable-pip-version-check --index-url https://pypi.org/simple --require-hashes -r requirements-test.txt
.\.venv\Scripts\python.exe -I -m pip check
.\.venv\Scripts\python.exe -I -m pytest -q
```

The tests use [an in-memory gimbal](../tests/conftest.py), replace the Bluetooth scanner and client, and run the Qt panel offscreen. Try changing an input in [the joystick tests](../tests/test_stream.py) before working with hardware.

In VS Code, open the repository folder and install the recommended Python and Ruff extensions. After creating the environment above, use **Python: Select Interpreter** to select `.venv\Scripts\python.exe` if VS Code has another interpreter selected. The **Testing** view discovers the pytest suite in `tests`. The [Windows workflow](../.github/workflows/tests.yml) runs the same checks on pushes and pull requests to `main`.

To inspect the response curve alone, run this from the same folder. The result is the target pan and tilt percentages for a half-right input.

```powershell
.\.venv\Scripts\python.exe -c "from crane3s.motion import Settings; print(Settings().targets(0.5, 0))"
```

## Where to start an integration

| File | What to reuse |
| --- | --- |
| [motion.py](../crane3s/motion.py) | `Settings.targets(x, y)` maps a normalized stick position to bounded commands. `Hold.update(x, y)` accepts fresh samples between −1 and 1, with positive right and up. |
| [worker.py](../crane3s/worker.py) | The panel queues one request at a time. The worker owns selection, arming, mode changes and the BLE session. |
| [discovery.py](../crane3s/discovery.py) and [link.py](../crane3s/link.py) | Device validation, status queries, the heartbeat, timed movement and neutral commands. |
| [protocol.py](../crane3s/protocol.py) | Characteristic IDs, status registers, frame encoder, reply decoder and angle conversion. |
| [diagnostics.py](../crane3s/diagnostics.py) | CSV fields for studying response. Each completed action has before and after estimates. Joystick rows also contain the input and command at each recorded tick. |

For a wireless controller or vision tracker, feed new samples through the existing arming and cancellation logic. A held input expires after 200 ms without renewal or 30 seconds total. Cancel on release, link loss or lost tracking. Never renew an old sample to keep a move going. The axes are sampled at different times and may lag. Tracking needs fresh observations from a separate source.

## Bluetooth sessions

The panel opens the picker on the Qt thread. The worker runs short BLE scans and publishes changes as advertisements arrive. It also checks [Windows BLE endpoints](https://learn.microsoft.com/en-us/windows/apps/develop/devices-sensors/gatt-client) for matching model names with an active connection flag. The picker returns the address and name of the selected row. The worker resolves that pair against the current candidates and stops scanning before connecting. The optional console probe takes a single filtered advertisement snapshot per scan and exits after reading status.

Only a completed initial status enables automatic recovery. Local input expiry ends the gesture and requests a fresh status. A healthy link in L mode can accept fresh input immediately. A stalled motion write, lost link, missing heartbeat or missing status reply discards the motion queue. After a write timeout the worker allows up to 2.5 seconds to revalidate the existing link, including a new heartbeat. An unresponsive link is released before opening another client.

The worker records each interruption and its verified recovery using a monotonic clock. The panel uses those timestamps for the Bluetooth statistics, including the time spent in an active retry. For interruptions under 2 seconds, the panel can carry a previous enable action forward to a fresh command queue after validation. Stop, loss of focus and leaving L mode invalidate that permission. At 2 seconds the panel disarms and shows the remaining retry time in a dialog. Delayed Qt events cannot extend the cutoff.

The worker uses one 30-second deadline for the link check, scans and retries. A 250 ms first scan looks for the previous address. Name-only matching waits for a full scan. When the device stops advertising, the worker can pass the session's last verified BLE device directly to [BleakClient](https://bleak.readthedocs.io/en/latest/api/client.html). Passing an address string would start another scan. Each attempt repeats validation through a full status read. Failed attempts cannot change the last good angle history. Explicit disconnect, cancellation and shutdown end the session.

## Angle conversion

The three angle replies carry little-endian 16-bit values. Version 1.1.0 interprets tilt (`0x22`), roll (`0x23`) and pan (`0x24`) as signed hundredths of a degree. This matches the [register definitions](https://github.com/dknr/cranectl/blob/5e7cf42916e088585762765909f512306208a133/internal/protocol/opcodes.go#L16-L20) and [conversion](https://github.com/dknr/cranectl/blob/5e7cf42916e088585762765909f512306208a133/internal/gimbal/gimbal.go#L395-L413) in an independent CRANE-M2S implementation. The model differs, so verify against a physical reference on the 3S.

Version 1.0.0 assumed 65,536 counts per revolution. That makes a signed count of 9,000 display as +49.44°, consistent with a reported 45–50° for a vertical camera. The new scale gives +90.00°. Changing the sign convention alone would leave that positive reading unchanged.

`AngleTracker` starts each total at the first signed reading of a manual session and adds the shortest signed difference between consecutive replies for that axis. An automatic reconnect continues from a copy of the last samples and totals, assuming no unobserved turns. It works in integer hundredths of a degree. This preserves small changes across repeated turns. Direction is ambiguous at half a turn, and motion of more than half a turn between samples can be missed. A joystick command alone never changes the total.

`Status.angles(zero)` wraps each offset to ±180°. `Status.totals(zero)` subtracts the same reference without wrapping. Only the panel holds a custom zero. `Status.change(previous)` uses the difference between totals for the motion summary and CSV change columns.

### Sampling in motion

Call `await crane.status()` before moving to establish the baseline. After that, the controller can query one angle after every other complete joystick update, cycling through pan, tilt and roll. At 25 updates per second this is roughly one reading per axis every 240 ms when the link keeps up.

The controller skips a poll if fewer than 5 ms remain in the current update or a query is still active. The write timeout uses the remaining time. Windows scheduling and Bluetooth delays can reduce the actual update rate. A stalled write stops the move and triggers the usual neutral attempts. The next command and neutral updates never wait for an angle reply. A motion query expires after 160 ms or when the move ends.

Only valid replies matching the active sequence and register update the totals on the BLE thread. This includes readings received during interrupted idle polls and those Qt skips displaying. Motion summaries and CSVs use the most recent reading of each axis before the action, followed by a fresh status after stopping. CSVs keep the original column order and append `app_version`.

## Try the source with hardware

Follow the [first hardware check](CONTROLS.md#first-hardware-check). The first command opens the interactive status-only probe. The second launches the panel.

```powershell
.\.venv\Scripts\python.exe -E -s -m crane3s --probe
.\.venv\Scripts\python.exe -E -s -m crane3s
```

## Build the one-file EXE

Use a clean checkout, a fresh `.venv-build` and a Windows 11 x64 machine with Microsoft Defender Antivirus active and up to date. Creating a virtual environment over an existing folder can retain old packages. The version in [crane3s/__init__.py](../crane3s/__init__.py) sets the window title, file name and Windows version information.

```powershell
python -I -m venv .venv-build
.\.venv-build\Scripts\python.exe -I -m pip --isolated install --disable-pip-version-check --index-url https://pypi.org/simple --require-hashes -r requirements-build.txt
.\.venv-build\Scripts\python.exe -I -m pip check
.\.venv-build\Scripts\python.exe -I scripts\build_release.py
```

The [bundler](../scripts/build_release.py) packages the [windowed launcher](../scripts/desktop.py), controller, Python runtime, Qt, Bluetooth libraries, UI assets and licenses. It limits the child process's search path to Python and Windows so unrelated programs cannot supply runtime libraries through `PATH`.

Before launching the EXE, the script scans it with Defender and checks each packaged DLL and Python extension against the installed build inputs. The `--self-test` check loads the UI and native libraries without Bluetooth discovery, connections or motion. Only an unchanged file that passes these checks replaces the output in `dist`. Use the SHA-256 printed by that run. A failed build can leave an older file in `dist`.

To use a modified Qt, PySide6 or Shiboken6 build, install compatible replacement wheels in your own build environment after installing the pins. Run the same bundler there. The source can also run directly against those libraries. Keep any changes to the official release pins separate and review [release checks](../SECURITY.md#release-checks) before redistribution.
