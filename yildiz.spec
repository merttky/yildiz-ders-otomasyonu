# PyInstaller build: pyinstaller yildiz.spec
# Windows gets a single .exe, macOS a normal .app bundle.
import re
import sys

sys.path.insert(0, SPECPATH)
from config import APP_NAME, APP_VERSION

FILE_NAME = "YILDIZ-Ders-Otomasyonu"
MAC = sys.platform == "darwin"

analysis = Analysis(
    ["main.py"],
    pathex=[SPECPATH],
    datas=[("assets/icon.png", "assets"), ("assets/icon.ico", "assets")],
    hiddenimports=["keyring.backends.macOS", "keyring.backends.Windows",
                   "pystray._darwin" if MAC else "pystray._win32"],
    excludes=["numpy", "pytest"],
)
archive = PYZ(analysis.pure)
options = dict(name=FILE_NAME, console=False, upx=False)

if MAC:
    exe = EXE(archive, analysis.scripts, exclude_binaries=True, **options)
    files = COLLECT(exe, analysis.binaries, analysis.datas, name=FILE_NAME, upx=False)
    app = BUNDLE(
        files,
        name=f"{APP_NAME}.app",
        icon="assets/icon.png",
        bundle_identifier="io.github.merttky.yildiz-ders-otomasyonu",
        version=re.search(r"\d+(\.\d+)+", APP_VERSION).group(),
        info_plist={
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            # Background throttling would delay the lesson checks.
            "LSAppNapIsDisabled": True,
        },
    )
else:
    exe = EXE(archive, analysis.scripts, analysis.binaries, analysis.datas, icon="assets/icon.ico", **options)
