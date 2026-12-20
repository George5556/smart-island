# -*- mode: python ; coding: utf-8 -*-
"""Единая сборка DOROGOY ISLAND для PyInstaller."""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = [
    "win32timezone",
    "win32api",
    "win32con",
    "win32gui",
    "win32file",
    "win32process",
    "pythoncom",
    "pywintypes",
    "comtypes",
    "comtypes.client",
    "comtypes.automation",
    "pycaw",
    "pycaw.pycaw",
    "pycaw.callbacks",
    "pycaw.api.endpointvolume",
    "winrt",
    "winrt.runtime",
    "winrt.windows.media.control",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.storage.streams",
    "pypresence",
    "pypresence.presence",
    "pypresence.baseclient",
    "soundcard",
    "soundcard.mediafoundation",
    "numpy",
    "numpy.fft",
    "cffi",
]
hiddenimports += collect_submodules("pycaw")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[("assets/smart_island.ico", ".")]
    + collect_data_files("soundcard"),
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SmartIsland",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/smart_island.ico",
    version="version_info.txt",
)
