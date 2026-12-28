"""Exercise release checks without running a packaged EXE or invoking antivirus."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import build_release as release


def test_package_search_paths_are_independent_of_installed_apps(tmp_path, monkeypatch):
    windows = tmp_path / "Windows"
    external = str(tmp_path / "other application")
    monkeypatch.setenv("SystemRoot", str(windows))
    for key in (
        "PATH",
        "PYTHONHOME",
        "PYTHONPATH",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
    ):
        monkeypatch.setenv(key, external)
    env = release.build_environment(tmp_path)
    python = Path(sys.base_prefix)
    assert env["PATH"].split(os.pathsep) == [
        str(python),
        str(python / "DLLs"),
        str(windows / "System32"),
        str(windows),
    ]
    assert external not in env.values()
    assert env["PYINSTALLER_CONFIG_DIR"] == str(tmp_path / "cache")
    assert os.environ["PATH"] == external


def archive(files):
    return SimpleNamespace(toc=files, extract=files.__getitem__)


def test_compare_packaged_python_and_wheel_libraries(tmp_path):
    packages = tmp_path / "site-packages"
    (packages / "winrt").mkdir(parents=True)
    (tmp_path / "python313.dll").write_bytes(b"runtime")
    (packages / "winrt" / "module.pyd").write_bytes(b"extension")
    contents = {"python313.dll": b"runtime", "winrt/module.pyd": b"extension", "LICENSE": b"text"}
    assert release.verify_libraries(archive(contents), [tmp_path, packages]) == 2


@pytest.mark.parametrize("name", ["ucrtbase.dll", "native.pyd", "unexpected.exe", "../outside.dll"])
def test_reject_external_or_changed_libraries(tmp_path, name):
    root = tmp_path / "python"
    root.mkdir()
    (root / "python313.dll").write_bytes(b"runtime")
    (root / "native.pyd").write_bytes(b"original")
    (root / "unexpected.exe").write_bytes(b"unknown")
    (tmp_path / "outside.dll").write_bytes(b"unknown")
    with pytest.raises(SystemExit):
        release.verify_libraries(archive({"python313.dll": b"runtime", name: b"unknown"}), [root])


def test_reject_empty_inventory(tmp_path):
    with pytest.raises(SystemExit, match="Missing"):
        release.verify_libraries(archive({}), [tmp_path])


@pytest.fixture
def staged(tmp_path, monkeypatch):
    exe = tmp_path / "example.exe"
    exe.write_bytes(b"test data")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    runner = Mock()
    inspect = Mock()
    monkeypatch.setattr(release.subprocess, "run", runner)
    monkeypatch.setattr(release, "inspect_package", inspect)
    return exe, runner, inspect


def test_scan_and_inspect_before_launch(staged):
    exe, runner, inspect = staged
    env = {"PATH": "build-path"}
    calls = Mock()
    calls.attach_mock(runner, "run")
    calls.attach_mock(inspect, "inspect")
    assert release.check_release(exe, env) == hashlib.sha256(b"test data").hexdigest()
    assert [call[0] for call in calls.mock_calls] == ["run", "inspect", "run"]
    scan, start = runner.call_args_list
    assert scan.args[0][0] == exe.parent / "Windows Defender/MpCmdRun.exe"
    assert scan.args[0][1:] == ["-Scan", "-ScanType", "3", "-File", exe]
    assert scan.kwargs["check"]
    inspect.assert_called_once_with(exe)
    assert start.args[0] == [exe, "--self-test"]
    assert start.kwargs["check"] and start.kwargs["env"] == env


@pytest.mark.parametrize("result", ["removed", "changed", "scan error", "missing scanner"])
def test_unsuccessful_scan_never_launches_app(staged, result):
    exe, runner, inspect = staged

    def scan(*args, **kwargs):
        if result == "removed":
            exe.unlink()
        elif result == "changed":
            exe.write_bytes(b"different")
        elif result == "missing scanner":
            raise FileNotFoundError
        else:
            raise subprocess.CalledProcessError(2, "scan")

    runner.side_effect = scan
    with pytest.raises(SystemExit):
        release.check_release(exe, {})
    assert runner.call_count == 1
    inspect.assert_not_called()


def test_library_check_failure_prevents_startup(staged):
    exe, runner, inspect = staged
    inspect.side_effect = SystemExit("mismatch")
    with pytest.raises(SystemExit, match="mismatch"):
        release.check_release(exe, {})
    assert runner.call_count == 1


def test_changed_exe_after_startup_is_rejected(staged):
    exe, runner, _ = staged

    def run(command, **kwargs):
        if command[0] == exe:
            exe.write_bytes(b"changed during startup")

    runner.side_effect = run
    with pytest.raises(SystemExit, match="changed during the startup test"):
        release.check_release(exe, {})
