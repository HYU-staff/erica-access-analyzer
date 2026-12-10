"""분석기 결과를 기존 v4.2 AUTO 출력(02_호실별집계.csv)과 호실 단위로 대조한다(로컬 전용, 개인정보 없음).

사용: .venv\\Scripts\\python.exe tools\\compare_with_v42.py <결과\\실행폴더\\집계결과.json> <v4.2 출력의 02_호실별집계.csv>
일치하면 종료코드 0, 하나라도 다르면 1(차이를 원인별로 출력).
"""
import csv
import json
import sys
from pathlib import Path


def main(run_json, v42_csv):
    run = json.loads(Path(run_json).read_text(encoding='utf-8'))
    ours = {(r['building'], r['room']): r['total'] for r in run['rows'] if r['total'] > 0}  # 공간정보로 추가한 0건 행은 비교 대상 아님
    with open(v42_csv, encoding='utf-8-sig', newline='') as fh:
        ref = {(r['건물명'], r['호실']): int(r['총출입횟수']) for r in csv.DictReader(fh)}
    only_ours = sorted(set(ours) - set(ref))
    only_ref = sorted(set(ref) - set(ours))
    diff = sorted(k for k in set(ours) & set(ref) if ours[k] != ref[k])
    zero_added = sum(1 for r in run['rows'] if r['total'] == 0)
    result = {
        'v42_rooms': len(ref), 'analyzer_recorded_rooms': len(ours), 'analyzer_zero_rows_from_master': zero_added,
        'v42_total': sum(ref.values()), 'analyzer_total': sum(ours.values()),
        'only_in_analyzer': only_ours[:20], 'only_in_v42': only_ref[:20], 'count_differences': [(k, ours[k], ref[k]) for k in diff[:20]],
        'identical': not only_ours and not only_ref and not diff,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['identical'] else 1


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
