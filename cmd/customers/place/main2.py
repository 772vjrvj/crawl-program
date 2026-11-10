import time
from datetime import datetime

import requests


# ============================================================
# 설정
# ============================================================

# 로컬 서버 주소
BASE_URL = "http://localhost"

# 테스트할 감지 대상 API
# 실제 화면에서 정상적으로 호출되는 URL을 입력하세요.
# 검색 조건이 필수라면 ? 뒤에 함께 입력하면 됩니다.
API_PATH = "/user/place/rest/select-all-search"

# 브라우저 개발자 도구의 Request Headers에서 확인한 Cookie 값
# 예시: "JSESSIONID=ABC123; userInfo=XYZ"
COOKIE = "Idea-db0e0afb=8fcc7090-2f57-4168-b566-4bf1e011f87a; userInfo=eyJlbXBOYW1lIjoi7YWM7Iqk7YSwIiwicm9sZXMiOiJST0xFX0FETUlOIiwidXNlcm5hbWUiOiJtYXN0ZXJhIn0=; JSESSIONID=5BA9022C695118BA5E611E427A730EC8"


# 5초 이내 30건 기준을 확인하기 위한 요청 횟수
REQUEST_COUNT = 35

# 요청 사이 대기 시간
# 0.05초 = 50ms
REQUEST_INTERVAL = 0.05

# 개별 요청의 최대 대기 시간
REQUEST_TIMEOUT = 10


def main():
    if COOKIE == "여기에_쿠키_전체_값_입력":
        print("❌ COOKIE 변수에 로그인 쿠키를 먼저 입력해주세요.")
        return

    url = BASE_URL.rstrip("/") + API_PATH

    headers = {
        "Cookie": COOKIE,
        "Accept": "application/json, text/plain, */*",
    }

    # Session을 사용해 연결을 재사용합니다.
    session = requests.Session()
    session.headers.update(headers)

    print("=" * 70)
    print("요청 차단 테스트 시작")
    print("=" * 70)
    print(f"요청 URL   : {url}")
    print(f"요청 횟수  : 최대 {REQUEST_COUNT}건")
    print(f"요청 간격  : {REQUEST_INTERVAL}초")
    print(f"시작 시간  : {datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 70)

    start_time = time.monotonic()
    blocked = False

    try:
        for number in range(1, REQUEST_COUNT + 1):
            request_start = time.monotonic()

            try:
                response = session.get(
                    url,
                    timeout=REQUEST_TIMEOUT,
                    # 로그인 페이지로 이동되는지 확인하기 위해 자동 이동을 끕니다.
                    allow_redirects=False,
                )

                elapsed = time.monotonic() - start_time
                request_duration = time.monotonic() - request_start

                print(
                    f"[{number:02d}회] "
                    f"상태코드={response.status_code} | "
                    f"전체경과={elapsed:.2f}초 | "
                    f"응답시간={request_duration:.2f}초"
                )

                # 감지 코드가 차단하면 429를 반환합니다.
                if response.status_code == 429:
                    blocked = True

                    print()
                    print("🚫 요청이 차단되었습니다.")
                    print(f"응답 내용   : {response.text}")
                    print(f"재시도 대기 : {response.headers.get('Retry-After', '없음')}초")
                    break

                # 로그인 화면 등으로 이동하면 쿠키나 인증 상태를 확인합니다.
                if 300 <= response.status_code < 400:
                    print()
                    print("⚠️ 리다이렉트 응답이 발생했습니다.")
                    print(f"이동 주소: {response.headers.get('Location', '없음')}")
                    print("로그인 쿠키가 유효한지 확인해주세요.")
                    break

                # 인증 또는 접근 권한이 없는 경우 중단합니다.
                if response.status_code in (401, 403):
                    print()
                    print("⚠️ 인증 또는 권한 문제가 발생했습니다.")
                    print("로그인 쿠키와 계정 권한을 확인해주세요.")
                    break

            except requests.RequestException as error:
                print()
                print(f"❌ 요청 실패: {error}")
                break

            # 마지막 요청 후에는 기다리지 않습니다.
            if number < REQUEST_COUNT:
                time.sleep(REQUEST_INTERVAL)

    finally:
        session.close()

    total_elapsed = time.monotonic() - start_time

    print()
    print("=" * 70)
    print("테스트 종료")
    print("=" * 70)
    print(f"총 경과 시간: {total_elapsed:.2f}초")

    if blocked:
        print("결과: ✅ 429 응답으로 차단 확인")
    else:
        print("결과: ⚠️ 429 차단 응답을 확인하지 못했습니다.")
        print("기능 활성화 여부, 쿠키, URL, 요청 속도를 확인해주세요.")

    print("=" * 70)


if __name__ == "__main__":
    main()