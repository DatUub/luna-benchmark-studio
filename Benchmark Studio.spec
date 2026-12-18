import re
import sys

sys.path.insert(0, SPECPATH)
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
    datas=[("assets/activity-bench-kit.zip", "assets"), ("assets/activity-builds.json", "assets"),
           ("assets/fairbench-kit", "assets/fairbench-kit")],
    hiddenimports=[
        "psutil", "pynput", f"pynput.keyboard.{input_backend}", f"pynput.mouse.{input_backend}",
        "mss", "mss.tools",
    ],
)
python_archive = PYZ(analysis.pure)
exe = EXE(
    python_archive,
    analysis.scripts,
    exclude_binaries=True,
    name="Benchmark Studio" if windows else "luna-benchmark-studio",
    icon=None,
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
