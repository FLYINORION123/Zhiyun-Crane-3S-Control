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

For a wireless controller or vision tracker, feed new samples through the existing arming and cancellation logic. A held input expires after 200 ms without renewal or 30 seconds total. Cancel on release, link loss or lost tracking. Never renew an old sample to keep a move going. The angle display pauses during movement, so tracking needs fresh observations from a separate source.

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
