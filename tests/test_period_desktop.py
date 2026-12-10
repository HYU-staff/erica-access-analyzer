"""v1.1: 가변 분석기간·자동 주수·수집범위 경고·세션 토큰·데스크톱 등록(원본 보존) 테스트. 모든 이름·카드값은 가짜."""
import csv
import datetime as dt
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyzer_core as core  # noqa: E402
import fixtures  # noqa: E402

D = dt.date.fromisoformat


def write_dated(path, events):
    """events: [(일시 문자열, 출입문명, 개수)]"""
    with open(path, 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(fixtures.HEADER)
        n = 0
        for when, door, count in events:
            for _ in range(count):
                n += 1
                w.writerow([when, '한양대학교', '공과대학', '가상사용자%04d' % (n % 50), 'T%05d' % n, door, 'CARD%06d' % n, '일반', '성공', '', ''])


# 범위 전날·시작일·종료일(마지막 1초)·다음 날 + 윤년·연도 교차 지점
EVENTS = [
    ('2026-03-31 23:59:59', '제1공학관출입(111)', 3),    # 4/1~4/10 의 전날
    ('2026-04-01 00:00:00', '제1공학관출입(111)', 5),    # 시작일 0시
    ('2026-04-05 12:00:00', '융합교육관4F_410', 7),
    ('2026-04-10 23:59:59', '제1공학관출입(111)', 11),   # 종료일 마지막 1초
    ('2026-04-11 00:00:00', '제1공학관출입(111)', 13),   # 다음 날 0시
    ('2026-04-28 09:00:00', '제4공학관B105', 2),
    ('2026-12-31 18:00:00', '제1공학관출입(111)', 4),    # 연도 교차
    ('2027-01-01 08:00:00', '제1공학관출입(111)', 6),
    ('2027-01-11 08:00:00', '제1공학관출입(111)', 8),
    ('2028-02-29 10:00:00', '융합교육관4F_410', 9),      # 윤년 2/29
    ('일시없음', '제1공학관출입(111)', 1),
]


class Period(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.src = cls.tmp / 'dated.csv'
        write_dated(cls.src, EVENTS)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_period(self, s, e, mode='auto', weeks=None):
        p = core.make_period(s, e, mode, weeks)
        summary, rooms, buildings = core.run_engine(self.src, self.tmp / ('w_' + s + e), p['start'], p['end'], p['weeks'])
        return p, summary['처리건수'], {(r['building'], r['room']): r['total'] for r in rooms}

    def test_date_inputs(self):
        self.assertEqual(core.parse_date('20260301', 's'), D('2026-03-01'))
        self.assertEqual(core.parse_date('2026-03-01', 's'), D('2026-03-01'))
        for bad, word in [('20260230', '달력에 없는'), ('202603', '형식'), ('2026-13-01', '달력에 없는'), ('', '입력하세요')]:
            with self.assertRaises(core.AnalysisError) as c:
                core.parse_date(bad, '분석 시작일')
            self.assertIn(word, str(c.exception), bad)
        for txt in ['20260301~20260831', '20260301 ~ 20260831', '2026-03-01 ~ 2026-08-31']:
            self.assertEqual(core.parse_period_text(txt), (D('2026-03-01'), D('2026-08-31')), txt)
        self.assertIsNone(core.parse_period_text('20260301'))
        with self.assertRaises(core.AnalysisError):
            core.make_period('20260831', '20260301')

    def test_weeks_auto_vs_manual(self):
        p = core.make_period('20260301', '20260831')
        self.assertEqual(p['days'], 184)
        self.assertAlmostEqual(p['weeks'], 184 / 7)
        self.assertAlmostEqual(22 / p['weeks'], 0.8370, places=4)
        m = core.make_period('20260301', '20260831', 'manual', 26)
        self.assertEqual((m['days'], m['weeks']), (184, 26))
        self.assertIn('자동 계산 아님', m['label'])
        for s, e, days in [('20260401', '20260410', 10), ('20260401', '20260401', 1), ('20260401', '20260407', 7), ('20260401', '20260428', 28),
                           ('20280228', '20280301', 3), ('20261220', '20270110', 22)]:
            p = core.make_period(s, e)
            self.assertEqual(p['days'], days, (s, e))
            self.assertAlmostEqual(p['weeks'], days / 7)
        self.assertEqual(core.xlsx_name(core.make_period('20260401', '20260430')), 'ERICA_공간출입현황_20260401_20260430_자동주수.xlsx')
        self.assertEqual(core.xlsx_name(core.make_period('20260301', '20260831', 'manual', 26), filtered=True, stamp='101500'),
                         'ERICA_공간출입현황_20260301_20260831_고정26주_필터결과_101500.xlsx')

    def test_boundaries_inclusive(self):
        p, c, rooms = self.run_period('20260401', '20260410')
        self.assertEqual(rooms, {('제1공학관', '111'): 5 + 11, ('융합교육관', '410'): 7}, '시작일 0시·종료일 23:59:59 포함, 전날·다음 날 제외')
        self.assertEqual(c['호실집계인정'], 23)
        self.assertEqual(c['일시확인필요'], 1)
        self.assertEqual(c['원본전체'], sum(n for _, _, n in EVENTS))
        self.assertEqual(c['기간외'], c['원본전체'] - 23 - 1, '기간 밖 기록은 모두 기간외')
        rows, _ = core.build_dataset([{'building': b, 'room': r, 'total': t} for (b, r), t in rooms.items()], p['weeks'])
        self.assertAlmostEqual([r for r in rows if r['room'] == '111'][0]['weekly'], 16 / (10 / 7))

    def test_one_day_seven_28_leap_year_cross(self):
        self.assertEqual(self.run_period('20260401', '20260401')[2], {('제1공학관', '111'): 5})
        self.assertEqual(self.run_period('20260410', '20260410')[2], {('제1공학관', '111'): 11})
        self.assertEqual(sum(self.run_period('20260401', '20260407')[2].values()), 12)
        self.assertEqual(sum(self.run_period('20260401', '20260428')[2].values()), 5 + 7 + 11 + 13 + 2)
        self.assertEqual(self.run_period('20280228', '20280301')[2], {('융합교육관', '410'): 9}, '윤년 2/29 포함')
        self.assertEqual(self.run_period('20261220', '20270110')[2], {('제1공학관', '111'): 4 + 6}, '연도 교차, 1/11 제외')

    def test_no_records_in_period_and_coverage(self):
        p, c, rooms = self.run_period('20300101', '20300131')
        self.assertEqual(rooms, {})
        self.assertEqual(c.get('호실집계인정', 0), 0, '엔진은 0건 항목을 생략함')
        dates = core.scan_dates(self.src, 'utf-8-sig')
        self.assertEqual((dates['first'], dates['last'], dates['unparsed'], dates['rows']), ('2026-03-31', '2028-02-29', 1, sum(n for _, _, n in EVENTS)))
        cov = core.coverage(p, dates)
        self.assertFalse(cov['covered'])
        self.assertIn('밖입니다', cov['message'])
        self.assertTrue(core.coverage(core.make_period('20260401', '20260410'), dates)['covered'])
        part = core.coverage(core.make_period('20280201', '20280331'), dates)
        self.assertFalse(part['covered'])
        self.assertIn('벗어난 날', part['message'])
        # 공간정보가 있어도 수집 범위가 모자라면 0건 호실에 '기간 수집범위 확인 필요'를 붙인다
        m = core.master_rooms(core.load_master(self._master()))
        rows, _ = core.build_dataset([], p['weeks'], m, covered=False)
        self.assertTrue(rows and all(r['status'] == core.STATUS_NONE_UNCOVERED for r in rows))
        rows2, _ = core.build_dataset([], p['weeks'], None, covered=False)
        self.assertEqual(rows2, [], '공간정보가 없으면 0건 호실을 만들지 않음')

    def _master(self):
        p = self.tmp / 'm.csv'
        if not p.exists():
            fixtures.write_master_csv(p)
        return p

    def test_verification_meta_fields(self):
        p = core.make_period('20260401', '20260410')
        summary, rooms, b = core.run_engine(self.src, self.tmp / 'wm', p['start'], p['end'], p['weeks'])
        rows, _ = core.build_dataset(rooms, p['weeks'])
        dates = core.scan_dates(self.src, 'utf-8-sig')
        run = {'summary': summary, 'reconcile': core.reconcile(summary, rows, b), 'master_info': None, 'source_name': 'x.csv', 'source_size': 1,
               'start': '2026-04-01', 'end': '2026-04-10', 'weeks': p['weeks'], 'period': {'days': 10, 'mode': 'auto'}, 'dates': dates,
               'coverage': core.coverage(p, dates), 'master_name': '', 'finished_at': 'now', 'run_id': 'r'}
        keys = [k for k, _ in core.verification_meta(run, '전체', '', rows)]
        for k in ['분석시작일', '분석종료일', '포함일수', '주수', '분모선택(자동/수동)', '수집가능일자범위(원본 실제 기록)', '기간외 건수', '기간내_호실인정', '기간내_인증실패', '기간내_필수근무자(순찰 포함)', '기간내_공용문또는미분류', '일시확인필요']:
            self.assertIn(k, keys)


class DesktopServer(unittest.TestCase):
    """데스크톱 모드: 원본은 그 자리에서 읽기만, 자동 저장 없음, 세션 토큰 필수, 기간만 바꿔도 다시 계산."""

    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.tmp = Path(tempfile.mkdtemp())
        cls.saved = (server.WORK, dict(server.CONFIG))
        server.start_server(port=0, results=None, work=cls.tmp / 'work', mode='desktop')
        cls.src = cls.tmp / '원본 폴더' / '출입 원본.csv'
        cls.src.parent.mkdir()
        write_dated(cls.src, EVENTS)
        cls.src_bytes = cls.src.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server(cleanup=True)
        cls.server.WORK, old = cls.saved
        cls.server.CONFIG.update(old)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, token=True, extra=None):
        c = http.client.HTTPConnection('127.0.0.1', self.server.CONFIG['port'], timeout=60)
        h = {'Host': '127.0.0.1:%d' % self.server.CONFIG['port'], 'X-Analyzer': '1'}
        if token:
            h['X-Analyzer-Token'] = self.server.CONFIG['token']
        h.update(extra or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        d = r.read()
        c.close()
        return r, d

    def analyze(self, start, end, mode='auto', weeks=''):
        reg = self.server.register_local('source', str(self.src))
        r, d = self.req('POST', '/api/analyze', json.dumps({'source_id': reg['id'], 'start': start, 'end': end, 'weeks_mode': mode, 'weeks': weeks}).encode())
        self.assertTrue(json.loads(d)['ok'], d)
        for _ in range(240):
            job = json.loads(self.req('GET', '/api/job')[1])['job']
            if job['state'] != 'running':
                break
            time.sleep(0.2)
        self.assertEqual(job['state'], 'done', job)
        return json.loads(self.req('GET', '/api/run/%s/summary' % job['run_id'])[1])['run']

    def test_token_required(self):
        r, _ = self.req('GET', '/api/status', token=False)
        self.assertEqual(r.status, 403)
        r, _ = self.req('POST', '/api/cancel', b'{}', token=False)
        self.assertEqual(r.status, 403)
        r, d = self.req('GET', '/')
        self.assertIn(self.server.CONFIG['token'].encode(), d, '토큰은 화면 meta 로만 전달')
        self.assertIn(b'content="desktop"', d)
        r, _ = self.req('GET', '/api/status', extra={'X-Analyzer-Token': 'wrong'})
        self.assertEqual(r.status, 403)
        r, _ = self.req('POST', '/api/shutdown', b'{}')
        self.assertEqual(json.loads(_)['ok'], False, '데스크톱은 창 닫기로만 종료')

    def test_original_untouched_and_period_recalculated(self):
        a = self.analyze('20260401', '20260410')
        self.assertTrue(self.src.exists() and self.src.read_bytes() == self.src_bytes, '사용자가 고른 원본은 지우거나 바꾸지 않음')
        self.assertEqual(list((self.tmp / 'work').iterdir()), [], '작업 폴더 비움')
        self.assertEqual(a['outdir'], '', '데스크톱은 자동 저장하지 않음')
        self.assertEqual(a['counts']['호실집계인정'], 23)
        self.assertEqual(a['period']['days'], 10)
        self.assertAlmostEqual(a['weeks'], 10 / 7)
        self.assertTrue(a['coverage']['covered'])
        self.assertTrue(a['reconcile']['date_scan_rows_ok'] and a['reconcile']['date_scan_unparsed_ok'] and a['reconcile']['balance_ok'])
        b = self.analyze('20260401', '20260428')
        self.assertEqual(b['counts']['호실집계인정'], 38, '같은 파일, 기간만 바꾸면 다시 계산')
        self.assertNotEqual(a['run_id'], b['run_id'])
        self.assertEqual(b['full_xlsx'], 'ERICA_공간출입현황_20260401_20260428_자동주수.xlsx')
        m = self.analyze('20260401', '20260428', 'manual', '4')
        self.assertEqual(m['counts']['호실집계인정'], 38, '수동 주수도 기록 필터는 같은 기간')
        self.assertEqual(m['weeks'], 4)
        self.assertEqual(m['full_xlsx'], 'ERICA_공간출입현황_20260401_20260428_고정4주.xlsx')
        out = self.analyze('20300101', '20300131')
        self.assertEqual(out['counts'].get('호실집계인정', 0), 0)
        self.assertFalse(out['coverage']['covered'])
        # 필터 결과 내보내기(데스크톱은 임시 파일로 만들어 보내고 바로 지움)
        r, x = self.req('GET', '/api/run/%s/export?scope=filtered&b=%s&weekly=all' % (b['run_id'], urllib.parse.quote('제1공학관')))
        self.assertEqual(r.status, 200)
        self.assertIn(urllib.parse.quote('_자동주수_필터결과'), r.getheader('Content-Disposition'))
        self.assertEqual([p for p in (self.tmp / 'work').iterdir()], [])

    def test_bridge_save_excel_and_cancel(self):
        from desktop_bridge import Bridge
        run = self.analyze('20260401', '20260410')
        target = self.tmp / '저장 위치' / '결과.xlsx'
        target.parent.mkdir()

        class FakeWindow:  # Windows 대화상자 대신 사용자가 고른 경로를 돌려주는 가짜 창(로직 시험용)
            def __init__(self, ans):
                self.ans = ans

            def create_file_dialog(self, *a, **k):
                return self.ans
        br = Bridge()
        br._window = FakeWindow(str(target))
        res = br.save_excel(run['run_id'], 'filtered', {'b': ['제1공학관'], 'weekly': 'all', 'q': '', 'sort': 'building', 'dir': 'asc'})
        self.assertTrue(res['ok'], res)
        self.assertEqual((res['rows'], res['total']), (1, 16))
        from openpyxl import load_workbook
        wb = load_workbook(target, read_only=True)
        meta = {r[0]: r[1] for r in wb['분석 검증'].iter_rows(min_row=2, values_only=True)}
        self.assertEqual((meta['분석시작일'], meta['분석종료일'], meta['포함일수']), ('2026-04-01', '2026-04-10', 10))
        self.assertIn('자동', meta['분모선택(자동/수동)'])
        wb.close()
        br._window = FakeWindow(None)
        self.assertTrue(br.save_excel(run['run_id'], 'all', {}).get('cancelled'), '저장 취소 → 파일 안 만듦')
        br._window = FakeWindow(str(self.tmp / '없는폴더' / 'x.xlsx'))
        self.assertFalse(br.save_excel(run['run_id'], 'all', {})['ok'], '쓸 수 없는 위치 → 한국어 오류')

    def test_desktop_helpers(self):
        import desktop_main as dm
        self.assertTrue(dm.webview2_version(), '이 PC에는 WebView2 가 설치되어 있음')
        os.environ['ERICA_TEST_NO_WEBVIEW2'] = '1'
        try:
            self.assertEqual(dm.webview2_version(), '')
        finally:
            del os.environ['ERICA_TEST_NO_WEBVIEW2']
        root = self.tmp / 'stale'
        (root / '999999_dead').mkdir(parents=True)
        (root / ('%d_me' % os.getpid())).mkdir()
        dm.cleanup_stale_work(root)
        self.assertEqual([p.name for p in root.iterdir()], ['%d_me' % os.getpid()])


if __name__ == '__main__':
    unittest.main()
