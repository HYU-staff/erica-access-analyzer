"""데스크톱 창(pywebview)과 화면(JS) 사이의 다리: Windows 파일 열기/저장 대화상자, 폴더 열기.

- 원본 CSV·공간정보는 사용자가 대화상자로 고른 경로를 그 자리에서 읽기만 한다(복사·이동·수정 없음).
- 엑셀은 사용자가 '다른 이름으로 저장'에서 고른 위치에만 쓴다(같은 이름이 있으면 Windows 가 덮어쓸지 묻는다).
- 로그에는 파일 크기·건수만 남기고 파일 이름·경로·내용은 남기지 않는다.
"""
import logging
import os
import subprocess
from pathlib import Path

import analyzer_core as core
import server

log = logging.getLogger('erica.bridge')


def _documents():
    p = Path(os.environ.get('USERPROFILE', str(Path.home()))) / 'Documents'
    return str(p if p.is_dir() else Path.home())


def _first(res):
    if not res:
        return None
    return res if isinstance(res, str) else (res[0] if len(res) else None)


class Bridge:
    """window.pywebview.api 로 노출된다. 밑줄로 시작하는 속성은 화면에 노출되지 않는다."""

    def __init__(self):
        self._window = None
        self._last = {'source': None, 'master': None}
        self._open_dir = ''
        self._save_dir = ''

    def _webview(self):
        import webview
        return webview

    def _pick(self, kind):
        wv = self._webview()
        types = ('출입보안 CSV (*.csv)',) if kind == 'source' else ('공간정보 (*.xlsx;*.csv)', 'Excel (*.xlsx)', 'CSV (*.csv)')
        path = _first(self._window.create_file_dialog(wv.FileDialog.OPEN, directory=self._open_dir or _documents(), allow_multiple=False, file_types=types))
        if not path:
            return {'cancelled': True}
        self._open_dir = str(Path(path).parent)
        try:
            r = server.register_local(kind, path)
        except core.AnalysisError as e:
            return {'ok': False, 'error': str(e)}
        except PermissionError:
            return {'ok': False, 'error': '파일을 열 수 없습니다. 다른 프로그램(엑셀 등)에서 열려 있으면 닫고 다시 선택하세요.'}
        self._last[kind] = path
        log.info('%s 선택: %d bytes', kind, r['size'])
        return r

    def pick_source(self):
        return self._pick('source')

    def pick_master(self):
        return self._pick('master')

    def reselect(self, kind):
        """다시 분석할 때: 마지막으로 고른 같은 파일을 다시 등록한다(사용자가 새로 고르지 않은 경로는 쓰지 않음)."""
        path = self._last.get(kind)
        if not path:
            return {'ok': False, 'error': '파일을 다시 선택하세요.'}
        try:
            return server.register_local(kind, path)
        except core.AnalysisError as e:
            return {'ok': False, 'error': str(e) + ' (파일을 옮기거나 지웠다면 다시 선택하세요)'}

    def forget(self, kind):
        self._last[kind] = None
        for k, up in list(server.STATE['uploads'].items()):
            if up['kind'] == kind:
                server.STATE['uploads'].pop(k, None)
        return {'ok': True}

    def save_excel(self, run_id, scope, filters):
        run = server.STATE['runs'].get(str(run_id))
        if not run:
            return {'ok': False, 'error': '분석 결과를 찾을 수 없습니다. 다시 분석하세요.'}
        scope = 'filtered' if scope == 'filtered' else 'all'
        wv = self._webview()
        name = server.export_name(run, scope)
        path = _first(self._window.create_file_dialog(wv.FileDialog.SAVE, directory=self._save_dir or _documents(), save_filename=name, file_types=('Excel 통합 문서 (*.xlsx)',)))
        if not path:
            return {'ok': False, 'cancelled': True}
        p = Path(path)
        if p.suffix.lower() != '.xlsx':
            p = p.with_name(p.name + '.xlsx')
        try:
            _, rows, total = server.make_export(run, scope, server.norm_filters(filters or {}), p)
        except PermissionError:
            return {'ok': False, 'error': '그 위치에 저장할 수 없습니다. 같은 파일이 엑셀에서 열려 있거나 쓰기 권한이 없는 폴더입니다. 다른 위치를 고르세요.'}
        except OSError as e:
            if getattr(e, 'errno', None) == 28:
                return {'ok': False, 'error': '디스크 공간이 부족해 저장하지 못했습니다.'}
            return {'ok': False, 'error': '저장하지 못했습니다(' + str(e.strerror or e) + '). 다른 위치를 고르세요.'}
        self._save_dir = str(p.parent)
        log.info('엑셀 저장: %s, %d행', scope, rows)
        return {'ok': True, 'path': str(p), 'rows': rows, 'total': total}

    def open_folder(self, path):
        p = Path(str(path))
        if not p.exists():
            return {'ok': False, 'error': '파일을 찾을 수 없습니다.'}
        subprocess.Popen(['explorer', '/select,', str(p)])  # 탐색기는 GUI 프로그램이라 콘솔 창이 뜨지 않는다
        return {'ok': True}
