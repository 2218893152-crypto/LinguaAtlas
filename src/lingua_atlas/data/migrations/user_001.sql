CREATE TABLE study_records (
    id TEXT PRIMARY KEY,
    content_type TEXT NOT NULL,
    content_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    state_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state_json)),
    UNIQUE (content_type, content_id)
) WITHOUT ROWID;

CREATE TABLE review_schedule (
    study_record_id TEXT PRIMARY KEY REFERENCES study_records(id) ON DELETE CASCADE,
    due_at TEXT NOT NULL,
    algorithm_version TEXT NOT NULL,
    state_json TEXT NOT NULL CHECK (json_valid(state_json))
) WITHOUT ROWID;
CREATE INDEX review_due ON review_schedule(due_at);

CREATE TABLE test_history (
    id TEXT PRIMARY KEY,
    study_record_id TEXT REFERENCES study_records(id) ON DELETE SET NULL,
    completed_at TEXT NOT NULL,
    result_json TEXT NOT NULL CHECK (json_valid(result_json))
) WITHOUT ROWID;

CREATE TABLE error_records (
    id TEXT PRIMARY KEY,
    test_id TEXT REFERENCES test_history(id) ON DELETE SET NULL,
    content_type TEXT NOT NULL,
    content_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    detail_json TEXT NOT NULL CHECK (json_valid(detail_json))
) WITHOUT ROWID;

CREATE TABLE user_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL CHECK (json_valid(value_json))
) WITHOUT ROWID;
