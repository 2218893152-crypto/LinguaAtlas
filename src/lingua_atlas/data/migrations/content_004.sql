CREATE TABLE reading_collections (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    method TEXT NOT NULL,
    verification TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE reading_units (
    collection_id TEXT NOT NULL REFERENCES reading_collections(id),
    position INTEGER NOT NULL CHECK (position > 0),
    language_id TEXT NOT NULL REFERENCES languages(id),
    sentence_id TEXT NOT NULL REFERENCES sentences(id) ON DELETE CASCADE,
    anchor TEXT NOT NULL,
    PRIMARY KEY (collection_id, position, language_id),
    UNIQUE (collection_id, sentence_id)
) WITHOUT ROWID;
CREATE INDEX reading_units_sentence ON reading_units(sentence_id);

CREATE TABLE phonetics_lessons (
    id TEXT PRIMARY KEY,
    language_id TEXT NOT NULL REFERENCES languages(id),
    title TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('ipa', 'tone', 'syllable', 'articulation', 'system')),
    body TEXT NOT NULL,
    diagram TEXT,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;
