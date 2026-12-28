# Zhiyun Crane 3S Control

Pan and tilt a CRANE 3S over local Bluetooth Low Energy (BLE). Drag the on-screen joystick for a smooth move or tap an arrow for a short nudge. The panel shows the operating mode, firmware and estimated pan, tilt and roll angles. Roll is read-only.

## Get started on Windows 11 x64

[Run from source](docs/DEVELOPMENT.md#start-without-a-gimbal) with Python 3.13 or [build a standalone EXE](docs/DEVELOPMENT.md#build-the-one-file-exe). You can run the tests without a gimbal. Connecting to a CRANE 3S requires Bluetooth LE.

Download `Crane3SControl-1.0.0.exe` from the [v1.0.0 release](https://github.com/FLYINORION123/Zhiyun-Crane-3S-Control/releases/tag/v1.0.0). The standalone app runs without installing Python. Before opening it, run this PowerShell command in the download folder and compare the result with the SHA-256 in the release notes.

```powershell
Get-FileHash .\Crane3SControl-1.0.0.exe -Algorithm SHA256
```

If the hash differs or Windows flags the file, stop and [report the problem](SECURITY.md#reporting-a-problem). Leave quarantined files in quarantine even if the hash matches.

## Try it on your gimbal

1. [Mount and balance the camera](https://oss.zhiyun-tech.com/zyplay/instructions_edit/instructions/CRANE%203S%20User%20Guide%20-%20EN.pdf#page=10), release the transport locks and allow room for movement. Close other controller apps.
2. Click **Scan for devices**, verify the device ID and choose **Connect selected**. Check the readings while **DISARMED**. You can disconnect here for a status-only test.
3. For a first move, select **L (Lock)** with the gimbal’s MODE button. Under **Nudge settings**, set **Input** to **5%** and **Duration** to **80 ms**. Click **Enable motion** and tap one arrow.
4. Press **Esc** or **Stop** to disarm. Keep the hardware controls within reach. A lost connection can prevent a software stop.

The protocol is reverse engineered. [Hardware checks](SECURITY.md#hardware-checks) cover one CRANE 3S on firmware **v1.83**. Input percentages describe stick deflection. Travel varies with the rig.

## What you could build

- **Wireless joystick remote** — Map a handheld controller’s axes to pan and tilt. Require a held enable button and cancel motion if input stops arriving.
- **Camera tracking** — Use a video feed to measure how far a subject is from the center of the frame. Apply small corrections and stop when tracking is lost.

These are project ideas. The included panel supports manual control and optional local CSVs for comparing inputs with estimated angle changes. [Explore the code and tests](docs/DEVELOPMENT.md) to get started.

[Controls and troubleshooting](docs/CONTROLS.md) · [MIT license](LICENSE) · [Attribution and dependencies](NOTICE.md)

Independent project based on [Anuraag Warudkar’s protocol work](https://github.com/boopdotpng/crane3s-reversed). Unaffiliated with Zhiyun.
