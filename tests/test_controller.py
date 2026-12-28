import asyncio
from time import monotonic

import pytest

from crane3s import link
from crane3s.__main__ import main
from crane3s.link import AXES, AngleTracker, Status, connect
from crane3s.protocol import WRITE, Decoder, Encoder, Register, angle

# Protocol-only vectors from the supplied tests. No device or transport metadata.
HEARTBEAT = bytes.fromhex("24 3e 0c 00 18 15 08 00 01 80 00 10 00 00 00 00 f0 52")
TILT = bytes.fromhex("24 3e 08 00 18 12 43 10 22 00 ed ff 64 76")


def test_captured_frames_and_sequence_wrap():
    encoder = Encoder()
    assert encoder.read(Register.FIRMWARE) == bytes.fromhex(
        "24 3c 08 00 18 12 01 01 04 00 00 00 f6 51"
    )
    encoder.sequence = 0x1F
    assert encoder.joystick() == (
        bytes.fromhex("24 3c 08 00 18 12 20 01 01 10 00 08 70 5f"),
        bytes.fromhex("24 3c 08 00 18 12 21 01 02 10 00 08 0c 81"),
        bytes.fromhex("24 3c 08 00 18 12 22 01 03 10 00 08 58 39"),
    )
    assert encoder.joystick("right", 15)[2].hex() == "243c08001812250103103309feb1"
    encoder.sequence = 254
    assert [f[6] for f in encoder.joystick()] == [255, 0, 1]


@pytest.mark.parametrize("first,second", [(HEARTBEAT, TILT), (TILT, HEARTBEAT)])
def test_stream_decoding_across_all_notification_boundaries(first, second):
    joined = first + second
    for i in range(len(joined) + 1):
        decoder = Decoder()
        assert [*decoder.feed(joined[:i]), *decoder.feed(joined[i:])] == [
            first[4:-2],
            second[4:-2],
        ]
        assert not decoder.buffer
    decoder = Decoder()
    corrupt = first[:-1] + bytes([first[-1] ^ 1])
    assert list(decoder.feed(b"noise$>\xff\xff" + corrupt + second)) == [second[4:-2]]
    assert list(decoder.feed(bytes(5000))) == []
    assert len(decoder.buffer) < 4


@pytest.mark.parametrize(
    "direction,values",
    [
        ("right", [2048, 2048, 2355]),
        ("left", [2048, 2048, 1741]),
        ("up", [2355, 2048, 2048]),
        ("down", [1741, 2048, 2048]),
    ],
)
def test_axes_and_signs(direction, values):
    tick = Encoder().joystick(direction, 15)
    assert [f[8] for f in tick] == [1, 2, 3]
    assert [int.from_bytes(f[10:12], "little") for f in tick] == values


@pytest.mark.parametrize(
    "counts, degrees",
    [
        (0, 0),
        (1, 0.01),
        (-19, -0.19),
        (4_500, 45),
        (9_000, 90),
        (-9_000, -90),
        (18_000, 180),
        (-18_000, -180),
        (18_001, -179.99),
        (-18_001, 179.99),
        (32_767, -32.33),
        (-32_768, 32.32),
    ],
)
def test_signed_angle_scale(counts, degrees):
    raw = counts & 0xFFFF
    assert angle(raw) == degrees


def test_angles_and_change_at_wrap():
    assert Status(-179, 179, 0, 1).change(Status(179, -179, 0, 1)) == (2, -2)
    before = Status(179.99, -179.99, 179, 1)
    after = Status(-179.99, 179.99, -178, 1)
    assert after.angles(before) == (0.02, -0.02, 3)
    assert after.change(before) == (0.02, -0.02)
    assert Status(180, -180, 0, 1).angles(Status(-180, 180, 180, 1)) == (0, 0, -180)
    assert Status(179.99, -179.99, 0, 1).change(Status(-0.01, 0.01, 0, 1)) == (180, -180)


def test_first_sample_starts_at_the_signed_angles(ble):
    async def read():
        async with connect(ble.choice) as crane:
            return await crane.status()

    ble.values[Register.PAN] = 18_001
    ble.values[Register.TILT] = 9_000
    ble.values[Register.ROLL] = (-4_500) & 0xFFFF
    status = asyncio.run(read())
    assert status.angles() == (-179.99, 90, -45)
    assert status.totals() == status.angles()
    assert [f[8] for f in ble.writes] == [4, 0x24, 0x22, 0x23, 0x27]
    assert not ble.joystick


def test_signed_totals_include_full_turns_reversals_and_custom_zero(ble):
    async def scenario():
        async with connect(ble.choice) as crane:

            async def at(pan, tilt, roll):
                for axis, degrees in zip(AXES, (pan, tilt, roll), strict=True):
                    ble.values[axis] = (degrees * 100) & 0xFFFF
                return await crane.status()

            start = await at(0, 0, 0)
            for _ in range(3):
                for degrees in (90, 180, -90, 0):
                    full = await at(degrees, -degrees, degrees)
            assert full.angles() == (0, 0, 0)
            assert full.totals() == (1080, -1080, 1080)
            assert full.change(start) == (1080, -1080)
            assert full.totals(full) == (0, 0, 0)
            for degrees in (-90, -180, 90, 0, -90):
                reverse = await at(degrees, -degrees, 0)
            assert reverse.totals() == (630, -630, 1080)
            assert reverse.angles(full) == (-90, 90, 0)
            assert reverse.totals(full) == (-450, 450, 0)
            assert reverse.change(full) == (-450, 450)
            assert full.totals() == (1080, -1080, 1080)

        async with connect(ble.choice) as crane:
            again = await crane.status()
            assert again.totals() == (-90, 90, 0)

    asyncio.run(scenario())
    assert not ble.joystick


def test_totals_keep_centidegree_precision_through_many_crossings():
    tracker = AngleTracker()
    for axis in AXES:
        tracker.record(axis, 17_999)
    zero = tracker.snapshot(1)
    for _ in range(1_000):
        for counts in (18_000, -18_000, -17_999, -9_000, 0, 9_000, 17_999):
            tracker.record(Register.PAN, counts & 0xFFFF)
        for counts in (-17_999, 17_999):
            tracker.record(Register.ROLL, counts & 0xFFFF)
    tracker.record(Register.PAN, 18_000)
    now = tracker.snapshot(1)
    assert now.totals(zero) == (360_000.01, 0, 0)
    assert now.angles(zero) == (0.01, 0, 0)


def test_interrupted_idle_poll_still_counts_a_received_axis(ble):
    async def scenario():
        async with connect(ble.choice) as crane:
            ble.values[Register.PAN] = 0
            origin = await crane.status()
            for pan in (12_000, -12_000):
                ble.values[Register.PAN] = pan & 0xFFFF
                assert await crane.status(interrupted=lambda: True) is None
            ble.values[Register.PAN] = 0
            assert (await crane.status()).totals(origin) == (360, 0, 0)

    asyncio.run(scenario())


def test_probe_only_reads_then_disconnects(ble, capsys, answers):
    answers("1")
    assert main(["--probe"]) == 0
    assert ble.scans == 1 and not ble.is_connected and not ble.joystick
    assert [f[8] for f in ble.writes] == [4, 0x24, 0x22, 0x23, 0x27]
    assert "1.83 | L | pan +17.92 | tilt -0.19 | roll +0.00" in capsys.readouterr().out


def test_no_fallback_to_nearby_gimbal_or_unexpected_endpoint(ble, answers):
    answers("1", "1", "1")
    original = ble.name
    ble.advertised = "CRANE 3-S_OTHER"
    assert main(["--probe"]) == 1
    ble.advertised = original
    ble.name = "CRANE 3-S_OTHER"
    assert main(["--probe"]) == 1
    ble.name = original
    ble.properties[WRITE] = ["write"]
    assert main(["--probe"]) == 1
    assert not ble.is_connected and not ble.writes


def test_failure_to_read_disables_motion(ble):
    async def scenario():
        async with connect(ble.choice) as g:
            ble.silent = True
            with pytest.raises(ConnectionError, match="mode reply"):
                await g.jog("left", 15, 160)
            assert g.pending is None

    asyncio.run(scenario())
    assert not ble.joystick and not ble.is_connected


def test_reject_unconfirmed_or_stale_requests(ble):
    async def scenario():
        async with connect(ble.choice) as g:
            for direction, percent, duration in [
                ("roll", 15, 160),
                ("up", 0, 160),
                ("up", 26, 160),
                ("up", True, 160),
                ("right", 15, -1),
                ("left", 15, 501),
                ("left", 15, 39),
                ("left", 15, True),
                ("left", 15, 80.5),
                ("up", float("inf"), 80),
                ("up", float("nan"), 80),
                ("up", 10**500, 80),
                ("left", 15, float("nan")),
            ]:
                with pytest.raises(ValueError):
                    await g.jog(direction, percent, duration)
            assert not await g.jog("left", 15, 160, stopped=lambda: True)
            with pytest.raises(ValueError):
                await g.jog("up", 15, 80, requested=float("nan"))
            with pytest.raises(TimeoutError):
                await g.jog("left", 15, 160, requested=monotonic() - 1)
            ble.values[Register.MODE] = 0
            with pytest.raises(ValueError, match="L mode"):
                await g.jog("up", 15, 160)
            g.heartbeat -= 3
            with pytest.raises(ConnectionError, match="heartbeat"):
                await g.jog("up", 15, 160)
            ble.is_connected = False
            with pytest.raises(ConnectionError, match="disconnected"):
                await g.jog("up", 15, 160)

    asyncio.run(scenario())
    assert not ble.joystick


def assert_release(frames):
    assert [frame[8] for frame in frames[-6:]] == [1, 2, 3] * 2
    assert all(frame[10:12] == b"\x00\x08" for frame in frames[-6:])


def test_normal_pulse_returns_to_neutral(ble):
    async def scenario():
        async with connect(ble.choice) as g:
            assert await g.jog("left", 15, 160)
            assert (await g.status()).mode == 1

    asyncio.run(scenario())
    assert 1 <= len(ble.deflected) <= 4
    assert all(frame[8] == 3 and frame[10:12] == b"\xcd\x06" for frame in ble.deflected)
    assert_release(ble.joystick)


def test_stop_partway_through_triplet_never_reaches_pan(ble):
    async def scenario():
        async with connect(ble.choice) as g:
            assert not await g.jog("left", 15, 160, stopped=lambda: bool(ble.joystick))

    asyncio.run(scenario())
    assert not ble.deflected
    assert_release(ble.joystick)
    assert [frame[6] for frame in ble.joystick] == list(range(3, 10))


@pytest.mark.parametrize("fault", ["write", "mode", "neutral"])
def test_faults_attempt_neutral_for_every_axis_and_never_retry_motion(ble, fault):
    async def interrupt(frame):
        if len(ble.joystick) == 1:
            if fault == "mode":
                ble.values[Register.MODE] = 0
                ble.callback(None, ble.heartbeat())
            else:
                raise OSError("write failed")
        elif fault == "neutral" and len(ble.joystick) == 2:
            raise OSError("first neutral failed")

    ble.on_joystick = interrupt

    async def scenario():
        async with connect(ble.choice) as g:
            with pytest.raises(
                OSError,
                match={"mode": "left L", "neutral": "Neutral", "write": "write failed"}[fault],
            ):
                await g.jog("up", 15, 160)

    asyncio.run(scenario())
    assert len(ble.deflected) == 1
    assert_release(ble.joystick)


def test_cancellation_releases_and_concurrent_commands_rejected(ble):
    async def scenario():
        started = asyncio.Event()

        async def pause(frame):
            if len(ble.joystick) == 1:
                started.set()
                await asyncio.sleep(10)

        ble.on_joystick = pause
        async with connect(ble.choice) as g:
            task = asyncio.create_task(g.jog("up", 15, 160))
            await asyncio.wait_for(started.wait(), 1)
            with pytest.raises(RuntimeError, match="busy"):
                await g.jog("down", 15, 160)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    assert len(ble.deflected) == 1
    assert_release(ble.joystick)


@pytest.mark.parametrize("field", ["sequence", "register", "checksum"])
def test_mismatched_or_damaged_read_cannot_enable_motion(ble, monkeypatch, field):
    from binascii import crc_hqx

    async def scenario():
        async with connect(ble.choice) as crane:
            original = ble.write_gatt_char

            async def unrelated_reply(char, frame, **kwargs):
                ble.silent = True
                await original(char, frame, **kwargs)
                body = bytearray((0x18, 0x12, frame[6], 0x10, frame[8], 0, 1, 0))
                if field == "sequence":
                    body[2] ^= 1
                if field == "register":
                    body[4] ^= 1
                crc = crc_hqx(body, 0) ^ int(field == "checksum")
                ble.callback(None, b"$>\x08\x00" + body + crc.to_bytes(2, "little"))

            monkeypatch.setattr(link, "READ_TIMEOUT", 0.03)
            monkeypatch.setattr(ble, "write_gatt_char", unrelated_reply)
            with pytest.raises(ConnectionError, match="mode reply"):
                await crane.jog("up", 15, 160)
            assert crane.pending is None and not crane.busy.locked()

    asyncio.run(scenario())
    assert not ble.joystick and ble.disconnections == 1


def test_keyboard_interrupt_still_neutralizes_then_disconnects(ble):
    async def interrupt(_frame):
        if len(ble.joystick) == 1:
            raise KeyboardInterrupt

    async def scenario():
        with pytest.raises(KeyboardInterrupt):
            async with connect(ble.choice) as crane:
                await crane.jog("up", 15, 160)

    ble.on_joystick = interrupt
    asyncio.run(scenario())
    assert_release(ble.joystick)
    assert ble.disconnections == 1
