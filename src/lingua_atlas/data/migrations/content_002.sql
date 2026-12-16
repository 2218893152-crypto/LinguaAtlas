ALTER TABLE source_revisions ADD COLUMN attribution TEXT;

ALTER TABLE lexemes ADD COLUMN original_spelling TEXT;
ALTER TABLE lexemes ADD COLUMN review_status TEXT NOT NULL DEFAULT 'unreviewed'
    CHECK (review_status IN ('unreviewed', 'reviewed', 'flagged'));
ALTER TABLE senses ADD COLUMN external_id TEXT;
ALTER TABLE senses ADD COLUMN gloss_key TEXT;
ALTER TABLE senses ADD COLUMN register TEXT;
ALTER TABLE senses ADD COLUMN usage TEXT;
ALTER TABLE senses ADD COLUMN review_status TEXT NOT NULL DEFAULT 'unreviewed'
    CHECK (review_status IN ('unreviewed', 'reviewed', 'flagged'));
ALTER TABLE concepts ADD COLUMN external_id TEXT;
ALTER TABLE senses ADD COLUMN gloss_source_revision_id TEXT REFERENCES source_revisions(id);
ALTER TABLE grammar_topics ADD COLUMN source_revision_id TEXT REFERENCES source_revisions(id);
ALTER TABLE sentences ADD COLUMN external_id TEXT;
ALTER TABLE sentences ADD COLUMN text_key TEXT;
ALTER TABLE frequency_data ADD COLUMN form_id TEXT REFERENCES word_forms(id);
ALTER TABLE frequency_data ADD COLUMN scope TEXT NOT NULL DEFAULT 'lexeme'
    CHECK (scope IN ('lexeme', 'form'));
ALTER TABLE frequency_data ADD COLUMN ranking INTEGER CHECK (ranking IS NULL OR ranking > 0);
ALTER TABLE frequency_data ADD COLUMN corpus_version TEXT;

CREATE INDEX senses_concept ON senses(concept_id, lexeme_id, id) WHERE concept_id IS NOT NULL;
CREATE UNIQUE INDEX senses_external ON senses(source_revision_id, external_id) WHERE external_id IS NOT NULL;
CREATE UNIQUE INDEX concepts_external ON concepts(source_revision_id, external_id) WHERE external_id IS NOT NULL;
CREATE UNIQUE INDEX sentences_external ON sentences(source_revision_id, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX sentences_text ON sentences(language_id, text_key, id) WHERE text_key IS NOT NULL;
CREATE INDEX lexemes_source ON lexemes(source_revision_id);
CREATE INDEX lexemes_variety ON lexemes(variety_tag, lemma_key, id);
CREATE INDEX sentences_source ON sentences(source_revision_id);
CREATE INDEX frequency_lexeme ON frequency_data(lexeme_id);
CREATE INDEX readings_source ON reading_texts(source_revision_id);
CREATE INDEX tokens_lexeme ON sentence_tokens(lexeme_id);
CREATE INDEX alignment_sentences ON text_alignment_members(sentence_id);
CREATE INDEX pron_audio ON pronunciations(audio_id);
CREATE INDEX lexical_relations_source ON lexical_relations(source_revision_id);
CREATE INDEX word_forms_source ON word_forms(source_revision_id);
CREATE INDEX senses_source ON senses(source_revision_id);

CREATE TABLE vocabulary_topics (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES vocabulary_topics(id),
    label_zh TEXT NOT NULL
) WITHOUT ROWID;

INSERT INTO vocabulary_topics VALUES
 ('life', NULL, '生活与社会'), ('nature', NULL, '自然与数量'), ('knowledge', NULL, '知识与文化'),
 ('daily', 'life', '日常生活'), ('body', 'life', '人体'), ('family', 'life', '家庭与亲属'),
 ('food', 'life', '饮食'), ('produce', 'food', '水果蔬菜'), ('plants-animals', 'nature', '动植物'),
 ('geography', 'nature', '自然地理'), ('weather', 'nature', '天气气候'), ('time', 'nature', '时间日期'),
 ('numbers', 'nature', '数字数量'), ('colors', 'nature', '颜色形状'), ('clothes', 'life', '衣物服饰'),
 ('home', 'life', '房屋家具'), ('transport', 'life', '城市交通'), ('travel', 'life', '旅游住宿'),
 ('shopping', 'life', '购物消费'), ('social', 'life', '情感社交'), ('health', 'life', '医疗健康'),
 ('education', 'life', '教育学习'), ('jobs', 'life', '职业工作'), ('commerce', 'life', '商业经济'),
 ('finance', 'commerce', '金融贸易'), ('history', 'knowledge', '历史文化'), ('politics', 'life', '政治法律'),
 ('philosophy', 'knowledge', '哲学宗教'), ('math', 'knowledge', '数学'), ('physics', 'knowledge', '物理'),
 ('chemistry', 'knowledge', '化学'), ('biology', 'knowledge', '生物'), ('computing', 'knowledge', '计算机'),
 ('engineering', 'knowledge', '工程技术'), ('arts', 'knowledge', '文学艺术'), ('music', 'arts', '音乐'),
 ('games', 'knowledge', '游戏动漫'), ('sports', 'life', '体育运动'), ('research', 'knowledge', '学术研究'),
 ('internet', 'knowledge', '网络流行语'), ('slang', 'life', '常见俚语'),
 ('technical', 'knowledge', '专业术语');

CREATE TABLE sense_topics (
    sense_id TEXT NOT NULL REFERENCES senses(id) ON DELETE CASCADE,
    topic_id TEXT NOT NULL REFERENCES vocabulary_topics(id),
    source_revision_id TEXT NOT NULL REFERENCES source_revisions(id),
    evidence TEXT NOT NULL,
    PRIMARY KEY (sense_id, topic_id, source_revision_id)
) WITHOUT ROWID;
CREATE INDEX sense_topics_topic ON sense_topics(topic_id, sense_id);

CREATE TABLE pack_sources (
    pack_id TEXT NOT NULL REFERENCES language_packs(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL UNIQUE REFERENCES sources(id),
    PRIMARY KEY (pack_id, source_id)
) WITHOUT ROWID;

CREATE TABLE pack_manifests (
    pack_id TEXT PRIMARY KEY REFERENCES language_packs(id) ON DELETE CASCADE,
    manifest_json TEXT NOT NULL CHECK (json_valid(manifest_json)),
    installed_bytes INTEGER NOT NULL CHECK (installed_bytes >= 0)
) WITHOUT ROWID;

CREATE TABLE pack_checkpoints (
    asset TEXT PRIMARY KEY,
    rows_committed INTEGER NOT NULL CHECK (rows_committed >= 0),
    offset_committed INTEGER NOT NULL CHECK (offset_committed >= 0),
    finished INTEGER NOT NULL CHECK (finished IN (0, 1))
) WITHOUT ROWID;

CREATE TABLE search_documents (
    rowid INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lemma', 'form', 'gloss')),
    item_id TEXT NOT NULL,
    lexeme_id TEXT NOT NULL REFERENCES lexemes(id) ON DELETE CASCADE,
    language_id TEXT NOT NULL REFERENCES languages(id),
    query_key TEXT NOT NULL,
    UNIQUE(kind, item_id)
);
CREATE INDEX search_documents_lexeme ON search_documents(lexeme_id);
CREATE INDEX search_documents_exact ON search_documents(language_id, query_key, lexeme_id) WHERE kind <> 'gloss';

CREATE VIRTUAL TABLE content_fts USING fts5(
    query_key, content='search_documents', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 0'
);

CREATE TABLE search_ngrams (
    language_id TEXT NOT NULL REFERENCES languages(id),
    gram TEXT NOT NULL,
    document_id INTEGER NOT NULL REFERENCES search_documents(rowid) ON DELETE CASCADE,
    PRIMARY KEY (language_id, gram, document_id)
) WITHOUT ROWID;
CREATE INDEX search_ngrams_document ON search_ngrams(document_id);

CREATE TRIGGER search_documents_insert AFTER INSERT ON search_documents BEGIN
    INSERT INTO content_fts(rowid, query_key) VALUES (new.rowid, new.query_key);
    INSERT INTO search_ngrams(language_id, gram, document_id)
    SELECT new.language_id, grams.gram, new.rowid FROM (
        WITH RECURSIVE positions(pos) AS (
            SELECT 1 WHERE new.kind <> 'gloss'
                AND new.language_id IN ('cmn','yue','nan','wuu','lzh','ja','ko')
                AND length(new.query_key) > 0
            UNION ALL SELECT pos + 1 FROM positions WHERE pos < length(new.query_key)
        )
        SELECT substr(new.query_key, pos, 1) AS gram FROM positions
        UNION
        SELECT substr(new.query_key, pos, 2) FROM positions WHERE pos < length(new.query_key)
    ) AS grams;
END;
CREATE TRIGGER search_documents_delete AFTER DELETE ON search_documents BEGIN
    INSERT INTO content_fts(content_fts, rowid, query_key)
    VALUES ('delete', old.rowid, old.query_key);
END;

CREATE TRIGGER lexemes_search_insert AFTER INSERT ON lexemes BEGIN
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    VALUES ('lemma', new.id, new.id, new.language_id, new.lemma_key);
END;
CREATE TRIGGER lexemes_search_update AFTER UPDATE OF lemma_key, language_id ON lexemes BEGIN
    DELETE FROM search_documents WHERE kind = 'lemma' AND item_id = old.id;
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    VALUES ('lemma', new.id, new.id, new.language_id, new.lemma_key);
END;
CREATE TRIGGER forms_search_insert AFTER INSERT ON word_forms BEGIN
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    SELECT 'form', new.id, new.lexeme_id, language_id, new.form_key FROM lexemes WHERE id = new.lexeme_id;
END;
CREATE TRIGGER forms_search_delete AFTER DELETE ON word_forms BEGIN
    DELETE FROM search_documents WHERE kind = 'form' AND item_id = old.id;
END;
CREATE TRIGGER forms_search_update AFTER UPDATE OF form_key, lexeme_id ON word_forms BEGIN
    DELETE FROM search_documents WHERE kind = 'form' AND item_id = old.id;
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    SELECT 'form', new.id, new.lexeme_id, language_id, new.form_key FROM lexemes WHERE id = new.lexeme_id;
END;
CREATE TRIGGER senses_search_insert AFTER INSERT ON senses BEGIN
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    SELECT 'gloss', new.id, new.lexeme_id, language_id, coalesce(new.gloss_key, lower(new.gloss))
    FROM lexemes WHERE id = new.lexeme_id;
END;
CREATE TRIGGER senses_search_delete AFTER DELETE ON senses BEGIN
    DELETE FROM search_documents WHERE kind = 'gloss' AND item_id = old.id;
END;
CREATE TRIGGER senses_search_update AFTER UPDATE OF gloss_key, gloss, lexeme_id ON senses BEGIN
    DELETE FROM search_documents WHERE kind = 'gloss' AND item_id = old.id;
    INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
    SELECT 'gloss', new.id, new.lexeme_id, language_id, coalesce(new.gloss_key, lower(new.gloss))
    FROM lexemes WHERE id = new.lexeme_id;
END;

INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
SELECT 'lemma', id, id, language_id, lemma_key FROM lexemes;
INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
SELECT 'form', w.id, w.lexeme_id, l.language_id, w.form_key FROM word_forms w JOIN lexemes l ON l.id=w.lexeme_id;
INSERT INTO search_documents(kind, item_id, lexeme_id, language_id, query_key)
SELECT 'gloss', s.id, s.lexeme_id, l.language_id, lower(s.gloss) FROM senses s JOIN lexemes l ON l.id=s.lexeme_id;
