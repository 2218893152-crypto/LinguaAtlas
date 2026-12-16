CREATE TABLE study_context (
    study_record_id TEXT PRIMARY KEY REFERENCES study_records(id) ON DELETE CASCADE,
    language_id TEXT NOT NULL,
    difficulty TEXT,
    topic TEXT,
    label TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX study_context_language ON study_context(language_id,study_record_id);
CREATE INDEX test_history_study_time ON test_history(study_record_id,completed_at,id);
CREATE INDEX test_history_time ON test_history(completed_at,id);
CREATE INDEX error_study_lookup ON error_records(content_type,content_id,occurred_at);

CREATE TABLE learning_sessions (
    slot TEXT PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL,
    cursor INTEGER NOT NULL CHECK (cursor >= 0),
    questions_json TEXT NOT NULL CHECK (json_valid(questions_json) AND json_type(questions_json)='array')
) WITHOUT ROWID;

CREATE TABLE learning_plans (
    language_id TEXT PRIMARY KEY,
    daily_items INTEGER NOT NULL CHECK (daily_items BETWEEN 1 AND 500),
    daily_minutes INTEGER NOT NULL CHECK (daily_minutes BETWEEN 1 AND 720),
    focus TEXT NOT NULL DEFAULT ''
) WITHOUT ROWID;

CREATE TABLE favorite_collections (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL UNIQUE
) WITHOUT ROWID;

CREATE TABLE favorite_members (
    collection_id TEXT NOT NULL REFERENCES favorite_collections(id) ON DELETE CASCADE,
    sense_id TEXT NOT NULL REFERENCES sense_annotations(sense_id) ON DELETE CASCADE,
    PRIMARY KEY (collection_id,sense_id)
) WITHOUT ROWID;
