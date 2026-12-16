CREATE TABLE personal_lexemes (
    id TEXT PRIMARY KEY,
    language_id TEXT NOT NULL,
    lemma TEXT NOT NULL CHECK (length(lemma) > 0),
    lemma_key TEXT NOT NULL,
    pos TEXT NOT NULL,
    UNIQUE(language_id, lemma_key, pos)
) WITHOUT ROWID;

CREATE TABLE personal_senses (
    id TEXT PRIMARY KEY,
    lexeme_id TEXT NOT NULL REFERENCES personal_lexemes(id) ON DELETE CASCADE,
    gloss_language_id TEXT NOT NULL,
    gloss TEXT NOT NULL CHECK (length(gloss) > 0),
    UNIQUE(lexeme_id, gloss_language_id, gloss)
) WITHOUT ROWID;
CREATE INDEX personal_senses_lexeme ON personal_senses(lexeme_id);
