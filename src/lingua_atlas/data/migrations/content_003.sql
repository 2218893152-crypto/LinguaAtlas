CREATE TABLE knowledge_snapshot (
    id TEXT PRIMARY KEY,
    digest TEXT NOT NULL CHECK (length(digest) = 64)
) WITHOUT ROWID;

CREATE TABLE grammar_notes (
    rule_id TEXT PRIMARY KEY REFERENCES grammar_rules(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('typology', 'lesson')),
    external_id TEXT,
    limit_text TEXT NOT NULL,
    exception_text TEXT,
    example_sentence_id TEXT REFERENCES sentences(id) ON DELETE SET NULL,
    exercise_prompt TEXT,
    exercise_answer TEXT,
    CHECK ((exercise_prompt IS NULL) = (exercise_answer IS NULL))
) WITHOUT ROWID;
CREATE INDEX grammar_notes_examples ON grammar_notes(example_sentence_id);

CREATE TABLE sentence_annotation (
    sentence_id TEXT PRIMARY KEY REFERENCES sentences(id) ON DELETE CASCADE,
    method TEXT NOT NULL,
    limitation TEXT NOT NULL,
    origin TEXT,
    romanization TEXT
) WITHOUT ROWID;

CREATE TABLE sentence_token_readings (
    sentence_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    romanization TEXT NOT NULL,
    PRIMARY KEY (sentence_id, position),
    FOREIGN KEY (sentence_id, position) REFERENCES sentence_tokens(sentence_id, position) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE sentence_token_glosses (
    sentence_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    gloss TEXT NOT NULL,
    rule_id TEXT NOT NULL REFERENCES grammar_rules(id) ON DELETE CASCADE,
    PRIMARY KEY (sentence_id, position),
    FOREIGN KEY (sentence_id, position) REFERENCES sentence_tokens(sentence_id, position) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX sentence_token_glosses_rule ON sentence_token_glosses(rule_id);

CREATE TABLE etymology_nodes (
    id TEXT PRIMARY KEY,
    language_id TEXT REFERENCES languages(id),
    spelling TEXT NOT NULL,
    search_key TEXT NOT NULL,
    sense_label TEXT NOT NULL,
    note TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;
CREATE INDEX etymology_lookup ON etymology_nodes(language_id, search_key, id);
CREATE INDEX etymology_search ON etymology_nodes(search_key, id);

CREATE TABLE etymology_edges (
    origin_id TEXT NOT NULL REFERENCES etymology_nodes(id),
    target_id TEXT NOT NULL REFERENCES etymology_nodes(id),
    kind TEXT NOT NULL CHECK (kind IN
        ('cognate', 'ancestor', 'borrowing', 'derivation', 'affix', 'semantic-change',
         'spelling', 'meaning', 'mnemonic', 'disputed')),
    evidence_level TEXT NOT NULL CHECK (evidence_level IN ('attested', 'reconstructed', 'comparison', 'uncertain')),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    note TEXT NOT NULL,
    PRIMARY KEY (origin_id, target_id, kind),
    CHECK (origin_id <> target_id),
    CHECK ((kind IN ('spelling','meaning','mnemonic')) = (evidence_level = 'comparison')),
    CHECK ((kind = 'disputed') = (evidence_level = 'uncertain'))
) WITHOUT ROWID;
CREATE INDEX etymology_reverse ON etymology_edges(target_id);

CREATE TABLE script_courses (
    id TEXT PRIMARY KEY,
    name_zh TEXT NOT NULL,
    script_code TEXT,
    direction TEXT NOT NULL CHECK (direction IN ('ltr','rtl')),
    overview TEXT NOT NULL,
    practice TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;

CREATE TABLE script_characters (
    codepoint INTEGER PRIMARY KEY CHECK (codepoint BETWEEN 0 AND 1114111),
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    bidi TEXT NOT NULL,
    uppercase INTEGER,
    lowercase INTEGER
);

CREATE TABLE script_course_characters (
    course_id TEXT NOT NULL REFERENCES script_courses(id),
    codepoint INTEGER NOT NULL REFERENCES script_characters(codepoint),
    PRIMARY KEY (course_id, codepoint)
) WITHOUT ROWID;

CREATE TABLE romanization_schemes (
    id TEXT PRIMARY KEY,
    name_zh TEXT NOT NULL,
    language_id TEXT NOT NULL REFERENCES languages(id),
    scope TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;

CREATE TABLE romanization_units (
    scheme_id TEXT NOT NULL REFERENCES romanization_schemes(id),
    original TEXT NOT NULL,
    romanized TEXT NOT NULL,
    PRIMARY KEY (scheme_id, original)
) WITHOUT ROWID;

CREATE TABLE knowledge_articles (
    id TEXT PRIMARY KEY,
    position INTEGER UNIQUE NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id)
) WITHOUT ROWID;

CREATE TABLE knowledge_article_links (
    article_id TEXT NOT NULL REFERENCES knowledge_articles(id),
    page TEXT NOT NULL CHECK (page IN ('roots','grammar','scripts','parallel','dictionary','languages','pedia')),
    target TEXT NOT NULL,
    title TEXT NOT NULL,
    PRIMARY KEY (article_id, page, target)
) WITHOUT ROWID;
