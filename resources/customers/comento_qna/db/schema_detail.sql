CREATE TABLE IF NOT EXISTS comento_qna (
    detail_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hist_id INTEGER NOT NULL,
    site_name TEXT NOT NULL,
    worker_name TEXT NOT NULL,
    table_name TEXT NOT NULL,
    job_id TEXT NOT NULL,
    user_id TEXT,
    row_status TEXT NOT NULL DEFAULT 'SUCCESS',
    row_error_message TEXT,
    row_start_at TEXT,
    row_end_at TEXT,
    keyword TEXT,
    q_questionNo TEXT,
    q_createdAt TEXT,
    q_content TEXT,
    q_category TEXT,
    q_company TEXT,
    m_canonical TEXT,
    m_title TEXT,
    r_job TEXT,
    a_no TEXT,
    a_createdAt TEXT,
    a_content TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_comento_qna_hist_id ON comento_qna (hist_id);
CREATE INDEX IF NOT EXISTS idx_comento_qna_job_id ON comento_qna (job_id);
CREATE INDEX IF NOT EXISTS idx_comento_qna_question ON comento_qna (q_questionNo);
CREATE INDEX IF NOT EXISTS idx_comento_qna_keyword ON comento_qna (keyword);
