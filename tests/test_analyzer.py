"""자동 테스트: python -m unittest discover -s tests -v  (프로젝트 폴더에서, .venv 의 python 사용)"""
import http.client
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyzer_core as core  # noqa: E402
import fixtures  # noqa: E402

ZIP = Path(r'D:\HY공간실사\HYU_SPACE_ACCESS_CLEANER_AUTO_V42.zip')


def load_engine_module():
    spec = importlib.util.spec_from_file_location('v42_engine', core.ENGINE_DIR / 'clean_access.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EngineIdentity(unittest.TestCase):
    def test_engine_files_equal_zip_original(self):
        self.assertEqual(core.check_engine(), [])
        if not ZIP.exists():
            self.skipTest('ZIP 원본 없음')
        with zipfile.ZipFile(ZIP) as z:
            for name in core.ENGINE_FILES:
                self.assertEqual(z.read('HYU_SPACE_ACCESS_CLEANER_AUTO/' + name), (core.ENGINE_DIR / name).read_bytes(), name)

    def test_door_rules_from_unmodified_engine(self):
        eng = load_engine_module()
        cfg = json.loads((core.ENGINE_DIR / 'config.json').read_text(encoding='utf-8-sig'))
        names = eng.building_table(cfg)
        ok = {'제1공학관출입(111)': ('제1공학관', '111'), '융합교육관4F_410': ('융합교육관', '410'), '제4공학관B105': ('제4공학관', 'B105'),
              '5공학관출입(201)': ('제5공학관', '201'), '학생복지관1층101-3호_외부': ('학생복지관', '101-3')}
        for door, (b, r) in ok.items():
            st, bb, rr = eng.interpret_door(door, names)
            self.assertEqual((st, bb, rr), ('호실인정', b, r), door)
        for door in ['제1공학관정문', '융합교육관현관', '제2공학관785i', 'DUMMY_01', 'UNKNOWN']:
            st, _, _ = eng.interpret_door(door, names)
            self.assertNotIn(st, ('호실인정', '건물명자동추출'), door)

    def test_engine_change_is_refused(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            fake = tmp / 'engine'
            shutil.copytree(core.ENGINE_DIR, fake)
            (fake / 'config.json').write_text('{}', encoding='utf-8')
            old = core.ENGINE_DIR
            core.ENGINE_DIR = fake
            try:
                self.assertTrue(core.check_engine())
                with self.assertRaises(core.AnalysisError):
                    core.run_engine(tmp / 'x.csv', tmp, core.parse_date('2026-03-01', 's'), core.parse_date('2026-08-31', 'e'), 26)
            finally:
                core.ENGINE_DIR = old
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.src = cls.tmp / 'access.csv'
        cls.n = fixtures.write_csv(cls.src)
        cls.master = cls.tmp / 'master.csv'
        fixtures.write_master_csv(cls.master)
        t = time.time()
        cls.summary, cls.rooms, cls.buildings = core.run_engine(cls.src, cls.tmp / 'w', core.parse_date('2026-03-01', 's'), core.parse_date('2026-08-31', 'e'), 26)
        cls.seconds = time.time() - t

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_100k_rows_counts_and_balance(self):
        self.assertGreaterEqual(self.n, 100000)
        c = self.summary['처리건수']
        for k, v in fixtures.EXPECTED_COUNTS.items():
            self.assertEqual(c.get(k, 0), v, k)
        got = {(r['building'], r['room']): r['total'] for r in self.rooms}
        self.assertEqual(got, fixtures.EXPECTED_ROOMS)
        rows, _ = core.build_dataset(self.rooms, 26)
        rc = core.reconcile(self.summary, rows, self.buildings)
        self.assertTrue(rc['balance_ok'] and rc['room_sum_ok'] and rc['building_sum_ok'], rc)
        self.assertFalse((self.tmp / 'w' / 'engine_output' / '01_정제기록.csv').exists(), '사용자명이 든 중간 파일은 지운다')

    def test_mode_a_no_invented_zero_rooms(self):
        rows, info = core.build_dataset(self.rooms, 26)
        self.assertIsNone(info)
        self.assertTrue(all(r['total'] > 0 for r in rows), '공간정보 없이 0건 호실을 만들지 않음')
        z, notice = core.apply_filters(rows, False, weekly='zero')
        self.assertEqual(z, [])
        self.assertEqual(notice, core.NO_MASTER_ZERO_NOTICE)
        lt1, _ = core.apply_filters(rows, False, weekly='lt1')
        self.assertEqual([(r['building'], r['room']) for r in lt1], [('제3공학관', '305')], '1/26주 = 0.038 은 주 1회 미만, 정확히 1.0 은 제외')
        self.assertAlmostEqual(lt1[0]['weekly'], 1 / 26)
        s = core.building_summary(rows, False)
        self.assertTrue(all(b['master_rooms'] is None and b['zero_rooms'] is None for b in s), '목록 없으면 N/A')

    def test_mode_b_master_zero_rooms(self):
        m = core.master_rooms(core.load_master(self.master))
        keys = [k for k, _, _ in m[0]]
        self.assertEqual(m[1]['duplicates'], 1)
        self.assertIn('제1공학관|111', [k for k in keys])
        self.assertIn('제1공학관|B103', keys)
        self.assertIn('융합교육관|410', keys, '이미 410 이면 결합하지 않음')
        self.assertIn('학생복지관|101-3', keys)
        rows, info = core.build_dataset(self.rooms, 26, m)
        zero = [(r['building'], r['room']) for r in rows if r['total'] == 0]
        self.assertEqual(sorted(zero), sorted([('제1공학관', '112'), ('제1공학관', 'B103'), ('약학관', '101')]))
        self.assertTrue(all(r['status'] == core.STATUS_NONE for r in rows if r['total'] == 0))
        self.assertEqual(info['recorded_not_in_master'], 2, '제5공학관 201·제3공학관 305 는 목록에 없어도 그대로 유지')
        self.assertEqual(info['master_buildings_without_records'], ['약학관'])
        z, notice = core.apply_filters(rows, True, weekly='zero')
        self.assertEqual(len(z), 3)
        self.assertEqual(notice, '')
        self.assertNotIn(('제3공학관', '305'), [(r['building'], r['room']) for r in z], '1건은 주 0회가 아님')
        for b in core.building_summary(rows, True):
            in_master_recorded = sum(1 for r in rows if r['building'] == b['building'] and r['in_master'] and r['total'] > 0)
            self.assertEqual(b['master_rooms'], in_master_recorded + b['zero_rooms'], b['building'])
            self.assertEqual(b['recorded_rooms'], in_master_recorded + b['recorded_not_in_master'], b['building'])

    def test_master_file_released_after_reading(self):
        """Windows 에서 파일 핸들이 남으면 업로드 사본(관리자 성명 포함 공간대장)을 지울 수 없다."""
        from openpyxl import Workbook
        p = self.tmp / 'm.xlsx'
        wb = Workbook()
        ws = wb.active
        ws.title = '호실현황'
        ws.append(['건물명', '층', '호실', '관리자(정)'])
        ws.append(['제1공학관', '지상 01', '11', '가상관리자'])
        wb.save(p)
        self.assertEqual(len(core.load_master(p)), 1)
        p.unlink()  # 핸들이 열려 있으면 PermissionError
        self.assertFalse(p.exists())
        c = self.tmp / 'm2.csv'
        fixtures.write_master_csv(c)
        core.load_master(c)
        c.unlink()

    def test_filters_and_sort(self):
        rows, _ = core.build_dataset(self.rooms, 26)
        one, _ = core.apply_filters(rows, False, buildings=['제1공학관'])
        self.assertEqual([r['room'] for r in one], ['111'])
        q, _ = core.apply_filters(rows, False, q='b105')
        self.assertEqual([r['room'] for r in q], ['B105'])
        q2, _ = core.apply_filters(rows, False, q='101-3')
        self.assertEqual(len(q2), 1)
        desc, _ = core.apply_filters(rows, False, sort='weekly', direction='desc')
        self.assertEqual(desc[0]['room'], '111')
        self.assertEqual(core.natural_key('B2') < core.natural_key('B10'), True)

    def test_xlsx_filtered_matches_screen(self):
        from openpyxl import load_workbook
        rows, _ = core.build_dataset(self.rooms, 26, core.master_rooms(core.load_master(self.master)))
        flt, _ = core.apply_filters(rows, True, weekly='lt2')
        run = {'summary': self.summary, 'reconcile': core.reconcile(self.summary, rows, self.buildings), 'master_info': None, 'source_name': 'access.csv',
               'source_size': 1, 'start': '2026-03-01', 'end': '2026-08-31', 'weeks': 26.0, 'master_name': '', 'finished_at': 'now', 'run_id': 't'}
        p = self.tmp / 'f.xlsx'
        core.export_xlsx(p, flt, core.verification_meta(run, '필터 결과', 'weekly lt2', flt), True, '필터 결과')
        wb = load_workbook(p)
        ws = wb['호실별 출입현황']
        data = list(ws.iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(data), len(flt))
        self.assertEqual(sum(d[2] for d in data), sum(r['total'] for r in flt))
        self.assertIsInstance(data[0][2], int, '숫자 셀')
        self.assertTrue(all(isinstance(d[3], (int, float)) for d in data), '주간평균도 숫자 셀')
        self.assertAlmostEqual([d for d in data if d[1] == '305'][0][3], 1 / 26, places=9, msg='반올림하지 않은 원 수치')
        self.assertEqual(ws.freeze_panes, 'A2')
        self.assertTrue(ws.auto_filter.ref)
        self.assertEqual([s for s in wb.sheetnames], ['호실별 출입현황', '건물별 요약', '분석 검증'])
        text = json.dumps([list(r) for r in wb['분석 검증'].iter_rows(values_only=True)], ensure_ascii=False)
        self.assertNotIn('가상사용자', text)
        self.assertNotIn('CARD', text)

    def test_cp949_and_bad_header(self):
        p = self.tmp / 'cp949.csv'
        fixtures.write_csv(p, encoding='cp949', plan=[(10, '제1공학관출입(111)', '공과대학', '일반', '성공', '2026-03-16 09:00:00')])
        self.assertEqual(core.check_source(p)[0], 'cp949')
        s, rooms, _ = core.run_engine(p, self.tmp / 'w2', core.parse_date('2026-03-01', 's'), core.parse_date('2026-08-31', 'e'), 26)
        self.assertEqual(rooms, [{'building': '제1공학관', 'room': '111', 'total': 10}])
        bad = self.tmp / 'agg.csv'
        bad.write_text('\ufeff건물명,호실,총출입횟수,주간평균출입횟수\n제1공학관,111,1,0.1\n', encoding='utf-8')
        with self.assertRaises(core.AnalysisError):
            core.check_source(bad)

    def test_input_validation(self):
        for bad in ['2026-02-30', '2026-13-01', '', 'abc']:
            with self.assertRaises(core.AnalysisError):
                core.parse_date(bad, '시작일')
        self.assertEqual(core.parse_date('20260301', 's').isoformat(), '2026-03-01')
        for bad in ['0', '-1', 'x', 'nan']:
            with self.assertRaises(core.AnalysisError):
                core.parse_weeks(bad)


class Http(unittest.TestCase):
    """실제 로컬 서버를 띄워 업로드 → 분석 → 조회 → 엑셀 다운로드까지 HTTP 로 확인한다."""

    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.tmp = Path(tempfile.mkdtemp())
        server.WORK = cls.tmp / '_work'
        server.WORK.mkdir()
        server.CONFIG['results'] = cls.tmp / 'results'
        cls.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.CONFIG['port'] = cls.httpd.server_address[1]
        server.SERVER['httpd'] = cls.httpd
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.src = cls.tmp / 'access.csv'
        fixtures.write_csv(cls.src)
        cls.master = cls.tmp / 'master.csv'
        fixtures.write_master_csv(cls.master)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection('127.0.0.1', self.server.CONFIG['port'], timeout=60)
        h = {'Host': host or '127.0.0.1:%d' % self.server.CONFIG['port'], 'X-Analyzer-Token': self.server.CONFIG['token']}  # v1.1: 세션 토큰
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def upload(self, kind, path):
        r, d = self.req('POST', '/api/upload?kind=' + kind, path.read_bytes(), {'X-Analyzer': '1', 'X-File-Name': urllib.parse.quote(path.name)})
        return json.loads(d)

    def test_guards(self):
        r, _ = self.req('GET', '/', host='evil.example:80')
        self.assertEqual(r.status, 403)
        r, _ = self.req('POST', '/api/cancel', b'{}')
        self.assertEqual(r.status, 403, 'X-Analyzer 헤더 없는 POST 거부')
        r, d = self.req('GET', '/')
        self.assertEqual(r.status, 200)
        self.assertIn("default-src 'self'", r.getheader('Content-Security-Policy'))
        self.assertNotIn(b'http://', d.replace(b'http://127.0.0.1', b''), '외부 주소 없음')
        j = self.upload('source', self.master)
        self.assertFalse(j['ok'], '공간정보 파일을 출입기록 칸에 넣으면 거부')

    def test_end_to_end(self):
        s = self.upload('source', self.src)
        self.assertTrue(s['ok'], s)
        m = self.upload('master', self.master)
        self.assertTrue(m['ok'], m)
        r, d = self.req('POST', '/api/analyze', json.dumps({'source_id': s['id'], 'master_id': m['id'], 'start': '2026-03-01', 'end': '2026-08-31', 'weeks': '26'}).encode(), {'X-Analyzer': '1'})
        self.assertTrue(json.loads(d)['ok'], d)
        for _ in range(240):
            job = json.loads(self.req('GET', '/api/job')[1])['job']
            if job['state'] != 'running':
                break
            time.sleep(0.25)
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual(list((self.tmp / '_work').iterdir()), [], '업로드 사본·중간 파일 삭제')
        rid = job['run_id']
        summ = json.loads(self.req('GET', '/api/run/%s/summary' % rid)[1])['run']
        self.assertEqual(summ['counts']['원본전체'], 115387)
        self.assertIn('제1공학관', summ['buildings'])
        q = 'b=%s&weekly=lt5&q=&sort=building&dir=asc' % urllib.parse.quote('제1공학관')
        rows = json.loads(self.req('GET', '/api/run/%s/rows?%s' % (rid, q))[1])
        self.assertEqual([x['room'] for x in rows['rows']], ['112', 'B103'], '제1공학관 전체 중 주 5회 미만')
        r, x = self.req('GET', '/api/run/%s/export?scope=filtered&%s' % (rid, q))
        self.assertEqual(r.status, 200)
        self.assertIn('_%ED%95%84%ED%84%B0%EA%B2%B0%EA%B3%BC', r.getheader('Content-Disposition'), '파일명에 _필터결과')
        from openpyxl import load_workbook
        p = self.tmp / 'dl.xlsx'
        p.write_bytes(x)
        data = list(load_workbook(p)['호실별 출입현황'].iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(data), rows['total'])
        self.assertEqual(sum(v[2] for v in data), rows['sum_total'])
        r, x = self.req('GET', '/api/run/%s/export?scope=all' % rid)
        p.write_bytes(x)
        self.assertEqual(load_workbook(p)['호실별 출입현황'].max_row - 1, summ['rows_total'])
        z = json.loads(self.req('GET', '/api/run/%s/rows?weekly=zero' % rid)[1])
        self.assertEqual(z['total'], 3)
        saved = list(Path(summ['outdir']).iterdir())
        self.assertTrue(any(f.name.endswith('.xlsx') for f in saved))
        self.assertFalse(any('정제기록' in f.name for f in saved))
        self.assertNotIn('가상사용자', (Path(summ['outdir']) / '집계결과.json').read_text(encoding='utf-8'))

    def test_bad_inputs_and_cancel(self):
        s = self.upload('source', self.src)
        r, d = self.req('POST', '/api/analyze', json.dumps({'source_id': s['id'], 'start': '2026-08-31', 'end': '2026-03-01', 'weeks': '26'}).encode(), {'X-Analyzer': '1'})
        self.assertIn('빠릅니다', json.loads(d)['error'])
        r, d = self.req('POST', '/api/analyze', json.dumps({'source_id': s['id'], 'start': '2026-03-01', 'end': '2026-08-31', 'weeks': '0'}).encode(), {'X-Analyzer': '1'})
        self.assertIn('0보다', json.loads(d)['error'])
        r, d = self.req('POST', '/api/analyze', json.dumps({'source_id': s['id'], 'start': '2026-03-01', 'end': '2026-08-31', 'weeks': '26'}).encode(), {'X-Analyzer': '1'})
        self.assertTrue(json.loads(d)['ok'])
        self.req('POST', '/api/cancel', b'{}', {'X-Analyzer': '1'})
        for _ in range(240):
            job = json.loads(self.req('GET', '/api/job')[1])['job']
            if job['state'] != 'running':
                break
            time.sleep(0.25)
        self.assertIn(job['state'], ('cancelled', 'done'))
        if job['state'] == 'cancelled':
            self.assertEqual(job['run_id'], '', '취소하면 결과를 만들지 않음')


if __name__ == '__main__':
    unittest.main()
