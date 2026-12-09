# -*- mode: python ; coding: utf-8 -*-
block_cipher = None

a = Analysis(
    ['testmp3.py'],
    pathex=[],
    binaries=[],
    datas=[
        # 用户配置/历史含个人数据，不打包；程序运行时从 exe 同目录读取
        # （上传目录已附带干净的 config.json / search_history.json / download_metadata.db）
        ('music_player.ico', '.'),
    ],
    hiddenimports=[
        'pygame',
        'pygame.mixer',
        'mutagen',
        'mutagen.mp3',
        'mutagen.wave',
        'requests',
        'requests.adapters',
        'PIL',
        'keyboard',
        'tkinter',
        'tkinter.ttk',
        'tkinter.messagebox',
        'tkinter.filedialog',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'numpy',
        'pandas',
        'scipy',
        'unittest',
        'pydoc',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='音乐播放器',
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
    icon='music_player.ico',
)