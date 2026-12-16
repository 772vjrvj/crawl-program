"""KRX 과거 전종목 시세를 DB 입력용 CSV로 수집합니다. DB에는 접속하지 않습니다."""
import csv
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from getpass import getpass
from pathlib import Path

import requests

START_DATE = '20260910'
END_DATE = '20261110'
SLEEP_SEC = 0.5
OUTPUT_FILE = Path('krx_history_20260910_20261110.csv')
REPORT_FILE = Path('krx_history_20260910_20261110_report.csv')
URL = 'https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd'
FIELDS = ['TRD_DD', 'ISU_SRT_CD', 'ISU_CD', 'ISU_ABBRV', 'MKT_NM',
          'SECT_TP_NM', 'TDD_CLSPRC', 'FLUC_TP_CD', 'CMPPREVDD_PRC',
          'FLUC_RT', 'TDD_OPNPRC', 'TDD_HGPRC', 'TDD_LWPRC', 'ACC_TRDVOL',
          'ACC_TRDVAL', 'MKTCAP', 'LIST_SHRS', 'MKT_ID', 'CREATED_AT',
          'UPDATED_AT', 'CRAWL_TYPE', 'REMARK']
NUMERIC_FIELDS = {'TDD_CLSPRC', 'CMPPREVDD_PRC', 'FLUC_RT', 'TDD_OPNPRC',
                  'TDD_HGPRC', 'TDD_LWPRC', 'ACC_TRDVOL', 'ACC_TRDVAL',
                  'MKTCAP', 'LIST_SHRS'}
EXPECTED_MARKETS = {'STK', 'KSQ', 'KNX'}


def dates():
    current = datetime.strptime(START_DATE, '%Y%m%d').date()
    last = datetime.strptime(END_DATE, '%Y%m%d').date()
    while current <= last:
        yield current
        current += timedelta(days=1)


def fetch(session, day):
    payload = {'bld': 'dbms/MDC/STAT/standard/MDCSTAT01501', 'locale': 'ko_KR',
               'mktId': 'ALL', 'trdDd': day, 'share': '1', 'money': '1',
               'csvxls_isNo': 'false'}
    response = session.post(URL, data=payload, timeout=(10, 30), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f'HTTP {response.status_code}: 로그인 상태 또는 접근 여부 확인')
    try:
        data = response.json()
    except ValueError as exc:
        raise ValueError('JSON 응답이 아닙니다. 로그인 세션을 확인하세요.') from exc
    if not isinstance(data, dict) or not isinstance(data.get('OutBlock_1'), list):
        raise ValueError('정상 시세 목록(OutBlock_1)이 없는 응답입니다.')
    return data['OutBlock_1']


def transform(rows, day):
    counters = Counter()
    codes = set()
    converted = []
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    for source in rows:
        if not isinstance(source, dict):
            raise ValueError('종목 응답 형식 오류')
        code = str(source.get('ISU_SRT_CD') or '').strip()
        market = str(source.get('MKT_ID') or '').strip()
        if not code or market not in EXPECTED_MARKETS:
            raise ValueError(f'종목코드 또는 시장구분 오류: {code}, {market}')
        if code in codes:
            raise ValueError(f'종목코드 중복: {code}')
        codes.add(code)
        counters[market] += 1
        row = {}
        for field in FIELDS:
            raw = source.get(field)
            value = '' if raw is None else str(raw).strip()
            if field in NUMERIC_FIELDS:
                value = value.replace(',', '')
            row[field] = value
        row.update(TRD_DD=day, CREATED_AT=stamp, UPDATED_AT=stamp,
                   CRAWL_TYPE='KRX', REMARK='')
        converted.append(row)
    if set(counters) != EXPECTED_MARKETS:
        raise ValueError(f'시장이 누락된 응답: {dict(counters)}')
    return converted, counters


def main():
    if OUTPUT_FILE.exists() or REPORT_FILE.exists():
        print('출력 파일이 이미 있습니다. 덮어쓰지 않으므로 파일을 옮기거나 파일명을 바꿔주세요.')
        return 1
    cookie = getpass('KRX 로그인 후 복사한 Cookie: ').strip()
    if not cookie:
        print('Cookie가 비어 있습니다.')
        return 1
    session = requests.Session()
    session.headers.update({'Accept': 'application/json, text/javascript, */*; q=0.01',
        'Accept-Language': 'ko-KR,ko;q=0.9',
        'Origin': 'https://data.krx.co.kr',
        'Referer': 'https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201020101',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36',
        'X-Requested-With': 'XMLHttpRequest', 'Cookie': cookie})
    del cookie
    failed = False
    try:
        with OUTPUT_FILE.open('x', encoding='utf-8-sig', newline='') as out, REPORT_FILE.open('x', encoding='utf-8-sig', newline='') as report:
            writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator='\n')
            writer.writeheader()
            report_writer = csv.DictWriter(report, fieldnames=['date', 'status', 'total', 'STK', 'KSQ', 'KNX', 'note'], lineterminator='\n')
            report_writer.writeheader()
            for day in dates():
                key = day.strftime('%Y%m%d')
                if day.weekday() >= 5:
                    report_writer.writerow({'date': key, 'status': 'WEEKEND_SKIPPED', 'note': '주말 미조회'})
                    print(f'{key}: 주말 미조회')
                    continue
                try:
                    rows = fetch(session, key)
                    if not rows:
                        report_writer.writerow({'date': key, 'status': 'EMPTY_UNVERIFIED', 'note': '휴장 또는 응답 확인 필요'})
                        report.flush()
                        print(f'{key}: 빈 응답 - 휴장 여부 확인 필요')
                        continue
                    output, counts = transform(rows, key)
                    writer.writerows(output)
                    out.flush()
                    report_writer.writerow({'date': key, 'status': 'OK', 'total': len(output),
                                            'STK': counts['STK'], 'KSQ': counts['KSQ'], 'KNX': counts['KNX']})
                    report.flush()
                    print(f'{key}: {len(output)}건 / STK={counts["STK"]}, KSQ={counts["KSQ"]}, KNX={counts["KNX"]}')
                except (requests.RequestException, ValueError, OSError) as exc:
                    # 예외에 요청 헤더나 쿠키가 포함되지 않도록 상세 본문을 기록하지 않는다.
                    report_writer.writerow({'date': key, 'status': 'ERROR', 'note': type(exc).__name__})
                    report.flush()
                    print(f'{key}: 오류({type(exc).__name__}) - 수집을 중단합니다. 인증 상태를 확인하세요.')
                    failed = True
                    break
                time.sleep(SLEEP_SEC)
    finally:
        session.close()
    print(f'데이터 파일: {OUTPUT_FILE.resolve()}')
    print(f'확인 파일: {REPORT_FILE.resolve()}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
