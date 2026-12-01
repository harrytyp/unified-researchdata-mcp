# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('tga_dark.css', '.'), ('tga.png', '.'),
         # The .tseq/.tprc builders are loaded by PATH, not imported at the top of
         # a module: PyInstaller only follows imports, so they were absent from
         # the packaged app and the batch download answered "tseq_builder.py not
         # found next to the app". Ship them as data so they sit beside the exe.
         # The sources live in nomad/plugins - a bare ('tseq_builder.py', '.') only
         # worked from a working directory that happened to contain a copy, which
         # is why the build failed with "Unable to find ... tga_v2/tseq_builder.py".
         ('../../nomad/plugins/tseq_builder.py', '.'),
         ('../../nomad/plugins/tprc_builder.py', '.')]
binaries = []
hiddenimports = []
tmp_ret = collect_all('uvicorn')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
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
    name='TGA_Operator',
    icon='tga.ico',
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
)
