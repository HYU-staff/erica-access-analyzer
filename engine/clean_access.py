#!/usr/bin/env python3
"""HYU-ERICA V4.2: stream a source access CSV, infer building/room from door name.
No master workbook or third-party modules are required.
"""
import argparse
import csv
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

DEFAULT_BUILDINGS = [
    '제1과학기술관', '제2과학기술관', '맞춤의약연구원',
    '제1공학관', '제2공학관', '제3공학관', '제4공학관', '제5공학관',
    '융합교육관', '국제문화관', '언론정보관', '디자인문화관', '디자인연구관',
    '디자인교육관', '실용음악관', '학생복지관', '인재1관', '인재2관',
    '인재3관', '기숙사교육동', '제1과학관', '제2과학관', '경상관',
    '약학대학', '약학대', '컨퍼런스홀', 'ERICA 컨벤션센터', '체육관',
    '창의관', '행복관', '복지관', '본관', '제1생활관', '제2생활관',
    '제3생활관', '제4생활관', '제5생활관', '생활관', '기숙사',
    '대학본관', '학연산클러스터지원센터', '산학연협력관', '라이언스홀',
]
# '출입' is deliberately NOT in this list.
COMMON_ENTRANCES = re.compile(
    r'정문|후문|현관|로비|경사로|자동문|주차|엘리베이터|계단|'
    r'수위실|식당동정문|편의점|출입구|승강기', re.I
)
ROOM_ID = r'(?:B\d{2,4}|\d{2,4})(?:-\d{1,3})?'
RE_ROOM = re.compile(rf'^{ROOM_ID}$', re.I)
RE_PAREN = re.compile(rf'^출입\(({ROOM_ID})\)$', re.I)
RE_FLOOR = re.compile(rf'^(?:\d{{1,2}}F|B\d{{1,2}}F)[_-]({ROOM_ID})(?:호)?(?:\(.*\))?$', re.I)
RE_PLAIN = re.compile(rf'^({ROOM_ID})(?:호)?(?:\(.*\))?$', re.I)
RE_SIMPLE = re.compile(rf'^출입\s*({ROOM_ID})(?:호)?$', re.I)
RE_OTHER_PAREN = re.compile(rf'^(.+?)출입\(({ROOM_ID})\)$', re.I)
RE_OTHER_FLOOR = re.compile(rf'^(.+?)(?:B?\d{{1,2}}F)[_-]({ROOM_ID})(?:호)?$', re.I)
RE_OTHER_PLAIN = re.compile(rf'^(.+?)(B\d{{2,4}}|\d{{3,4}})(?:호)?$', re.I)
DUMMY = re.compile(r'dummy|unknown|test|테스트|미등록|가상', re.I)
RE_TAIL_DUMMY = re.compile(r'^(?:출입)?\(?dummy\)?$', re.I)
# Explicit room number followed by a room label or a location qualifier.
# A suffix such as 101-3호_외부 is an individual room; '1층헬스장입구' is not.
RE_ROOM_QUALIFIED = re.compile(rf'^(?:\d{{1,2}}층)?({ROOM_ID})호(?:[_\-(].*)?$', re.I)
# Example: '제1공학관 F4 LS-5 408(학생회실)' (device position prefix)
RE_DEVICE_ROOM = re.compile(rf'^(?:F\d{{1,2}}|B\d{{1,2}}|\d{{1,2}}F)[_-]?(?:LS|LX|ES)-?\d{{1,2}}((?:B\d{{2,4}}|\d{{3,4}})(?:-\d{{1,3}})?)\([^)]*\)$', re.I)
# Example: '제5공학관418-1행정실' (named room after explicit number)
RE_ROOM_LABEL = re.compile(rf'^({ROOM_ID})(?:행정실|학생회실|연구실|실험실)$', re.I)
# Known labels that indicate an entrance, regardless of incidental floor / device numbers.
NONROOM_TRAITS = re.compile(r'옥상|옥탑|기계실|관리실|갱의실|입구|EV앞|출입통제|외곽|국제방향|좌측|우측|헬스장입구', re.I)



def txt(value):
    return str(value if value is not None else '').strip().replace('\ufeff', '')


def compact(value):
    return re.sub(r'\s+', '', txt(value))


def room_id(value):
    return compact(value).upper().removesuffix('호')


def iso_date(value):
    match = re.match(r'^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', txt(value))
    if not match:
        return None
    try:
        return dt.date(*(int(x) for x in match.groups()))
    except ValueError:
        return None


def source_encoding(path, forced):
    if forced:
        return forced
    with open(path, 'rb') as handle:
        sample = handle.read(1024 * 128)
    for candidate in ['utf-8-sig', 'cp949', 'euc-kr']:
        try:
            sample.decode(candidate)
            return candidate
        except UnicodeError:
            continue
    raise ValueError('CSV encoding detection failed; use --encoding cp949 or utf-8-sig')


def building_table(config):
    names = set(DEFAULT_BUILDINGS + config.get('건물명_추가', []))
    aliases = {compact(name).casefold(): name for name in names if compact(name)}
    for raw, canonical in config.get('건물별칭', {}).items():
        aliases[compact(raw).casefold()] = canonical
    return sorted(aliases.items(), key=lambda x: len(x[0]), reverse=True)


def interpret_door(door, buildings, extra_aliases=None):
    """Return (reason, building, room); master workbook is never required.

    Prefer known building names. Recover unregistered building names only when
    the suffix has an unambiguous room pattern; flag those separately.
    """
    raw = compact(door)
    if not raw:
        return '출입문명없음', '', ''
    if DUMMY.search(raw):
        return 'DUMMY_미등록', '', ''
    key = raw.casefold()
    match = next(((prefix, building) for prefix, building in buildings if key.startswith(prefix)), None)
    if match:
        prefix, building = match
        tail = raw[len(prefix):]
        if COMMON_ENTRANCES.search(tail) or '785i' in tail.casefold():
            return '공용출입문', building, ''
        for pattern in (RE_PAREN, RE_FLOOR, RE_PLAIN, RE_SIMPLE, RE_ROOM_QUALIFIED, RE_ROOM_LABEL, RE_DEVICE_ROOM):
            candidate = pattern.fullmatch(tail)
            if candidate:
                room = room_id(candidate.group(1))
                if RE_ROOM.fullmatch(room):
                    return '호실인정', building, room
        # Name variants: '본관(신축동)113호' and '학생복지관1층101-3호_외부'.
        if not NONROOM_TRAITS.search(tail):
            variant = re.fullmatch(rf'(?:\(신축동\))?(?:\d{{1,2}}층)?({ROOM_ID})호?(?:\([^)]*\))?', tail, re.I)
            if variant:
                return '호실인정', building, room_id(variant.group(1))
        return '호실형식미확정', building, ''
    # Do not pretend that a missing building prefix proves an exit is a room.
    # Recover only if the raw name has an explicit room-form suffix.
    for pattern in (RE_OTHER_PAREN, RE_OTHER_FLOOR, RE_OTHER_PLAIN):
        candidate = pattern.fullmatch(raw)
        if not candidate:
            continue
        building, room = candidate.group(1), room_id(candidate.group(2))
        # remove the connector ('출입') only as part of the matched suffix.
        building = building.strip(' _-')
        if not building or len(building) > 30 or COMMON_ENTRANCES.search(building):
            break
        if not RE_ROOM.fullmatch(room):
            break
        return '건물명자동추출', building, room
    # Recovered buildings where the door explicitly says '<building>_<room>호'.
    # Keep the auto-extraction review flag rather than claiming a verified building.
    candidate = re.fullmatch(rf'(.+?)[_\s]({ROOM_ID})호(?:\([^)]*\))?', raw, re.I)
    if candidate and not NONROOM_TRAITS.search(candidate.group(1)):
        building = candidate.group(1).strip(' _-')
        if building and len(building) <= 30 and not COMMON_ENTRANCES.search(building):
            return '건물명자동추출', building, room_id(candidate.group(2))
    if COMMON_ENTRANCES.search(raw) or '785i' in key:
        return '공용출입문_건물미매칭', '', ''
    return '건물미매칭', '', ''


def main():
    parser = argparse.ArgumentParser(description='ERICA V4.2 automatic room access cleaner')
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--weeks', type=float, required=True)
    parser.add_argument('--config', default=str(Path(__file__).with_name('config.json')))
    parser.add_argument('--encoding')
    args = parser.parse_args()
    source = Path(args.input).resolve()
    output = Path(args.output).resolve()
    if not source.is_file():
        raise ValueError(f'Input CSV missing: {source}')
    if output.exists() and any(output.iterdir()):
        raise ValueError(f'Output folder not empty: {output}')
    if args.weeks <= 0:
        raise ValueError('Weeks must be positive')
    start = dt.date.fromisoformat(args.start)
    end = dt.date.fromisoformat(args.end)
    if end < start:
        raise ValueError('End date before start date')
    config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
    names = building_table(config)
    excluded_org = [compact(x).casefold() for x in config.get('제외_조직명_포함문구', [])]
    excluded_user = [compact(x).casefold() for x in config.get('제외_사용자명_포함문구', [])]
    excluded_types = {compact(x).casefold() for x in config.get('제외_출입타입_일치', [])}
    output.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    room_totals = Counter()
    building_totals = Counter()
    building_rooms = {}
    cache = {}
    enc = source_encoding(source, args.encoding)
    with source.open('r', encoding=enc, newline='') as handle, \
         (output / '01_정제기록.csv').open('w', encoding='utf-8-sig', newline='') as target:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError('Missing CSV header')
        reader.fieldnames = [txt(col) for col in reader.fieldnames]
        required = ['일시', '사용자명', '조직명', '출입문명', '출입타입', '인증결과']
        missing = [col for col in required if col not in reader.fieldnames]
        if missing:
            raise ValueError(f'Missing input columns: {missing}')
        writer = csv.writer(target)
        writer.writerow(['사용자명', '건물명', '호실'])
        for i, row in enumerate(reader, start=1):
            counts['원본전체'] += 1
            date = iso_date(row.get('일시'))
            if date is None:
                counts['일시확인필요'] += 1
                continue
            if not start <= date <= end:
                counts['기간외'] += 1
                continue
            if compact(row.get('인증결과')).casefold() != '성공':
                counts['인증실패또는불명'] += 1
                continue
            org = compact(row.get('조직명')).casefold()
            user = compact(row.get('사용자명')).casefold()
            record_type = compact(row.get('출입타입')).casefold()
            if (any(k in org for k in excluded_org)
                or any(k in user for k in excluded_user)
                or record_type in excluded_types):
                counts['필수근무자또는순찰'] += 1
                continue
            door = txt(row.get('출입문명'))
            if door not in cache:
                cache[door] = interpret_door(door, names)
            status, building, room = cache[door]
            if status not in ('호실인정', '건물명자동추출'):
                counts['호실미확정'] += 1
                # Intentionally do not save ignored event or door data.
                continue
            if status == '건물명자동추출':
                counts['건물명자동추출_인정'] += 1
            writer.writerow([txt(row.get('사용자명')), building, room])
            room_totals[(building, room)] += 1
            building_totals[building] += 1
            building_rooms.setdefault(building, set()).add(room)
            counts['호실집계인정'] += 1
            if i % 250000 == 0:
                print(f'Processed: {i:,} rows', flush=True)

    def write_csv(name, header, content):
        with (output / name).open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(content)

    write_csv('02_호실별집계.csv',
              ['건물명', '호실', '총출입횟수', '주간평균출입횟수'],
              ([b, r, n, f'{n / args.weeks:.4f}']
               for (b, r), n in sorted(room_totals.items(), key=lambda item: (item[0][0], item[0][1]))))
    write_csv('03_건물별집계.csv',
              ['건물명', '인정호실수', '총출입횟수', '건물주간평균출입횟수'],
              ([b, len(building_rooms[b]), n, f'{n / args.weeks:.4f}']
               for b, n in sorted(building_totals.items())))
    result = {
        '버전': 'v4.2-auto', '원본': str(source), '분석기간': f'{start}~{end}',
        '평균산정주수': args.weeks, '입력인코딩': enc,
        '처리건수': dict(counts), '인정된고유호실': len(room_totals),
        '인정된건물수': len(building_totals),
        '집계기준': 'v4.2 출입문명 우선; 공간정보와 참고열 미사용',
        '설명': '공용문·DUMMY·필수근무자·인증실패·미확정 기록은 결과 CSV에 저장하지 않음',
        '주의': [
            '출입횟수는 인증 성공 이벤트 수이며 고유 인원수나 점유시간이 아님',
            '공동 출입문은 출입문명에 적힌 대표 호실로 귀속',
            '자동 추출 건물명은 실제 이름과 다른 경우가 있어 최초 검토 권장',
            '전체 원본이 1048575행인 경우 Excel 행수 제한에 따른 누락 여부 확인 필요'
        ],
    }
    (output / '04_실행요약.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    print('OUTPUT:', output, flush=True)

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
