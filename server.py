"""ERICA 공간별 주간 출입현황 — 로컬 전용 HTTP 서버(브라우저 모드와 데스크톱 EXE 가 함께 쓴다).

- 127.0.0.1 에만 바인딩한다(0.0.0.0 금지). 외부 접속·외부 전송·CDN 없음(표준 라이브러리 + openpyxl).
- 모든 /api/ 요청은 실행마다 새로 만든 세션 토큰과 Host 를 확인하고, POST 는 사용자 정의 헤더까지 요구한다(교차 출처 방어).
- 브라우저 모드: 파일을 작업 폴더로 업로드해 분석하고 끝나면(성공·실패·취소 모두) 지운다. 결과 폴더에 집계·XLSX 저장.
- 데스크톱 모드: 사용자가 Windows 대화상자로 고른 원본을 그 자리에서 읽기만 한다(사본 없음). XLSX 는 사용자가 고른 위치에만 저장.
실행(브라우저 모드): RUN_ANALYZER.cmd 또는 .venv\\Scripts\\python.exe server.py   데스크톱: ERICA_공간출입현황.exe
"""
import argparse
import datetime as dt
import json
import multiprocessing
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import analyzer_core as core

ROOT = core.ROOT
WEB = ROOT / 'web'
STATIC = {'index.html': 'text/html; charset=utf-8', 'style.css': 'text/css; charset=utf-8', 'app.js': 'text/javascript; charset=utf-8'}
PAGE_SIZE = 100
STAGES = ['파일 확인', '출입기록 정제', '호실별 집계', '엑셀 생성', '완료']
WEEKLY_LABEL = {'all': '전체', 'zero': '주 0회', 'lt1': '주 1회 미만', 'lt2': '주 2회 미만', 'lt5': '주 5회 미만'}

STATE = {'uploads': {}, 'job': None, 'runs': {}, 'lock': threading.Lock()}
# work: 작업 폴더(개인정보가 든 임시 파일이 잠깐 생길 수 있는 곳), results: 자동 저장 폴더(None 이면 자동 저장 안 함)
CONFIG = {'port': 8788, 'results': ROOT / '결과', 'token': secrets.token_urlsafe(24), 'mode': 'browser', 'logger': None}
WORK = ROOT / '_work'
SERVER = {'httpd': None, 'stop': threading.Event()}


def work_dir():
    return Path(WORK)


def log(*a):
    """최소한의 진단 로그. 사용자명·카드·사원번호·개별 출입내역은 절대 넣지 않는다(호출부에서 건수만 넘긴다)."""
    line = dt.datetime.now().strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    if CONFIG.get('logger'):
        CONFIG['logger'](line)
    elif sys.stdout is not None:
        try:
            print(line, flush=True)
        except Exception:
            pass


def cleanup_dir(p):
    try:
        shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def discard_upload(up):
    """업로드 사본만 지운다. 데스크톱에서 사용자가 고른 원본(owned=False)은 절대 지우지 않는다."""
    if up and up.get('owned', True):
        cleanup_dir(Path(up['path']).parent)


# ---------------------------------------------------------------- 분석 작업

def run_job(job, source, master, period):
    workdir = work_dir() / ('job_' + job['id'])
    workdir.mkdir(parents=True, exist_ok=True)
    final = {'state': 'error'}  # 임시 파일 정리가 끝난 뒤에야 완료·오류 상태를 알린다
    scan = {'result': None, 'error': None}
    scan_thread = None
    start, end, weeks = period['start'], period['end'], period['weeks']
    try:
        job['stage'] = 0
        enc, _ = core.check_source(source['path'])
        free = shutil.disk_usage(workdir).free
        if free < source['size'] * 0.1 + 100 * 1024 * 1024:
            raise core.AnalysisError('디스크 공간이 부족합니다(남은 공간 %.1fGB). 공간을 확보한 뒤 다시 분석하세요.' % (free / 1e9))
        master_parsed = None
        if master:
            master_parsed = core.master_rooms(core.load_master(master['path']))
        job['stage'] = 1

        # 원본의 실제 기록 날짜 범위(수집 범위)를 엔진과 동시에 확인한다(같은 날짜 파서, 결과는 날짜·건수만).
        def do_scan():
            try:
                scan['result'] = core.scan_dates(source['path'], enc, job['cancel'], lambda n: job.__setitem__('scanned_rows', n))
            except core.Cancelled:
                pass
            except Exception as e:
                scan['error'] = e
        scan_thread = threading.Thread(target=do_scan, daemon=True)
        scan_thread.start()

        def progress(n):
            job['processed_rows'] = n
        summary, rooms, buildings = core.run_engine(source['path'], workdir, start, end, weeks, progress, job['cancel'])
        job['processed_rows'] = summary.get('처리건수', {}).get('원본전체', job.get('processed_rows', 0))
        scan_thread.join()
        if job['cancel'].is_set():
            raise core.Cancelled()
        if scan['error']:
            raise core.AnalysisError('원본의 날짜 범위를 확인하지 못했습니다: ' + str(scan['error']))
        dates = scan['result']
        cov = core.coverage(period, dates)
        job['stage'] = 2
        rows, master_info = core.build_dataset(rooms, weeks, master_parsed, covered=cov['covered'])
        run_id = dt.datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + secrets.token_hex(3)
        c = summary.get('처리건수', {})
        rec = core.reconcile(summary, rows, buildings)
        # 엔진과 별개로 센 원본 행 수·날짜 해석 실패 건수가 엔진 결과와 같은지 대조
        rec['date_scan_rows_ok'] = dates['rows'] == c.get('원본전체', 0)
        rec['date_scan_unparsed_ok'] = dates['unparsed'] == c.get('일시확인필요', 0)
        run = {
            'run_id': run_id, 'source_name': source['name'], 'source_size': source['size'], 'master_name': master['name'] if master else '',
            'start': start.isoformat(), 'end': end.isoformat(), 'weeks': weeks,
            'period': {'start': start.isoformat(), 'end': end.isoformat(), 'days': period['days'], 'weeks': weeks, 'mode': period['mode'], 'label': period['label']},
            'dates': dates, 'coverage': cov, 'summary': summary, 'rows': rows,
            'master_info': master_info, 'has_master': master_parsed is not None, 'reconcile': rec, 'engine_buildings': buildings,
            'finished_at': dt.datetime.now().isoformat(timespec='seconds'), 'outdir': '', 'full_xlsx': core.xlsx_name(period),
        }
        job['stage'] = 3
        if CONFIG['results']:
            # 브라우저 모드: 결과 폴더에 전체 XLSX 와 개인정보 없는 집계 JSON 을 남긴다(실행마다 새 폴더, 덮어쓰기 없음).
            outdir = Path(CONFIG['results']) / run_id
            outdir.mkdir(parents=True, exist_ok=True)
            run['outdir'] = str(outdir)
            try:
                core.export_xlsx(outdir / run['full_xlsx'], rows, core.verification_meta(run, '전체', '', rows), run['has_master'], '전체')
            except OSError as e:
                raise core.AnalysisError('엑셀 파일을 저장하지 못했습니다(' + str(e.strerror or e) + '). 결과 폴더 권한과 디스크 공간을 확인하세요.')
            keep = ('run_id', 'source_name', 'source_size', 'master_name', 'start', 'end', 'weeks', 'period', 'dates', 'coverage', 'summary', 'master_info', 'reconcile', 'finished_at', 'rows')
            (outdir / '집계결과.json').write_text(json.dumps({k: run[k] for k in keep}, ensure_ascii=False), encoding='utf-8')
        STATE['runs'][run_id] = run
        job['run_id'] = run_id
        job['stage'] = 4
        final['state'] = 'done'
        log('분석 완료', run_id, start, '~', end, period['mode'], round(weeks, 4), '주', '원본', c.get('원본전체'), '인정', c.get('호실집계인정'), '호실', len(rows))
    except core.Cancelled:
        final['state'] = 'cancelled'
        job['error'] = '분석을 취소했습니다. 결과는 만들지 않았고 임시 파일은 지웠습니다.'
    except core.AnalysisError as e:
        job['error'] = str(e)
    except MemoryError:
        job['error'] = '메모리가 부족합니다. 다른 프로그램을 닫고 다시 시도하세요.'
    except Exception as e:  # 원인 불명 오류도 성공으로 표시하지 않는다
        job['error'] = '예상하지 못한 오류로 분석을 끝내지 못했습니다(' + type(e).__name__ + '). 입력 파일을 확인하고 다시 시도하세요.'
        log('오류', type(e).__name__)
    finally:
        job['cancel'].set() if final['state'] != 'done' else None  # 날짜 확인 스레드도 멈춘다
        if scan_thread is not None:
            scan_thread.join(10)
        # 업로드 사본과 엔진 중간 파일(01_정제기록 포함)은 결과와 관계없이 지운다.
        cleanup_dir(workdir)
        for up in (source, master):
            if up:
                discard_upload(up)
                STATE['uploads'].pop(up['id'], None)
        job['ended'] = time.time()
        job['state'] = final['state']
        if final['state'] != 'done':
            log('분석 종료', final['state'])


def make_export(run, scope, f, dest):
    """화면과 같은 필터 함수(apply_filters)로 XLSX 를 만든다. dest 에 원자적으로 저장."""
    if scope == 'filtered':
        rows, _ = core.apply_filters(run['rows'], run['has_master'], **f)
        desc = '건물: ' + (', '.join(f['buildings']) or '전체') + ' / 주간 평균: ' + WEEKLY_LABEL.get(f['weekly'], f['weekly']) + \
               (' / 호실 검색: ' + f['q'] if f['q'] else '') + ' / 정렬: ' + f['sort'] + ' ' + f['direction']
        label = '필터 결과'
    else:
        rows, desc, label = run['rows'], '', '전체'
    core.export_xlsx(dest, rows, core.verification_meta(run, label, desc, rows), run['has_master'], label)
    return dest, len(rows), sum(r['total'] for r in rows)


def export_name(run, scope):
    p = run['period']
    period = {'start': dt.date.fromisoformat(p['start']), 'end': dt.date.fromisoformat(p['end']), 'weeks': p['weeks'], 'mode': p['mode']}
    return core.xlsx_name(period, filtered=(scope == 'filtered'), stamp=dt.datetime.now().strftime('%H%M%S') if scope == 'filtered' else '')


def norm_filters(d):
    b = [x for x in (d.get('b') or d.get('buildings') or []) if x]
    one = lambda k, dflt: (d.get(k) if not isinstance(d.get(k), list) else (d.get(k) or [dflt])[0]) or dflt
    return {'buildings': b, 'weekly': one('weekly', 'all'), 'q': str(one('q', '')).strip(), 'sort': one('sort', 'building'), 'direction': one('dir', one('direction', 'asc'))}


def register_local(kind, path):
    """데스크톱: 사용자가 Windows 대화상자로 고른 파일을 복사 없이 등록한다(owned=False → 절대 삭제하지 않음).
    HTTP 로는 호출할 수 없다(임의 경로 읽기 방지)."""
    p = Path(path)
    if not p.is_file():
        raise core.AnalysisError('파일을 찾을 수 없습니다.')
    ext = p.suffix.lower()
    if kind == 'source':
        if ext != '.csv':
            raise core.AnalysisError('보안 출입기록은 CSV 파일만 사용할 수 있습니다.')
        enc, _ = core.check_source(p)
        info = {'encoding': enc}
    elif kind == 'master':
        if ext not in ('.xlsx', '.csv'):
            raise core.AnalysisError('공간정보는 XLSX 또는 CSV 파일만 사용할 수 있습니다.')
        mrows = core.load_master(p)
        mr, _ = core.master_rooms(mrows)
        info = {'rows': len(mrows), 'rooms': len(mr), 'buildings': len({k.split('|')[0] for k, _, _ in mr})}
    else:
        raise core.AnalysisError('알 수 없는 파일 종류입니다.')
    if STATE['job'] and STATE['job']['state'] == 'running':
        raise core.AnalysisError('분석이 진행 중입니다. 끝나거나 취소한 뒤 다시 선택하세요.')
    for k, up in list(STATE['uploads'].items()):
        if up['kind'] == kind:
            discard_upload(up)
            STATE['uploads'].pop(k, None)
    uid = secrets.token_hex(8)
    size = p.stat().st_size
    STATE['uploads'][uid] = {'id': uid, 'kind': kind, 'name': p.name, 'size': size, 'path': str(p), 'owned': False}
    return {'ok': True, 'id': uid, 'name': p.name, 'size': size, 'info': info}


def start_analysis(body):
    with STATE['lock']:
        if STATE['job'] and STATE['job']['state'] == 'running':
            raise core.AnalysisError('다른 분석이 진행 중입니다. 끝나거나 취소한 뒤 다시 시도하세요.')
        source = STATE['uploads'].get(str(body.get('source_id', '')))
        if not source or source['kind'] != 'source':
            raise core.AnalysisError('보안 출입기록 CSV를 먼저 선택하세요.')
        mid = str(body.get('master_id') or '')
        master = STATE['uploads'].get(mid) if mid else None
        if mid and (not master or master['kind'] != 'master'):
            raise core.AnalysisError('공간정보 파일을 다시 선택하세요.')
        mode = body.get('weeks_mode') or ('manual' if str(body.get('weeks') or '').strip() else 'auto')
        period = core.make_period(core.parse_date(body.get('start'), '분석 시작일'), core.parse_date(body.get('end'), '분석 종료일'), mode, body.get('weeks'))
        problems = core.check_engine()
        if problems:
            raise core.AnalysisError('정제 엔진이 v4.2 AUTO 원본과 다릅니다: ' + ', '.join(problems))
        job = {'id': secrets.token_hex(6), 'state': 'running', 'stage': 0, 'processed_rows': 0, 'scanned_rows': 0, 'error': '', 'run_id': '',
               'cancel': threading.Event(), 'started': time.time(), 'ended': None,
               'params': {'source': source['name'], 'master': master['name'] if master else '', 'start': period['start'].isoformat(), 'end': period['end'].isoformat(),
                          'days': period['days'], 'weeks': period['weeks'], 'weeks_mode': period['mode'], 'weeks_label': period['label']}}
        STATE['job'] = job
    threading.Thread(target=run_job, args=(job, source, master, period), daemon=True).start()
    log('분석 시작', job['params']['start'], '~', job['params']['end'], period['mode'], round(period['weeks'], 4), '주')
    return job


def cancel_running(wait=0):
    job = STATE['job']
    if job and job['state'] == 'running':
        job['cancel'].set()
        t = time.time()
        while wait and job['state'] == 'running' and time.time() - t < wait:
            time.sleep(0.1)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = 'ERICA-Analyzer'
    sys_version = ''

    def log_message(self, fmt, *args):  # 요청 로그는 남기지 않는다(조회 조건·파일 내용 없음)
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.common_headers()
        self.end_headers()
        self.wfile.write(body)

    def common_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.send_header('Referrer-Policy', 'no-referrer')

    def fail(self, msg, status=400):
        self.send_json({'ok': False, 'error': msg}, status)

    def host_ok(self):
        host = (self.headers.get('Host') or '').lower()
        return host in ('127.0.0.1:%d' % CONFIG['port'], 'localhost:%d' % CONFIG['port'])

    def token_ok(self, q):
        t = self.headers.get('X-Analyzer-Token') or (q.get('t') or [''])[0]
        return secrets.compare_digest(str(t), CONFIG['token'])

    def guard_post(self):
        # 다른 사이트가 사용자 브라우저를 통해 요청하지 못하도록 Host·사용자 정의 헤더·세션 토큰을 모두 요구한다.
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if not self.host_ok() or self.headers.get('X-Analyzer') != '1' or not self.token_ok(q):
            self.fail('허용되지 않은 요청입니다.', 403)
            return False
        return True

    def body_json(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > 1_000_000:
            raise core.AnalysisError('요청이 너무 큽니다.')
        try:
            return json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            raise core.AnalysisError('요청 형식이 올바르지 않습니다.')

    # ---------------- GET
    def do_GET(self):
        if not self.host_ok():
            return self.fail('허용되지 않은 접속입니다.', 403)
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        try:
            if path in ('/', '/index.html'):
                return self.static('index.html')
            if path.startswith('/static/') and path[8:] in STATIC:
                return self.static(path[8:])
            if path.startswith('/api/') and not self.token_ok(q):
                return self.fail('세션이 만료되었습니다. 프로그램을 다시 시작하세요.', 403)
            if path == '/api/status':
                return self.send_json({'ok': True, 'engine_problems': core.check_engine(), 'mode': CONFIG['mode'],
                                       'results_dir': str(CONFIG['results']) if CONFIG['results'] else '', 'busy': bool(STATE['job'] and STATE['job']['state'] == 'running'),
                                       'stages': STAGES, 'last_run': STATE['job']['run_id'] if STATE['job'] and STATE['job'].get('run_id') else ''})
            if path == '/api/job':
                return self.send_json({'ok': True, 'job': job_view(STATE['job'])})
            m = re.fullmatch(r'/api/run/([0-9_a-f]+)/(summary|rows|export)', path)
            if m:
                run = STATE['runs'].get(m.group(1))
                if not run:
                    return self.fail('분석 결과를 찾을 수 없습니다. 프로그램을 다시 시작했다면 다시 분석하세요.', 404)
                return getattr(self, 'run_' + m.group(2))(run, q)
            return self.fail('없는 주소입니다.', 404)
        except core.AnalysisError as e:
            return self.fail(str(e))

    def static(self, name):
        data = (WEB / name).read_bytes()
        if name == 'index.html':  # 세션 토큰과 실행 방식을 화면에 전달(인라인 스크립트 없이 meta 로)
            data = data.replace(b'__ANALYZER_TOKEN__', CONFIG['token'].encode()).replace(b'__ANALYZER_MODE__', CONFIG['mode'].encode())
        self.send_response(200)
        self.send_header('Content-Type', STATIC[name])
        self.send_header('Content-Length', str(len(data)))
        self.common_headers()
        self.end_headers()
        self.wfile.write(data)

    def run_summary(self, run, q):
        c = run['summary'].get('처리건수', {})
        bnames = sorted({r['building'] for r in run['rows']}, key=core.natural_key)
        return self.send_json({'ok': True, 'run': {
            'run_id': run['run_id'], 'source_name': run['source_name'], 'source_size': run['source_size'], 'master_name': run['master_name'],
            'start': run['start'], 'end': run['end'], 'weeks': run['weeks'], 'period': run['period'], 'dates': run['dates'], 'coverage': run['coverage'],
            'has_master': run['has_master'], 'counts': c, 'unique_rooms': run['summary'].get('인정된고유호실', 0),
            'buildings_recognized': run['summary'].get('인정된건물수', 0), 'buildings': bnames, 'reconcile': run['reconcile'],
            'master_info': run['master_info'], 'excel_limit_warning': c.get('원본전체', 0) == core.EXCEL_ROW_LIMIT,
            'outdir': run['outdir'], 'full_xlsx': run['full_xlsx'], 'rows_total': len(run['rows']),
            'building_summary': core.building_summary(run['rows'], run['has_master']),
        }})

    def run_rows(self, run, q):
        f = norm_filters(q)
        rows, notice = core.apply_filters(run['rows'], run['has_master'], **f)
        page = max(0, int((q.get('page') or ['0'])[0] or 0))
        pages = max(1, -(-len(rows) // PAGE_SIZE))
        page = min(page, pages - 1)
        part = rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
        return self.send_json({'ok': True, 'total': len(rows), 'sum_total': sum(r['total'] for r in rows), 'page': page, 'pages': pages, 'notice': notice,
                               'rows': [{'building': r['building'], 'room': r['room'], 'total': r['total'], 'weekly': r['weekly'], 'status': r['status']} for r in part]})

    def run_export(self, run, q):
        scope = (q.get('scope') or ['all'])[0]
        name = export_name(run, scope) if scope == 'filtered' else run['full_xlsx']
        if run['outdir']:  # 브라우저 모드: 결과 폴더에 남긴다(전체는 분석 때 이미 저장됨)
            path, temp = Path(run['outdir']) / name, False
            if scope == 'filtered':
                make_export(run, scope, norm_filters(q), path)
        else:
            path, temp = work_dir() / ('export_' + secrets.token_hex(6) + '.xlsx'), True
            make_export(run, scope, norm_filters(q), path)
        try:
            data = path.read_bytes()
        finally:
            if temp:
                path.unlink(missing_ok=True)
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.send_header('Content-Disposition', "attachment; filename=\"export.xlsx\"; filename*=UTF-8''" + urllib.parse.quote(name))
        self.send_header('Content-Length', str(len(data)))
        self.common_headers()
        self.end_headers()
        self.wfile.write(data)

    # ---------------- POST
    def do_POST(self):
        if not self.guard_post():
            return
        u = urllib.parse.urlsplit(self.path)
        try:
            if u.path == '/api/upload':
                return self.upload(urllib.parse.parse_qs(u.query))
            if u.path == '/api/analyze':
                return self.send_json({'ok': True, 'job': job_view(start_analysis(self.body_json()))})
            if u.path == '/api/cancel':
                cancel_running()
                return self.send_json({'ok': True})
            if u.path == '/api/discard':
                up = STATE['uploads'].pop(str(self.body_json().get('id', '')), None)
                discard_upload(up)
                return self.send_json({'ok': True})
            if u.path == '/api/shutdown':
                if CONFIG['mode'] != 'browser':
                    return self.fail('창의 닫기(X) 버튼으로 종료하세요.')
                self.send_json({'ok': True})
                threading.Thread(target=shutdown_later, daemon=True).start()
                return
            return self.fail('없는 주소입니다.', 404)
        except core.AnalysisError as e:
            return self.fail(str(e))

    def upload(self, q):
        kind = (q.get('kind') or [''])[0]
        if kind not in ('source', 'master'):
            raise core.AnalysisError('알 수 없는 파일 종류입니다.')
        name = urllib.parse.unquote(self.headers.get('X-File-Name') or '')
        ext = Path(name).suffix.lower()
        allowed = ('.csv',) if kind == 'source' else ('.xlsx', '.csv')
        if ext not in allowed:
            raise core.AnalysisError(('보안 출입기록은 CSV 파일만' if kind == 'source' else '공간정보는 XLSX 또는 CSV 파일만') + ' 사용할 수 있습니다.')
        length = int(self.headers.get('Content-Length') or 0)
        if length <= 0:
            raise core.AnalysisError('빈 파일입니다.')
        if STATE['job'] and STATE['job']['state'] == 'running':
            raise core.AnalysisError('다른 분석이 진행 중입니다. 끝나거나 취소한 뒤 다시 시도하세요.')
        wd = work_dir()
        wd.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(wd).free
        if free < length + 300 * 1024 * 1024:
            raise core.AnalysisError('디스크 공간이 부족합니다(필요 약 %.1fGB, 남은 공간 %.1fGB).' % ((length + 3e8) / 1e9, free / 1e9))
        uid = secrets.token_hex(8)
        d = wd / ('up_' + uid)
        d.mkdir(parents=True)
        path = d / ('upload' + ext)
        got = 0
        try:
            with open(path, 'wb') as fh:
                while got < length:
                    chunk = self.rfile.read(min(1 << 20, length - got))
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
            if got != length:
                raise core.AnalysisError('파일 전송이 중간에 끊겼습니다. 다시 선택하세요.')
            if kind == 'source':
                enc, header = core.check_source(path)
                info = {'encoding': enc}
            else:
                mrows = core.load_master(path)
                mr, stats = core.master_rooms(mrows)
                info = {'rows': len(mrows), 'rooms': len(mr), 'buildings': len({k.split('|')[0] for k, _, _ in mr})}
        except core.AnalysisError:
            cleanup_dir(d)
            raise
        except OSError as e:
            cleanup_dir(d)
            raise core.AnalysisError('파일을 저장하지 못했습니다(' + str(e.strerror or e) + '). 디스크 공간과 권한을 확인하세요.')
        for k, up in list(STATE['uploads'].items()):
            if up['kind'] == kind:
                discard_upload(up)
                STATE['uploads'].pop(k, None)
        STATE['uploads'][uid] = {'id': uid, 'kind': kind, 'name': Path(name).name, 'size': got, 'path': str(path), 'owned': True}
        return self.send_json({'ok': True, 'id': uid, 'name': Path(name).name, 'size': got, 'info': info})


def job_view(job):
    if not job:
        return None
    return {'id': job['id'], 'state': job['state'], 'stage': job['stage'], 'stage_name': STAGES[job['stage']], 'processed_rows': job['processed_rows'],
            'scanned_rows': job.get('scanned_rows', 0), 'error': job['error'], 'run_id': job['run_id'], 'params': job['params'],
            'elapsed': round((job['ended'] or time.time()) - job['started'], 1)}


def start_server(port=0, results=None, work=None, mode='browser', logger=None):
    """127.0.0.1 에만 바인딩한 서버를 백그라운드 스레드에서 시작한다. port=0 이면 운영체제가 빈 포트를 정한다."""
    global WORK
    CONFIG.update({'results': Path(results) if results else None, 'mode': mode, 'logger': logger, 'token': secrets.token_urlsafe(24)})
    if work is not None:
        WORK = Path(work)
    SERVER['stop'].clear()
    work_dir().mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    httpd.daemon_threads = True
    CONFIG['port'] = httpd.server_address[1]
    SERVER['httpd'] = httpd
    threading.Thread(target=httpd.serve_forever, name='erica-http', daemon=True).start()
    return httpd


def stop_server(cleanup=True):
    """진행 중 분석을 취소하고(자식 프로세스 종료·임시 파일 삭제) 서버를 닫는다."""
    cancel_running(wait=15)
    httpd = SERVER.get('httpd')
    if httpd:
        httpd.shutdown()
        httpd.server_close()
        SERVER['httpd'] = None
    for up in list(STATE['uploads'].values()):
        discard_upload(up)
    STATE['uploads'].clear()
    if cleanup:
        cleanup_dir(work_dir())


def shutdown_later():
    time.sleep(0.3)
    SERVER['stop'].set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8788)
    ap.add_argument('--results', default=os.environ.get('ANALYZER_RESULT_DIR', str(ROOT / '결과')))
    ap.add_argument('--no-browser', action='store_true')
    a = ap.parse_args()
    work = ROOT / '_work'
    # 지난 실행이 비정상 종료되어 남은 업로드 사본·중간 파일을 지운다(이 프로그램의 _work 폴더만).
    if work.exists():
        cleanup_dir(work)
    problems = core.check_engine()
    try:
        httpd = start_server(a.port, a.results, work, 'browser')
    except OSError:
        print('[오류] 127.0.0.1:%d 포트를 열 수 없습니다. 분석기가 이미 실행 중이면 그 창을 쓰거나 닫고 다시 실행하세요.' % a.port, flush=True)
        return 2
    url = 'http://127.0.0.1:%d/' % CONFIG['port']
    print('=' * 64)
    print(' ERICA 공간별 주간 출입현황 — 로컬 분석기(브라우저 모드)')
    print(' 주소:', url, '(이 PC에서만 접속됨)')
    print(' 결과 폴더:', CONFIG['results'])
    print(' 정제 엔진: v4.2 AUTO', '확인됨' if not problems else '문제 있음 — ' + ', '.join(problems))
    print(' 종료: 화면의 [프로그램 종료] 버튼 또는 이 창에서 Ctrl+C')
    print('=' * 64, flush=True)
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        while not SERVER['stop'].wait(0.5):  # 짧게 나눠 기다려야 Windows 에서 Ctrl+C 가 먹는다
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop_server()
        print('분석기를 종료했습니다.', flush=True)
    return 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
