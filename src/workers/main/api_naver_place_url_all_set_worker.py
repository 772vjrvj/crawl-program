# src/workers/main/api_naver_place_url_all_set_worker.py
from __future__ import annotations

import json
import csv
import os
import random
import re
import requests
import shutil
import time
from typing import Any, Dict, List, Optional, Union, Set, Pattern, Iterator
from urllib.parse import urlparse, parse_qs

import pandas as pd
from bs4 import BeautifulSoup
from openpyxl import load_workbook

from src.utils.api_utils import APIClient
from src.utils.selenium_utils import SeleniumUtils
from src.utils.excel_utils import ExcelUtils
from src.utils.file_utils import FileUtils
from src.workers.api_base_worker import BaseApiWorker
from src.repositories.worker_db_repository import WorkerDbRepository


class ApiNaverPlaceUrlAllSetWorker(BaseApiWorker):

    LIMIT_IMAGE_SIZE_MB: int = 1000

    # 네이버 플레이스 요청 제한 대응값
    PLACE_WAIT_MIN_SECONDS: float = 2.5
    PLACE_WAIT_MAX_SECONDS: float = 3.0
    PLACE_BATCH_SIZE: int = 100
    PLACE_BATCH_WAIT_SECONDS: float = 3 * 60
    PLACE_BATCH_WAIT_AFTER_429_SECONDS: float = 5 * 60
    PLACE_429_MAX_RETRIES: int = 3

    # 초기화
    def __init__(self) -> None:
        super().__init__()

        self.url_list: Optional[List[str]] = None
        self.columns: Optional[List[str]] = None
        self.csv_filename: Optional[str] = None
        self.photo_csv_path: Optional[str] = None
        self.keyword_list: Optional[List[str]] = None
        self.site_name: str = "네이버 플레이스 URL"
        self.total_cnt: int = 0
        self.worker_name: str = "naver_place_url_all"
        self.detail_table_name: str = "naver_place_url_all"
        self.total_pages: int = 0
        self.current_cnt: int = 0
        self.before_pro_value: float = 0.0
        self.file_driver: Optional[FileUtils] = None
        self.excel_driver: Optional[ExcelUtils] = None
        self.api_client: Optional[APIClient] = None
        self.photo_browser: Optional[SeleniumUtils] = None
        self.saved_ids: Set[str] = set()
        self.db_repository: Optional[WorkerDbRepository] = None
        self.auto_save_yn = True
        self._cleaned_up = False
        self._db_insert_failed = False
        self._column_defs: List[Dict[str, Any]] = []
        self.image_size_mb: Optional[int] = None
        self.image_count: Optional[int] = None
        self.photo_source: str = "place"
        self.photo_media: str = "image"
        self.photo_scroll_delay: float = 0.5
        self._photo_thumbnail_urls: Dict[str, str] = {}
        self._photo_business_type = "place"
        self.zip: bool = True

        # === 신규 ===
        self.folder_path: str = ""
        self.out_dir: str = "output_naver_place_url"

        # 상세 HTML/이미지 GraphQL을 모두 같은 호출량으로 관리한다.
        self._place_request_count: int = 0
        self._next_place_rest_at: int = self.PLACE_BATCH_SIZE
        self._place_rest_seconds: float = self.PLACE_BATCH_WAIT_SECONDS
        self._http_429_detected: bool = False

    def _wait_crawl_delay(self, seconds: float, label: str = "") -> bool:
        """중지 요청을 즉시 반영할 수 있도록 짧게 나누어 대기한다."""
        if label:
            self.log_signal_func(label)

        end_time = time.monotonic() + seconds
        while self.running:
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.2, remaining))
        return False

    def _increase_rest_after_429(self) -> None:
        """429가 한 번이라도 발생하면 이후 주기 휴식을 5분으로 늘린다."""
        if self._place_rest_seconds < self.PLACE_BATCH_WAIT_AFTER_429_SECONDS:
            self._place_rest_seconds = self.PLACE_BATCH_WAIT_AFTER_429_SECONDS
            self.log_signal_func(
                "⚠️ [휴식시간 변경] HTTP 429 발생으로 이후 플레이스 상세/이미지 요청 "
                f"{self.PLACE_BATCH_SIZE}회마다 {self._place_rest_seconds / 60:g}분 휴식합니다."
            )

    def _api_log_with_delay(self, message: str) -> None:
        """APIClient의 로그를 유지하면서 429 응답을 감지한다."""
        self.log_signal_func(message)
        text = str(message)
        if re.search(r"\b429\b", text) and ("HTTP" in text or "Too Many Requests" in text):
            self._http_429_detected = True
            self._increase_rest_after_429()

    def _wait_before_place_request(self, request_label: str) -> bool:
        """실제 네이버 요청 전 간격 및 100회 단위 휴식을 적용한다."""
        if self._place_request_count >= self._next_place_rest_at:
            self.log_signal_func(
                f"⏸️ [주기적 휴식] 플레이스 요청 {self._place_request_count}회 "
                f"완료. {self._place_rest_seconds / 60:g}분 대기합니다."
            )
            if not self._wait_crawl_delay(self._place_rest_seconds):
                return False
            self._next_place_rest_at += self.PLACE_BATCH_SIZE

        # 첫 요청은 바로 실행하고, 이후에는 요청 사이에 랜덤 간격을 둔다.
        if self._place_request_count > 0:
            seconds = random.uniform(self.PLACE_WAIT_MIN_SECONDS, self.PLACE_WAIT_MAX_SECONDS)
            if not self._wait_crawl_delay(seconds, f"⏳ [{request_label}] {seconds:.1f}초 대기"):
                return False
        return True

    def _call_place_api(self, request_label: str, request_func: Any) -> Any:
        """429이면 5분 뒤 같은 요청을 최대 3회 재시도한다."""
        for retry in range(self.PLACE_429_MAX_RETRIES + 1):
            if not self.running or not self._wait_before_place_request(request_label):
                return None

            self._http_429_detected = False
            self._place_request_count += 1
            result = request_func()

            # APIClient가 Response를 그대로 반환하는 구현도 함께 처리한다.
            if getattr(result, "status_code", None) == 429:
                self._http_429_detected = True

            if not self._http_429_detected:
                return result

            self._increase_rest_after_429()
            if retry >= self.PLACE_429_MAX_RETRIES:
                self.log_signal_func(
                    f"⛔ [{request_label}] HTTP 429 재시도 {self.PLACE_429_MAX_RETRIES}회 실패"
                )
                return None

            seconds = self.PLACE_BATCH_WAIT_AFTER_429_SECONDS
            self.log_signal_func(
                f"⏸️ [HTTP 429 휴식] {seconds / 60:g}분 대기 후 같은 요청 재시도 "
                f"({retry + 1}/{self.PLACE_429_MAX_RETRIES})"
            )
            if not self._wait_crawl_delay(seconds):
                return None

            # 429 대기 직후 같은 요청에서 주기 휴식이 중복되지 않게 한다.
            if self._place_request_count >= self._next_place_rest_at:
                self._next_place_rest_at += self.PLACE_BATCH_SIZE

        return None

    # 초기화
    def init(self) -> bool:
        self.data_set()
        self.driver_set()
        self.auto_save_yn = bool(self.get_setting_value(self.setting, "auto_save_yn"))
        if not self.db_set():
            self.cleanup()
            return False
        self.log_signal_func(f"선택 항목 : {self.columns}")
        self.log_signal_func(f"[DEBUG] folder_path = {self.folder_path}")
        self.log_signal_func(f"[DEBUG] out_dir = {self.out_dir}")
        return True

    def db_set(self) -> bool:
        """다른 플레이스 워커와 동일한 이력 및 상세 저장소를 사용한다."""
        config = self.read_runtime_customer_config(customer_name=self.worker_name)
        columns = config.get("columns") or []
        if not isinstance(columns, list) or not columns:
            self.log_signal_func("❌ [config] columns가 없거나 형식이 올바르지 않습니다.")
            return False
        self._column_defs = columns
        try:
            self.db_repository = WorkerDbRepository(
                db_path=self.get_runtime_db_path(), site_name=self.site_name,
                worker_name=self.worker_name, detail_table_name=self.detail_table_name,
                column_defs=columns, user_id=self.user, log_func=self.log_signal_func,
                detail_log_fields=("id", "name"),
            )
            schemas = [
                os.path.join("resources", "customers", "common", "db", "schema_hist.sql"),
                os.path.join("resources", "customers", self.worker_name, "db", "schema_detail.sql"),
            ]
            if not self.db_repository.initialize(schemas, start_job=True):
                return False
            self.columns = list(self.db_repository.excel_columns)
            self.log_signal_func(f"✅ [DB] 저장소 초기화 완료: {self.detail_table_name}")
            return True
        except Exception as e:
            self.log_signal_func(f"❌ [DB] 초기화 실패: {e}")
            return False

    def _db_row(self, info: Dict[str, Any]) -> Dict[str, Any]:
        """기존 수집값의 한글 키를 config 및 DB의 영문 컬럼으로 변환한다."""
        mapping = {
            "id": "아이디", "name": "이름", "addr_jibun": "주소(지번)",
            "addr_road": "주소(도로명)", "category_main": "대분류", "category_sub": "소분류",
            "visitorReviewsScore": "별점", "visitorReviewsTotal": "방문자리뷰수",
            "votedKeywordReviewCount": "블로그리뷰수", "open_time1": "이용시간1",
            "open_time2": "이용시간2", "category": "카테고리", "url": "URL",
            "map": "지도", "amenities": "편의시설", "virtual_phone": "가상번호",
            "phone": "전화번호", "site": "사이트", "region_info": "주소지정보",
        }
        row = {code: info.get(label, "") for code, label in mapping.items()}
        # 기존 방식: 수집한 전체 이미지 URL을 JSON 배열로 저장
        # row["image"] = json.dumps(info.get("이미지") or [], ensure_ascii=False)

        # 현재 방식: 실제 유형의 업체 사진 페이지 주소만 저장
        place_id = str(info.get("아이디") or "").strip()
        business_type = str(getattr(self, "_photo_business_type", "place") or "place")
        row["image"] = (
            f"https://m.place.naver.com/{business_type}/{place_id}/photo"
            if place_id else ""
        )
        if isinstance(row.get("site"), list):
            row["site"] = ", ".join(str(value) for value in row["site"] if value)
        return row

    # 프로그램 실행
    def main(self) -> bool:
        try:
            if not self.url_list:
                self.log_signal_func("⚠️ URL 목록이 비어있습니다.")
                return True

            if not self.columns:
                self.log_signal_func("⚠️ columns가 비어있습니다.")
                return True

            if not self.file_driver or not self.excel_driver:
                self.log_signal_func("⚠️ 드라이버가 초기화되지 않았습니다. (file_driver/excel_driver)")
                return True

            self.log_signal_func(f"크롤링 시작. 전체 {len(self.url_list)}개 URL")

            self.csv_filename = self.get_csv_filename()

            self.excel_driver.init_csv(
                filename=self.csv_filename,
                columns=self.columns,
                folder_path=self.folder_path,
                sub_dir=self.out_dir
            )

            # 이미지 목록은 임시 CSV에 한 업체씩 저장한다.
            csv_path = self.excel_driver.build_file_path(
                self.csv_filename, self.folder_path, self.out_dir
            )
            self.photo_csv_path = os.path.splitext(csv_path)[0] + "_사진목록.csv"
            with open(self.photo_csv_path, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerow(["업체 아이디", "업체 이름", "원본 URL", "썸네일 URL"])

            results: List[Dict[str, Any]] = []
            pattern: Pattern[str] = re.compile(r"/(\d+)(?=[/?#]|$)")

            for index, url in enumerate(self.url_list, start=1):
                if not self.running:
                    return True

                match = pattern.search(url)
                if match:
                    place_id = match.group(1)

                    # 입력 URL에서 업체 ID 바로 앞의 유형을 확인한다.
                    path_parts = [part for part in urlparse(url).path.split("/") if part]
                    id_index = path_parts.index(place_id) if place_id in path_parts else -1
                    candidate = path_parts[id_index - 1] if id_index > 0 else ""
                    self._photo_business_type = (
                        candidate if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", candidate) else "place"
                    )

                    row_start_at = time.strftime("%Y-%m-%d %H:%M:%S")
                    place_info = self.fetch_place_info(place_id)
                    if not self.running:
                        break
                    row_end_at = time.strftime("%Y-%m-%d %H:%M:%S")
                    if not place_info:
                        error = f"ID {place_id}의 상세 정보를 가져오지 못했습니다."
                        self.log_signal_func(f"⚠️ {error}")
                        if not self.db_repository.insert_detail(
                            {"id": place_id, "url": url}, row_status="FAIL",
                            row_error_message=error, row_start_at=row_start_at,
                            row_end_at=row_end_at
                        ):
                            self._db_insert_failed = True
                        continue

                    # 엑셀용 문구로 바꾸기 전에 원본 URL을 DB에 저장한다.
                    if not self.db_repository.insert_detail(
                        self._db_row(place_info), row_status="SUCCESS",
                        row_start_at=row_start_at, row_end_at=row_end_at
                    ):
                        self._db_insert_failed = True
                        self.log_signal_func(f"❌ [DB] 상세 저장 실패: {place_id}")
                    else:
                        self.log_signal_func(f"✅ [DB] 상세 저장 완료: {place_id}")

                    self.log_signal_func(
                        f"진행 : {index} / {len(self.url_list)}, 아이디: {place_id}, 이름: {place_info['이름']}"
                    )
                    # 이미지 URL을 두 번째 시트용 임시 파일에 기록한다.
                    image_urls = place_info.get("이미지") or []
                    with open(self.photo_csv_path, "a", encoding="utf-8-sig", newline="") as f:
                        writer = csv.writer(f)
                        for image_url in image_urls:
                            writer.writerow([
                                place_id, place_info.get("이름", ""), image_url,
                                self._photo_thumbnail_urls.get(image_url, "")
                            ])
                    # 엑셀 첫 시트에는 긴 목록 대신 위치와 건수만 표시한다.
                    excel_info = dict(place_info)
                    # config의 표시명(value)과 DB 코드(code)를 연결한다.
                    row_values = self._db_row(place_info)
                    for column in self._column_defs:
                        code = str(column.get("code") or "")
                        label = str(column.get("value") or "")
                        if code in row_values and label:
                            excel_info[label] = row_values[code]
                    excel_info["이미지"] = f"사진목록 시트 참조 ({len(image_urls)}건)"
                    excel_info["이미지 URL 목록"] = excel_info["이미지"]
                    results.append(excel_info)

                    pro_value: float = (index / len(self.url_list)) * 1000000
                    self.progress_signal.emit(self.before_pro_value, pro_value)
                    self.before_pro_value = pro_value

                    if results:
                        self.excel_driver.append_to_csv(
                            filename=self.csv_filename,
                            data_list=results,
                            columns=self.columns,
                            folder_path=self.folder_path,
                            sub_dir=self.out_dir
                        )

            self.excel_driver.append_to_csv(
                filename=self.csv_filename,
                data_list=results,
                columns=self.columns,
                folder_path=self.folder_path,
                sub_dir=self.out_dir
            )

            pro_value = 1000000.0
            self.progress_signal.emit(self.before_pro_value, pro_value)
            self.before_pro_value = pro_value
            if self.db_repository and self.db_repository.status == "RUNNING":
                if not self.running:
                    self.db_repository.set_job_result("STOP", "사용자 중단")
                elif self._db_insert_failed:
                    self.db_repository.set_job_result("FAIL", "상세 DB 저장 실패")
                else:
                    self.db_repository.set_job_result("SUCCESS")

        except Exception as e:
            self.log_signal_func(f"크롤링 에러: {e}")
            if self.db_repository:
                self.db_repository.set_job_result("FAIL", str(e))
            return False

        return True

    # 데이터 세팅
    def data_set(self) -> None:
        value = self.get_setting_value(self.setting, "image_size")
        self.image_size_mb = None
        if value is not None and str(value).strip():
            try:
                self.image_size_mb = int(str(value).strip())
            except (TypeError, ValueError):
                raise ValueError(f"image_size 값이 올바르지 않습니다: {value}")
            if not 1 <= self.image_size_mb <= self.LIMIT_IMAGE_SIZE_MB:
                raise ValueError("image_size는 1 ~ 1000 MB 사이여야 합니다.")

        count = self.get_setting_value(self.setting, "image_count")
        self.image_count = None
        if count is not None and str(count).strip():
            try:
                self.image_count = int(str(count).strip())
            except (TypeError, ValueError):
                raise ValueError(f"image_count 값이 올바르지 않습니다: {count}")
            if self.image_count < 1:
                raise ValueError("업체별 이미지 개수는 1 이상의 정수여야 합니다.")

        self.photo_source = str(self.get_setting_value(self.setting, "photo_source") or "place").strip().lower()
        self.photo_media = str(self.get_setting_value(self.setting, "photo_media") or "image").strip().lower()
        if self.photo_source not in ("place", "blog", "all"):
            raise ValueError("photo_source는 place, blog, all만 가능합니다.")
        if self.photo_media not in ("image", "video", "all"):
            raise ValueError("photo_media는 image, video, all만 가능합니다.")
        delay = self.get_setting_value(self.setting, "photo_scroll_delay")
        try:
            self.photo_scroll_delay = float(0.5 if delay is None or str(delay).strip() == "" else delay)
        except (TypeError, ValueError):
            raise ValueError(f"스크롤 대기 시간이 올바르지 않습니다: {delay}")
        if not 0.1 <= self.photo_scroll_delay <= 60:
            raise ValueError("스크롤 대기 시간은 0.1 ~ 60초 사이여야 합니다.")

        self.zip = bool(self.get_setting_value(self.setting, "zip"))

        # === 신규 ===
        self.folder_path = str(self.get_setting_value(self.setting, "folder_path") or "").strip()

        self.url_list = [
            str(row[k]).strip()
            for row in (self.excel_data_list or [])
            for k in row.keys()
            if str(k).lower() == "url" and row.get(k) and str(row[k]).strip()
        ]
        direct_urls = str(self.get_setting_value(self.setting, "url_list") or "")
        self.url_list.extend(url.strip() for url in direct_urls.split(",") if url.strip())

    # 드라이버 세팅
    def driver_set(self) -> None:
        self.log_signal_func("드라이버 세팅 ========================================")

        self.excel_driver = ExcelUtils(self.log_signal_func)
        self.file_driver = FileUtils(self.log_signal_func)
        self.api_client = APIClient(use_cache=False, log_func=self._api_log_with_delay, verify=True)

    def safe_filename(self, name: str) -> str:
        name = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "").strip())
        return (name or "output")[:120]

    def now_stamp(self) -> str:
        return time.strftime("%Y%m%d_%H%M%S")

    def get_csv_filename(self) -> str:
        return f"{self.safe_filename(self.site_name)}_{self.now_stamp()}.csv"

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self.db_repository:
            try:
                if self.db_repository.status == "RUNNING":
                    self.db_repository.set_job_result("STOP" if not self.running else "FAIL", "사용자 중단" if not self.running else "비정상 종료")
                if self.db_repository.finish_job():
                    self.log_signal_func("✅ [DB] 작업 이력 저장 완료")
                else:
                    self.log_signal_func("❌ [DB] 작업 이력 저장 실패")
            except Exception as e:
                self.log_signal_func(f"❌ [DB] 작업 이력 저장 실패: {e}")
            finally:
                try:
                    self.db_repository.close()
                except Exception as e:
                    self.log_signal_func(f"[cleanup] DB 종료 실패: {e}")
                self.db_repository = None
        if self.photo_browser:
            try:
                self.photo_browser.quit()
            except Exception as e:
                self.log_signal_func(f"[cleanup] 사진 브라우저 종료 실패: {e}")
            self.photo_browser = None

        try:
            if self.auto_save_yn and self.csv_filename and self.excel_driver:
                converted = self.excel_driver.convert_csv_to_excel_and_delete(
                    csv_filename=self.csv_filename,
                    folder_path=self.folder_path,
                    sub_dir=self.out_dir,
                    keep_csv=True
                )
                if converted:
                    csv_path = self.excel_driver.build_file_path(
                        self.csv_filename, self.folder_path, self.out_dir
                    )
                    excel_path = os.path.splitext(csv_path)[0] + ".xlsx"
                    wb = load_workbook(excel_path)
                    try:
                        if "사진목록" in wb.sheetnames:
                            del wb["사진목록"]
                        ws = wb.create_sheet("사진목록")
                        if self.photo_csv_path and os.path.exists(self.photo_csv_path):
                            with open(self.photo_csv_path, encoding="utf-8-sig", newline="") as f:
                                for row in csv.reader(f):
                                    ws.append(row)
                        else:
                            ws.append(["업체 아이디", "업체 이름", "원본 URL", "썸네일 URL"])
                        ws.freeze_panes = "A2"
                        ws.auto_filter.ref = ws.dimensions
                        ws.column_dimensions["A"].width = 18
                        ws.column_dimensions["B"].width = 25
                        ws.column_dimensions["C"].width = 60
                        ws.column_dimensions["D"].width = 60
                        wb.save(excel_path)
                    finally:
                        wb.close()
                    # 두 시트 저장이 모두 성공한 경우에만 임시 CSV를 삭제한다.
                    os.remove(csv_path)
                    if self.photo_csv_path and os.path.exists(self.photo_csv_path):
                        os.remove(self.photo_csv_path)
                    self.log_signal_func("✅ [엑셀 변환] 업체 정보와 사진목록 저장 성공")
                else:
                    self.log_signal_func("⚠️ [엑셀 변환] 실패 또는 데이터 없음. CSV를 유지합니다.")
        except Exception as e:
            self.log_signal_func(f"[cleanup] 엑셀 변환 실패: {e} (임시 CSV 유지)")

        try:
            if self.api_client:
                self.api_client.close()
        except Exception as e:
            self.log_signal_func(f"[cleanup] api_client.close 실패: {e}")

        try:
            if self.file_driver:
                self.file_driver.close()
        except Exception as e:
            self.log_signal_func(f"[cleanup] file_driver.close 실패: {e}")

        try:
            if self.excel_driver:
                self.excel_driver.close()
        except Exception as e:
            self.log_signal_func(f"[cleanup] excel_driver.close 실패: {e}")

    # 정지
    def stop(self) -> None:
        self.log_signal_func("✅ stop 시작")
        self.running = False
        if self.db_repository:
            self.db_repository.set_job_result("STOP", "사용자 중단")
        time.sleep(2.5)
        self.cleanup()
        self.log_signal_func("✅ stop 완료")

    # 마무리
    def destroy(self) -> None:
        self.cleanup()
        self.progress_signal.emit(self.before_pro_value, 1000000)
        self.log_signal_func("✅ destroy")
        time.sleep(2.5)
        self.progress_end_signal.emit()

    # 플레이스 목록
    def fetch_search_results(self, keyword: str, page: int) -> List[str]:
        url: str = "https://pcmap-api.place.naver.com/graphql"

        headers: Dict[str, str] = {
            "method": "POST",
            "accept-encoding": "gzip, deflate, br, zstd",
            "accept-language": "ko",
            "content-type": "application/json",
            "referer": "https://pcmap.place.naver.com",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
        }

        payload: List[Dict[str, Any]] = [{
            "operationName": "getPlacesList",
            "variables": {
                "useReverseGeocode": True,
                "input": {
                    "query": keyword,
                    "start": (page - 1) * 100 + 1,
                    "display": 100,
                    "adult": True,
                    "spq": True,
                    "queryRank": "",
                    "x": "",
                    "y": "",
                    "clientX": "",
                    "clientY": "",
                    "deviceType": "pcmap",
                    "bounds": ""
                },
                "isNmap": True,
                "isBounds": True,
                "reverseGeocodingInput": {
                    "x": "",
                    "y": ""
                }
            },
            "query": "query getPlacesList($input: PlacesInput, $isNmap: Boolean!, $isBounds: Boolean!, $reverseGeocodingInput: ReverseGeocodingInput, $useReverseGeocode: Boolean = false) {  businesses: places(input: $input) {    total    items {      id      name      normalizedName      category      cid      detailCid {        c0        c1        c2        c3        __typename      }      categoryCodeList      dbType      distance      roadAddress      address      fullAddress      commonAddress      bookingUrl      phone      virtualPhone      businessHours      daysOff      imageUrl      imageCount      x      y      poiInfo {        polyline {          shapeKey {            id            name            version            __typename          }          boundary {            minX            minY            maxX            maxY            __typename          }          details {            totalDistance            arrivalAddress            departureAddress            __typename          }          __typename        }        polygon {          shapeKey {            id            name            version            __typename          }          boundary {            minX            minY            maxX            maxY            __typename          }          __typename        }        __typename      }      subwayId      markerId @include(if: $isNmap)      markerLabel @include(if: $isNmap) {        text        style        stylePreset        __typename      }      imageMarker @include(if: $isNmap) {        marker        markerSelected        __typename      }      oilPrice @include(if: $isNmap) {        gasoline        diesel        lpg        __typename      }      isPublicGas      isDelivery      isTableOrder      isPreOrder      isTakeOut      isCvsDelivery      isCvsDelivery      hasBooking      naverBookingCategory      bookingDisplayName      bookingBusinessId      bookingVisitId      bookingPickupId      baemin {        businessHours {          deliveryTime {            start            end            __typename          }          closeDate {            start            end            __typename          }          temporaryCloseDate {            start            end            __typename          }          __typename        }        __typename      }      yogiyo {        businessHours {          actualDeliveryTime {            start            end            __typename          }          bizHours {            start            end            __typename          }          __typename        }        __typename      }      isPollingStation      hasNPay      talktalkUrl      visitorReviewCount      visitorReviewScore      blogCafeReviewCount      bookingReviewCount      streetPanorama {        id        pan        tilt        lat        lon        __typename      }      naverBookingHubId      bookingHubUrl      bookingHubButtonName      newOpening      newBusinessHours {        status        description        dayOff        dayOffDescription        __typename      }      coupon {        total        promotions {          promotionSeq          couponSeq          conditionType          image {            url            __typename          }          title          description          type          couponUseType          __typename        }        __typename      }      mid      hasMobilePhoneNumber      hiking {        distance        startName        endName        __typename      }      __typename    }    optionsForMap @include(if: $isBounds) {      ...OptionsForMap      displayCorrectAnswer      correctAnswerPlaceId      __typename    }    searchGuide {      queryResults {        regions {          displayTitle          query          region {            rcode            __typename          }          __typename        }        isBusinessName        __typename      }      queryIndex      types      __typename    }    queryString    siteSort    __typename  }  reverseGeocodingAddr(input: $reverseGeocodingInput) @include(if: $useReverseGeocode) {    ...ReverseGeocodingAddr    __typename  }}fragment OptionsForMap on OptionsForMap {  maxZoom  minZoom  includeMyLocation  maxIncludePoiCount  center  spotId  keepMapBounds  __typename}fragment ReverseGeocodingAddr on ReverseGeocodingResult {  rcode  region  __typename}"
        }]

        try:
            if not self.api_client:
                self.log_signal_func("[에러] api_client가 초기화되지 않았습니다.")
                return []

            res: Any = self.api_client.post(url=url, headers=headers, json=payload)
            if not isinstance(res, list) or not res or not isinstance(res[0], dict):
                return []

            items: Any = res[0].get("data", {}).get("businesses", {}).get("items", [])
            if not isinstance(items, list):
                return []

            out: List[str] = []
            for item in items:
                if not self.running:
                    return out
                if isinstance(item, dict):
                    pid = item.get("id")
                    if pid:
                        out.append(str(pid))
            return out

        except Exception as e:
            self.log_signal_func(f"[에러] fetch_search_results 실패: {e}")
            return []

    # 숫자 체크
    def clean_number(self, value: Any) -> Union[str, float]:
        try:
            num: float = float(value)
            return "" if num == 0 else num
        except (ValueError, TypeError):
            return ""


    def _get_photo_browser(self):
        if self.photo_browser and self.photo_browser.driver:
            return self.photo_browser.driver
        browser = SeleniumUtils(headless=False, log_func=self.log_signal_func)
        self.photo_browser = browser
        driver = browser.start_driver(view_mode="browser", window_size=(1920, 1080))
        # 페이지 로딩 전 후킹을 설치하고 여러 업체에서 같은 브라우저를 재사용한다.
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
            window.photoResponses = [];
            window.photoHttp429 = false;
            window.photoHookStatuses = [];
            window.photoHookErrors = [];
            window.photoGraphqlErrors = [];
            function isPhotoGraphql(url) {
                try {
                    const parsed = new URL(String(url), location.href);
                    return parsed.hostname === 'api.place.naver.com' &&
                        (parsed.pathname === '/place/graphql' || parsed.pathname === '/graphql');
                } catch (e) { return false; }
            }
            function savePhotoResponse(text) {
                try {
                    const data = JSON.parse(text);
                    for (const item of (Array.isArray(data) ? data : [data])) {
                        if (Array.isArray(item?.errors)) {
                            for (const error of item.errors) {
                                window.photoGraphqlErrors.push({
                                    message: String(error.message || ''),
                                    code: error.extensions?.code || '',
                                    status: error.status || ''
                                });
                            }
                        }
                        const viewer = item?.data?.photoViewer;
                        if (viewer && Array.isArray(viewer.photos)) window.photoResponses.push(viewer);
                    }
                } catch (e) {}
            }
            const originalFetch = window.fetch;
            window.fetch = async function(...args) {
                let response;
                try {
                    response = await originalFetch.apply(this, args);
                } catch (error) {
                    const url = String(args[0]?.url || args[0]);
                    if (isPhotoGraphql(url)) window.photoHookErrors.push(String(error));
                    throw error;
                }
                if (isPhotoGraphql(response.url)) {
                    window.photoHookStatuses.push(response.status);
                    if (response.status === 429) window.photoHttp429 = true;
                    response.clone().text().then(savePhotoResponse).catch(() => {});
                }
                return response;
            };
            const open = XMLHttpRequest.prototype.open;
            const send = XMLHttpRequest.prototype.send;
            XMLHttpRequest.prototype.open = function(method, url, ...args) {
                this.photoHookUrl = String(url);
                return open.call(this, method, url, ...args);
            };
            XMLHttpRequest.prototype.send = function(body) {
                if (isPhotoGraphql(this.photoHookUrl)) {
                    this.addEventListener('load', function() {
                        window.photoHookStatuses.push(this.status);
                        if (this.status === 429) window.photoHttp429 = true;
                        try { savePhotoResponse(this.responseText); } catch (e) {}
                    });
                }
                return send.call(this, body);
            };
        """})
        return driver

    def _collect_photo_urls(self, place_id: str, name: str) -> Iterator[List[str]]:
        """직접 API를 호출하지 않고 페이지 스크롤로 발생한 응답을 수집한다."""
        driver = self._get_photo_browser()
        self._photo_thumbnail_urls = {}
        image_urls: List[str] = []
        seen: Set[str] = set()
        business_type = getattr(self, "_photo_business_type", "place")
        driver.get(f"https://m.place.naver.com/{business_type}/{place_id}/photo")
        self.log_signal_func(f"사진 응답 대기: {name}({place_id})")
        # 페이지가 비동기로 첫 요청을 보낼 시간을 짧게 확보한다.
        initial_deadline = time.monotonic() + 10
        last_response_at = None
        next_wait_log = time.monotonic()
        response_count = 0
        completed = False
        while self.running:
            state = driver.execute_script("""
                return {responses: (window.photoResponses || []).splice(0),
                        limited: window.photoHttp429, statuses: window.photoHookStatuses || [],
                        hookInstalled: Array.isArray(window.photoResponses),
                        errors: window.photoHookErrors || [],
                        graphqlErrors: window.photoGraphqlErrors || [],
                        navigationStatus: performance.getEntriesByType('navigation')[0]?.responseStatus || null,
                        title: document.title, ready: document.readyState};
            """) or {}
            now = time.monotonic()
            if last_response_at is None and now >= next_wait_log:
                self.log_signal_func(
                    f"사진 첫 응답 대기: 남은 시간 {max(0, int(initial_deadline - now))}초 / "
                    f"페이지={driver.current_url} / 제목={state.get('title')} / "
                    f"준비={state.get('ready')} / 후킹={state.get('hookInstalled')} / "
                    f"페이지 HTTP={state.get('navigationStatus')} / "
                    f"GraphQL 상태={state.get('statuses')} / "
                    f"통신 오류={state.get('errors')} / GraphQL 오류={state.get('graphqlErrors')}"
                )
                next_wait_log = now + 5
            new_urls: List[str] = []
            for response in state.get("responses") or []:
                response_count += 1
                last_response_at = time.monotonic()
                page_photos = response.get("photos") or []
                for photo in page_photos:
                    if not isinstance(photo, dict):
                        continue
                    is_blog = photo.get("sourceTitle") == "블로그"
                    if self.photo_source == "blog" and not is_blog:
                        continue
                    if self.photo_source == "place" and is_blog:
                        continue
                    if self.photo_media != "all" and str(photo.get("mediaFormat") or "").lower() != self.photo_media:
                        continue
                    original = photo.get("originalUrl")
                    if not isinstance(original, str) or not original.startswith(("http://", "https://")) or original in seen:
                        continue
                    if self.image_count is not None and len(image_urls) >= self.image_count:
                        break
                    seen.add(original)
                    image_urls.append(original)
                    new_urls.append(original)
                    self._photo_thumbnail_urls[original] = photo.get("thumbnailUrl") or ""
                self.log_signal_func(f"사진 응답 {response_count}회: {len(page_photos)}건 / 수집 {len(image_urls)}건")
                cursors = response.get("cursors") or []
                if cursors and all(isinstance(c, dict) and c.get("hasNext") is False for c in cursors):
                    completed = True
            if new_urls:
                yield new_urls
            if self.image_count is not None and len(image_urls) >= self.image_count:
                self.log_signal_func(f"이미지 수집 제한 {self.image_count}개 도달. 스크롤을 종료합니다.")
                break
            if state.get("limited"):
                self._increase_rest_after_429()
                self.log_signal_func("⚠️ 사진 요청이 HTTP 429로 제한되어 부분 수집을 종료합니다.")
                break
            if completed:
                self.log_signal_func(f"사진 마지막 페이지 확인: {len(image_urls)}건")
                break
            now = time.monotonic()
            if last_response_at is None and now >= initial_deadline:
                self.log_signal_func(
                    f"⚠️ 첫 사진 응답 대기 시간 초과: URL={driver.current_url}, "
                    f"제목={state.get('title')}, 준비={state.get('ready')}, "
                    f"후킹={state.get('hookInstalled')}, 페이지 HTTP={state.get('navigationStatus')}, "
                    f"GraphQL 상태={state.get('statuses')}, 통신 오류={state.get('errors')}, "
                    f"GraphQL 오류={state.get('graphqlErrors')}"
                )
                self.log_signal_func("⚠️ 첫 사진 응답이 없어 이 업체의 사진 수집을 종료합니다.")
                break
            if last_response_at is not None and now - last_response_at >= 33:
                self.log_signal_func(f"⚠️ 사진 응답이 33초 동안 없어 부분 수집 종료: {len(image_urls)}건")
                break
            for _ in range(3):
                if not self.running:
                    break
                driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
                if not self._wait_crawl_delay(0.2):
                    break
            if not self._wait_crawl_delay(self.photo_scroll_delay):
                break
        return

    def fetch_place_image(self, place_id: str, name: str) -> List[str]:
        if self.image_count is None and self.image_size_mb is None:
            self.log_signal_func("이미지 개수와 용량이 모두 비어 있어 이미지 수집을 건너뜁니다.")
            return []

        if not self.excel_driver:
            self.log_signal_func("[에러] excel_driver가 초기화되지 않았습니다.")
            return []

        safe_name = re.sub(r'[\\/:*?"<>|]+', "_", str(name))
        folder_name = f"{safe_name}({place_id})"
        base_dir = self.excel_driver.resolve_output_dir(self.folder_path)
        image_root = os.path.join(base_dir, self.out_dir, "images")
        folder = os.path.join(image_root, folder_name)
        # 기존 실행 파일과 섞이지 않도록 새 폴더를 만든다.
        if os.path.exists(folder):
            base_name = folder_name + "_" + self.now_stamp()
            folder_name = base_name
            suffix = 1
            while os.path.exists(os.path.join(image_root, folder_name)):
                folder_name = f"{base_name}_{suffix}"
                suffix += 1
            folder = os.path.join(image_root, folder_name)
        os.makedirs(folder, exist_ok=True)
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
        saved = 0
        saved_bytes = 0
        max_bytes = self.image_size_mb * 1024 * 1024 if self.image_size_mb is not None else None
        self.log_signal_func(f"다운로드 용량 제한: {str(self.image_size_mb) + 'MB' if self.image_size_mb is not None else '없음'} (원본 이미지 파일 합계)")
        self.log_signal_func(f"이미지 다운로드 시작 / 저장 폴더: {folder}")
        image_url_list: List[str] = []
        try:
            for batch in self._collect_photo_urls(place_id, name):
                image_url_list.extend(batch)
                saved, saved_bytes, limit_reached = self._download_photo_batch(
                    batch, len(image_url_list) - len(batch) + 1, folder, folder_name,
                    saved, saved_bytes, max_bytes, ua,
                )
                if limit_reached or not self.running:
                    break
        except Exception as e:
            self.log_signal_func(f"[에러] 사진 수집 중단: {place_id}: {e}")

        self.log_signal_func(f"이미지 저장 완료: {saved}/{len(image_url_list)}개 / {saved_bytes / (1024 * 1024):.2f}MB")
        if self.running and self.zip and saved:
            try:
                zip_path = shutil.make_archive(
                    os.path.join(image_root, folder_name), "zip",
                    root_dir=image_root, base_dir=folder_name,
                )
                self.log_signal_func(f"압축 완료: {zip_path}")
            except Exception as e:
                self.log_signal_func(f"압축 실패: {e}")
        return image_url_list

    def _download_photo_batch(
        self, batch: List[str], start_index: int, folder: str, folder_name: str,
        saved: int, saved_bytes: int, max_bytes: Optional[int], ua: str,
    ) -> tuple[int, int, bool]:
        class ImageSizeLimitReached(Exception):
            pass

        for idx, image_url in enumerate(batch, start_index):
            if not self.running:
                return saved, saved_bytes, True
            if max_bytes is not None and saved_bytes >= max_bytes:
                self.log_signal_func(f"이미지 용량 제한 {self.image_size_mb}MB 도달. 다운로드를 종료합니다.")
                return saved, saved_bytes, True
            thumbnail = self._photo_thumbnail_urls.get(image_url, "")
            candidates = [image_url]
            if thumbnail and thumbnail != image_url:
                candidates.append(thumbnail)
            success = False
            limit_reached = False
            for url in candidates:
                fpath = ""
                try:
                    with requests.get(url, stream=True, headers={"user-agent": ua}, timeout=20) as r:
                        r.raise_for_status()
                        content_type = (r.headers.get("Content-Type") or "").split(";", 1)[0].lower()
                        if not content_type.startswith("image/"):
                            raise ValueError(f"이미지 응답이 아닙니다: {content_type}")
                        ext_map = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}
                        ext = ext_map.get(content_type, ".jpg")
                        fpath = os.path.join(folder, f"{folder_name}_{idx}{ext}")
                        file_bytes = 0
                        with open(fpath, "wb") as f:
                            for chunk in r.iter_content(8192):
                                if not self.running:
                                    break
                                if chunk:
                                    if max_bytes is not None and saved_bytes + file_bytes + len(chunk) > max_bytes:
                                        raise ImageSizeLimitReached()
                                    f.write(chunk)
                                    file_bytes += len(chunk)
                        if not self.running:
                            os.remove(fpath)
                            return saved, saved_bytes, True
                    saved += 1
                    saved_bytes += file_bytes
                    success = True
                    break
                except ImageSizeLimitReached:
                    if fpath and os.path.exists(fpath):
                        os.remove(fpath)
                    limit_reached = True
                    self.log_signal_func(
                        f"이미지 용량 제한 {self.image_size_mb}MB에 도달하여 다운로드 종료: "
                        f"{saved}개 / {saved_bytes / (1024 * 1024):.2f}MB"
                    )
                    break
                except (requests.RequestException, OSError, ValueError) as e:
                    if fpath and os.path.exists(fpath):
                        try:
                            os.remove(fpath)
                        except OSError:
                            pass
                    if url == candidates[-1]:
                        self.log_signal_func(f"⚠️ 이미지 다운로드 실패 ({idx}): {e}")
            if limit_reached:
                return saved, saved_bytes, True
            failed = idx - saved
            self.log_signal_func(
                f"이미지 다운로드 진행: {idx}개 처리 / "
                f"성공 {saved}개 / 실패 {failed}개 / "
                f"용량 {saved_bytes / (1024 * 1024):.2f}MB / "
                f"{str(self.image_size_mb) + 'MB' if self.image_size_mb is not None else '제한 없음'}"
            )
        return saved, saved_bytes, max_bytes is not None and saved_bytes >= max_bytes

    def _find_place_detail_key(self, root_query: Any, place_id: str) -> str:
        """네이버가 placeDetail input 필드를 바꿔도 현재 장소의 캐시 키를 찾는다."""
        if not isinstance(root_query, dict):
            return ""

        id_token = f'"id":"{place_id}"'
        for key in root_query.keys():
            if isinstance(key, str) and key.startswith("placeDetail(") and id_token in key:
                return key
        return ""

    def _set_photo_business_type_from_html(self, soup: BeautifulSoup, place_id: str) -> None:
        """상세 HTML의 og:url에서 실제 업체 유형을 확인한다."""
        tag = soup.find("meta", attrs={"property": "og:url"})
        if not tag:
            tag = soup.find("meta", attrs={"id": "og:url"})
        meta_url = str(tag.get("content") or "").strip() if tag else ""
        parsed = urlparse(meta_url)
        parts = [part for part in parsed.path.split("/") if part]
        if (parsed.scheme == "https" and parsed.hostname in ("m.place.naver.com", "place.naver.com")
                and len(parts) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", parts[0])
                and parts[1] == str(place_id)):
            self._photo_business_type = parts[0]
            self.log_signal_func(f"사진 업체 유형 확인: {place_id} / {parts[0]} (og:url)")
        else:
            self.log_signal_func(
                f"사진 업체 유형 확인 불가: {place_id} / 입력 주소 기준 {self._photo_business_type} 사용"
            )

    # 상세조회
    def fetch_place_info(self, place_id: str) -> Optional[Dict[str, Any]]:
        url: str = f"https://m.place.naver.com/place/{place_id}"
        try:
            headers: Dict[str, str] = {
                "authority": "m.place.naver.com",
                "method": "GET",
                "scheme": "https",
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
                "accept-encoding": "gzip, deflate",
                "accept-language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
                "priority": "u=0, i",
                "sec-ch-ua": '"Not/A)Brand";v="99", "Google Chrome";v="127", "Chromium";v="127"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"Windows"',
                "sec-fetch-dest": "document",
                "sec-fetch-mode": "navigate",
                "sec-fetch-site": "none",
                "referer": f"https://m.place.naver.com/place/{place_id}",
                "sec-fetch-user": "?1",
                "upgrade-insecure-requests": "1",
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
            }

            if not self.api_client:
                self.log_signal_func("[에러] api_client가 초기화되지 않았습니다.")
                return None

            response: Any = self._call_place_api(
                f"상세 HTML Place ID {place_id}",
                lambda: self.api_client.get(url=url, headers=headers),
            )
            if not response:
                self.log_signal_func(f"⚠️ Place ID {place_id} 응답 없음.")
                return None

            soup = BeautifulSoup(response, "html.parser")
            self._set_photo_business_type_from_html(soup, place_id)
            script_tag = soup.find("script", string=re.compile("window.__APOLLO_STATE__"))

            if not script_tag or not script_tag.string:
                self.log_signal_func(f"⚠️ Place ID {place_id}의 스크립트 태그 없음 또는 비어 있음.")
                return None

            script_text = script_tag.string
            marker = "window.__APOLLO_STATE__"
            marker_index = script_text.find(marker)
            if marker_index < 0:
                self.log_signal_func(f"⚠️ Place ID {place_id} APOLLO_STATE marker 없음.")
                return None

            equal_index = script_text.find("=", marker_index)
            json_start = script_text.find("{", equal_index)
            if equal_index < 0 or json_start < 0:
                self.log_signal_func(f"⚠️ Place ID {place_id}의 JSON 시작 위치를 찾지 못했습니다.")
                return None

            try:
                # 뒤에 붙는 자바스크립트 코드와 무관하게 JSON 객체 하나만 정확히 읽는다.
                data, _ = json.JSONDecoder().raw_decode(script_text[json_start:])
            except Exception as e:
                self.log_signal_func(f"⚠️ Place ID {place_id} JSON decode 실패: {e}")
                return None

            if not isinstance(data, dict):
                self.log_signal_func(f"⚠️ Place ID {place_id} data가 dict가 아님: {type(data)}")
                return None

            base: Any = data.get(f"PlaceDetailBase:{place_id}", {})
            if not isinstance(base, dict):
                base = {}

            name: str = str(base.get("name", "") or "")
            road: str = str(base.get("road", "") or "")
            address: str = str(base.get("address", "") or "")
            roadAddress: str = str(base.get("roadAddress", "") or "")
            category: str = str(base.get("category", "") or "")
            conveniences_raw: Any = base.get("conveniences", [])
            conveniences: List[str] = [str(x) for x in conveniences_raw] if isinstance(conveniences_raw, list) else []
            phone: str = str(base.get("phone", "") or "")
            virtualPhone: str = str(base.get("virtualPhone", "") or "")

            review_stats: Any = data.get(f"VisitorReviewStatsResult:{place_id}", {})
            if not isinstance(review_stats, dict):
                review_stats = {}

            review: Any = review_stats.get("review", {}) or {}
            analysis: Any = review_stats.get("analysis", {}) or {}
            if not isinstance(review, dict):
                review = {}
            if not isinstance(analysis, dict):
                analysis = {}

            visitorReviewsScore: Union[str, float] = self.clean_number(review.get("avgRating", ""))
            visitorReviewsTotal: Union[str, float] = self.clean_number(review.get("totalCount", ""))

            voted_keyword: Any = analysis.get("votedKeyword") or {}
            if not isinstance(voted_keyword, dict):
                voted_keyword = {}
            fsasReviewsTotal: Union[str, float] = self.clean_number(voted_keyword.get("userCount", ""))

            root_query: Any = data.get("ROOT_QUERY", {})
            if not isinstance(root_query, dict):
                root_query = {}

            place_detail_key = self._find_place_detail_key(root_query, place_id)
            if not place_detail_key:
                self.log_signal_func(f"⚠️ Place ID {place_id} placeDetail key를 찾지 못했습니다.")
                return None

            place_detail_obj: Any = root_query.get(place_detail_key, {})
            if not isinstance(place_detail_obj, dict):
                place_detail_obj = {}

            # source/format 인자가 바뀌어도 접두어 기준으로 현재 응답 값을 사용한다.
            business_hours: Any = []
            new_business_hours_json: Any = []
            for key, value in place_detail_obj.items():
                if not business_hours and isinstance(key, str) and key.startswith("businessHours"):
                    business_hours = value
                if not new_business_hours_json and isinstance(key, str) and key.startswith("newBusinessHours"):
                    new_business_hours_json = value
                if business_hours and new_business_hours_json:
                    break

            urls: List[str] = []
            shop_window: Any = place_detail_obj.get("shopWindow", {})
            if not isinstance(shop_window, dict):
                shop_window = {}

            homepages: Any = shop_window.get("homepages", "")
            if isinstance(homepages, dict):
                etc_list = homepages.get("etc", [])
                if isinstance(etc_list, list):
                    for item in etc_list:
                        if isinstance(item, dict):
                            urls.append(str(item.get("url", "") or ""))

                repr_data = homepages.get("repr")
                if isinstance(repr_data, dict):
                    repr_url = repr_data.get("url", "")
                    if repr_url:
                        urls.append(str(repr_url))

            category_list: List[str] = category.split(",") if category else ["", ""]
            main_category: str = category_list[0] if len(category_list) > 0 else ""
            sub_category: str = category_list[1] if len(category_list) > 1 else ""

            image_url_list: List[str] = self.fetch_place_image(place_id, name)

            result: Dict[str, Any] = {
                "아이디": place_id,
                "이름": name,
                "이미지": image_url_list,
                "주소(지번)": address,
                "주소(도로명)": roadAddress,
                "대분류": main_category,
                "소분류": sub_category,
                "별점": visitorReviewsScore,
                "방문자리뷰수": visitorReviewsTotal,
                "블로그리뷰수": fsasReviewsTotal,
                "이용시간1": self.format_new_business_hours(new_business_hours_json),
                "이용시간2": self.format_business_hours(business_hours),
                "카테고리": category,
                "URL": url,
                "지도": f"https://map.naver.com/p/entry/place/{place_id}",
                "편의시설": ", ".join(conveniences) if conveniences else "",
                "가상번호": virtualPhone,
                "전화번호": phone,
                "사이트": urls,
                "주소지정보": road,
            }

            return result

        except requests.exceptions.RequestException as e:
            self.log_signal_func(f"❌ 네트워크 에러: Place ID {place_id}: {e}")
        except Exception as e:
            self.log_signal_func(f"❌ 처리 중 에러: Place ID {place_id}: {e}")

        return None

    # 영업시간 함수1
    def format_business_hours(self, business_hours: Any) -> str:
        formatted_hours: List[str] = []
        try:
            if business_hours and isinstance(business_hours, list):
                for hour in business_hours:
                    if not isinstance(hour, dict):
                        continue
                    day = hour.get("day", "") or ""
                    start_time = hour.get("startTime", "") or ""
                    end_time = hour.get("endTime", "") or ""
                    if day and start_time and end_time:
                        formatted_hours.append(f"{day} {start_time} - {end_time}")
        except Exception as e:
            self.log_signal_func(f"Unexpected error: {e}")
            return ""
        return "\n".join(formatted_hours).strip() if formatted_hours else ""

    # 영업시간 함수2
    def format_new_business_hours(self, new_business_hours: Any) -> str:
        formatted_hours: List[str] = []
        try:
            if new_business_hours and isinstance(new_business_hours, list):
                for item in new_business_hours:
                    if not isinstance(item, dict):
                        continue

                    status_description = item.get("businessStatusDescription", {}) or {}
                    if not isinstance(status_description, dict):
                        status_description = {}

                    status = status_description.get("status", "") or ""
                    description = status_description.get("description", "") or ""

                    if status:
                        formatted_hours.append(status)
                    if description:
                        formatted_hours.append(description)

                    bh_list = item.get("businessHours", []) or []
                    if not isinstance(bh_list, list):
                        bh_list = []

                    for info in bh_list:
                        if not isinstance(info, dict):
                            continue

                        day = info.get("day", "") or ""
                        business_hours_obj = info.get("businessHours", {}) or {}
                        if not isinstance(business_hours_obj, dict):
                            business_hours_obj = {}

                        start_time = business_hours_obj.get("start", "") or ""
                        end_time = business_hours_obj.get("end", "") or ""

                        break_hours = info.get("breakHours", []) or []
                        if not isinstance(break_hours, list):
                            break_hours = []
                        break_times = [
                            f"{(bh.get('start', '') or '')} - {(bh.get('end', '') or '')}"
                            for bh in break_hours
                            if isinstance(bh, dict)
                        ]
                        break_times_str = (", ".join(break_times) + " 브레이크타임") if break_times else ""

                        last_order_times = info.get("lastOrderTimes", []) or []
                        if not isinstance(last_order_times, list):
                            last_order_times = []
                        last_order_times_str = (
                                ", ".join([
                                    f"{(lo.get('type', '') or '')}: {(lo.get('time', '') or '')}"
                                    for lo in last_order_times
                                    if isinstance(lo, dict)
                                ]) + " 라스트오더"
                        ) if last_order_times else ""

                        if day:
                            formatted_hours.append(day)
                        if start_time and end_time:
                            formatted_hours.append(f"{start_time} - {end_time}")
                        if break_times_str:
                            formatted_hours.append(break_times_str)
                        if last_order_times_str:
                            formatted_hours.append(last_order_times_str)

        except Exception as e:
            self.log_signal_func(f"영업시간 에러: {e}")
            return ""

        return "\n".join(formatted_hours).strip() if formatted_hours else ""
