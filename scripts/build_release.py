"""Build, scan and smoke-test one Windows EXE in a clean, pinned environment."""

import hashlib
import os
import runpy
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
VERSION = runpy.run_path(ROOT / "crane3s" / "__init__.py")["__version__"]
NAME = f"Crane3SControl-{VERSION}"


def windows_version():
    numbers = (*map(int, VERSION.split(".")), 0)
    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, fileType=1, OS=0x40004),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'Zhiyun Crane 3S Control'),
            StringStruct('FileVersion', '{VERSION}'),
            StringStruct('ProductName', 'Zhiyun Crane 3S Control'),
            StringStruct('ProductVersion', '{VERSION}'),
            StringStruct('OriginalFilename', '{NAME}.exe')
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])
    ])"""


def runtime_licenses():
    yield f"Python {sys.version.split()[0]}", Path(sys.base_prefix) / "LICENSE.txt"
    for name in ("bleak", "winrt-runtime", "typing_extensions", "pyinstaller"):
        package = distribution(name)
        for file in package.files:
            if ".dist-info/licenses/" in file.as_posix():
                yield f"{name} {package.version}", file.locate()


def build_environment(stage):
    # PyInstaller resolves DLLs on PATH. An unrelated application (e.g. a JDK)
    # can otherwise supply its own copies of Windows runtime libraries.
    windows = Path(os.environ["SystemRoot"])
    python = Path(sys.base_prefix)
    paths = (python, python / "DLLs", windows / "System32", windows)
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join(map(str, paths))
    env["PYINSTALLER_CONFIG_DIR"] = str(stage / "cache")
    for key in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        env.pop(key, None)
    return env


def verify_libraries(archive, roots):
    """Check the actual bundled DLLs and Python extensions against the build inputs."""
    roots = [root.resolve() for root in roots]
    count = 0
    for name in archive.toc:
        relative = Path(name)
        if relative.suffix.lower() not in {".dll", ".pyd", ".exe"}:
            continue
        if relative.anchor or ".." in relative.parts or relative.suffix.lower() == ".exe":
            raise SystemExit(f"Unexpected executable or library path in package: {name}")
        data = archive.extract(name)
        for root in roots:
            source = (root / relative).resolve()
            if source.is_relative_to(root) and source.is_file() and source.read_bytes() == data:
                break
        else:
            raise SystemExit(f"Bundled library does not match Python or the build wheels: {name}")
        count += 1
    if "python313.dll" not in archive.toc:
        raise SystemExit("Missing the CPython 3.13 runtime in the package.")
    return count


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_package(exe):
    from PyInstaller.archive.readers import CArchiveReader

    python = Path(sys.base_prefix)
    roots = (python, python / "DLLs", Path(sysconfig.get_path("platlib")))
    count = verify_libraries(CArchiveReader(str(exe)), roots)
    print(f"Checked {count} packaged libraries against the build environment.")


def check_release(exe, env):
    scanner = Path(os.environ["ProgramFiles"]) / "Windows Defender/MpCmdRun.exe"
    try:
        digest = sha256(exe)
        subprocess.run([scanner, "-Scan", "-ScanType", "3", "-File", exe], check=True, timeout=300)
        # Defender can return 0 after successful remediation. Check the bytes too.
        if sha256(exe) != digest:
            raise SystemExit("The EXE changed during scanning. Stop and investigate.")
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(
            f"Could not confirm a successful Defender scan. Check Windows Security > "
            f"Protection history.\n{exc}"
        ) from exc

    inspect_package(exe)
    subprocess.run([exe, "--self-test"], cwd=exe.parent, env=env, check=True, timeout=60)
    if sha256(exe) != digest:
        raise SystemExit("The EXE changed during the startup test. Stop and investigate.")
    return digest


def build():
    if sys.version_info[:2] != (3, 13) or sysconfig.get_platform() != "win-amd64":
        raise SystemExit("Build with CPython 3.13 x64 on Windows.")
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Use a fresh build environment as described in docs/DEVELOPMENT.md.")
    work = ROOT / "build"
    work.mkdir(exist_ok=True)
    destination = ROOT / "dist" / f"{NAME}.exe"
    destination.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=work) as folder:
        stage = Path(folder)
        version = stage / "version.txt"
        version.write_text(windows_version(), encoding="utf-8")
        licenses = stage / "Runtime.txt"
        licenses.write_text(
            "\n\n".join(
                f"{title}\n\n{path.read_text('utf-8')}" for title, path in runtime_licenses()
            ),
            encoding="utf-8",
        )
        args = [
            sys.executable,
            "-I",
            "-m",
            "PyInstaller",
            "--onefile",
            "--windowed",
            "--noupx",
            "--disable-windowed-traceback",
            f"--name={NAME}",
            f"--paths={ROOT}",
            f"--specpath={stage}",
            f"--workpath={stage / 'work'}",
            f"--distpath={stage / 'out'}",
            f"--version-file={version}",
            f"--icon={ROOT / 'crane3s/icon.ico'}",
            f"--add-data={ROOT / 'crane3s/style.qss'}:crane3s",
            f"--add-data={ROOT / 'crane3s/icon.ico'}:crane3s",
            f"--add-data={ROOT / 'LICENSE'}:.",
            f"--add-data={ROOT / 'NOTICE.md'}:.",
            f"--add-data={ROOT / 'licenses/GPL-3.0.txt'}:licenses",
            f"--add-data={ROOT / 'licenses/LGPL-3.0.txt'}:licenses",
            f"--add-data={licenses}:licenses",
            str(ROOT / "scripts/desktop.py"),
        ]
        env = build_environment(stage)
        subprocess.run(args, cwd=ROOT, env=env, check=True)
        exe = stage / "out" / destination.name
        digest = check_release(exe, env)
        exe.replace(destination)
    print(f"Verified {destination}\nSHA-256 {digest}")


if __name__ == "__main__":
    build()
