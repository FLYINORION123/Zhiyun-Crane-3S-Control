"""Windowed entry point. The interactive console probe stays in python -m crane3s."""

import logging
import os
import sys
from pathlib import Path


def self_test():
    """Load the native backends and the real panel without scanning or connecting."""
    from importlib import import_module

    from bleak.backends.client import get_platform_client_backend_type
    from bleak.backends.scanner import get_platform_scanner_backend_type
    from PySide6.QtWidgets import QApplication
    from winrt.system import unbox_boolean, unbox_string
    from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind

    from crane3s import __version__
    from crane3s.panel import Panel

    get_platform_scanner_backend_type()
    get_platform_client_backend_type()
    import_module("winrt.windows.foundation.collections")
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    panel = Panel()
    panel.ensurePolished()
    notices = (
        "LICENSE",
        "NOTICE.md",
        "licenses/Runtime.txt",
        "licenses/GPL-3.0.txt",
        "licenses/LGPL-3.0.txt",
    )
    ok = (
        panel.worker is None
        and callable(unbox_boolean)
        and callable(unbox_string)
        and callable(DeviceInformation.find_all_async)
        and DeviceInformationKind.ASSOCIATION_ENDPOINT is not None
        and panel.windowTitle() == f"Zhiyun Crane 3S Control {__version__}"
        and panel.badge.text() == "DISCONNECTED"
        and not panel.status_timer.isActive()
        and all(
            field.text() == "—"
            for field in (
                panel.disconnects,
                panel.average,
                panel.uptime,
                panel.expiry_count,
                panel.expiry_average,
            )
        )
        and not panel.enable.isEnabled()
        and not panel.zero.isEnabled()
        and not panel.clear_zero.isEnabled()
        and not panel.record.isChecked()
        and panel.styleSheet()
        and not panel.windowIcon().pixmap(32, 32).isNull()
        and all((Path(__file__).parent / name).read_text("utf-8") for name in notices)
    )
    panel.close()
    return 0 if ok else 1


def main():
    os.environ.pop("BLEAK_LOGGING", None)
    logging.getLogger("bleak").setLevel(logging.CRITICAL + 1)
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    if len(sys.argv) != 1:
        from ctypes import windll

        windll.user32.MessageBoxW(
            None, "Open the EXE without arguments to use the panel.", "Crane 3S Control", 48
        )
        return 2
    from crane3s.panel import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
