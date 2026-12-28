# Attribution and third-party software

## Project source

Derived from [boopdotpng/crane3s-reversed](https://github.com/boopdotpng/crane3s-reversed) by **Anuraag Warudkar**. The original MIT [LICENSE](LICENSE) is preserved verbatim, including `Copyright (c) 2025 Anuraag Warudkar`.

Modifications copyright (c) 2026 Ryan Carpenter. These changes are also provided under the [MIT License](LICENSE). Include the copyright and permission notices with copies or substantial portions of the software.

The comparison used upstream [revision d445ed5](https://github.com/boopdotpng/crane3s-reversed/tree/d445ed5a5a09920f0984ab3af837323a241d3d95) and the author's [protocol notes](https://anuraagw.me/blog/crane3s). The original extraction revision is unknown. The upstream framing, checksum, characteristic UUIDs, joystick scaling and neutral roll behavior informed this implementation. The automatic demonstration and captures are excluded.

This independent project has no affiliation with Zhiyun or the upstream author.

## Windows release

The **Licenses** button displays this notice, the application license, the GNU license texts and the runtime notices included in the EXE. The application loads shared libraries from a temporary directory at launch.

| Component | License or notices |
| --- | --- |
| [CPython](https://docs.python.org/3/license.html) and its runtime libraries | Python Software Foundation license and included third-party notices |
| [Bleak](https://github.com/hbldh/bleak) and [PyWinRT](https://github.com/pywinrt/pywinrt) runtime and projections | MIT |
| typing_extensions | PSF-2.0 |
| [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html), Shiboken6 and Qt | LGPL v3. Individual [Qt components](https://doc.qt.io/qt-6/licenses-used-in-qt.html) also carry third-party notices. |
| [PyInstaller](https://pyinstaller.org/en/stable/license.html) bootloader and runtime hooks | GPL v2 or later with bootloader exception, Apache 2.0 for runtime hooks |
| Microsoft runtime libraries | Microsoft redistributable components |

Qt, PySide6 and Shiboken6 are copyright The Qt Company Ltd. and other contributors. The release uses unmodified version 6.12.1 under the [GNU Lesser General Public License v3](licenses/LGPL-3.0.txt), incorporating the [GNU General Public License v3](licenses/GPL-3.0.txt).

Source for the shared libraries is available from the [Qt 6.12.1 source archives](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/) (qtbase, qtsvg, qtimageformats and qttranslations) and [Qt for Python 6.12.1 source archives](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) (PySide6 and Shiboken6). You may modify and replace these libraries and reverse engineer the application to debug those modifications. Use the application source at the matching release tag and the [rebuild instructions](docs/DEVELOPMENT.md#build-the-one-file-exe) to make a new EXE.

The [runtime](requirements.txt), [build](requirements-build.txt) and [test](requirements-test.txt) files identify the pinned wheels. Review [Qt's redistribution guidance](https://www.qt.io/development/open-source-lgpl-obligations) and the notices for the exact components you ship when redistributing a build.
