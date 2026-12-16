CREATE TABLE scripts (
    code TEXT PRIMARY KEY,
    name_zh TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('ltr', 'rtl'))
) WITHOUT ROWID;

CREATE TABLE languages (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL UNIQUE CHECK (position > 0),
    name_zh TEXT NOT NULL,
    native_name TEXT NOT NULL,
    iso639_3 TEXT NOT NULL UNIQUE,
    tier TEXT NOT NULL CHECK (tier IN ('core', 'extended', 'classical')),
    description TEXT NOT NULL DEFAULT ''
) WITHOUT ROWID;

CREATE TABLE language_varieties (
    tag TEXT PRIMARY KEY COLLATE NOCASE,
    language_id TEXT NOT NULL REFERENCES languages(id),
    script_code TEXT NOT NULL REFERENCES scripts(code),
    name_zh TEXT NOT NULL,
    region TEXT,
    period TEXT,
    UNIQUE (language_id, tag)
) WITHOUT ROWID;

CREATE TABLE licenses (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    attribution TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    homepage TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE source_revisions (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    license_id TEXT NOT NULL REFERENCES licenses(id),
    upstream_version TEXT NOT NULL,
    artifact_url TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    UNIQUE (source_id, sha256)
) WITHOUT ROWID;

CREATE TABLE language_packs (
    id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    schema_version INTEGER NOT NULL CHECK (schema_version > 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    license_id TEXT NOT NULL REFERENCES licenses(id)
) WITHOUT ROWID;

CREATE TABLE language_pack_members (
    pack_id TEXT NOT NULL REFERENCES language_packs(id),
    language_id TEXT NOT NULL REFERENCES languages(id),
    PRIMARY KEY (pack_id, language_id)
) WITHOUT ROWID;

CREATE TABLE concepts (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    description TEXT,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;

CREATE TABLE lexemes (
    id TEXT PRIMARY KEY,
    language_id TEXT NOT NULL REFERENCES languages(id),
    variety_tag TEXT,
    lemma TEXT NOT NULL CHECK (length(lemma) > 0),
    lemma_key TEXT NOT NULL CHECK (length(lemma_key) > 0),
    pos TEXT,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    FOREIGN KEY (language_id, variety_tag) REFERENCES language_varieties(language_id, tag)
);

CREATE INDEX lexemes_lookup ON lexemes(language_id, lemma_key, id);

CREATE TABLE external_lexeme_ids (
    source_id TEXT NOT NULL REFERENCES sources(id),
    external_id TEXT NOT NULL,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
    PRIMARY KEY (source_id, external_id)
) WITHOUT ROWID;

CREATE TABLE word_forms (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
    script_code TEXT REFERENCES scripts(code),
    form TEXT NOT NULL,
    form_key TEXT NOT NULL,
    features_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(features_json)),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;
CREATE INDEX word_forms_lookup ON word_forms(form_key, lexeme_id);
CREATE INDEX word_forms_lexeme ON word_forms(lexeme_id);

CREATE TABLE senses (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
    concept_id TEXT REFERENCES concepts(id),
    gloss_language_id TEXT NOT NULL REFERENCES languages(id),
    gloss TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;
CREATE INDEX senses_lexeme ON senses(lexeme_id, ordinal);

CREATE TABLE translations (
    id TEXT PRIMARY KEY,
    from_sense_id TEXT NOT NULL REFERENCES senses(id),
    to_sense_id TEXT NOT NULL REFERENCES senses(id),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    CHECK (from_sense_id <> to_sense_id),
    UNIQUE (from_sense_id, to_sense_id, source_revision_id)
) WITHOUT ROWID;
CREATE INDEX translations_reverse ON translations(to_sense_id);

CREATE TABLE audio_assets (
    id TEXT PRIMARY KEY,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    license_id TEXT NOT NULL REFERENCES licenses(id),
    relative_path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('human', 'synthesized')),
    speaker_attribution TEXT,
    duration_ms INTEGER CHECK (duration_ms >= 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64)
) WITHOUT ROWID;

CREATE TABLE pronunciations (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id),
    variety_tag TEXT REFERENCES language_varieties(tag),
    notation TEXT,
    transcription TEXT,
    audio_id TEXT REFERENCES audio_assets(id),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    CHECK ((notation IS NOT NULL AND transcription IS NOT NULL) OR audio_id IS NOT NULL)
) WITHOUT ROWID;
CREATE INDEX pronunciations_lexeme ON pronunciations(lexeme_id);

CREATE TABLE etymologies (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id),
    text TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;
CREATE INDEX etymologies_lexeme ON etymologies(lexeme_id);

CREATE TABLE lexical_relations (
    id TEXT PRIMARY KEY,
    from_sense_id TEXT NOT NULL REFERENCES senses(id),
    to_sense_id TEXT NOT NULL REFERENCES senses(id),
    relation_type TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    CHECK (from_sense_id <> to_sense_id),
    UNIQUE (from_sense_id, to_sense_id, relation_type, source_revision_id)
) WITHOUT ROWID;
CREATE INDEX lexical_relations_reverse ON lexical_relations(to_sense_id);

CREATE TABLE frequency_data (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    corpus TEXT,
    UNIQUE (lexeme_id, source_revision_id, metric, corpus)
) WITHOUT ROWID;

CREATE TABLE grammar_topics (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES grammar_topics(id),
    name_zh TEXT NOT NULL,
    description TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE grammar_rules (
    id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL REFERENCES grammar_topics(id),
    language_id TEXT NOT NULL REFERENCES languages(id),
    variety_tag TEXT,
    text TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    FOREIGN KEY (language_id, variety_tag) REFERENCES language_varieties(language_id, tag)
) WITHOUT ROWID;
CREATE INDEX grammar_rules_topic ON grammar_rules(topic_id, language_id);

CREATE TABLE reading_texts (
    id TEXT PRIMARY KEY,
    language_id TEXT NOT NULL REFERENCES languages(id),
    variety_tag TEXT,
    title TEXT NOT NULL,
    body TEXT,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    FOREIGN KEY (language_id, variety_tag) REFERENCES language_varieties(language_id, tag)
) WITHOUT ROWID;

CREATE TABLE sentences (
    id TEXT PRIMARY KEY,
    language_id TEXT NOT NULL REFERENCES languages(id),
    variety_tag TEXT,
    reading_text_id TEXT REFERENCES reading_texts(id),
    audio_id TEXT REFERENCES audio_assets(id),
    ordinal INTEGER CHECK (ordinal > 0),
    text TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    contributor_attribution TEXT,
    FOREIGN KEY (language_id, variety_tag) REFERENCES language_varieties(language_id, tag),
    UNIQUE (reading_text_id, ordinal)
) WITHOUT ROWID;
CREATE INDEX sentences_language ON sentences(language_id, id);

CREATE TABLE sentence_links (
    id TEXT PRIMARY KEY,
    from_sentence_id TEXT NOT NULL REFERENCES sentences(id),
    to_sentence_id TEXT NOT NULL REFERENCES sentences(id),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    CHECK (from_sentence_id <> to_sentence_id),
    UNIQUE (from_sentence_id, to_sentence_id, source_revision_id)
) WITHOUT ROWID;
CREATE INDEX sentence_links_reverse ON sentence_links(to_sentence_id);

CREATE TABLE sentence_tokens (
    sentence_id TEXT NOT NULL REFERENCES sentences(id),
    position INTEGER NOT NULL CHECK (position > 0),
    surface TEXT NOT NULL,
    lemma TEXT,
    upos TEXT,
    features_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(features_json)),
    lexeme_id TEXT REFERENCES lexemes(id),
    PRIMARY KEY (sentence_id, position)
) WITHOUT ROWID;

CREATE TABLE syntax_dependencies (
    sentence_id TEXT NOT NULL,
    dependent_position INTEGER NOT NULL,
    head_position INTEGER,
    relation TEXT NOT NULL,
    PRIMARY KEY (sentence_id, dependent_position),
    FOREIGN KEY (sentence_id, dependent_position) REFERENCES sentence_tokens(sentence_id, position),
    FOREIGN KEY (sentence_id, head_position) REFERENCES sentence_tokens(sentence_id, position),
    CHECK (head_position IS NULL OR head_position <> dependent_position)
) WITHOUT ROWID;

CREATE TABLE text_alignments (
    id TEXT PRIMARY KEY,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;

CREATE TABLE text_alignment_members (
    alignment_id TEXT NOT NULL REFERENCES text_alignments(id),
    side INTEGER NOT NULL CHECK (side IN (1, 2)),
    position INTEGER NOT NULL CHECK (position > 0),
    sentence_id TEXT NOT NULL REFERENCES sentences(id),
    PRIMARY KEY (alignment_id, side, position),
    UNIQUE (alignment_id, sentence_id)
) WITHOUT ROWID;

CREATE VIRTUAL TABLE lexeme_fts USING fts5(
    lemma_key, content='lexemes', content_rowid='rowid', tokenize='unicode61 remove_diacritics 0'
);
CREATE TRIGGER lexemes_insert AFTER INSERT ON lexemes BEGIN
    INSERT INTO lexeme_fts(rowid, lemma_key) VALUES (new.rowid, new.lemma_key);
END;
CREATE TRIGGER lexemes_delete AFTER DELETE ON lexemes BEGIN
    INSERT INTO lexeme_fts(lexeme_fts, rowid, lemma_key) VALUES ('delete', old.rowid, old.lemma_key);
END;
CREATE TRIGGER lexemes_update AFTER UPDATE ON lexemes BEGIN
    INSERT INTO lexeme_fts(lexeme_fts, rowid, lemma_key) VALUES ('delete', old.rowid, old.lemma_key);
    INSERT INTO lexeme_fts(rowid, lemma_key) VALUES (new.rowid, new.lemma_key);
END;
