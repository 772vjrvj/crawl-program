-- resources/customers/common/db/schema_hist.sql
-- 공통 hist 테이블
-- 모든 워커가 공통으로 사용

CREATE TABLE IF NOT EXISTS worker_job_hist (
    hist_id INTEGER PRIMARY KEY AUTOINCREMENT, -- 이력 PK
    job_id TEXT NOT NULL UNIQUE,               -- 작업 ID
    table_name TEXT NOT NULL,                  -- 상세 테이블명
    site_name TEXT NOT NULL,                   -- 사이트명
    worker_name TEXT NOT NULL,                 -- 워커명
    user_id TEXT,                              -- 작업자 ID

    start_at TEXT NOT NULL,                    -- 시작시간 yyyy-mm-dd hh:mm:ss.SSS
    end_at TEXT,                               -- 종료시간 yyyy-mm-dd hh:mm:ss.SSS
    status TEXT NOT NULL DEFAULT 'READY',      -- READY/RUNNING/SUCCESS/FAIL/STOP

    total_count INTEGER NOT NULL DEFAULT 0,    -- 전체 대상 건수
    success_count INTEGER NOT NULL DEFAULT 0,  -- 성공 건수
    fail_count INTEGER NOT NULL DEFAULT 0,     -- 실패 건수

    error_message TEXT,                        -- 대표 오류 메시지
    memo TEXT,                                 -- 메모

    created_at TEXT NOT NULL,                  -- 생성시간
    updated_at TEXT NOT NULL                   -- 수정시간
);

CREATE INDEX IF NOT EXISTS idx_worker_job_hist_site_name
ON worker_job_hist(site_name);

CREATE INDEX IF NOT EXISTS idx_worker_job_hist_worker_name
ON worker_job_hist(worker_name);

CREATE INDEX IF NOT EXISTS idx_worker_job_hist_status
ON worker_job_hist(status);

CREATE INDEX IF NOT EXISTS idx_worker_job_hist_start_at
ON worker_job_hist(start_at);

CREATE INDEX IF NOT EXISTS idx_worker_job_hist_end_at
ON worker_job_hist(end_at);