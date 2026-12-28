"""Exercise the same command loop as the live panel, with no hardware or Qt."""

import asyncio
from binascii import crc_hqx
from itertools import pairwise
from math import hypot
from time import monotonic

import pytest

from crane3s import link, motion
from crane3s.link import AXES, connect
from crane3s.motion import PERIOD, AxisSettings, Hold, Settings
from crane3s.protocol import Encoder, Register, commanded


def active(x=0.8, y=0.6):
    hold = Hold(Settings())
    assert hold.update(x, y)
    return hold


def neutral(ble):
    assert [f[8] for f in ble.joystick[-6:]] == [1, 2, 3] * 2
    assert not any(commanded(f) for f in ble.joystick[-6:])
    assert all(commanded(f) == 0 for f in ble.joystick if f[8] == 2)


def test_radial_dead_zone_curve_saturation_and_axis_limits():
    s = Settings()
    assert s.targets(0.04, -0.04) == s.targets(0, 0.06) == (0, 0)
    assert s.targets(0.53, 0) == pytest.approx((3.75, 0))
    assert s.targets(0.8, -0.6) == pytest.approx((12, -9))
    assert hypot(*s.targets(1, 1)) == pytest.approx(15)
    assert 0 < s.targets(0.12, 0)[0] < 0.1
    s = Settings(AxisSettings(25, 2), AxisSettings(8, 0.5), 1, 0)
    assert s.targets(-0.8, 0.6) == pytest.approx((-25, 2.4))
    assert s.targets(0, -0.5) == (0, -2)


def test_independent_ramps_and_neutral_before_reversal():
    s = Settings(AxisSettings(15, 1, 50, 100), AxisSettings(12, 1, 100, 50))
    assert s.step((0, 0), (0.6, 0.8), PERIOD) == (2, 4)
    cmd = s.step((8, 3), (-0.6, -0.8), PERIOD)
    assert cmd == (4, 1)
    assert s.step(cmd, (-0.6, -0.8), PERIOD) == (0, 0)
    assert s.step((10, -2), (0, 0), PERIOD) == (6, 0)


@pytest.mark.parametrize("bad", [True, None, float("nan"), float("inf"), -101, 101])
def test_invalid_numbers_fail_closed(bad):
    hold = active()
    for call in (
        lambda: AxisSettings(maximum=bad),
        lambda: Settings(dead_zone=bad),
        lambda: Encoder().vector(0, bad),
        lambda: hold.update(bad, 0),
    ):
        with pytest.raises(ValueError):
            call()
    assert not hold.update(0, 1) and hold.sample() is None


def test_late_renewal_cannot_resurrect_stale_input(monkeypatch):
    hold = active()
    monkeypatch.setattr(motion, "monotonic", lambda: hold.requested + 1)
    assert not hold.update(1, 0)
    with pytest.raises(TimeoutError, match="expired"):
        hold.sample()


def test_continuous_renewal_has_an_absolute_limit(monkeypatch):
    hold = active()
    for decisecond in range(1, 301):
        now = hold.requested + decisecond / 10
        monkeypatch.setattr(motion, "monotonic", lambda t=now: t)
        assert hold.update(0, 1) is (decisecond < 300)
    with pytest.raises(TimeoutError, match="expired"):
        hold.sample()


def test_axis_frames_support_fractional_inputs_and_sequence_wrap():
    encoder = Encoder()
    encoder.sequence = 254
    frames = encoder.vector(-15, 0.25)
    assert [f[6] for f in frames] == [255, 0, 1]
    assert [f[8] for f in frames] == [1, 2, 3]
    assert [commanded(f) for f in frames] == pytest.approx([0.25, 0, -15], abs=0.049)
    assert frames[2][10:12] == Encoder().joystick("left", 15)[2][10:12]
    full = encoder.vector(-100, 100)
    assert [int.from_bytes(f[10:12], "little") for f in full] == [4095, 2048, 1]
    with pytest.raises(ValueError):
        encoder.joystick("right", 26)


@pytest.mark.parametrize("track", [False, True])
def test_stationary_hold_cadence_includes_writes_and_optional_samples(ble, track):
    ticks = []
    starts = []

    async def delay(frame):
        if frame[8] == 1:
            starts.append(monotonic())
            await asyncio.sleep(0.016)

    async def scenario():
        async with connect(ble.choice) as crane:
            if track:
                await crane.status()
            start = len(ble.writes)
            hold = active()

            def report(tick, position, pan, tilt):
                ticks.append((tick, position, pan, tilt))
                if len(ticks) == 16:
                    hold.cancel()

            writer = asyncio.create_task(crane.stream(hold, report=report))
            while not writer.done():
                await asyncio.sleep(0.025)
                hold.update(0.8, 0.6)
            await writer
            assert hold.cancelled.is_set()
            assert len(ble.joystick) == 16 * 3 + 6
            assert ble.writes[start][8] == Register.MODE
            commands = ble.writes[start + 1 :]
            assert commands[-6:] == ble.joystick[-6:]
            assert all(b[6] == (a[6] + 1) % 256 for a, b in pairwise(ble.writes))
            queries = []
            for i, frame in enumerate(commands):
                if frame[9] == 0x10:
                    continue
                assert track and frame[9] == 0
                assert [f[8] for f in commands[i - 3 : i]] == [1, 2, 3]
                queries.append(frame[8])
            if track:
                assert 3 <= len(queries) <= 8
                assert queries == list(AXES * 3)[: len(queries)]

    ble.on_joystick = delay
    asyncio.run(scenario())
    assert len(ticks) == 16
    assert ticks[-1][2:] == pytest.approx((12, 9), abs=0.05)
    assert (starts[15] - starts[0]) / 15 == pytest.approx(PERIOD, abs=0.008)
    assert min(b - a for a, b in pairwise(starts[:16])) > PERIOD * 0.6
    neutral(ble)


@pytest.mark.parametrize("fault", ["no_reply", "cancel_task", "stalled_write"])
def test_motion_query_never_blocks_neutral_or_overwrites_later_status(ble, monkeypatch, fault):
    async def scenario():
        async with connect(ble.choice) as crane:
            start = await crane.status()
            send = ble.write_gatt_char
            queried = asyncio.Event()
            hold = active()

            async def suspend_query(char, frame, **kwargs):
                if frame[8] == Register.PAN:
                    ble.silent = True
                    await send(char, frame, **kwargs)
                    ble.silent = False
                    queried.set()
                    if fault != "no_reply":
                        await asyncio.sleep(5)
                else:
                    await send(char, frame, **kwargs)

            monkeypatch.setattr(ble, "write_gatt_char", suspend_query)
            task = asyncio.create_task(crane.stream(hold))
            await asyncio.wait_for(queried.wait(), 1)
            query = crane.pending
            if fault == "cancel_task":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif fault == "stalled_write":
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(task, 0.25)
                assert not task.cancelled()
            else:
                hold.cancel()
                await asyncio.wait_for(task, 0.25)
            assert query.reply.cancelled() and crane.pending is None
            assert not crane.busy.locked()
            neutral(ble)
            # A late +120° reply must not create a phantom turn on the next -120° read.
            body = query.header + (12_000).to_bytes(2, "little")
            ble.callback(None, b"$>\x08\x00" + body + crc_hqx(body, 0).to_bytes(2, "little"))
            monkeypatch.setattr(ble, "write_gatt_char", send)
            ble.values[Register.PAN] = (-12_000) & 0xFFFF
            assert (await crane.status()).change(start) == (-137.92, 0)

    asyncio.run(scenario())


def test_angle_poll_skips_a_nearly_spent_tick_without_consuming_an_axis(ble, monkeypatch):
    async def scenario():
        async with connect(ble.choice) as crane:
            await crane.status()
            now = monotonic()
            monkeypatch.setattr(link, "monotonic", lambda: now)
            count = len(ble.writes)
            await crane._poll_angle(now + 0.001)
            assert len(ble.writes) == count and crane.pending is None
            await crane._poll_angle(now + PERIOD)
            assert ble.writes[-1][8] == Register.PAN

    asyncio.run(scenario())


def test_motion_accepts_only_fresh_matching_angle_replies(ble, monkeypatch):
    def respond(header, degrees, *, corrupt=False):
        body = header + (degrees * 100 & 0xFFFF).to_bytes(2, "little")
        crc = crc_hqx(body, 0) ^ int(corrupt)
        ble.callback(None, b"$>\x08\x00" + body + crc.to_bytes(2, "little"))

    async def scenario():
        async with connect(ble.choice) as crane:
            origin = await crane.status()
            now = monotonic()
            monkeypatch.setattr(link, "monotonic", lambda: now)
            ble.silent = True
            await crane._poll_angle(now + PERIOD)
            header = crane.pending.header
            respond(header, 120, corrupt=True)
            respond(header[:4] + bytes((Register.TILT, 0)), 120)
            respond(header[:2] + bytes((header[2] ^ 1,)) + header[3:], 120)
            assert crane.angles.snapshot(1) == origin
            now += 5 * PERIOD  # Expired, but the next poll hasn't started yet.
            respond(header, 120)
            assert crane.angles.snapshot(1) == origin
            await crane._poll_angle(now + PERIOD)
            tilt = crane.pending.header
            now += PERIOD
            respond(header, 120)
            respond(tilt, -90)
            respond(tilt, 60)  # Duplicate.
            assert crane.angles.snapshot(1).angles() == (origin.pan, -90, origin.roll)

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["mode", "heartbeat", "expired_input"])
def test_angle_queries_cannot_keep_an_unsafe_hold_alive(ble, monkeypatch, fault):
    async def scenario():
        async with connect(ble.choice) as crane:
            await crane.status()
            hold = active()
            send = ble.write_gatt_char

            async def interrupt(char, frame, **kwargs):
                await send(char, frame, **kwargs)
                if frame[8] != Register.PAN:
                    return
                if fault == "mode":
                    ble.values[Register.MODE] = 0
                    lost = ble.heartbeat()
                    ble.values[Register.MODE] = 1
                    ble.callback(None, lost + ble.heartbeat())
                elif fault == "heartbeat":
                    crane.heartbeat -= link.HEARTBEAT_TIMEOUT + 1
                else:
                    monkeypatch.setattr(motion, "monotonic", lambda: hold.requested + 1)

            monkeypatch.setattr(ble, "write_gatt_char", interrupt)
            with pytest.raises(TimeoutError if fault == "expired_input" else ConnectionError):
                await crane.stream(hold)
            assert hold.cancelled.is_set() and crane.pending is None
            assert ble.writes[-7][8] == Register.PAN
            assert ble.writes[-6:] == ble.joystick[-6:]
            neutral(ble)

    asyncio.run(scenario())


def test_latest_only_reversal_mid_drag_with_no_release(ble):
    output = []

    async def scenario():
        async with connect(ble.choice) as crane:
            hold = active(1, 0)

            def report(tick, position, pan, tilt):
                output.append((pan, tilt))
                for _ in range(100):
                    hold.update(0, -1)
                hold.update(1 if len(output) < 4 else -1, 0)
                if len(output) == 12:
                    hold.cancel()

            await crane.stream(hold, report=report)
            await crane.stream(hold)  # A finished gesture cannot be replayed.

    asyncio.run(scenario())
    pan = [p for p, _ in output]
    assert all(t == 0 for _, t in output)
    assert 0 < pan[0] < pan[1] < pan[2] <= pan[3] <= 15
    assert 0 in pan and min(pan) < -14.9
    assert all(a >= b for a, b in pairwise(pan[3:]))
    assert max(abs(a - b) for a, b in pairwise(pan)) < 7.3
    neutral(ble)


@pytest.mark.parametrize("reason", ["cancelled", "mode", "missing", "read", "during_read"])
def test_no_motion_before_valid_preflight(ble, reason, monkeypatch):
    async def scenario():
        async with connect(ble.choice) as crane:
            hold = active()
            if reason == "cancelled":
                hold.cancel()
            elif reason == "mode":
                ble.values[Register.MODE] = 0
            elif reason == "missing":
                hold = Hold(Settings())
            elif reason == "read":
                ble.silent = True
            else:
                read = crane._read

                async def release(register):
                    hold.cancel()
                    return await read(register)

                monkeypatch.setattr(crane, "_read", release)
            if reason in ("cancelled", "during_read"):
                await crane.stream(hold)
            else:
                with pytest.raises((ValueError, ConnectionError)):
                    await crane.stream(hold)
            assert hold.cancelled.is_set()

    asyncio.run(scenario())
    assert not ble.joystick


@pytest.mark.parametrize("fault", ["mode", "heartbeat", "disconnect", "write", "neutral"])
def test_loss_of_valid_status_or_write_stops_between_axes(ble, fault):
    async def scenario():
        async with connect(ble.choice) as crane:
            hold = active()

            async def interrupt(frame):
                if len(ble.joystick) == 1:
                    if fault == "mode":
                        ble.values[Register.MODE] = 0
                        lost = ble.heartbeat()
                        ble.values[Register.MODE] = 1
                        ble.callback(None, lost + ble.heartbeat())
                    elif fault == "heartbeat":
                        crane.heartbeat -= 3
                    elif fault == "disconnect":
                        ble.is_connected = False
                    elif fault == "write":
                        raise OSError("write failed")
                    else:
                        hold.cancel()
                elif fault == "neutral" and len(ble.joystick) == 2:
                    raise OSError("failed")

            ble.on_joystick = interrupt
            with pytest.raises(OSError, match="Neutral" if fault == "neutral" else None):
                await crane.stream(hold)
            assert not hold.update(1, 1)

    asyncio.run(scenario())
    assert len(ble.deflected) == 1
    if fault == "disconnect":
        # A dead transport must not receive more writes, even neutral ones.
        assert len(ble.joystick) == 1
    else:
        neutral(ble)


@pytest.mark.parametrize("reason", ["release", "shutdown", "cancel_task", "stall", "stale"])
def test_watchdog_and_stop_do_not_wait_for_suspended_writer(ble, reason):
    async def scenario():
        started = asyncio.Event()
        shutdown = asyncio.Event()

        async def pause(frame):
            if len(ble.joystick) == 1:
                started.set()
                if reason != "stale":
                    await asyncio.sleep(5)

        ble.on_joystick = pause
        async with connect(ble.choice) as crane:
            hold = active()
            task = asyncio.create_task(crane.stream(hold, stopped=shutdown.is_set))
            await asyncio.wait_for(started.wait(), 1)
            with pytest.raises(RuntimeError, match="busy"):
                await crane.status()
            with pytest.raises(RuntimeError, match="busy"):
                await crane.jog("up", 15, 160)
            if reason == "cancel_task":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif reason in ("stall", "stale"):
                if reason == "stall":
                    await asyncio.sleep(0.080)
                    hold.update(0, 1)
                with pytest.raises(
                    TimeoutError, match="stalled" if reason == "stall" else "expired"
                ):
                    await task
            else:
                if reason == "release":
                    hold.cancel()
                else:
                    shutdown.set()
                await asyncio.wait_for(task, 0.23)
            assert not hold.update(1, 0) and not crane.busy.locked()

    asyncio.run(scenario())
    if reason != "stale":
        assert len(ble.deflected) == 1
    neutral(ble)


@pytest.mark.parametrize("gesture", ["nudge", "hold"])
def test_cancel_during_neutral_still_finishes_both_triplets(ble, gesture):
    async def scenario():
        first = asyncio.Event()
        resume = asyncio.Event()
        hold = active()

        async def pause(frame):
            if len(ble.joystick) == 3:
                hold.cancel()
            if len(ble.joystick) == 4:
                first.set()
                await resume.wait()

        ble.on_joystick = pause
        async with connect(ble.choice) as crane:
            action = (
                crane.jog("right", 15, 160, stopped=hold.cancelled.is_set)
                if gesture == "nudge"
                else crane.stream(hold)
            )
            task = asyncio.create_task(action)
            await asyncio.wait_for(first.wait(), 1)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                assert crane.busy.locked()
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    neutral(ble)


def test_idle_telemetry_yields_after_current_register(ble):
    async def scenario():
        async with connect(ble.choice) as crane:
            assert await crane.status(interrupted=lambda: True) is None
            assert [f[8] for f in ble.writes] == [Register.FIRMWARE, Register.PAN]
            assert crane.pending is None and not crane.busy.locked()

    asyncio.run(scenario())
