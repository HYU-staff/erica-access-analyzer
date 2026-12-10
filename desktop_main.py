"""ERICA 공간별 출입현황 분석기 — Windows 데스크톱 진입점(ERICA_공간출입현황.exe).

- 콘솔·외부 브라우저 없이 전용 창(pywebview + Microsoft Edge WebView2)에 기존 화면을 띄운다.
- 분석 서버는 같은 프로세스의 백그라운드 스레드에서 127.0.0.1 의 운영체제 할당 빈 포트로 연다(포트 충돌·중복 실행 안전).
- 정제 엔진(v4.2 AUTO, 수정 없음)은 이 EXE 를 다시 띄운 자식 프로세스에서 실행된다(multiprocessing).
- 창을 닫으면 진행 중 분석 취소 → 자식 프로세스 종료 → 서버 종료 → 임시 폴더 삭제 후 프로세스가 끝난다.
- 쓰기 위치: %LOCALAPPDATA%\\ERICA_Access_Analyzer\\(work|logs|webview). 설치 폴더에는 쓰지 않는다.
"""
import ctypes
import datetime as dt
import logging
import multiprocessing
import os
import secrets
import shutil
import socket
import sys
import time
from pathlib import Path

APP_TITLE = 'ERICA 공간별 출입현황 분석기'
APP_ID = 'ERICA_Access_Analyzer'
LOG_KEEP_DAYS = 30
WEBVIEW2_GUID = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
WEBVIEW2_URL = 'https://developer.microsoft.com/ko-kr/microsoft-edge/webview2/'


def app_data():
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    return Path(base) / APP_ID


def resource(*parts):
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    return base.joinpath(*parts)


def setup_logging():
    """최소 진단 로그. 사용자명·카드·사원번호·개별 출입내역·파일 경로는 남기지 않는다. 30일 지난 로그는 시작할 때 지운다."""
    logs = app_data() / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    for f in logs.glob('analyzer_*.log'):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass
    logging.basicConfig(filename=str(logs / f'analyzer_{dt.date.today():%Y%m%d}.log'), level=logging.INFO, encoding='utf-8',
                        format='%(asctime)s %(levelname)s [%(process)d] %(message)s')
    # --windowed EXE 에서는 stdout/stderr 가 None 이다. 다른 라이브러리의 print 가 실패하지 않도록 버린다.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')
    return logs


def message_box(text, title=APP_TITLE, error=True):
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 if error else 0x40)
    except Exception:
        pass


def webview2_version():
    """설치된 WebView2 Runtime 버전(없으면 ''). Microsoft 문서의 레지스트리 위치를 확인한다."""
    if os.environ.get('ERICA_TEST_NO_WEBVIEW2') == '1':  # 미설치 안내 화면 시험용
        return ''
    import winreg
    keys = [(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_GUID),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_GUID),
            (winreg.HKEY_CURRENT_USER, r'Software\Microsoft\EdgeUpdate\Clients\\' + WEBVIEW2_GUID)]
    for hive, key in keys:
        try:
            with winreg.OpenKey(hive, key) as k:
                v = winreg.QueryValueEx(k, 'pv')[0]
                if v and v != '0.0.0.0':
                    return v
        except OSError:
            continue
    return ''


def pid_alive(pid):
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    except Exception:
        return False


def cleanup_stale_work(root):
    """비정상 종료로 남은 이전 실행의 작업·화면 데이터 폴더(실행 중인 다른 창의 폴더는 제외)를 지운다."""
    if not root.exists():
        return
    for d in root.iterdir():
        pid = d.name.split('_', 1)[0]
        if d.is_dir() and pid.isdigit() and int(pid) != os.getpid() and not pid_alive(pid):
            shutil.rmtree(d, ignore_errors=True)
            logging.info('이전 실행의 폴더 정리(%s): pid %s', root.name, pid)


def wait_port(port, timeout=10):
    t = time.time()
    while time.time() - t < timeout:
        try:
            with socket.create_connection(('127.0.0.1', port), 0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main():
    logs = setup_logging()
    logging.info('시작 v1.1 frozen=%s', getattr(sys, 'frozen', False))
    wv2 = webview2_version()
    if not wv2:
        logging.warning('WebView2 Runtime 없음')
        message_box('이 프로그램을 실행하려면 Microsoft Edge WebView2 Runtime이 필요합니다.\n\n'
                    'Windows 10/11 대부분에는 이미 설치되어 있지만, 이 PC에서는 찾지 못했습니다.\n'
                    'Microsoft 공식 페이지에서 "Evergreen Bootstrapper"를 내려받아 설치한 뒤 다시 실행하세요.\n\n'
                    + WEBVIEW2_URL + '\n\n학교 PC라면 정보통신처(IT 담당)에 설치를 요청하세요. 이 프로그램은 스스로 설치하지 않습니다.')
        return 3
    logging.info('WebView2 %s', wv2)

    import analyzer_core as core
    import server
    from desktop_bridge import Bridge

    work_root = app_data() / 'work'
    cleanup_stale_work(work_root)
    work = work_root / f'{os.getpid()}_{secrets.token_hex(4)}'
    # 화면 엔진(WebView2) 데이터도 실행마다 따로 둔다: 창을 여러 개 띄워도 서로 간섭하지 않는다.
    webview_root = app_data() / 'webview'
    cleanup_stale_work(webview_root)
    webview_dir = webview_root / f'{os.getpid()}_{secrets.token_hex(4)}'
    problems = core.check_engine()
    if problems:
        logging.error('엔진 무결성 실패: %s', problems)
    try:
        server.start_server(port=0, results=None, work=work, mode='desktop', logger=lambda line: logging.info(line))
    except OSError as e:
        logging.exception('서버 시작 실패')
        message_box('내부 분석 서버를 시작하지 못했습니다(' + str(e) + ').\n보안 프로그램이 이 PC 안의 연결(127.0.0.1)을 막는지 확인하고 다시 실행하세요.')
        return 4
    port = server.CONFIG['port']
    if not wait_port(port):
        message_box('내부 분석 서버가 응답하지 않습니다. 프로그램을 닫고 다시 실행하세요.')
        server.stop_server()
        return 4
    logging.info('서버 127.0.0.1:%d', port)

    import webview
    dbg = os.environ.get('ERICA_E2E_DEBUG_PORT')  # 개발자 자동 시험 전용(평소에는 꺼져 있음)
    if dbg and dbg.isdigit():
        webview.settings['REMOTE_DEBUGGING_PORT'] = int(dbg)
        logging.warning('자동 시험용 원격 디버깅 포트 사용')
    bridge = Bridge()
    # 개발자 자동 시험 전용(원격 디버깅을 켠 경우에만): 사용자의 작업 화면을 가리지 않게 창을 숨기거나 화면 밖에 둔다.
    hidden = os.environ.get('ERICA_E2E_HIDDEN') == '1' and bool(dbg)
    offscreen = os.environ.get('ERICA_E2E_OFFSCREEN') == '1' and bool(dbg)
    pos = {'x': -4000, 'y': 40, 'focus': False} if offscreen else {}
    window = webview.create_window(APP_TITLE, url=f'http://127.0.0.1:{port}/', js_api=bridge, width=1280, height=800, min_size=(1024, 650),
                                   background_color='#FFFFFF', text_select=True, hidden=hidden, **pos)
    bridge._window = window

    def on_closing():
        logging.info('창 닫기 요청')
        server.cancel_running(wait=10)  # 진행 중 분석 취소(자식 프로세스 종료·임시 파일 삭제)
    window.events.closing += on_closing

    icon = resource('app.ico')
    code = 0
    try:
        webview.start(gui='edgechromium', private_mode=True, storage_path=str(webview_dir), icon=str(icon) if icon.exists() else None)
    except Exception:
        logging.exception('창 표시 실패')
        message_box('프로그램 창을 열지 못했습니다. Microsoft Edge WebView2 Runtime이 정상인지 확인하세요.\n' + WEBVIEW2_URL + '\n\n자세한 내용: ' + str(logs))
        code = 5
    finally:
        server.stop_server(cleanup=True)
        shutil.rmtree(work, ignore_errors=True)
        for _ in range(10):  # WebView2 프로세스가 끝나 파일 잠금이 풀릴 때까지 잠깐 기다린다(남으면 다음 실행 때 정리)
            shutil.rmtree(webview_dir, ignore_errors=True)
            if not webview_dir.exists():
                break
            time.sleep(0.3)
        logging.info('종료(서버 닫음, 작업 폴더 삭제)')
        logging.shutdown()
    return code


if __name__ == '__main__':
    multiprocessing.freeze_support()  # EXE 가 엔진 자식 프로세스로 다시 실행될 때 여기서 분기한다
    sys.exit(main())
