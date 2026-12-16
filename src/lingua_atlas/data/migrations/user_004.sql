CREATE TABLE reading_imports (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('TXT', 'CSV', 'TSV', 'EPUB')),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    method TEXT NOT NULL,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
) WITHOUT ROWID;

CREATE TABLE reading_import_units (
    collection_id TEXT NOT NULL REFERENCES reading_imports(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position > 0),
    language_id TEXT NOT NULL,
    variety_tag TEXT,
    anchor TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (collection_id,position,language_id)
) WITHOUT ROWID;

CREATE TABLE reading_progress (
    collection_id TEXT PRIMARY KEY,
    position INTEGER NOT NULL CHECK (position > 0)
) WITHOUT ROWID;
