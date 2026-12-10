"""ERICA 공간별 주간 출입현황 — 분석 핵심 모듈 (로컬 전용).

정제 기준은 v4.2 AUTO 엔진(engine/clean_access.py)을 **수정 없이** 별도 프로세스로 실행해 그대로 쓴다.
(v1.1: python.exe 가 없는 EXE 배포판에서도 같도록 multiprocessing 자식 프로세스에서 엔진의 main() 을 같은 인자로 실행한다.)
이 모듈은 엔진이 만든 02_호실별집계.csv·04_실행요약.json 만 읽는다(사용자명이 든 01_정제기록.csv 는 읽지 않고 지운다).
공간정보 파일은 '기록 없는 호실' 후보를 만드는 데에만 쓰며, 엔진이 인정한 기록을 지우거나 다시 귀속하지 않는다.
"""
import csv
import datetime as dt
import hashlib
import importlib.util
import json
import math
import multiprocessing
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

# 패키지(EXE)에서는 읽기 전용 자원이 sys._MEIPASS 아래에 있다. 쓰기는 절대 여기에 하지 않는다.
ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
ENGINE_DIR = ROOT / 'engine'
ENGINE_FILES = ('clean_access.py', 'config.json')
# HYU_SPACE_ACCESS_CLEANER_AUTO_V42.zip 에서 꺼낸 원본의 SHA-256. 다르면 분석을 거부한다(엔진 무단 변경 방지).
ENGINE_SHA256 = {
    'clean_access.py': 'D44A0B55C8E5F3635E27317FE5F32145DF626AECC466C10E82AFCAF29558B725',
    'config.json': 'BE47A381BC562492301CC78275394B835A51CC46D8221C8C2B96F60DC9FC5EA9',
}
REQUIRED_COLUMNS = ['일시', '사용자명', '조직명', '출입문명', '출입타입', '인증결과']
STATUS_RECORDED = '기록 있음'
STATUS_NONE = '기록 없음(장치 유무 확인)'
EXCEL_ROW_LIMIT = 1048575
WEEKLY_FILTERS = {'all': None, 'zero': 0, 'lt1': 1, 'lt2': 2, 'lt5': 5}
NO_MASTER_ZERO_NOTICE = '출입기록만으로는 0건 호실을 확정할 수 없습니다. 공간정보 파일을 추가해 주세요.'


class AnalysisError(Exception):
    """사용자에게 그대로 보여 줄 한글 오류(원인 + 조치)."""


class Cancelled(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest().upper()


def check_engine():
    """엔진 파일이 ZIP 원본과 같은지 확인. 다르면 사유 목록을 돌려준다."""
    problems = []
    for name in ENGINE_FILES:
        p = ENGINE_DIR / name
        if not p.is_file():
            problems.append(name + ' 없음')
        elif sha256(p) != ENGINE_SHA256[name]:
            problems.append(name + ' 이(가) v4.2 AUTO 원본과 다름')
    return problems


def engine_aliases():
    """엔진 config 의 사전 정의 건물 별칭(예: 5공학관→제5공학관). 이것만 공간정보 건물명에 적용한다."""
    cfg = json.loads((ENGINE_DIR / 'config.json').read_text(encoding='utf-8-sig'))
    return {compact(k).casefold(): v for k, v in cfg.get('건물별칭', {}).items()}


# ---------------------------------------------------------------- 문자열 규칙

def compact(v):
    return re.sub(r'\s+', '', str(v if v is not None else '').strip().replace('﻿', ''))


def norm_room(v):
    s = compact(v).upper()
    return s[:-1] if s.endswith('호') else s


def combine_floor_room(floor, room):
    """'지상 03'+'11'→'311', '지하 01'+'03'→'B103'. 이미 311·B103·101-3 처럼 완성된 호실이면 None(원래 표기 유지)."""
    f = compact(floor).upper()
    m = re.fullmatch(r'(지상|지하|B)?0*(\d{1,2})(층|F)?', f)
    if not m or int(m.group(2)) == 0:
        return None
    r = re.fullmatch(r'(\d{1,2})(-\d{1,3})?', norm_room(room))
    if not r:
        return None
    return ('B' if m.group(1) in ('지하', 'B') else '') + str(int(m.group(2))) + r.group(1).zfill(2) + (r.group(2) or '')


def building_key(name):
    return compact(name).casefold()


def natural_key(s):
    return tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in re.split(r'(\d+)', str(s)) if p != '')


def parse_date(s, label):
    """YYYYMMDD 또는 YYYY-MM-DD(./ 구분 허용). 없는 날짜·자릿수 부족은 한국어 오류."""
    s = str(s or '').strip()
    if not s:
        raise AnalysisError(f'{label}을(를) 입력하세요. 예: 20260301 또는 2026-03-01')
    m = re.fullmatch(r'(\d{4})(\d{2})(\d{2})', s) or re.fullmatch(r'(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})', s)
    if not m:
        raise AnalysisError(f'{label} 형식이 올바르지 않습니다({s}). 8자리 YYYYMMDD(예: 20260301) 또는 YYYY-MM-DD로 입력하세요.')
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise AnalysisError(f'{label}({s})은(는) 달력에 없는 날짜입니다.')


def parse_period_text(s):
    """'20260301~20260831', '2026-03-01 ~ 2026-08-31' 같은 기간 문자열을 (시작, 종료)로. 아니면 None."""
    m = re.fullmatch(r'\s*(\d{8}|\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2})\s*[~∼〜]\s*(\d{8}|\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2})\s*', str(s or ''))
    if not m:
        return None
    return parse_date(m.group(1), '분석 시작일'), parse_date(m.group(2), '분석 종료일')


def parse_weeks(v):
    try:
        w = float(str(v).strip())
    except ValueError:
        raise AnalysisError('평균 산정 주수는 숫자여야 합니다.')
    if not math.isfinite(w) or w <= 0:
        raise AnalysisError('평균 산정 주수는 0보다 커야 합니다.')
    return w


def make_period(start, end, mode='auto', manual_weeks=None):
    """분석기간과 주간 평균 분모. 기본(auto)은 달력 기준 포함 일수 ÷ 7, manual 은 사용자가 정한 고정 주수(과거 결과 비교용).
    어느 모드든 기록 필터는 [시작일, 종료일] 양 끝 포함으로 똑같이 적용된다."""
    start = start if isinstance(start, dt.date) else parse_date(start, '분석 시작일')
    end = end if isinstance(end, dt.date) else parse_date(end, '분석 종료일')
    if end < start:
        raise AnalysisError(f'분석 종료일({end})이 시작일({start})보다 빠릅니다.')
    days = (end - start).days + 1
    if mode == 'manual':
        weeks = parse_weeks(manual_weeks)
    elif mode == 'auto':
        weeks = days / 7
    else:
        raise AnalysisError('주수 산정 방식이 올바르지 않습니다.')
    return {'start': start, 'end': end, 'days': days, 'weeks': weeks, 'mode': mode,
            'label': (f'{weeks:.4f}주 (자동: {days}일÷7)' if mode == 'auto' else f'{weeks:g}주 (수동 고정, 자동 계산 아님)')}


def xlsx_name(period, filtered=False, stamp=''):
    mode = '자동주수' if period['mode'] == 'auto' else f"고정{period['weeks']:g}주"
    return f"ERICA_공간출입현황_{period['start']:%Y%m%d}_{period['end']:%Y%m%d}_{mode}" + ('_필터결과' if filtered else '') + (f'_{stamp}' if stamp else '') + '.xlsx'


# ---------------------------------------------------------------- 1. 파일 확인

def read_header(path):
    """첫 줄(열 이름)만 읽어 인코딩과 필수 열을 확인한다. 데이터 행은 읽지 않는다."""
    last = None
    for enc in ('utf-8-sig', 'cp949', 'euc-kr'):
        try:
            with open(path, 'r', encoding=enc, newline='') as fh:
                return enc, [str(c).strip().replace('﻿', '') for c in next(csv.reader(fh), [])]
        except UnicodeError as e:
            last = e
        except PermissionError:
            raise AnalysisError('파일을 열 수 없습니다. 다른 프로그램(엑셀 등)에서 열려 있으면 닫고 다시 시도하세요.')
    raise AnalysisError('파일 인코딩을 확인할 수 없습니다(UTF-8·CP949·EUC-KR 아님). 출입보안 시스템에서 CSV로 다시 내려받으세요.') from last


def check_source(path):
    enc, header = read_header(path)
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise AnalysisError('보안 출입기록 CSV 형식이 아닙니다. 필요한 열이 없습니다: ' + ', '.join(missing) +
                            '. 출입보안 시스템에서 내려받은 원본 출입기록 CSV를 선택하세요(02_호실별집계.csv 같은 집계 파일이 아님).')
    return enc, header


# ---------------------------------------------------------------- 2. 정제(v4.2 엔진 그대로)

def load_engine_module():
    """수정하지 않은 v4.2 엔진 파일을 모듈로 읽는다(코드는 바꾸지 않고 함수만 호출)."""
    spec = importlib.util.spec_from_file_location('erica_v42_clean_access', ENGINE_DIR / 'clean_access.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _engine_worker(engine_dir, argv, log_path):
    """자식 프로세스: 엔진 main() 을 runner.py 와 같은 명령행 인자로 실행한다. 출력은 로그 파일(작업 폴더)로."""
    global ENGINE_DIR
    ENGINE_DIR = Path(engine_dir)
    code = 0
    with open(log_path, 'w', encoding='utf-8', buffering=1) as fh:
        sys.stdout = fh
        sys.stderr = fh
        try:
            mod = load_engine_module()
            sys.argv = ['clean_access.py'] + list(argv)
            mod.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except BaseException as e:  # 엔진의 __main__ 블록과 같은 형식으로 남긴다
            print(f'ERROR: {e}', flush=True)
            code = 1
        fh.flush()
    os._exit(code)


def run_engine(source, workdir, start, end, weeks, on_progress=None, cancel=None, python=None):
    """엔진을 runner.py 와 같은 인자로 실행한다. 01_정제기록.csv(개인 이름 포함)는 끝나면 바로 지운다.
    취소·창 닫힘이면 자식 프로세스를 즉시 종료한다."""
    problems = check_engine()
    if problems:
        raise AnalysisError('정제 엔진이 v4.2 AUTO 원본과 다릅니다(' + ', '.join(problems) + '). engine 폴더를 ZIP 원본으로 되돌리기 전에는 분석하지 않습니다.')
    Path(workdir).mkdir(parents=True, exist_ok=True)
    out = Path(workdir) / 'engine_output'
    if out.exists():
        shutil.rmtree(out)
    log_path = Path(workdir) / 'engine_console.txt'
    argv = ['--input', str(source), '--output', str(out), '--start', start.isoformat(), '--end', end.isoformat(),
            '--weeks', repr(float(weeks)), '--config', str(ENGINE_DIR / 'config.json')]
    proc = multiprocessing.get_context('spawn').Process(target=_engine_worker, args=(str(ENGINE_DIR), argv, str(log_path)), daemon=True)
    proc.start()
    seen = 0
    try:
        while True:
            alive = proc.is_alive()
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if on_progress and log_path.exists():
                try:
                    text = log_path.read_text(encoding='utf-8', errors='replace')
                    for m in re.finditer(r'Processed: ([\d,]+) rows', text[seen:]):
                        on_progress(int(m.group(1).replace(',', '')))
                    seen = len(text)
                except OSError:
                    pass
            if not alive:
                break
            proc.join(0.3)
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(5)
        refined = out / '01_정제기록.csv'
        for _ in range(20):  # 종료 직후 파일 핸들이 풀릴 때까지 잠깐 기다린다
            try:
                if refined.exists():
                    refined.unlink()  # 사용자명이 든 중간 파일은 남기지 않는다
                break
            except OSError:
                time.sleep(0.1)
    if proc.exitcode != 0:
        msg = log_path.read_text(encoding='utf-8', errors='replace').strip() if log_path.exists() else ''
        msg = '\n'.join(l for l in msg.splitlines() if l.startswith('ERROR') or 'Error' in l) or msg
        msg = re.sub(r'^ERROR:\s*', '', msg)
        if 'Missing input columns' in msg:
            raise AnalysisError('출입기록 CSV에 필요한 열이 없습니다. 원본 출입기록 CSV인지 확인하세요.')
        if 'encoding detection failed' in msg:
            raise AnalysisError('파일 인코딩을 확인할 수 없습니다. CSV(UTF-8 또는 CP949)로 다시 저장하세요.')
        if 'No space' in msg or 'Errno 28' in msg:
            raise AnalysisError('디스크 공간이 부족해 정제를 끝내지 못했습니다. 공간을 확보한 뒤 다시 분석하세요.')
        if 'Permission denied' in msg:
            raise AnalysisError('파일에 접근할 수 없습니다(다른 프로그램이 사용 중). 닫고 다시 시도하세요.')
        raise AnalysisError('정제 엔진이 오류로 끝났습니다: ' + (msg.splitlines()[-1] if msg else '원인 불명') + ' — 입력 파일과 기간을 확인하세요.')
    summary = json.loads((out / '04_실행요약.json').read_text(encoding='utf-8'))
    rooms = []
    with open(out / '02_호실별집계.csv', 'r', encoding='utf-8-sig', newline='') as fh:
        for r in csv.DictReader(fh):
            rooms.append({'building': r['건물명'], 'room': r['호실'], 'total': int(r['총출입횟수'])})
    buildings = {}
    p3 = out / '03_건물별집계.csv'
    if p3.exists():
        with open(p3, 'r', encoding='utf-8-sig', newline='') as fh:
            for r in csv.DictReader(fh):
                buildings[r['건물명']] = {'rooms': int(r['인정호실수']), 'total': int(r['총출입횟수'])}
    return summary, rooms, buildings


def scan_dates(source, encoding, cancel=None, on_rows=None):
    """원본의 실제 기록 시작·종료일(수집 가능 범위)을 엔진과 같은 날짜 파서(iso_date)로 구한다.
    '일시' 열의 날짜 부분만 쓰며 시간대 변환을 하지 않는다(원본 시스템의 현지 시각 그대로).
    사용자명 등 다른 열은 읽어 들이기만 하고 저장하지 않는다."""
    iso_date = load_engine_module().iso_date
    first = last = None
    rows = bad = 0
    with open(source, 'r', encoding=encoding, newline='') as fh:
        reader = csv.reader(fh)
        header = [str(c).strip().replace('﻿', '') for c in next(reader, [])]
        try:
            i = header.index('일시')
        except ValueError:
            raise AnalysisError("원본에 '일시' 열이 없습니다.")
        for row in reader:
            rows += 1
            if rows % 100000 == 0:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                if on_rows:
                    on_rows(rows)
            d = iso_date(row[i] if i < len(row) else '')
            if d is None:
                bad += 1
                continue
            if first is None or d < first:
                first = d
            if last is None or d > last:
                last = d
    return {'rows': rows, 'unparsed': bad, 'first': first.isoformat() if first else '', 'last': last.isoformat() if last else ''}


def coverage(period, dates):
    """요청 기간이 원본의 실제 기록 날짜 범위 안에 있는지. 벗어나면 '자료가 기간을 모두 포괄하지 않을 수 있음'."""
    if not dates or not dates.get('first'):
        return {'covered': False, 'message': '원본에서 해석할 수 있는 날짜가 없어 수집 범위를 확인할 수 없습니다.'}
    first, last = dt.date.fromisoformat(dates['first']), dt.date.fromisoformat(dates['last'])
    s, e = period['start'], period['end']
    if s >= first and e <= last:
        return {'covered': True, 'message': ''}
    if e < first or s > last:
        msg = f'선택 기간({s}~{e})이 원본 기록 범위({first}~{last}) 밖입니다. 이 기간의 기록이 수집되지 않았을 수 있으며, 0건은 출입이 없었다는 증거가 아닙니다.'
    else:
        msg = f'선택 기간({s}~{e}) 중 원본 기록 범위({first}~{last})를 벗어난 날이 있습니다. 자료가 선택 기간을 모두 포괄하지 않을 수 있습니다.'
    return {'covered': False, 'message': msg}


# ---------------------------------------------------------------- 3. 공간정보(선택)

def load_master(path):
    """공간정보 XLSX(호실현황 시트) 또는 CSV 에서 건물명·층·호실만 읽는다. 다른 열(관리자 성명 등)은 결과에 남기지 않는다.
    읽은 뒤에는 파일 핸들을 반드시 닫는다(열린 채로 두면 Windows 에서 업로드 사본을 지울 수 없다)."""
    holder = {}
    try:
        return _load_master(Path(path), [], holder)
    finally:
        for k in ('wb', 'fh'):
            if holder.get(k) is not None:
                try:
                    holder[k].close()
                except Exception:
                    pass


def _load_master(path, rows, holder):
    fh = None
    if path.suffix.lower() == '.xlsx':
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception:
            raise AnalysisError('공간정보 XLSX를 열 수 없습니다. 엑셀에서 열려 있으면 닫고, 손상되지 않은 파일인지 확인하세요.')
        holder['wb'] = wb
        ws = wb['호실현황'] if '호실현황' in wb.sheetnames else wb[wb.sheetnames[0]]
        it = ws.iter_rows(values_only=True)
        table = it
    elif path.suffix.lower() == '.csv':
        enc, _ = read_header(path)
        fh = open(path, 'r', encoding=enc, newline='')
        holder['fh'] = fh
        table = csv.reader(fh)
    else:
        raise AnalysisError('공간정보는 XLSX 또는 CSV 파일만 사용할 수 있습니다.')
    header, idx = None, None
    for i, row in enumerate(table):
        cells = [compact(c) for c in row]
        if header is None:
            if '건물명' in cells and '호실' in cells:
                header = cells
                idx = {k: cells.index(k) for k in ('건물명', '층', '호실') if k in cells}
            elif i >= 15:
                break
            continue
        get = lambda k: (row[idx[k]] if k in idx and idx[k] < len(row) else None)
        b, room = get('건물명'), get('호실')
        if b in (None, '') or room in (None, ''):
            continue
        rows.append({'building': str(b).strip(), 'floor': str(get('층') or '').strip(), 'room': str(room).strip()})
    if header is None:
        raise AnalysisError("공간정보 파일에서 '건물명'과 '호실' 열을 찾지 못했습니다. 공간정보_261111.xlsx 의 호실현황 시트 같은 공간대장을 선택하세요.")
    return rows


def master_rooms(master_rows):
    """건물명(+사전 정의 별칭) + 정규화 호실로 중복 제거. (key, 표시 건물명, 표시 호실) 목록과 통계."""
    aliases = engine_aliases()
    out, seen, stats = [], set(), {'rows': len(master_rows), 'combined': 0, 'kept': 0, 'duplicates': 0, 'aliased': 0}
    for r in master_rows:
        b = r['building']
        ali = aliases.get(building_key(b))
        if ali and ali != b:
            b = ali
            stats['aliased'] += 1
        c = combine_floor_room(r['floor'], r['room'])
        room = c or norm_room(r['room'])
        stats['combined' if c else 'kept'] += 1
        key = building_key(b) + '|' + room
        if key in seen:
            stats['duplicates'] += 1
            continue
        seen.add(key)
        out.append((key, b, room))
    return out, stats


# ---------------------------------------------------------------- 4. 데이터셋

STATUS_NONE_UNCOVERED = '기록 없음(장치 유무 확인·기간 수집범위 확인 필요)'


def build_dataset(engine_rooms, weeks, master=None, covered=True):
    """엔진 집계(+선택 공간정보)를 화면·엑셀용 행으로. 공간정보는 0건 호실 '추가'에만 쓴다(엔진 인정 기록은 그대로)."""
    rows, index = [], {}
    for r in engine_rooms:
        row = {'building': r['building'], 'room': r['room'], 'total': r['total'], 'weekly': r['total'] / weeks,
               'status': STATUS_RECORDED, 'in_master': None}
        rows.append(row)
        index[building_key(r['building']) + '|' + norm_room(r['room'])] = row
    info = None
    if master is not None:
        mrooms, stats = master
        master_keys = set()
        added = 0
        for key, b, room in mrooms:
            master_keys.add(key)
            if key in index:
                index[key]['in_master'] = True
            else:
                rows.append({'building': b, 'room': room, 'total': 0, 'weekly': 0.0, 'status': STATUS_NONE if covered else STATUS_NONE_UNCOVERED, 'in_master': True})
                added += 1
        for row in rows:
            if row['in_master'] is None:
                row['in_master'] = False
        mb = {}
        for key, b, room in mrooms:
            mb.setdefault(building_key(b), b)
        rec_b = {building_key(r['building']): r['building'] for r in engine_rooms}
        recorded_by_b = {}
        for r in rows:
            if r['total'] > 0:
                recorded_by_b[building_key(r['building'])] = recorded_by_b.get(building_key(r['building']), 0) + 1
        info = dict(stats)
        info.update({
            'master_rooms': len(mrooms), 'zero_rooms_added': added,
            'recorded_not_in_master': sum(1 for r in rows if r['total'] > 0 and not r['in_master']),
            # 이름이 달라 연결되지 않았을 수 있는 건물: 자동으로 합치지 않고 알린다.
            'master_buildings_without_records': sorted(b for k, b in mb.items() if not recorded_by_b.get(k)),
            'record_buildings_not_in_master': sorted(b for k, b in rec_b.items() if k not in mb),
        })
    rows.sort(key=lambda r: (natural_key(r['building']), natural_key(r['room'])))
    return rows, info


def building_summary(rows, has_master):
    out = {}
    for r in rows:
        s = out.setdefault(r['building'], {'building': r['building'], 'master_rooms': 0 if has_master else None, 'recorded_rooms': 0,
                                           'recorded_not_in_master': 0 if has_master else None, 'zero_rooms': 0 if has_master else None, 'total': 0})
        if r['total'] > 0:
            s['recorded_rooms'] += 1
            if has_master and not r['in_master']:
                s['recorded_not_in_master'] += 1
        elif has_master:
            s['zero_rooms'] += 1
        if has_master and r['in_master']:
            s['master_rooms'] += 1
        s['total'] += r['total']
    return [out[k] for k in sorted(out, key=natural_key)]


def apply_filters(rows, has_master, buildings=None, weekly='all', q='', sort='building', direction='asc'):
    """화면과 '필터 결과 다운로드'가 함께 쓰는 단일 필터 함수. (결과 행, 안내문) 을 돌려준다."""
    if weekly not in WEEKLY_FILTERS:
        raise AnalysisError('알 수 없는 주간 평균 조건입니다.')
    notice = ''
    bset = set(buildings or [])
    qn = norm_room(q) if q else ''
    out = []
    for r in rows:
        if bset and r['building'] not in bset:
            continue
        if qn and qn not in norm_room(r['room']):
            continue
        if weekly == 'zero' and r['total'] != 0:
            continue  # '주 0회' = 기간 내 인정 건수가 진짜 0건. 반올림 0.00 은 해당 없음
        lim = WEEKLY_FILTERS[weekly]
        if lim and not (r['weekly'] < lim):
            continue
        out.append(r)
    if weekly == 'zero' and not has_master:
        notice = NO_MASTER_ZERO_NOTICE
    rev = direction == 'desc'
    if sort == 'weekly':
        out.sort(key=lambda r: (r['weekly'], natural_key(r['building']), natural_key(r['room'])), reverse=rev)
    elif sort == 'room':
        out.sort(key=lambda r: (natural_key(r['room']), natural_key(r['building'])), reverse=rev)
    else:
        out.sort(key=lambda r: (natural_key(r['building']), natural_key(r['room'])), reverse=rev)
    return out, notice


def reconcile(summary, rows, engine_buildings):
    """검산: 원본 전체 = 인정 + 각 제외 / 인정 = 호실별 합 = 건물별 합."""
    c = summary.get('처리건수', {})
    excluded = sum(c.get(k, 0) for k in ('기간외', '일시확인필요', '인증실패또는불명', '필수근무자또는순찰', '호실미확정'))
    room_sum = sum(r['total'] for r in rows)
    b_sum = sum(b['total'] for b in engine_buildings.values()) if engine_buildings else None
    return {
        'source_total': c.get('원본전체', 0), 'accepted': c.get('호실집계인정', 0), 'excluded': excluded,
        'balance_ok': c.get('원본전체', 0) == c.get('호실집계인정', 0) + excluded,
        'room_sum': room_sum, 'room_sum_ok': room_sum == c.get('호실집계인정', 0),
        'building_sum': b_sum, 'building_sum_ok': (b_sum == room_sum) if b_sum is not None else None,
    }


# ---------------------------------------------------------------- 5. 엑셀

def export_xlsx(path, rows, meta, has_master, scope_label):
    """openpyxl 로 실제 숫자 셀 엑셀을 쓴다. 개인정보 열은 없다."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    head_font, head_fill = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='1F3F68')

    def sheet(ws, header, data, widths, formats=None):
        ws.append(header)
        for c in ws[1]:
            c.font, c.fill, c.alignment = head_font, head_fill, Alignment(horizontal='center', vertical='center')
        for row in data:
            ws.append(row)
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = 'A1:' + get_column_letter(len(header)) + str(max(1, len(data) + 1))
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        for col, fmt in (formats or {}).items():
            for cell in ws[col][1:]:
                cell.number_format = fmt

    ws1 = wb.active
    ws1.title = '호실별 출입현황'
    sheet(ws1, ['건물명', '호실', '총출입횟수', '주간평균출입횟수', '자료상태'],
          [[r['building'], r['room'], r['total'], r['weekly'], r['status']] for r in rows], [22, 12, 14, 18, 26],
          {'C': '#,##0', 'D': '0.0000'})
    ws2 = wb.create_sheet('건물별 요약')
    na = 'N/A'
    summ = building_summary(rows, has_master)
    sheet(ws2, ['건물명', '목록상 전체 호실 수', '기록 있는 호실 수', '기록 있으나 목록에 없는 호실 수', '0건 호실 수', '총 출입횟수'],
          [[s['building'], na if s['master_rooms'] is None else s['master_rooms'], s['recorded_rooms'],
            na if s['recorded_not_in_master'] is None else s['recorded_not_in_master'], na if s['zero_rooms'] is None else s['zero_rooms'], s['total']] for s in summ],
          [22, 18, 16, 26, 12, 14], {'F': '#,##0'})
    ws3 = wb.create_sheet('분석 검증')
    ws3.append(['항목', '값'])
    for c in ws3[1]:
        c.font, c.fill = head_font, head_fill
    for k, v in meta:
        ws3.append([k, v])
    ws3.column_dimensions['A'].width = 34
    ws3.column_dimensions['B'].width = 100
    for row in ws3.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical='top')
        if isinstance(row[1].value, int):
            row[1].number_format = '#,##0'
    ws3.freeze_panes = 'A2'
    tmp = Path(str(path) + '.part')
    wb.save(tmp)
    tmp.replace(path)
    return path


def verification_meta(run, scope_label, filter_desc, rows):
    """'분석 검증' 시트 내용. 개인정보(사용자명·사원번호·카드데이터)는 넣지 않는다."""
    s, c, rc = run['summary'], run['summary'].get('처리건수', {}), run['reconcile']
    mi = run.get('master_info')
    meta = [
        ('내보내기 범위', scope_label + (f' — {filter_desc}' if filter_desc else '')),
        ('포함 행 수', len(rows)), ('포함 행 총출입 합계', sum(r['total'] for r in rows)),
        ('원본 파일명', run['source_name']), ('원본 크기(바이트)', run['source_size']),
        ('분석시작일', run['start']), ('분석종료일', run['end']),
        ('포함일수', (run.get('period') or {}).get('days', '')),
        ('주수', run['weeks']),
        ('분모선택(자동/수동)', ('자동(포함일수÷7)' if (run.get('period') or {}).get('mode') == 'auto' else '수동 고정(자동 계산 아님)') if run.get('period') else '수동 고정'),
        ('기간 판정 기준', "원본 '일시'의 날짜 부분으로 시작일·종료일 양 끝 포함(시간대 변환 없음, 원본 시스템 현지 시각)"),
        ('수집가능일자범위(원본 실제 기록)', (f"{run['dates']['first']} ~ {run['dates']['last']}" if run.get('dates') and run['dates'].get('first') else '확인 불가')),
        ('기간 수집범위 확인', ((run.get('coverage') or {}).get('message') or '선택 기간이 원본 기록 범위 안에 있음') if run.get('coverage') else '확인 안 함'),
        ('원본전체', c.get('원본전체', 0)), ('기간외 건수', c.get('기간외', 0)), ('일시확인필요', c.get('일시확인필요', 0)),
        ('기간내_인증실패', c.get('인증실패또는불명', 0)), ('기간내_필수근무자(순찰 포함)', c.get('필수근무자또는순찰', 0)),
        ('기간내_공용문또는미분류', c.get('호실미확정', 0)), ('기간내_호실인정', c.get('호실집계인정', 0)),
        ('그중 건물명 자동추출 인정', c.get('건물명자동추출_인정', 0)),
        ('검산: 원본 = 인정 + 제외', '일치' if rc['balance_ok'] else '불일치'),
        ('검산: 인정 = 호실별 합계', '일치' if rc['room_sum_ok'] else '불일치'),
        ('검산: 호실별 합계 = 건물별 합계', '일치' if rc['building_sum_ok'] else ('불일치' if rc['building_sum_ok'] is False else '건물별 집계 없음')),
        ('인정 고유 호실 수', s.get('인정된고유호실', 0)), ('인식 건물 수', s.get('인정된건물수', 0)),
        ('정제 기준', 'v4.2 AUTO 엔진(clean_access.py, 수정 없음) SHA-256 ' + ENGINE_SHA256['clean_access.py'][:16] + '…'),
        ('공간정보', (run['master_name'] + f" — 목록 호실 {mi['master_rooms']}개(중복 {mi['duplicates']}행 제거), 기록 없음 호실 {mi['zero_rooms_added']}개 추가") if mi else '등록 안 함(기록 없는 호실은 알 수 없음)'),
        ('분석 시각', run['finished_at']), ('결과 식별자', run['run_id']),
    ]
    notes = [
        '출입횟수는 인증 성공 이벤트 수이며 고유 인원 수나 점유 시간이 아님. 같은 사람이 여러 번 출입하면 각각 1회로 셈',
        '공동 출입장치 기록은 출입문명에 적힌 대표 호실로 귀속(단독 점유 확정 아님)',
        '정문·현관·785i 등 공용문, DUMMY·UNKNOWN·테스트, 필수근무자·순찰, 인증 실패는 호실 집계에서 제외',
        "'기록 없음(장치 유무 확인)'은 공간 미사용 확정이 아님: 출입장치 미설치·미연동, 현관만 통과, 무기록 사용 가능",
        '이 자료는 공간실사 사전 참고자료이며 유휴공간·회수 대상을 자동으로 확정하지 않음',
    ]
    cov = run.get('coverage') or {}
    if run.get('coverage') and not cov.get('covered'):
        notes.insert(0, '검증 주의: ' + cov.get('message', '') + " 공간정보로 추가한 0건 호실은 '기간 수집범위 확인 필요'로 표시함")
    if (run.get('period') or {}).get('mode') == 'manual':
        notes.insert(0, '주간 평균은 수동 고정 주수로 나눈 값(과거 결과 비교용, 달력 기준 자동 계산 아님)')
    if c.get('원본전체', 0) == EXCEL_ROW_LIMIT:
        notes.insert(0,'원본 행 수가 1,048,575행으로 Excel 시트 최대 행 수와 같음: 내보내기 과정에서 잘렸을 가능성 확인 필요(누락 확정 아님)')
    if mi:
        notes.append('공간정보 기준일과 출입기록 분석기간이 다르면 그 사이 호실 변경이 반영되지 않았을 수 있음(시점 차이)')
        if mi['master_buildings_without_records']:
            notes.append('공간정보 건물 중 출입기록이 하나도 연결되지 않은 건물(건물명 표기 차이 가능, 자동으로 합치지 않음): ' + ', '.join(mi['master_buildings_without_records']))
        if mi['record_buildings_not_in_master']:
            notes.append('출입기록 건물 중 공간정보에 없는 건물명: ' + ', '.join(mi['record_buildings_not_in_master']))
    meta += [('한계 및 참고 ' + str(i + 1), n) for i, n in enumerate(notes)]
    return meta
