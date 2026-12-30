# -*- mode: python ; coding: utf-8 -*-


import os
import subprocess
import sys


def bridge_icon():
    """The program icon is drawn from brand.py at build time; without it the build keeps the default icon."""
    target = os.path.join(SPECPATH, 'build', 'claude-bridge.ico')
    try:
        subprocess.run([sys.executable, os.path.join(SPECPATH, 'scripts', 'make_icon.py'), target], check=True, timeout=180)
        return target
    except Exception:
        return None


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('remote.py', '.'), ('desktop_remote.py', '.'), ('desktop_stream.py', '.'), ('windows_desktop.ps1', '.'), ('themes', 'themes')],
    hiddenimports=[],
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
    [],
    exclude_binaries=True,
    name='ClaudeBridge',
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
    icon=bridge_icon(),
)

collection = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    name='ClaudeBridge',
)
