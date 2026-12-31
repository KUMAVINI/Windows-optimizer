# -*- mode: python ; coding: utf-8 -*-
import re


a = Analysis(
    ['WinCheck.py'],
    pathex=[],
    binaries=[('wincheck_scan.exe', '.')],
    datas=[('art', 'art')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6.QtNetwork', 'ssl', '_ssl', '_hashlib'],
    noarchive=False,
    optimize=0,
)
# The program is unpacked at every start, so what it never uses is left out: 3D without a graphics driver, network,
# picture formats other than its own, and the texts of Qt in other languages.
unused = re.compile(r'opengl32sw|Qt6Network|libcrypto|libssl|plugins.(tls|networkinformation|generic)'
                    r'|plugins.platforms.(?!qwindows)|plugins.imageformats.(?!qsvg|qico)|translations.(?!qtbase_ko)')
a.binaries = [file for file in a.binaries if not unused.search(file[0])]
a.datas = [file for file in a.datas if not unused.search(file[0])]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='WinCheck',
    icon='WinCheck.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
