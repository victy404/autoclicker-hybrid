# -*- mode: python ; coding: utf-8 -*-

import sys, os
_py_base = sys.base_prefix
_tcl_dir = os.path.join(_py_base, 'tcl', 'tcl8.6')
_tk_dir = os.path.join(_py_base, 'tcl', 'tk8.6')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('dd_files', 'dd_files'),
        ('dd_hid_files', 'dd_hid_files'),
        ('dd_new', 'dd_new'),
        ('km_files', 'km_files'),
        ('kmclass_files', 'kmclass_files'),
        ('lj_files', 'lj_files'),
        ('nc_files', 'nc_files'),
        ('web', 'web'),
        ('app_icon.ico', '.'),
        (_tcl_dir, '_tcl_data'),
        (_tk_dir, '_tk_data'),
    ],
    hiddenimports=['cv2', 'numpy', 'PIL', 'PIL.ImageGrab', 'cv2.dnn', 'cv2.imgproc', 'cv2.imgcodecs', 'numpy.core._methods', 'numpy.lib.format', 'win32com', 'win32com.client', 'pythoncom', 'pywintypes', 'win32com.client.dynamic'],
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
    name='main',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
    icon=['app_icon.ico'],
)
