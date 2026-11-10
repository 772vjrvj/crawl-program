import json
import time

from src.utils.selenium_utils import SeleniumUtils


# =========================================================
# 설정
# =========================================================

PLACE_ID = "1229648516"

# blog: 블로그만
# place: 블로그 제외
# all: 전체
SOURCE_FLAG = "all"

# image: 이미지만
# video: 동영상만
# all: 전체
MEDIA_FLAG = "all"

OUTPUT_FILE = "photos.json"

URL = f"https://m.place.naver.com/place/{PLACE_ID}/photo"

# 새로운 응답이 없는 경우 최대 반복 횟수
MAX_NO_RESPONSE = 10


def main():
    # 설정값 확인
    if SOURCE_FLAG not in ("blog", "place", "all"):
        raise ValueError(
            "SOURCE_FLAG는 blog, place, all만 가능합니다."
        )

    if MEDIA_FLAG not in ("image", "video", "all"):
        raise ValueError(
            "MEDIA_FLAG는 image, video, all만 가능합니다."
        )

    selenium = SeleniumUtils(headless=False)

    driver = selenium.start_driver(
        view_mode="browser",
        window_size=(1920, 1080)
    )

    # 원본 URL 기준으로 중복 제거
    photos = {}

    try:
        # 페이지가 보내는 GraphQL 응답을 저장
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": """
                    window.photoResponses = [];

                    // GraphQL 응답에서 photoViewer 추출
                    function saveResponse(text) {
                        try {
                            const data = JSON.parse(text);

                            const items = Array.isArray(data)
                                ? data
                                : [data];

                            for (const item of items) {
                                const viewer = item?.data?.photoViewer;

                                if (viewer && Array.isArray(viewer.photos)) {
                                    window.photoResponses.push(viewer);
                                }
                            }
                        } catch (e) {}
                    }

                    // fetch 응답 후킹
                    const originalFetch = window.fetch;

                    window.fetch = async function(...args) {
                        const response = await originalFetch.apply(
                            this,
                            args
                        );

                        if (response.url.includes("/place/graphql")) {
                            response.clone()
                                .text()
                                .then(saveResponse)
                                .catch(() => {});
                        }

                        return response;
                    };

                    // XMLHttpRequest 응답 후킹
                    const originalOpen = XMLHttpRequest.prototype.open;
                    const originalSend = XMLHttpRequest.prototype.send;

                    XMLHttpRequest.prototype.open = function(
                        method,
                        url,
                        ...args
                    ) {
                        this.hookUrl = url;

                        return originalOpen.call(
                            this,
                            method,
                            url,
                            ...args
                        );
                    };

                    XMLHttpRequest.prototype.send = function(body) {
                        if (String(this.hookUrl).includes("/place/graphql")) {
                            this.addEventListener("load", function() {
                                try {
                                    saveResponse(this.responseText);
                                } catch (e) {}
                            });
                        }

                        return originalSend.call(this, body);
                    };
                """
            }
        )

        # 네이버 사진 페이지 이동
        driver.get(URL)

        print("브라우저 창 크기:", driver.get_window_size())
        print("사진 응답을 기다리는 중...")

        # 첫 번째 응답을 최대 60초 대기
        first_responses = []

        for _ in range(60):
            first_responses = driver.execute_script(
                "return window.photoResponses.splice(0);"
            )

            if first_responses:
                break

            time.sleep(1)

        if not first_responses:
            raise RuntimeError(
                "사진 응답을 찾지 못했습니다. "
                "사진 화면에서 사진을 클릭해야 할 수 있습니다."
            )

        # 첫 응답도 반복문에서 처리
        pending_responses = first_responses

        no_response_count = 0
        response_count = 0
        completed = False

        while True:
            # 이전에 확보한 응답과 새 응답 가져오기
            responses = pending_responses + driver.execute_script(
                "return window.photoResponses.splice(0);"
            )

            pending_responses = []

            if responses:
                no_response_count = 0

                for response in responses:
                    response_count += 1

                    page_photos = response.get("photos") or []

                    for photo in page_photos:
                        # 블로그 여부 확인
                        is_blog = photo.get("sourceTitle") == "블로그"

                        if SOURCE_FLAG == "blog" and not is_blog:
                            continue

                        if SOURCE_FLAG == "place" and is_blog:
                            continue

                        # SOURCE_FLAG가 all이면 모두 통과

                        # 이미지 / 동영상 확인
                        media_format = (
                                photo.get("mediaFormat") or ""
                        ).lower()

                        if (
                                MEDIA_FLAG != "all"
                                and media_format != MEDIA_FLAG
                        ):
                            continue

                        original_url = photo.get("originalUrl")

                        if original_url:
                            photos[original_url] = {
                                "originalUrl": original_url,
                                "thumbnailUrl": photo.get("thumbnailUrl"),
                            }

                    print(
                        f"응답 {response_count}회 / "
                        f"이번 응답 {len(page_photos)}건 / "
                        f"조건에 맞는 사진 {len(photos)}건"
                    )

                    # 모든 커서의 hasNext가 false인지 확인
                    cursors = response.get("cursors") or []

                    if cursors and all(
                            not cursor.get("hasNext")
                            for cursor in cursors
                    ):
                        completed = True

            else:
                no_response_count += 1

                print(
                    f"새 응답 대기 중... "
                    f"{no_response_count}/{MAX_NO_RESPONSE}"
                )

            if completed:
                print("마지막 페이지 응답을 확인했습니다.")
                break

            if no_response_count >= MAX_NO_RESPONSE:
                print(
                    "새 응답이 없어 종료합니다. "
                    "마지막 페이지까지 수집했는지 확인해 주세요."
                )
                break

            # 짧은 간격으로 3번 스크롤
            for _ in range(3):
                driver.execute_script(
                    "window.scrollTo(0, document.body.scrollHeight);"
                )
                time.sleep(0.2)

            # 네이버의 추가 응답 대기
            time.sleep(0.5)

    finally:
        # 오류가 발생해도 수집한 결과 저장
        try:
            with open(
                    OUTPUT_FILE,
                    "w",
                    encoding="utf-8"
            ) as file:
                json.dump(
                    list(photos.values()),
                    file,
                    ensure_ascii=False,
                    indent=2
                )

            print(
                f"{OUTPUT_FILE} 저장 완료: "
                f"{len(photos)}건"
            )

        finally:
            selenium.quit()


if __name__ == "__main__":
    main()