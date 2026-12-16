"""Offline workbench queries and user-owned vocabulary annotations."""

import csv
import json
import time
from dataclasses import dataclass
from itertools import chain

from lingua_atlas.reading import mastery
from lingua_atlas.catalog import search_key
from lingua_atlas.database import DATA, connect
from lingua_atlas.lexicon import CJK, _page_size, senses, translations

POS = {
    "n": "名词", "v": "动词", "a": "形容词", "s": "卫星形容词", "r": "副词",
}
KINDS = {"direct": "直接", "indirect": "同概念推导", "near": "近义证据", "personal": "我的对应"}
EMPTY = "暂无可靠对应资料"
ASCII_WIDTH = {0x3000: 0x20, **{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}}


def families():
    with DATA.joinpath("families.tsv").open(encoding="utf-8", newline="") as stream:
        return {row["id"]: row for row in csv.DictReader(stream, delimiter="\t")}


@dataclass(frozen=True)
class Filters:
    topic: str = ""
    pos: str = ""
    minimum_zipf: float | None = None
    difficulty: str = ""


@dataclass(frozen=True)
class Lookup:
    text: str
    languages: tuple[str, ...]
    mode: str = "text"
    filters: Filters = Filters()
    private: bool = False


def _slots(values):
    return ",".join("?" for _ in values)


def _query_key(text):
    # Preserve stored spellings. Accept width variants of Latin/ASCII input.
    original = search_key(text.strip())
    folded = search_key(text.translate(ASCII_WIDTH).strip())
    if len(original) > 256 or "\0" in original:
        raise ValueError("查询限 256 个字符")
    return tuple(dict.fromkeys((original, folded)))


def _matches(languages, keys, mode):
    """Return matching lexeme IDs or matching concept IDs and bound parameters."""
    scopes = _slots(languages)
    if mode == "exact":
        return (f"""SELECT lexeme_id FROM search_documents WHERE language_id IN ({scopes})
                    AND query_key IN ({_slots(keys)}) AND kind <> 'gloss'""", (*languages, *keys))
    cjk = tuple(lang for lang in languages if lang in CJK and mode == "text")
    tokens = tuple(lang for lang in languages if lang not in cjk)
    queries, params = [], []
    if cjk:
        for key in keys:
            queries.append(
                f"""SELECT d.lexeme_id FROM search_ngrams n JOIN search_documents d ON d.rowid=n.document_id
                    WHERE n.language_id IN ({_slots(cjk)}) AND n.gram=? AND instr(d.query_key,?)>0"""
            )
            params.extend((*cjk, key[:2], key))
    if tokens:
        term = " OR ".join('"' + key.replace('"', '""') + '"' for key in keys)
        if mode == "concept":
            match = (
                f"""SELECT s.concept_id FROM content_fts JOIN search_documents d ON d.rowid=content_fts.rowid
                   JOIN senses s ON s.id=d.item_id AND d.kind='gloss'
                   WHERE content_fts MATCH ? AND s.concept_id IS NOT NULL
                   UNION
                   SELECT s.concept_id FROM search_documents d JOIN senses s ON s.lexeme_id=d.lexeme_id
                   WHERE d.language_id IN ({scopes}) AND d.kind<>'gloss'
                       AND d.query_key=? AND s.concept_id IS NOT NULL"""
            )
            return (match, (term, *languages, keys[-1]))
        condition = "d.kind='gloss'" if mode == "gloss" else "d.kind<>'gloss'"
        queries.append(
            f"""SELECT d.lexeme_id FROM content_fts JOIN search_documents d ON d.rowid=content_fts.rowid
                WHERE content_fts MATCH ? AND d.language_id IN ({_slots(tokens)}) AND {condition}"""
        )
        params.extend((term, *tokens))
    return " UNION ALL ".join(queries), params


def dictionary_page(db, request: Lookup, *, after=None, limit=35):
    limit = _page_size(limit)
    if not request.languages:
        return [], None
    keys = _query_key(request.text)
    if request.mode not in {"text", "exact", "gloss", "concept"}:
        raise ValueError("未知检索方式")
    filters = request.filters
    candidate_sql, candidates = "", []
    conditions = [f"l.language_id IN ({_slots(request.languages)})"]
    values = list(request.languages)
    if after:
        conditions.append("(l.language_id,l.lemma_key,l.id)>(?,?,?)")
        values.extend(after)
    if keys[0]:
        concept_id = request.text.strip()
        if request.mode == "concept" and db.execute("SELECT 1 FROM concepts WHERE id=?", (concept_id,)).fetchone():
            candidate_sql = "SELECT lexeme_id FROM senses WHERE concept_id=?"
            candidates = [concept_id]
        else:
            match, params = _matches(request.languages, keys, request.mode)
            candidate_sql = f"SELECT lexeme_id FROM senses WHERE concept_id IN ({match})" if request.mode == "concept" else match
            candidates = list(params)
    elif request.mode == "concept":
        conditions.append("EXISTS (SELECT 1 FROM senses s WHERE s.lexeme_id=l.id AND s.concept_id IS NOT NULL)")
    if filters.pos:
        conditions.append("l.pos=?")
        values.append(filters.pos)
    zipf = "(SELECT max(f.value) FROM frequency_data f WHERE f.lexeme_id=l.id AND f.metric='zipf')"
    frequency_conditions, frequency_parameters = [], []
    if filters.minimum_zipf is not None:
        frequency_conditions.append(">=?")
        frequency_parameters.append(filters.minimum_zipf)
    difficulty = {"common": (">=5",), "intermediate": (">=3.5", "<5"),
                  "rare": ("<3.5",), "unknown": (" IS NULL",)}
    if filters.difficulty:
        if filters.difficulty not in difficulty:
            raise ValueError("未知难度")
        frequency_conditions.extend(difficulty[filters.difficulty])
    if frequency_conditions:
        if not candidate_sql and (filters.minimum_zipf is not None or filters.difficulty != "unknown"):
            metric = " AND ".join("max(value)" + condition for condition in frequency_conditions)
            candidate_sql = f"SELECT lexeme_id FROM frequency_data WHERE metric='zipf' GROUP BY lexeme_id HAVING {metric}"
            candidates = frequency_parameters
        else:
            conditions.extend(zipf + condition for condition in frequency_conditions)
            values.extend(frequency_parameters)
    if filters.topic:
        topic_matches = """SELECT s.lexeme_id
                           FROM sense_topics t INDEXED BY sense_topics_topic
                           CROSS JOIN senses s ON s.id=t.sense_id
                           WHERE t.topic_id IN (
                               WITH RECURSIVE topics(id) AS (
                                   SELECT ? UNION SELECT v.id FROM vocabulary_topics v JOIN topics ON v.parent_id=topics.id
                               ) SELECT id FROM topics
                           )"""
        if candidate_sql:
            candidate_sql = f"SELECT lexeme_id FROM ({candidate_sql}) INTERSECT {topic_matches}"
            candidates = [*candidates, filters.topic]
        else:
            candidate_sql, candidates = topic_matches, [filters.topic]
    # Enumerate a bounded search result set before visiting lexemes. Walking the entire
    # language index for a rare term can otherwise dominate an exact lookup.
    prefix = f"WITH matches AS (SELECT DISTINCT lexeme_id FROM ({candidate_sql}))," if candidate_sql else "WITH"
    source = "matches CROSS JOIN lexemes l ON l.id=matches.lexeme_id" if candidate_sql else "lexemes l"
    rows = db.execute(
        f"""{prefix} page AS MATERIALIZED (
                SELECT l.id,l.language_id,l.lemma,l.lemma_key,l.pos,l.source_revision_id
                FROM {source} WHERE {' AND '.join(conditions)}
                ORDER BY l.language_id,l.lemma_key,l.id LIMIT ?
            )
            SELECT l.id,l.language_id,l.lemma,l.lemma_key,l.pos,{zipf} AS zipf,
                   source.name AS source,
                   (SELECT gloss FROM senses WHERE lexeme_id=l.id ORDER BY ordinal,id LIMIT 1) AS preview
            FROM page l JOIN source_revisions r ON r.id=l.source_revision_id
            JOIN sources source ON source.id=r.source_id
            ORDER BY l.language_id,l.lemma_key,l.id""",
        (*candidates, *values, limit + 1),
    ).fetchall()
    return _result_page(rows, limit)

def _result_page(rows, limit):
    cursor = tuple(rows[limit - 1][key] for key in ("language_id", "lemma_key", "id")) if len(rows) > limit else None
    return [dict(row) for row in rows[:limit]], cursor


def personal_page(db, request, *, after=None, limit=35):
    limit = _page_size(limit)
    if not request.languages:
        return [], None
    keys = _query_key(request.text)
    query = f"""SELECT l.*,NULL AS zipf,'私人词表' AS source,
                       (SELECT gloss FROM personal_senses WHERE lexeme_id=l.id ORDER BY id LIMIT 1) AS preview
                FROM personal_lexemes l WHERE l.language_id IN ({_slots(request.languages)})
                AND (l.language_id,l.lemma_key,l.id)>(?,?,?)"""
    params = [*request.languages, *(after or ("", "", ""))]
    if keys[0]:
        if request.mode == "exact":
            query += f" AND l.lemma_key IN ({_slots(keys)})"
            params.extend(keys)
        elif request.mode == "gloss":
            # SELECT uses the same Unicode normalization as the official index.
            db.create_function("atlas_search_key", 1, search_key, deterministic=True)
            query += """ AND EXISTS (SELECT 1 FROM personal_senses s WHERE s.lexeme_id=l.id
                          AND instr(atlas_search_key(s.gloss),?)>0)"""
            params.append(keys[0])
        else:
            query += f" AND ({' OR '.join('instr(l.lemma_key,?)>0' for _ in keys)})"
            params.extend(keys)
    rows = db.execute(query + " ORDER BY l.language_id,l.lemma_key,l.id LIMIT ?", (*params, limit + 1)).fetchall()
    return _result_page(rows, limit)


def _sense_rows(content, user, lexeme_id, after=(0, ""), limit=30):
    if lexeme_id.startswith("personal:"):
        return [dict(row) for row in user.execute(
            """SELECT s.*, 0 AS ordinal FROM personal_senses s WHERE lexeme_id=? AND id>?
               ORDER BY id LIMIT ?""", (lexeme_id, after[1], limit),
        )]
    return [dict(row) for row in senses(content, lexeme_id, after=after, limit=limit)]


def entry_details(content, user, lexeme_id, *, wanted=None, after=(0, "")):
    private = lexeme_id.startswith("personal:")
    db = user if private else content
    sql = ("SELECT * FROM personal_lexemes WHERE id=?" if private else
           """SELECT l.*, r.upstream_version, r.artifact_url, r.attribution, r.license_id, s.name AS source
              FROM lexemes l JOIN source_revisions r ON r.id=l.source_revision_id
              JOIN sources s ON s.id=r.source_id WHERE l.id=?""")
    entry = db.execute(sql, (lexeme_id,)).fetchone()
    if entry is None:
        return None
    rows = _sense_rows(content, user, lexeme_id, after, 31)
    more = (rows[29]["ordinal"], rows[29]["id"]) if len(rows) > 30 else None
    rows = rows[:30]
    if wanted and not after[1] and all(row["id"] != wanted for row in rows):
        table = "personal_senses" if private else "senses"
        needle = db.execute(f"SELECT id FROM {table} WHERE id=? AND lexeme_id=?", (wanted, lexeme_id)).fetchone()
        if needle is not None:
            if private:
                selected = user.execute("SELECT *,0 AS ordinal FROM personal_senses WHERE id=?", (wanted,)).fetchone()
                if selected is not None:
                    rows.append(dict(selected))
            else:
                rank = content.execute("SELECT ordinal FROM senses WHERE id=?", (wanted,)).fetchone()[0]
                selected = next((row for row in _sense_rows(content, user, lexeme_id, (rank, ""), 100)
                                 if row["id"] == wanted), None)
                if selected:
                    rows.append(selected)
    for row in rows:
        row["annotation"] = annotation(user, row["id"])
        row["mastery"] = mastery(user, row["id"])
        row["gloss_display"] = row["annotation"]["corrected_gloss"] or row["gloss"]
        if row.get("concept_id"):
            concept = content.execute("SELECT description FROM concepts WHERE id=?", (row["concept_id"],)).fetchone()
            row["concept_description"] = concept["description"] if concept else None
        row["personal_links"] = [dict(peer) for peer in (
            sense_ref(content, user, target) for target in personal_links(user, row["id"], limit=20)
        ) if peer is not None]
        row["topics"] = [] if private else [item[0] for item in content.execute(
            """SELECT DISTINCT v.label_zh FROM sense_topics t JOIN vocabulary_topics v ON v.id=t.topic_id
               WHERE t.sense_id=? ORDER BY v.id""", (row["id"],),
        )]
    result = dict(entry)
    result.update(senses=rows, more_senses=more, private=private)
    result["forms"] = [] if private else [dict(row) for row in content.execute(
        "SELECT form,script_code,features_json FROM word_forms WHERE lexeme_id=? ORDER BY form_key,id LIMIT 40",
        (lexeme_id,),
    )]
    result["pronunciations"] = [] if private else [dict(row) for row in content.execute(
        """SELECT notation,transcription FROM pronunciations WHERE lexeme_id=?
           AND transcription IS NOT NULL ORDER BY notation,id LIMIT 20""", (lexeme_id,),
    )]
    result["frequency"] = [] if private else [dict(row) for row in content.execute(
        """SELECT metric,value,scope,corpus,corpus_version FROM frequency_data
           WHERE lexeme_id=? ORDER BY metric,value DESC,id LIMIT 12""", (lexeme_id,),
    )]
    return result


def sense_ref(content, user, sense_id):
    if sense_id.startswith("personal:"):
        return user.execute(
            """SELECT s.id,s.gloss,s.gloss_language_id,l.id AS lexeme_id,l.lemma,l.language_id,NULL AS variety_tag
               FROM personal_senses s JOIN personal_lexemes l ON l.id=s.lexeme_id WHERE s.id=?""", (sense_id,),
        ).fetchone()
    return content.execute(
        """SELECT s.id,s.gloss,s.gloss_language_id,l.id AS lexeme_id,l.lemma,l.language_id,l.variety_tag
           FROM senses s JOIN lexemes l ON l.id=s.lexeme_id WHERE s.id=?""", (sense_id,),
    ).fetchone()


def personal_links(user, sense_id, *, limit):
    return [row[0] for row in user.execute(
        """SELECT to_sense_id FROM personal_correspondences WHERE from_sense_id=?
           UNION ALL SELECT from_sense_id FROM personal_correspondences WHERE to_sense_id=?
           ORDER BY 1 LIMIT ?""", (sense_id, sense_id, limit),
    )]


def compare(content, user, sense_id, targets):
    target_set = set(targets)
    result = {language: [] for language in targets}
    origin = sense_ref(content, user, sense_id)
    if origin is None:
        return None, result
    origin = dict(origin)
    origin_correction = annotation(user, sense_id)["corrected_gloss"]
    origin["corrected"] = bool(origin_correction)
    origin["gloss"] = origin_correction or origin["gloss"]
    if not sense_id.startswith("personal:"):
        # Only installed languages with evidence are queried, including across all 38 columns.
        available = {row[0] for row in content.execute(
            "SELECT id FROM languages WHERE EXISTS (SELECT 1 FROM lexemes WHERE language_id=languages.id)"
        )}
        for language in available & target_set:
            rows = translations(content, sense_id, language, limit=100)
            result[language] = [dict(row) for row in rows]
            for candidate in result[language]:
                ref = sense_ref(content, user, candidate["id"])
                candidate["gloss_language_id"] = ref["gloss_language_id"]
                candidate["variety_tag"] = ref["variety_tag"]
        if target_set:
            peer_query = f"""WITH known AS (
                SELECT to_sense_id AS id, source_revision_id FROM lexical_relations
                WHERE from_sense_id=? AND relation_type IN ('synonym','near_synonym')
                UNION SELECT from_sense_id, source_revision_id FROM lexical_relations
                WHERE to_sense_id=? AND relation_type IN ('synonym','near_synonym')
            ) SELECT s.id,s.gloss,s.gloss_language_id,l.id AS lexeme_id,l.lemma,l.language_id,l.variety_tag,
                     json_group_array(k.source_revision_id) AS evidence
              FROM known k JOIN senses s ON s.id=k.id JOIN lexemes l ON l.id=s.lexeme_id
              WHERE l.language_id IN ({_slots(target_set)})
              GROUP BY s.id ORDER BY l.language_id,l.lemma_key,s.id LIMIT 200"""
            for peer in content.execute(peer_query, (sense_id, sense_id, *targets)):
                rows = result[peer["language_id"]]
                if not any(row["id"] == peer["id"] for row in rows):
                    rows.append(dict(peer, kind="near"))
    for peer_id in personal_links(user, sense_id, limit=100):
        peer = sense_ref(content, user, peer_id)
        if peer and peer["language_id"] in target_set:
            existing = next((row for row in result[peer["language_id"]] if row["id"] == peer_id), None)
            if existing:
                existing["personal_link"] = True
            else:
                result[peer["language_id"]].append(dict(peer, kind="personal", personal_link=True))
    evidence = {}
    for row in chain.from_iterable(result.values()):
        correction = annotation(user, row["id"])["corrected_gloss"]
        row["corrected"] = bool(correction)
        row["gloss"] = correction or row["gloss"]
        row["evidence_sources"] = []
        for revision in json.loads(row.get("evidence", "[]")):
            if revision not in evidence:
                source = content.execute(
                    """SELECT s.name,r.upstream_version,r.license_id,r.artifact_url FROM source_revisions r
                       JOIN sources s ON s.id=r.source_id WHERE r.id=?""", (revision,)
                ).fetchone()
                evidence[revision] = dict(source) if source else None
            if evidence[revision]:
                row["evidence_sources"].append(evidence[revision])
    return origin, result


def annotation(user, sense_id):
    row = user.execute(
        "SELECT corrected_gloss,labels,favorite FROM sense_annotations WHERE sense_id=?", (sense_id,),
    ).fetchone()
    return (dict(row, labels=json.loads(row["labels"])) if row else
            {"corrected_gloss": "", "labels": [], "favorite": 0})


def save_annotation(user, sense_id, corrected_gloss, labels, favorite):
    corrected_gloss = corrected_gloss.strip()
    labels = list(dict.fromkeys(tag.strip() for tag in labels if tag.strip()))
    if len(corrected_gloss) > 16_384 or len(labels) > 32 or any(len(tag) > 64 for tag in labels):
        raise ValueError("修正限 16,384 字符，最多 32 个标签，每个标签限 64 字符")
    with user:
        if corrected_gloss or labels or favorite:
            user.execute(
                """INSERT INTO sense_annotations VALUES (?,?,?,?)
                   ON CONFLICT(sense_id) DO UPDATE SET
                     corrected_gloss=excluded.corrected_gloss,labels=excluded.labels,favorite=excluded.favorite""",
                (sense_id, corrected_gloss, json.dumps(labels, ensure_ascii=False), int(bool(favorite))),
            )
        else:
            user.execute("DELETE FROM sense_annotations WHERE sense_id=?", (sense_id,))


def set_correspondence(content, user, first, second, *, add):
    if first == second:
        raise ValueError("请选择两个不同义项")
    pair = tuple(sorted((first, second)))
    with user:
        if add:
            if not (sense_ref(content, user, first) and sense_ref(content, user, second)):
                raise ValueError("有义项无法从当前词库读取")
            user.execute("INSERT OR IGNORE INTO personal_correspondences VALUES (?,?)", pair)
        else:
            user.execute("DELETE FROM personal_correspondences WHERE from_sense_id=? AND to_sense_id=?", pair)


def read_setting(user, key, default):
    row = user.execute("SELECT value_json FROM user_settings WHERE key=?", ("workbench." + key,)).fetchone()
    return json.loads(row[0]) if row else default


def save_setting(user, key, value):
    with user:
        user.execute(
            """INSERT INTO user_settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json""",
            ("workbench." + key, json.dumps(value, ensure_ascii=False)),
        )


def combinations(user):
    return {name: json.loads(value) for name, value in user.execute(
        "SELECT name,configuration FROM workbench_combinations ORDER BY name"
    )}


def save_combination(user, name, state):
    name = name.strip()
    if not 1 <= len(name) <= 64:
        raise ValueError("组合名称限 1 至 64 个字符")
    with user:
        user.execute(
            """INSERT INTO workbench_combinations VALUES (?,?) ON CONFLICT(name)
               DO UPDATE SET configuration=excluded.configuration""", (name, json.dumps(state, ensure_ascii=False)),
        )


def mark_recent(user, sense_id):
    with user:
        user.execute(
            """INSERT INTO recent_senses VALUES (?,?) ON CONFLICT(sense_id) DO UPDATE SET visited_at=excluded.visited_at""",
            (sense_id, time.time_ns()),
        )
        user.execute(
            """DELETE FROM recent_senses WHERE sense_id IN
               (SELECT sense_id FROM recent_senses ORDER BY visited_at DESC,sense_id LIMIT -1 OFFSET 60)"""
        )


def history(content, user, *, favorites=False):
    query = ("SELECT sense_id FROM sense_annotations WHERE favorite=1 ORDER BY sense_id"
             if favorites else "SELECT sense_id FROM recent_senses ORDER BY visited_at DESC,sense_id")
    result = []
    for row in user.execute(query):
        record = sense_ref(content, user, row[0])
        if record is not None:
            result.append(dict(record))
        if len(result) >= 12:
            break
    return result


def run_lookup(paths, request, after=None):
    with connect(paths.user if request.private else paths.content, readonly=True) as db:
        function = personal_page if request.private else dictionary_page
        return function(db, request, after=after)


def read_entry(paths, lexeme_id, *, wanted=None, after=(0, "")):
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        return entry_details(content, user, lexeme_id, wanted=wanted, after=after)


def read_comparison(paths, sense_id, targets):
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        return compare(content, user, sense_id, targets)


def read_history(paths):
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        return history(content, user), history(content, user, favorites=True)
