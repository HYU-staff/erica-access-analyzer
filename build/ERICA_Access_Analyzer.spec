# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 빌드 명세 — onedir + windowed(콘솔 없음). BUILD_EXE.cmd 에서 호출한다.
# 읽기 전용 자원(web/, engine/, app.ico)은 _internal 안에 들어가며, 실행 중 쓰기는 %LOCALAPPDATA% 에만 한다.
import os

PROJ = os.path.abspath(os.path.join(SPECPATH, '..'))

a = Analysis(
    [os.path.join(PROJ, 'desktop_main.py')],
    pathex=[PROJ],
    binaries=[],
    datas=[
        (os.path.join(PROJ, 'web'), 'web'),
        (os.path.join(PROJ, 'engine', 'clean_access.py'), 'engine'),   # v4.2 AUTO 원본 그대로(해시 확인 대상)
        (os.path.join(PROJ, 'engine', 'config.json'), 'engine'),
        (os.path.join(PROJ, 'engine', 'settings.json'), 'engine'),
        (os.path.join(SPECPATH, 'app.ico'), '.'),
    ],
    hiddenimports=['analyzer_core', 'server', 'desktop_bridge', 'webview.platforms.edgechromium', 'webview.platforms.winforms', 'clr_loader', 'pythonnet', 'openpyxl'],
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter', 'unittest.mock', 'pydoc_data', 'test', 'lib2to3'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ERICA_공간출입현황',
    debug=False,
    strip=False,
    upx=False,
    console=False,          # 콘솔(검은 창) 없음
    icon=os.path.join(SPECPATH, 'app.ico'),
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='ERICA_공간출입현황_분석기')
