"""Start disarmed, or run an interactive status-only check in the console."""

import argparse
import asyncio
import logging
import sys

from .discovery import SELECTION_TTL, explain, scan
from .link import connect


async def probe():
    # Never send the list of nearby devices to a redirected report or pipe.
    terminal = sys.stdout if sys.stdout.isatty() else sys.stderr
    if not terminal.isatty():
        print("Use an interactive terminal or the panel to verify the device ID.", file=sys.stderr)
        return 1
    while True:
        print("Scanning for nearby CRANE 3S gimbals…", file=terminal)
        candidates = await scan()
        if candidates:
            print(
                f"Local list (expires in {SELECTION_TTL:g} s). Verify the device ID.", file=terminal
            )
            for index, item in enumerate(candidates, 1):
                print(f"{index}. {item.label}", file=terminal)
        else:
            print("No CRANE 3S found. Check power, range and Bluetooth.", file=terminal)
        while True:
            # Scanning has stopped. Keep stdin on the main thread for Ctrl+C.
            print("Device number, [r]escan or [q]uit: ", end="", file=terminal, flush=True)
            choice = input("").strip().lower()  # noqa: ASYNC250
            if choice in {"q", "quit", "cancel", ""}:
                return 0
            if choice == "r":
                break
            if choice.isascii() and choice.isdecimal() and len(choice) <= 6:
                index = int(choice) - 1
                if 0 <= index < len(candidates):
                    async with connect(candidates[index]) as crane:
                        status = await crane.status()
                        print(
                            f"{crane.firmware} | {status.mode_name} | pan {status.pan:+.2f} "
                            f"| tilt {status.tilt:+.2f} | roll {status.roll:+.2f}"
                        )
                    return 0
            print("Choose a listed number, r or q.", file=terminal)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m crane3s",
        description="Zhiyun Crane 3S Control",
        allow_abbrev=False,
        exit_on_error=False,
    )
    parser.add_argument("--probe", action="store_true", help="select a device and read status only")
    try:
        args = parser.parse_args(argv)
    except argparse.ArgumentError:
        # Do not echo old name/address arguments in diagnostics.
        print("Unsupported arguments. Use --probe or --help.", file=sys.stderr)
        return 1
    # Avoid printing backend diagnostics with local identifiers, even with BLEAK_LOGGING set.
    logging.getLogger("bleak").setLevel(logging.CRITICAL + 1)
    try:
        if args.probe:
            return asyncio.run(probe())
        from .panel import run

        return run()
    except EOFError:
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(explain(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
