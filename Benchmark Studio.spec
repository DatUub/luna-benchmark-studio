from pathlib import Path
from tempfile import TemporaryDirectory
import re
import sys

from PIL import Image

sys.path.insert(0, SPECPATH)
from bench_art import desktop_icon
from bench_core import APP_VERSION

windows = sys.platform == "win32"
input_backend = "_win32" if windows else "_xorg"

version_info = None
if windows:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )
    _vm = re.match(r"(\d+)\.(\d+)\.(\d+)", APP_VERSION)
    parts = tuple(int(p) for p in _vm.groups()) + (0,) if _vm else (0, 0, 0, 0)
    version_tuple = (parts + (0, 0, 0, 0))[:4]
    version_str = ".".join(str(p) for p in version_tuple)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=version_tuple,
            prodvers=version_tuple,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,
            fileType=0x1,
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo([
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "LUNA Benchmark Studio"),
                        StringStruct("FileDescription", "LUNA Benchmark Studio"),
                        StringStruct("FileVersion", version_str),
                        StringStruct("InternalName", "Benchmark Studio"),
                        StringStruct("OriginalFilename", "Benchmark Studio.exe"),
                        StringStruct("ProductName", "LUNA Benchmark Studio"),
                        StringStruct("ProductVersion", APP_VERSION),
                    ],
                )
            ]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )

analysis = Analysis(
    ["benchdesk.py"],
    datas=[("scrub.py", "."), ("activity_client.py", "."), ("docs/TELEMETRY-SCHEMA.md", "docs"),
           ("assets/activity-bench-kit.zip", "assets"), ("assets/activity-builds.json", "assets"),
           ("assets/fairbench-kit", "assets/fairbench-kit"),
           ("assets/luna-asset-sheet.png", "assets"),
           ("assets/luna-logo.png", "assets"), ("assets/lunar-orbit.png", "assets"),
           ("assets/crimson-macabre.png", "assets"), ("assets/macabre-brass-corner.png", "assets"),
           ("assets/macabre-controls.png", "assets"), ("assets/macabre-crest.png", "assets")],
    hiddenimports=[
        "psutil", "pynput", f"pynput.keyboard.{input_backend}", f"pynput.mouse.{input_backend}",
        "mss", "mss.tools", "PIL.Image", "PIL.ImageTk", "PIL._tkinter_finder",
        "scrub", "activity_client",
    ],
)
python_archive = PYZ(analysis.pure)
with TemporaryDirectory(prefix="luna-icon-") as temporary:
    icon_path = Path(temporary) / "luna.ico"
    if windows:
        with Image.open(Path(SPECPATH) / "assets" / "luna-asset-sheet.png") as sheet:
            desktop_icon(sheet).save(icon_path, sizes=[(16, 16), (32, 32), (48, 48), (128, 128), (256, 256)])
    exe = EXE(
        python_archive,
        analysis.scripts,
        exclude_binaries=True,
        name="Benchmark Studio" if windows else "luna-benchmark-studio",
        icon=str(icon_path) if windows else None,
        version=version_info,
        uac_admin=False,
        console=False,
        upx=False,
    )
    coll = COLLECT(
        exe,
        analysis.binaries,
        analysis.datas,
        name="Benchmark Studio" if windows else "luna-benchmark-studio",
        strip=False,
        upx=False,
    )
