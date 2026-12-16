"""Bounded, offline queries for the dictionary workbench."""

from lingua_atlas.catalog import search_key

CJK = frozenset(("cmn", "yue", "nan", "wuu", "lzh", "ja", "ko"))


def _page_size(limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Page size must be an integer between 1 and 100")
    return limit


def search(db, language_id, text="", *, mode="text", after=None, limit=25):
    """Return rows and a stable next cursor (lemma_key, lexeme_id), or None."""
    limit = _page_size(limit)
    key = search_key(text.strip())
    if len(key) > 256 or "\0" in key or mode not in {"text", "exact", "gloss"}:
        raise ValueError("Invalid search text or mode")
    after = after or ("", "")
    query, parameters = "", []
    if key and mode == "exact":
        query = """
            SELECT lexeme_id FROM search_documents
            WHERE language_id=? AND query_key=? AND kind <> 'gloss'
        """
        parameters = [language_id, key]
    elif key and language_id in CJK and mode == "text":
        query = """
            SELECT d.lexeme_id FROM search_ngrams n
            JOIN search_documents d ON d.rowid=n.document_id
            WHERE n.language_id=? AND n.gram=? AND instr(d.query_key, ?) > 0
        """
        parameters = [language_id, key[:2], key]
    elif key:
        query = """
            SELECT d.lexeme_id FROM content_fts
            JOIN search_documents d ON d.rowid=content_fts.rowid
            WHERE content_fts MATCH ? AND d.language_id=? AND
                  CASE WHEN ?='gloss' THEN d.kind='gloss' ELSE d.kind<>'gloss' END
        """
        parameters = ['"' + key.replace('"', '""') + '"', language_id, mode]

    matches = f"AND l.id IN ({query})" if query else ""
    rows = db.execute(
        f"""SELECT l.id, l.lemma, l.lemma_key, l.pos, l.variety_tag, l.review_status
            FROM lexemes l
            WHERE l.language_id=? AND (l.lemma_key,l.id)>(?,?) {matches}
            ORDER BY l.lemma_key,l.id LIMIT ?""",
        (language_id, *after, *parameters, limit + 1),
    ).fetchall()
    next_cursor = tuple(rows[limit-1][field] for field in ("lemma_key", "id")) if len(rows) > limit else None
    return rows[:limit], next_cursor


def senses(db, lexeme_id, *, after=(0, ""), limit=50):
    return db.execute(
        """SELECT s.*, r.upstream_version, r.artifact_url, r.attribution, n.id AS license_id,
                  coalesce(g.license_id,r.license_id) AS gloss_license_id,
                  coalesce(g.artifact_url,r.artifact_url) AS gloss_artifact_url
           FROM senses s JOIN source_revisions r ON r.id=s.source_revision_id
           JOIN licenses n ON n.id=r.license_id
           LEFT JOIN source_revisions g ON g.id=s.gloss_source_revision_id
           WHERE s.lexeme_id=? AND (s.ordinal,s.id)>(?,?)
           ORDER BY s.ordinal,s.id LIMIT ?""", (lexeme_id, *after, _page_size(limit)),
    ).fetchall()


def translations(db, sense_id, target_language, *, limit=50):
    """Return explicit edges and independently labeled, ILI-based candidates."""
    return db.execute(
        """WITH observations AS (
               SELECT to_sense_id AS id, source_revision_id FROM translations WHERE from_sense_id=?
               UNION SELECT from_sense_id, source_revision_id FROM translations WHERE to_sense_id=?
           ), direct AS (
               SELECT id, min(source_revision_id) AS source_revision_id,
                      json_group_array(source_revision_id) AS evidence
               FROM observations GROUP BY id
           ), matches AS (
               SELECT id, source_revision_id, evidence, 'direct' AS kind FROM direct
               UNION ALL
               SELECT peer.id, c.source_revision_id, json_array(c.source_revision_id), 'indirect' FROM senses origin
               JOIN concepts c ON c.id=origin.concept_id
               JOIN senses peer ON peer.concept_id=c.id AND peer.id<>origin.id
               WHERE origin.id=? AND NOT EXISTS (SELECT 1 FROM direct WHERE id=peer.id)
           )
           SELECT s.id, l.id AS lexeme_id, l.lemma, s.gloss, matches.kind,
                  matches.source_revision_id, matches.evidence, s.concept_id
           FROM matches JOIN senses s ON s.id=matches.id JOIN lexemes l ON l.id=s.lexeme_id
           WHERE l.language_id=? ORDER BY matches.kind, l.lemma_key, s.id LIMIT ?""",
        (sense_id, sense_id, sense_id, target_language, _page_size(limit)),
    ).fetchall()


def parallel_sentences(db, sentence_id, target_language, *, limit=50):
    """Return observed direct sentence links and two-hop candidates."""
    return db.execute(
        """WITH neighbors AS (
               SELECT to_sentence_id AS id, source_revision_id FROM sentence_links WHERE from_sentence_id=?
               UNION SELECT from_sentence_id, source_revision_id FROM sentence_links WHERE to_sentence_id=?
           ), indirect AS (
               SELECT l.to_sentence_id AS id, n.id AS via, l.source_revision_id FROM neighbors n
               JOIN sentence_links l ON l.from_sentence_id=n.id
               UNION SELECT l.from_sentence_id, n.id, l.source_revision_id FROM neighbors n
               JOIN sentence_links l ON l.to_sentence_id=n.id
           ), matches AS (
               SELECT id, NULL AS via, source_revision_id, 'direct' AS kind FROM neighbors
               UNION ALL
               SELECT id, via, source_revision_id, 'indirect' FROM indirect
               WHERE indirect.id<>? AND NOT EXISTS (SELECT 1 FROM neighbors WHERE id=indirect.id)
           )
           SELECT s.*, matches.kind, matches.via, matches.source_revision_id AS relation_source
           FROM matches JOIN sentences s ON s.id=matches.id
           WHERE s.language_id=? ORDER BY matches.kind,s.id,matches.via LIMIT ?""",
        (sentence_id, sentence_id, sentence_id, target_language, _page_size(limit)),
    ).fetchall()
