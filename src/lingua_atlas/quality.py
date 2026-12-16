"""Compute coverage from rows in the current content database."""

from collections import Counter
from random import Random


def _by_language(db, query):
    return Counter({row[0]: row[1] for row in db.execute(query)})


def _rate(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def quality_report(db, *, pack=None, sqlite_bytes=None):
    lexemes = _by_language(db, "SELECT language_id, count(*) FROM lexemes GROUP BY language_id")
    unique = _by_language(db, """
        SELECT language_id,count(*) FROM (
            SELECT DISTINCT language_id,lemma_key,coalesce(pos,'') FROM lexemes
        ) GROUP BY language_id
    """)
    effective = _by_language(db, """
        SELECT language_id,count(*) FROM (
            SELECT DISTINCT l.language_id,l.lemma_key,coalesce(l.pos,'')
            FROM lexemes l WHERE l.lemma_key<>'' AND EXISTS (
                SELECT 1 FROM senses s WHERE s.lexeme_id=l.id AND length(trim(s.gloss))>0
            )
        ) GROUP BY language_id
    """)
    measures = {
        "word_forms": "SELECT DISTINCT w.id,l.language_id FROM word_forms w JOIN lexemes l ON l.id=w.lexeme_id",
        "senses": "SELECT s.id,l.language_id FROM senses s JOIN lexemes l ON l.id=s.lexeme_id",
        "ipa": "SELECT DISTINCT l.id,l.language_id FROM pronunciations p JOIN lexemes l ON l.id=p.lexeme_id WHERE p.notation='ipa'",
        "transcribed_lexemes": "SELECT DISTINCT l.id,l.language_id FROM pronunciations p JOIN lexemes l ON l.id=p.lexeme_id",
        "pos_lexemes": "SELECT id,language_id FROM lexemes WHERE length(pos)>0",
        "themed_lexemes": "SELECT DISTINCT l.id,l.language_id FROM sense_topics t JOIN senses s ON s.id=t.sense_id JOIN lexemes l ON l.id=s.lexeme_id",
        "human_audio": """SELECT DISTINCT l.id,l.language_id FROM pronunciations p JOIN lexemes l ON l.id=p.lexeme_id
                          JOIN audio_assets a ON a.id=p.audio_id WHERE a.kind='human'""",
        "etymology": "SELECT DISTINCT l.id,l.language_id FROM etymologies e JOIN lexemes l ON l.id=e.lexeme_id",
        "frequency": "SELECT DISTINCT l.id,l.language_id FROM frequency_data f JOIN lexemes l ON l.id=f.lexeme_id",
        "chinese_gloss": """SELECT DISTINCT l.id,l.language_id FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
                            WHERE s.gloss_language_id='cmn' AND length(s.gloss)>0""",
        "annotated_sentences": """SELECT DISTINCT s.id,s.language_id FROM sentence_tokens t
                                  JOIN sentences s ON s.id=t.sentence_id WHERE length(t.upos)>0""",
        "sentences": "SELECT id,language_id FROM sentences",
        "human_audio_sentences": """SELECT s.id,s.language_id FROM sentences s
                                    JOIN audio_assets a ON a.id=s.audio_id WHERE a.kind='human'""",
        "grammar_rules": "SELECT id,language_id FROM grammar_rules",
        "etymology_cards": "SELECT id,language_id FROM etymology_nodes WHERE language_id IS NOT NULL",
        "reading_units": "SELECT collection_id,position,language_id FROM reading_units",
        "direct_lexemes": """SELECT DISTINCT l.id,l.language_id FROM translations t
                             JOIN senses s ON s.id IN(t.from_sense_id,t.to_sense_id)
                             JOIN lexemes l ON l.id=s.lexeme_id""",
        "indirect_lexemes": """SELECT DISTINCT l.id,l.language_id FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
                               WHERE s.concept_id IS NOT NULL AND EXISTS (
                                   SELECT 1 FROM senses peer JOIN lexemes p ON p.id=peer.lexeme_id
                                   WHERE peer.concept_id=s.concept_id AND l.language_id<>p.language_id)""",
    }
    measures["comparable_lexemes"] = measures["direct_lexemes"] + " UNION " + measures["indirect_lexemes"]
    related = {key: _by_language(db, f"SELECT language_id,count(*) FROM ({sql}) GROUP BY language_id")
               for key, sql in measures.items()}
    db.execute("""CREATE TEMP TABLE IF NOT EXISTS quality_direct (
                    id TEXT NOT NULL, peer TEXT NOT NULL, PRIMARY KEY (id,peer)
                ) WITHOUT ROWID""")
    db.execute("DELETE FROM quality_direct")
    db.execute("""INSERT OR IGNORE INTO quality_direct
                  SELECT a.id,b.id FROM sentence_links x JOIN sentences a ON a.id=x.from_sentence_id
                  JOIN sentences b ON b.id=x.to_sentence_id WHERE a.language_id<>b.language_id
                  UNION ALL
                  SELECT b.id,a.id FROM sentence_links x JOIN sentences a ON a.id=x.from_sentence_id
                  JOIN sentences b ON b.id=x.to_sentence_id WHERE a.language_id<>b.language_id""")
    direct = _by_language(db, """SELECT s.language_id,count(*) FROM sentences s
                                 WHERE EXISTS (SELECT 1 FROM quality_direct d WHERE d.id=s.id)
                                 GROUP BY s.language_id""")
    indirect = _by_language(db, """SELECT s.language_id,count(*) FROM sentences s WHERE EXISTS (
        SELECT 1 FROM quality_direct a JOIN quality_direct b ON a.peer=b.id
        JOIN sentences t ON t.id=b.peer WHERE a.id=s.id AND t.language_id<>s.language_id
        AND NOT EXISTS (SELECT 1 FROM quality_direct d WHERE d.id=s.id AND d.peer=b.peer))
        GROUP BY s.language_id""")

    sources_by_language = {}
    for row in db.execute(
        """SELECT language_id, source_revision_id FROM lexemes
           UNION SELECT language_id, source_revision_id FROM sentences
           UNION SELECT l.language_id,f.source_revision_id FROM frequency_data f JOIN lexemes l ON l.id=f.lexeme_id
           UNION SELECT language_id, source_revision_id FROM grammar_rules
           UNION SELECT language_id, source_revision_id FROM reading_texts
           UNION SELECT language_id,source_revision_id FROM etymology_nodes WHERE language_id IS NOT NULL
           UNION SELECT s.language_id,a.source_revision_id FROM sentences s JOIN audio_assets a ON a.id=s.audio_id"""
    ):
        sources_by_language.setdefault(row[0], []).append(row[1])
    languages = []
    for lang in db.execute("SELECT id,name_zh,tier FROM languages ORDER BY position"):
        code = lang["id"]
        row = dict(lang, lexeme_records=lexemes[code], unique_lemma_pos=unique[code], effective_lexemes=effective[code],
                   direct_sentences=direct[code], indirect_sentences=indirect[code],
                   source_revisions=sorted(set(sources_by_language.get(code, ()))))
        row.update({key: values[code] for key, values in related.items()})
        row["coverage"] = {
            **{key: _rate(row[key], lexemes[code])
               for key in ("ipa", "transcribed_lexemes", "pos_lexemes", "themed_lexemes",
                           "human_audio", "etymology", "frequency", "chinese_gloss",
                           "direct_lexemes", "indirect_lexemes", "comparable_lexemes")},
            **{key: _rate(row[key], row["sentences"])
               for key in ("annotated_sentences", "human_audio_sentences", "direct_sentences", "indirect_sentences")},
        }
        if row["tier"] == "core":
            row["minimum_lexical_target"] = 20_000
            row["minimum_lexical_gap"] = max(0, 20_000 - row["effective_lexemes"])
        row["missing"] = [key for key in ("effective_lexemes", "senses", "sentences", "ipa", "transcribed_lexemes",
                                           "human_audio", "human_audio_sentences", "etymology", "etymology_cards",
                                           "frequency", "chinese_gloss", "annotated_sentences", "grammar_rules",
                                           "reading_units", "themed_lexemes")
                          if row[key] == 0]
        languages.append(row)
    # A deterministic matching gives a conservative count of disjoint directly linked groups.
    used = set()
    groups = 0
    for first, second in db.execute("SELECT id,peer FROM quality_direct WHERE id<peer ORDER BY id,peer"):
        if first not in used and second not in used:
            used.update((first, second))
            groups += 1
    return {
        "pack": pack, "sqlite_bytes": sqlite_bytes,
        "languages": languages,
        "totals": {
            **{key: sum(row[key] for row in languages) for key in (
                "lexeme_records", "unique_lemma_pos", "effective_lexemes", "word_forms", "senses", "sentences",
                "grammar_rules", "reading_units", "human_audio_sentences", "etymology_cards",
            )},
            "direct_sentence_pairs": db.execute("SELECT count(*)/2 FROM quality_direct").fetchone()[0],
            "disjoint_direct_sentence_groups": groups,
            "direct_lexical_observations": db.execute("SELECT count(*) FROM translations").fetchone()[0],
            "direct_lexical_edges": db.execute(
                """SELECT count(*) FROM (SELECT DISTINCT min(from_sense_id,to_sense_id),
                   max(from_sense_id,to_sense_id) FROM translations)"""
            ).fetchone()[0],
            "concepts": db.execute("SELECT count(*) FROM concepts").fetchone()[0],
        },
        "topics": [dict(row) for row in db.execute(
            """SELECT v.id,v.parent_id,v.label_zh,count(DISTINCT s.lexeme_id) AS lexemes
               FROM vocabulary_topics v LEFT JOIN sense_topics t ON t.topic_id=v.id
               LEFT JOIN senses s ON s.id=t.sense_id GROUP BY v.id ORDER BY v.id""")],
        "sources": [dict(row) for row in db.execute(
            """SELECT r.id,r.source_id,s.name,r.upstream_version,r.artifact_url,r.sha256,
                      r.license_id,n.url AS license_url,coalesce(r.attribution,n.attribution) AS attribution
               FROM source_revisions r JOIN sources s ON s.id=r.source_id
               JOIN licenses n ON n.id=r.license_id ORDER BY r.id""")],
        "packs": [dict(row) for row in db.execute(
            """SELECT p.id,p.version,p.sha256,m.installed_bytes FROM language_packs p
               JOIN pack_manifests m ON m.pack_id=p.id ORDER BY p.id""")],
    }


def spot_check(db, *, seed=2712, per_language=3):
    """Return bounded source-attributed samples for editorial inspection."""
    if type(per_language) is not int or not 1 <= per_language <= 10:
        raise ValueError("Invalid sample count")
    rng = Random(seed)
    observations = {}
    for code, in db.execute("SELECT id FROM languages ORDER BY position"):
        word_count = db.execute("SELECT count(*) FROM lexemes WHERE language_id=?", (code,)).fetchone()[0]
        sentence_count = db.execute("SELECT count(*) FROM sentences WHERE language_id=?", (code,)).fetchone()[0]
        if not word_count and not sentence_count:
            continue
        words, sentences = [], []
        for index in sorted(rng.sample(range(word_count), min(per_language, word_count))):
            word = dict(db.execute(
                """SELECT l.id,l.lemma,l.pos,l.review_status,r.artifact_url,r.upstream_version,r.license_id
                   FROM lexemes l JOIN source_revisions r ON r.id=l.source_revision_id
                   WHERE l.language_id=? ORDER BY l.lemma_key,l.id LIMIT 1 OFFSET ?""",
                (code, index)).fetchone())
            word["senses"] = [dict(row) for row in db.execute(
                """SELECT id,gloss,gloss_language_id,concept_id FROM senses WHERE lexeme_id=?
                   ORDER BY ordinal,id LIMIT 4""", (word["id"],))]
            word["forms"] = [row[0] for row in db.execute(
                "SELECT form FROM word_forms WHERE lexeme_id=? ORDER BY id LIMIT 4", (word["id"],))]
            words.append(word)
        for index in sorted(rng.sample(range(sentence_count), min(per_language, sentence_count))):
            sentence = dict(db.execute(
                """SELECT s.id,s.text,s.external_id,s.contributor_attribution,r.artifact_url,r.license_id
                   FROM sentences s JOIN source_revisions r ON r.id=s.source_revision_id
                   WHERE s.language_id=? ORDER BY s.id LIMIT 1 OFFSET ?""",
                (code, index)).fetchone())
            sentence["direct_links"] = [dict(row) for row in db.execute(
                """WITH neighbors AS (
                       SELECT to_sentence_id AS id FROM sentence_links WHERE from_sentence_id=?
                       UNION SELECT from_sentence_id FROM sentence_links WHERE to_sentence_id=?
                   ) SELECT s.id,s.language_id,s.text FROM neighbors JOIN sentences s ON s.id=neighbors.id
                   ORDER BY s.id LIMIT 3""", (sentence["id"], sentence["id"]))]
            sentences.append(sentence)
        observations[code] = {"lexemes": words, "sentences": sentences}
    return {"seed": seed, "per_language_and_record_kind": per_language, "languages": observations}
