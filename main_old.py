import logging
import os
import random
import tempfile
import time
import traceback
from collections import deque
from pathlib import Path

import requests
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    StaleElementReferenceException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from src.utils.selenium_utils import SeleniumUtils


URL = (
    "https://www.courtauction.go.kr/pgj/index.on"
    "?w2xPath=/pgj/ui/pgj100/PGJ151F00.xml"
)

DOWNLOAD_ROOT = Path(
    r"E:\git\crawl-program\downloads\court_auction"
)

LOG_FILE = DOWNLOAD_ROOT / "court_auction.log"

ITEM_SELECTOR = (
    "#mf_wfm_mainFrame_grd_gdsDtlSrchResult_body_tbody "
    "a[onclick^='moveDtlPage(']"
)

SELECTED_PAGE = (
    "ul.w2pageList_ul a.w2pageList_label_selected"
)

NEXT_GROUP = (
    "#mf_wfm_mainFrame_pgl_gdsDtlSrchPage_next_btn "
    "button.w2pageList_col_next"
)

POPUP_CLOSE = (
    "#mf_wfm_mainFrame_aeeWevlPopUp_body "
    "input.w2window_close"
)

# 다음 물건으로 이동하기 전 무작위 대기 시간 (초)
NEXT_ITEM_MIN_WAIT = 60
NEXT_ITEM_MAX_WAIT = 120

# 감정평가서 팝업을 여는 최소 간격
APPRAISAL_INTERVAL = 30.0

# 최근 팝업 열기 횟수를 확인할 시간
APPRAISAL_WINDOW = 40.0

# 최근 40초 동안 허용하는 팝업 열기 최대 횟수
APPRAISAL_MAX_OPENS = 9

# 감정평가서 팝업 대기 시간
POPUP_WAIT_SECONDS = 10

# 감정평가서 팝업을 연 시각
appraisal_open_times = deque()

logger = logging.getLogger("court_auction")


def setup_logging():
    """콘솔과 파일에 로그를 출력한다."""
    DOWNLOAD_ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    logger.setLevel(logging.INFO)
    logger.propagate = False

    # 디버거 재실행 시 로그 중복 방지
    if logger.handlers:
        return

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(
        LOG_FILE,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)


def wait_before_appraisal():
    """
    감정평가서 팝업을 여는 간격을 제한한다.

    이 함수가 기록하는 것은 팝업 열기 횟수다.
    Chrome 및 requests의 전체 HTTP 요청 횟수는 아니다.
    """
    while True:
        now = time.monotonic()

        # 최근 40초를 벗어난 기록 제거
        while (
                appraisal_open_times
                and now - appraisal_open_times[0] >= APPRAISAL_WINDOW
        ):
            appraisal_open_times.popleft()

        waits = []

        # 마지막 팝업을 연 뒤 최소 간격 확인
        if appraisal_open_times:
            elapsed = now - appraisal_open_times[-1]
            interval_wait = APPRAISAL_INTERVAL - elapsed

            if interval_wait > 0:
                waits.append(interval_wait)

        # 최근 40초의 팝업 열기 횟수 확인
        if len(appraisal_open_times) >= APPRAISAL_MAX_OPENS:
            window_wait = (
                    APPRAISAL_WINDOW
                    - (now - appraisal_open_times[0])
            )

            if window_wait > 0:
                waits.append(window_wait)

        if not waits:
            break

        wait_seconds = max(waits)

        logger.info(
            "감정평가서 요청 대기: %.1f초",
            wait_seconds,
        )

        time.sleep(wait_seconds)

    now = time.monotonic()

    while (
            appraisal_open_times
            and now - appraisal_open_times[0] >= APPRAISAL_WINDOW
    ):
        appraisal_open_times.popleft()

    appraisal_open_times.append(now)

    logger.info(
        "감정평가서 열기: 최근 %.0f초 %d회",
        APPRAISAL_WINDOW,
        len(appraisal_open_times),
    )


def click(driver, element, timeout=60):
    """로딩 화면이 사라진 뒤 일반 클릭을 재시도한다."""
    wait = WebDriverWait(driver, timeout, poll_frequency=0.5)
    wait.until(
        EC.invisibility_of_element_located((By.ID, "___processbar2"))
    )
    driver.execute_script(
        "arguments[0].scrollIntoView({block: 'center'});", element
    )

    def try_click(_):
        try:
            element.click()
            return True
        except ElementClickInterceptedException:
            return False

    wait.until(try_click)


def close_missing_appraisal_alert(driver):
    """감정평가서가 없다는 안내창만 확인하고 True를 반환한다.

    안내 문구를 알 수 없으면 임의로 건너뛰지 않고 오류로 중단한다.
    동적으로 생성되는 alert 번호는 CSS 선택자에 포함하지 않는다.
    """
    driver.switch_to.default_content()
    alerts = driver.find_elements(
        By.CSS_SELECTOR,
        "div[id^='mf_wfm_mainFrame_aeeWevlPopUp_wframe_alert']"
        "[id$='_wframe']",
    )
    for alert in alerts:
        try:
            if not alert.is_displayed():
                continue
            messages = alert.find_elements(
                By.CSS_SELECTOR, "textarea[id$='_tbx_message']"
            )
            if not messages:
                continue
            message = (messages[0].get_attribute("value") or "").strip()
            logger.info("감정평가서 안내창: %s", message or "(문구 없음)")
            compact = "".join(message.split())
            missing_words = (
                "없습니다", "없음", "없어요", "없거나", "없는",
                "존재하지않", "존재하지않습", "미존재", "미등록", "등록되지않",
                "제공되지않", "조회되지않", "찾을수없", "자료가없", "파일이없",
            )
            subjects = ("감정", "평가", "자료", "파일", "문서", "보고서", "첨부")
            if (
                    not any(subject in compact for subject in subjects)
                    or not any(word in compact for word in missing_words)
            ):
                raise RuntimeError(
                    "감정평가서 안내창의 문구를 확인해 주세요: "
                    + (message or "문구 없음")
                )
            buttons = alert.find_elements(
                By.CSS_SELECTOR, "input[id$='_btn_confirm']"
            )
            if not buttons or not buttons[0].is_displayed():
                raise RuntimeError("감정평가서 안내창의 확인 버튼을 찾지 못했습니다.")
            click(driver, buttons[0])
            logger.info("감정평가서 없음: 확인 후 다음 물건으로 이동")
            return True
        except StaleElementReferenceException:
            raise RuntimeError("안내창이 변경되어 확인하지 못했습니다. 브라우저를 확인하세요.")
    return False


def return_to_list(driver, page):
    """열린 감정평가서 팝업을 닫고 기존 목록으로 돌아간다."""
    driver.switch_to.default_content()
    close_buttons = driver.find_elements(By.CSS_SELECTOR, POPUP_CLOSE)
    visible_buttons = [button for button in close_buttons if button.is_displayed()]
    if visible_buttons:
        click(driver, visible_buttons[0])

    previous_button = WebDriverWait(driver, 20).until(
        EC.element_to_be_clickable((By.ID, "mf_wfm_mainFrame_trigger1"))
    )
    click(driver, previous_button)
    wait_for_list(driver, page)
    logger.info("목록 복귀 완료")


def current_page(driver):
    """현재 선택된 페이지 번호를 반환한다."""
    elements = driver.find_elements(
        By.CSS_SELECTOR,
        SELECTED_PAGE,
    )

    if not elements:
        return None

    value = elements[0].get_attribute("data-index")

    return int(value) if value and value.isdigit() else None


def wait_for_list(driver, page=None):
    """지정한 페이지의 물건 목록을 기다린다."""

    def condition(d):
        try:
            links = d.find_elements(
                By.CSS_SELECTOR,
                ITEM_SELECTOR,
            )

            if not links:
                return False

            if page is not None and current_page(d) != page:
                return False

            return links

        except StaleElementReferenceException:
            return False

    return WebDriverWait(
        driver,
        20,
        poll_frequency=0.3,
    ).until(condition)


def handle_captcha(driver):
    """
    감정평가서 팝업에 캡챠가 표시되면 체크박스를 클릭한다.

    이미지 선택 문제가 나오면 사용자가 직접 해결한다.
    인증이 완료되면 '열람하기'를 자동으로 클릭한다.
    """
    wait = WebDriverWait(driver, 10)

    driver.switch_to.default_content()

    try:
        # 감정평가서 팝업 iframe
        wait.until(
            EC.frame_to_be_available_and_switch_to_it(
                (By.ID, "sbx_iframeTest")
            )
        )

        sections = driver.find_elements(
            By.ID,
            "captcha_section",
        )

        if not sections or not sections[0].is_displayed():
            logger.info("캡챠 없음")
            return

        logger.info("캡챠 발견")

        # reCAPTCHA iframe
        wait.until(
            EC.frame_to_be_available_and_switch_to_it(
                (
                    By.CSS_SELECTOR,
                    'iframe[title="reCAPTCHA"]',
                )
            )
        )

        checkbox = wait.until(
            EC.element_to_be_clickable(
                (By.ID, "recaptcha-anchor")
            )
        )

        if checkbox.get_attribute("aria-checked") != "true":
            logger.info("캡챠 체크박스 클릭")
            click(driver, checkbox)

        logger.info(
            "캡챠 인증 대기: "
            "이미지 선택이 나오면 브라우저에서 직접 해결하세요."
        )

        WebDriverWait(
            driver,
            180,
            poll_frequency=0.5,
        ).until(
            lambda d: d.find_element(
                By.ID,
                "recaptcha-anchor",
            ).get_attribute("aria-checked") == "true"
        )

        logger.info("캡챠 인증 완료")

        # reCAPTCHA iframe → 감정평가서 팝업 iframe
        driver.switch_to.parent_frame()

        view_button = wait.until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    "#captcha_section button.captcha-btn",
                )
            )
        )

        click(driver, view_button)

        logger.info("열람하기 클릭 완료")

    finally:
        driver.switch_to.default_content()


def get_download_info(driver):
    """감정평가서 iframe에서 PDF 주소와 쿠키를 가져온다."""
    wait = WebDriverWait(driver, 10)

    driver.switch_to.default_content()

    try:
        # 감정평가서 팝업 iframe
        wait.until(
            EC.frame_to_be_available_and_switch_to_it(
                (By.ID, "sbx_iframeTest")
            )
        )

        referer = driver.execute_script(
            "return window.location.href;"
        )

        cookies = driver.get_cookies()

        user_agent = driver.execute_script(
            "return navigator.userAgent;"
        )

        # PDF 뷰어 iframe
        wait.until(
            EC.frame_to_be_available_and_switch_to_it(
                (By.ID, "pdfFrame")
            )
        )

        open_button = wait.until(
            EC.presence_of_element_located(
                (By.ID, "open-button")
            )
        )

        url = open_button.get_attribute("href")

        if not url:
            raise RuntimeError(
                "감정평가서 PDF 주소를 찾지 못했습니다."
            )

        return {
            "url": url.split("#", 1)[0],
            "referer": referer,
            "cookies": cookies,
            "user_agent": user_agent,
        }

    finally:
        driver.switch_to.default_content()


def download_pdf(info, final_file):
    """
    PDF를 임시 파일로 다운로드한 뒤 정상 파일이면 저장한다.

    다운로드에 실패하면 기존 파일은 유지한다.
    """
    final_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    headers = {
        "User-Agent": info["user_agent"],
        "Referer": info["referer"],
        "Accept": "application/pdf,application/octet-stream,*/*",
    }

    temp_file = None

    logger.info(
        "PDF 다운로드 요청 시작: %s",
        final_file,
    )

    try:
        with requests.Session() as session:
            # 브라우저 쿠키를 requests에 전달
            for cookie in info["cookies"]:
                options = {
                    "name": cookie["name"],
                    "value": cookie["value"],
                    "path": cookie.get("path") or "/",
                }

                if cookie.get("domain"):
                    options["domain"] = cookie["domain"]

                session.cookies.set(**options)

            with session.get(
                    info["url"],
                    headers=headers,
                    timeout=(15, 120),
                    stream=True,
            ) as response:
                logger.info(
                    "PDF 응답: HTTP %s / Content-Type: %s",
                    response.status_code,
                    response.headers.get(
                        "Content-Type",
                        "알 수 없음",
                    ),
                )

                response.raise_for_status()

                with tempfile.NamedTemporaryFile(
                        mode="wb",
                        suffix=".tmp",
                        dir=final_file.parent,
                        delete=False,
                ) as file:
                    temp_file = Path(file.name)

                    for chunk in response.iter_content(
                            chunk_size=65536
                    ):
                        if chunk:
                            file.write(chunk)

        # PDF 파일인지 확인
        with temp_file.open("rb") as file:
            if file.read(5) != b"%PDF-":
                raise RuntimeError(
                    "다운로드한 파일이 PDF가 아닙니다. "
                    "차단 또는 안내 화면일 수 있습니다."
                )

        file_size = temp_file.stat().st_size

        # 기존 파일이 있으면 덮어쓰기
        os.replace(
            temp_file,
            final_file,
        )

        temp_file = None

        logger.info(
            "다운로드 완료: %s / %d bytes",
            final_file,
            file_size,
        )

    finally:
        if temp_file is not None and temp_file.exists():
            temp_file.unlink()


def process_item(driver, page, index):
    """물건 상세로 이동하여 감정평가서를 다운로드한다."""
    links = wait_for_list(driver, page)

    if index >= len(links):
        raise RuntimeError(
            f"{index + 1}번째 물건을 찾지 못했습니다."
        )

    item = links[index]

    logger.info(
        "[%d페이지 / %d번째] %s",
        page,
        index + 1,
        item.text.strip(),
        )

    # 물건 상세 진입
    click(driver, item)

    # 감정평가서 팝업 버튼 대기
    appraisal_button = WebDriverWait(driver, 20).until(
        EC.element_to_be_clickable(
            (By.ID, "mf_wfm_mainFrame_btn_aeeWevl1")
        )
    )

    # 감정평가서 팝업 열기 간격 제한
    wait_before_appraisal()

    # 감정평가서 팝업 열기
    click(driver, appraisal_button)

    logger.info(
        "감정평가서 팝업 대기: %d초",
        POPUP_WAIT_SECONDS,
    )

    time.sleep(POPUP_WAIT_SECONDS)

    # 감정평가서가 없는 안내창이 뜨면 확인 후 목록으로 이동
    if close_missing_appraisal_alert(driver):
        return_to_list(driver, page)
        return

    # 캡챠가 있으면 인증 처리
    handle_captcha(driver)

    # 인증 후 안내창이 표시되는 경우도 확인
    if close_missing_appraisal_alert(driver):
        return_to_list(driver, page)
        return

    # PDF 주소 및 브라우저 쿠키 확인
    info = get_download_info(driver)

    final_file = (
            DOWNLOAD_ROOT
            / f"page_{page:04d}"
            / f"item_{index + 1:03d}"
            / "감정평가서.pdf"
    )

    # PDF 다운로드
    download_pdf(
        info,
        final_file,
    )

    # 팝업을 닫고 목록으로 복귀
    return_to_list(driver, page)


def move_to_next_page(driver, page):
    """
    다음 페이지로 이동한다.

    페이지 버튼이 다시 그려져 stale 상태가 되면 다시 찾는다.
    페이지 번호와 목록이 바뀐 뒤 반환한다.
    """
    next_page = page + 1

    driver.switch_to.default_content()

    def get_list_signature(d):
        return d.execute_script(
            """
            const links = document.querySelectorAll(arguments[0]);

            return Array.from(links)
                .map(link => link.textContent.trim())
                .join("\\n");
            """,
            ITEM_SELECTOR,
        )

    previous_signature = get_list_signature(driver)

    if not previous_signature:
        raise RuntimeError(
            f"{page}페이지의 현재 목록을 확인하지 못했습니다."
        )

    # 예: 10페이지 → 11페이지
    is_next_group = page % 10 == 0

    if is_next_group:
        locator = (
            By.CSS_SELECTOR,
            NEXT_GROUP,
        )

    else:
        locator = (
            By.CSS_SELECTOR,
            (
                "ul.w2pageList_ul "
                "a.w2pageList_control_label"
                f"[data-index='{next_page}']"
            ),
        )

    logger.info(
        "%d페이지 이동 시도",
        next_page,
    )

    def click_page(d):
        try:
            # 이미 이동했다면 다시 클릭하지 않는다.
            if current_page(d) == next_page:
                return True

            buttons = d.find_elements(*locator)

            if not buttons:
                return False

            button = buttons[0]

            if not button.is_displayed():
                return False

            if not button.is_enabled():
                return False

            click(d, button)

            return True

        except StaleElementReferenceException:
            return False

    WebDriverWait(
        driver,
        20,
        poll_frequency=0.3,
    ).until(click_page)

    def next_page_ready(d):
        try:
            if current_page(d) != next_page:
                return False

            links = d.find_elements(
                By.CSS_SELECTOR,
                ITEM_SELECTOR,
            )

            if not links:
                return False

            current_signature = get_list_signature(d)

            if not current_signature:
                return False

            if current_signature == previous_signature:
                return False

            return True

        except StaleElementReferenceException:
            return False

    WebDriverWait(
        driver,
        30,
        poll_frequency=0.3,
    ).until(next_page_ready)

    logger.info(
        "%d페이지 이동 완료",
        next_page,
    )


def main():
    setup_logging()

    logger.info("프로그램 시작")
    logger.info("저장 위치: %s", DOWNLOAD_ROOT)
    logger.info("로그 파일: %s", LOG_FILE)

    logger.info(
        "감정평가서 팝업 간격: 최소 %.0f초",
        APPRAISAL_INTERVAL,
    )

    logger.info(
        "최근 %.0f초 팝업 열기 제한: 최대 %d회",
        APPRAISAL_WINDOW,
        APPRAISAL_MAX_OPENS,
    )

    selenium_utils = SeleniumUtils(
        headless=False,
    )

    selenium_utils.download_dir = str(
        DOWNLOAD_ROOT
    )

    driver = None

    try:
        driver = selenium_utils.start_driver()

        driver.get(URL)

        print()
        print(
            "브라우저에서 검색 조건을 선택하고 검색하세요."
        )

        input(
            "검색 결과가 표시되면 엔터: "
        )

        wait_for_list(driver)

        page = current_page(driver)

        if page is None:
            raise RuntimeError(
                "현재 페이지 번호를 확인하지 못했습니다."
            )

        value = input(
            f"마지막 수집 페이지 "
            f"(엔터: 현재 {page}페이지만): "
        ).strip()

        last_page = int(value) if value else page

        if last_page < page:
            raise ValueError(
                "마지막 페이지가 현재 페이지보다 작습니다."
            )

        processed_count = 0

        while page <= last_page:
            item_count = len(
                wait_for_list(driver, page)
            )

            logger.info(
                "%d페이지 수집 시작: %d건",
                page,
                item_count,
            )

            for index in range(item_count):
                # 첫 물건을 제외하고, 이전 물건 처리 후 대기한다.
                # 페이지가 바뀌는 경우에도 동일하게 적용한다.
                if processed_count > 0:
                    wait_seconds = random.uniform(
                        NEXT_ITEM_MIN_WAIT,
                        NEXT_ITEM_MAX_WAIT,
                    )
                    logger.info(
                        "다음 물건 처리 전 대기: %.1f초",
                        wait_seconds,
                    )
                    time.sleep(wait_seconds)

                process_item(
                    driver,
                    page,
                    index,
                )
                processed_count += 1

            logger.info(
                "%d페이지 수집 완료",
                page,
            )

            if page == last_page:
                break

            move_to_next_page(
                driver,
                page,
            )

            page += 1

        logger.info(
            "수집 완료. 저장 위치: %s",
            DOWNLOAD_ROOT,
        )

    except Exception as error:
        logger.error(
            "수집 중 오류: %s: %s",
            type(error).__name__,
            error,
        )

        # 오류가 발생한 파이썬 파일과 줄 번호 기록
        logger.error(
            "오류 상세:\n%s",
            traceback.format_exc(),
        )

        if driver is not None:
            input(
                "\n브라우저 화면을 확인한 후 "
                "엔터를 누르면 종료합니다: "
            )

        raise

    finally:
        selenium_utils.quit()
        logger.info("프로그램 종료")


if __name__ == "__main__":
    main()
