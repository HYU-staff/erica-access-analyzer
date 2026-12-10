"""빌드 결과 검증 + 사용방법 복사 + 배포 ZIP 생성(개발자 전용). BUILD_EXE.cmd 가 호출한다.
원본 CSV·결과 파일은 절대 포함하지 않는다(폴더 안에 .csv/.xlsx 가 있으면 중단)."""
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

PROJ = Path(__file__).resolve().parents[1]
REL = PROJ / 'release'
APP = REL / 'ERICA_공간출입현황_분석기'
EXE = APP / 'ERICA_공간출입현황.exe'


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


def main():
    sys.path.insert(0, str(PROJ))
    import analyzer_core as core
    problems = []
    if not EXE.is_file():
        problems.append('EXE 없음: ' + str(EXE))
    internal = APP / '_internal'
    for rel in ['web/index.html', 'web/app.js', 'web/style.css', 'engine/clean_access.py', 'engine/config.json', 'engine/settings.json', 'app.ico']:
        if not (internal / rel).is_file():
            problems.append('누락: _internal/' + rel)
    for name, h in core.ENGINE_SHA256.items():
        p = internal / 'engine' / name
        if p.is_file() and sha(p) != h:
            problems.append('엔진 해시 불일치: ' + name)
    # 순수 파이썬 모듈은 PYZ 압축 안에 들어가므로 PyInstaller 의 목록(toc)으로 확인한다.
    toc = PROJ / 'build' / 'work' / 'ERICA_Access_Analyzer' / 'PYZ-00.toc'
    text = toc.read_text(encoding='utf-8', errors='replace') if toc.exists() else ''
    for mod in ('openpyxl.workbook.workbook', 'webview.platforms.edgechromium', 'analyzer_core', 'server', 'desktop_bridge', 'multiprocessing.spawn'):
        if "'" + mod + "'" not in text:
            problems.append('모듈 미포함: ' + mod)
    if not list(internal.rglob('*WebView2*.dll')):
        problems.append('WebView2 연동 DLL 미포함')
    bad = [p for p in APP.rglob('*') if p.suffix.lower() in ('.csv', '.xlsx') and 'openpyxl' not in str(p)]
    if bad:
        problems.append('배포 폴더에 자료 파일이 있음: ' + ', '.join(str(b) for b in bad[:5]))
    if problems:
        print('RELEASE CHECK FAILED')
        for p in problems:
            print(' -', p)
        return 1
    shutil.copyfile(PROJ / 'build' / '사용방법.txt', APP / '사용방법.txt')
    zpath = REL / 'ERICA_공간출입현황_분석기_v1.1.zip'
    if zpath.exists():
        zpath.unlink()
    with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(APP.rglob('*')):
            if p.is_file():
                z.write(p, p.relative_to(REL))
    size = sum(p.stat().st_size for p in APP.rglob('*') if p.is_file())
    print('RELEASE OK')
    print(' folder :', APP, '(%.1f MB)' % (size / 1048576))
    print(' exe    :', EXE, 'sha256', sha(EXE)[:16])
    print(' zip    :', zpath, '(%.1f MB)' % (zpath.stat().st_size / 1048576))
    return 0


if __name__ == '__main__':
    sys.exit(main())
