# CRANE 3S controls and first hardware check

Follow the [CRANE 3S user guide](https://oss.zhiyun-tech.com/zyplay/instructions_edit/instructions/CRANE%203S%20User%20Guide%20-%20EN.pdf#page=10) to mount and balance the camera. Unlock all three axis latches before use. Allow room for the camera, arms and cables to move. Keep the hardware controls within reach.

**Stop is best effort.** After motion, the app attempts two neutral updates over Bluetooth without delivery confirmation. A dropped link, stalled app or power failure can prevent them from reaching the gimbal. Never rely on the app as an emergency stop.

## First hardware check

1. Close other controllers such as ZY Play. Click **Scan for devices** and wait five seconds. Check the local device ID. Names and service labels are hints. If you're unsure, isolate your gimbal and choose **Rescan** or **Cancel**.
2. Choose your gimbal and click **Connect selected** within 30 seconds. Wait for **DISARMED**. Check the firmware and angle readings. The app sends no joystick commands during connection or status checks.
3. Use the gimbal's [MODE button](https://oss.zhiyun-tech.com/zyplay/instructions_edit/instructions/CRANE%203S%20User%20Guide%20-%20EN.pdf#page=16) to select **L (Lock)**. Confirm that the panel shows **L**. Leave the physical latches unlocked.
4. Under **Nudge settings**, set **Input** to **5%** and **Duration** to **80 ms**. Click **Enable motion**. Arming alone should leave the rig still. With clearance, click one direction once. Check direction, stopping and drift before testing another direction. A small input may fall inside the gimbal's dead zone.
5. At a low peak, try a short joystick drag and release. Test **Esc** and confirm **DISARMED**. Stop testing if anything behaves unexpectedly.
6. Once stationary, click **Disconnect**. The app never reconnects automatically. Scan again, select the gimbal and reconnect. Confirm the panel shows **DISARMED**.

## Controls

Change settings while disarmed. **Joystick settings** beside the disk apply only to drags. The arrow buttons and keyboard arrow keys use **Nudge settings** below the arrows. Use one control at a time. Percentages describe joystick deflection. Speed, travel and stopping distance vary with the rig.

| Control | What it does |
| --- | --- |
| Joystick | Press inside the disk and drag. Right pans right and up tilts up. Release requests neutral and leaves motion enabled. A hold expires after 30 seconds. |
| Joystick settings | Peak limits each axis (15% by default). Sensitivity, dead zone and curve shape the response. Rise and fall limit how quickly input changes while dragging. Allowing peaks above 50% requires a separate opt-in that resets on disconnect. |
| Nudge | Click a direction or tap an arrow key for a single pulse. Holding a key does not repeat it. |
| Nudge settings | Input sets the strength of each pulse (5–25%). Duration sets its length (80, 160 or 500 ms). |
| Stop or Esc | Cancels the current input and disarms. Hiding the panel or switching away also disarms. |

The controller targets 25 updates per second with roll held at neutral. **LAST** marks the most recent readings during a move. The panel updates them as samples arrive during a joystick hold and refreshes all axes after release or a nudge. Readings can lag and cannot establish clearance or exact travel. There is no automatic homing, absolute positioning, collision detection or mechanical limit protection.

## Angle readouts

The large **Angle** row shows the current position from −180° to +180°. Version 1.1.0 reads each axis in signed hundredths of a degree. For example, a reading of 9,000 now shows +90.00° where version 1.0.0 showed +49.44°.

**Total** tracks net rotation from the same zero, including full revolutions. Turning right adds to pan and turning left subtracts. Each axis has its own total.

| Pan movement starting at zero | Angle | Total |
| --- | ---: | ---: |
| 270° right | −90° | +270° |
| Three complete turns right | 0° | +1080° |
| Three turns right, then one left | 0° | +720° |
| Two complete turns left | 0° | −720° |

When you connect, both rows start at the gimbal's signed angles. With the camera stationary, click **Zero angles** to set both rows to 0° at your chosen position. The top row changes to **From zero**. Hover over a large value to see the unadjusted angle. **Clear zero** restores the gimbal's reference and the turns observed since connection. Neither button moves the gimbal or requires arming. Both are disabled during a move.

The app samples one axis at a time between joystick updates. It counts turns by following successive readings of each axis. For example, +179° to −179° adds 2°. If an axis moves **180° or more between successful readings**, the direction or turn count can be wrong. Slow or missing Bluetooth replies can cause this. Disconnecting clears both the totals and the local zero. Each connection starts fresh.

## Local data

**Save local motion CSVs** is off by default. Enable it before arming to record inputs, firmware and estimated pan and tilt before and after an action. Files in `%LOCALAPPDATA%\Crane3SControl\logs` omit device names, addresses and raw packets. Review files before sharing and delete unwanted traces there. Settings and device selection stay in memory. Windows may cache Bluetooth devices separately.

CSV before and after angles use the gimbal's reference even when **From zero** is active. Starting with version 1.1.0, the motion summary and the CSV change columns include full turns observed during each action. A move can end at the starting angle with a change of +360°. The last column, `app_version`, identifies the recording version. Version 1.0.0 files used the earlier angle conversion and lack this column.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Bluetooth unavailable | Check that Bluetooth is on, the adapter supports BLE central mode and Windows permits access. |
| No device or expired selection | Check power and range, close other controllers and rescan. Device IDs can change. |
| Unsupported device or missing reply | Confirm the model and firmware. The app checks the connected name, BLE service, characteristic properties, firmware reply and heartbeat before allowing control. |
| Motion disabled or interrupted | Check L mode, panel focus and the rig. After a timeout or link loss, verify the gimbal has stopped before reconnecting or rearming. |

**Optional source-only probe.** Run `python -m crane3s --probe` in an interactive terminal from the source environment. Enter a device number, `r` to rescan or `q` to quit. The probe writes status queries, prints readings and disconnects without sending joystick commands. Keep terminal device lists and picker screenshots private.
