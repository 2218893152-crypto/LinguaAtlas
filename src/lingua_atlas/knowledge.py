"""Bounded offline queries for the knowledge workbench."""

import json
import re
import unicodedata

from lingua_atlas.catalog import search_key
from lingua_atlas.database import connect

SOURCE_COLUMNS = """src.name AS source_name,src.homepage,r.upstream_version,r.artifact_url,
                    lic.name AS license_name,lic.url AS license_url,COALESCE(r.attribution,lic.attribution) AS attribution"""
SOURCE_JOINS = """JOIN source_revisions r ON r.id={revision}
                  JOIN sources src ON src.id=r.source_id JOIN licenses lic ON lic.id=r.license_id"""
PAGE_SIZE = 30
RELATION_NAMES = {
    "cognate": "历史同源", "ancestor": "共同祖形", "borrowing": "借词",
    "derivation": "历史派生", "affix": "词根／词缀", "semantic-change": "语义演变",
    "spelling": "拼写相似", "meaning": "意义相似", "mnemonic": "助记联想", "disputed": "存疑",
}
EVIDENCE_NAMES = {"attested": "有历史记录", "reconstructed": "据语言学重建",
                  "comparison": "学习对比", "uncertain": "证据未定"}
ROLE_NAMES = {"nsubj": "主语", "csubj": "从句主语", "obj": "宾语", "iobj": "间接宾语",
              "root": "依存树根", "amod": "形容词修饰", "advmod": "状语修饰"}


def sourced(db, select, table, revision, tail="", values=()):
    return [dict(row) for row in db.execute(
        f"SELECT {select},{SOURCE_COLUMNS} FROM {table} " + SOURCE_JOINS.format(revision=revision) + " " + tail, values
    )]


def source_card(item):
    license_name = ("引用资料" if item["license_name"] == "LicenseRef-Reference-Only" else item["license_name"])
    return f"{item['source_name']} · {item['upstream_version']} · {license_name}\n{item['homepage']}"


def grammar_topics(path):
    with connect(path, readonly=True) as db:
        return [tuple(row) for row in db.execute(
            "SELECT id,name_zh FROM grammar_topics ORDER BY id")]


def grammar_matrix(path, topic, languages=(), *, lesson_only=False):
    with connect(path, readonly=True) as db:
        lang_filter = f" AND g.language_id IN ({','.join('?' for _ in languages)})" if languages else ""
        return sourced(db, "g.*,n.*,lang.name_zh AS language,s.text AS example", """
                grammar_rules g JOIN grammar_notes n ON n.rule_id=g.id
                JOIN languages lang ON lang.id=g.language_id
                LEFT JOIN sentences s ON s.id=n.example_sentence_id""", "g.source_revision_id",
                       "WHERE g.topic_id=?" + lang_filter + (" AND n.kind='lesson'" if lesson_only else "") +
                       " ORDER BY CASE WHEN n.kind='lesson' THEN 0 ELSE 1 END, lang.position,g.id",
                       (topic, *languages))


def root_search(path, query="", language=""):
    with connect(path, readonly=True) as db:
        return sourced(db, "n.*,l.name_zh AS language", "etymology_nodes n LEFT JOIN languages l ON l.id=n.language_id",
                       "n.source_revision_id",
                       """WHERE (n.language_id=? OR ?='') AND
                                 (instr(n.search_key,?)>0 OR instr(n.sense_label,?)>0 OR ?='')
                          ORDER BY n.search_key,n.id LIMIT 100""",
                       (language, language, search_key(query), query, query))


def root_graph(path, root):
    with connect(path, readonly=True) as db:
        node = sourced(db, "n.*,l.name_zh AS language", "etymology_nodes n LEFT JOIN languages l ON l.id=n.language_id",
                       "n.source_revision_id", "WHERE n.id=?", (root,))
        edges = sourced(db, "e.*,n.id AS peer_id,n.spelling,n.sense_label,n.language_id,l.name_zh AS language",
                        """etymology_edges e JOIN etymology_nodes n
                           ON n.id=CASE WHEN e.origin_id=? THEN e.target_id ELSE e.origin_id END
                           LEFT JOIN languages l ON l.id=n.language_id""", "e.source_revision_id",
                        "WHERE e.origin_id=? OR e.target_id=? ORDER BY e.kind,n.spelling,n.id", (root, root, root))
        return (node[0] if node else None), edges


def scripts(path):
    with connect(path, readonly=True) as db:
        return [(row["id"], row["name_zh"]) for row in db.execute(
            """SELECT * FROM script_courses ORDER BY
               CASE WHEN id='latin' THEN 0 WHEN id='han' THEN 1 WHEN id='hiragana' THEN 2 ELSE 3 END,name_zh""")]


def character_page(path, course, query="", *, after=-1):
    with connect(path, readonly=True) as db:
        courses = sourced(db, "c.*", "script_courses c", "c.source_revision_id", "WHERE c.id=?", (course,))
        if not courses:
            return None, []
        query = unicodedata.normalize("NFC", query.strip())
        hex_code = re.fullmatch(r"(?:U\+|0X)([0-9A-F]{1,6})", query.upper())
        if hex_code or len(query) == 1:
            codepoint = int(hex_code[1], 16) if hex_code else ord(query)
            rows = db.execute(
                """SELECT c.*,m.course_id FROM script_characters c
                   LEFT JOIN script_course_characters m ON m.codepoint=c.codepoint AND m.course_id=?
                   WHERE c.codepoint=? AND c.codepoint>?""", (course, codepoint, after)
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT c.*,m.course_id FROM script_course_characters m JOIN script_characters c USING(codepoint)
                   WHERE m.course_id=? AND m.codepoint>? AND (?='' OR instr(c.name,?)>0)
                   ORDER BY m.codepoint LIMIT ?""", (course, after, query, query.upper(), PAGE_SIZE + 1)
            ).fetchall()
        return courses[0], [dict(row) for row in rows]


def source_for_course(language):
    return {
        "ja": "hiragana", "ko": "hangul", "arb": "arabic", "arz": "arabic", "fa": "persian",
        "ur": "arabic", "cmn": "han", "yue": "han", "nan": "han", "wuu": "han", "lzh": "han",
        "bn": "bengali", "hi": "devanagari", "mr": "devanagari", "pa": "gurmukhi", "grc": "greek",
        "ru": "cyrillic", "ta": "tamil", "te": "telugu", "am": "ethiopic", "th": "thai",
    }.get(language, "latin")


def schemes(path):
    with connect(path, readonly=True) as db:
        return [(row[0], row[1]) for row in db.execute(
            "SELECT id,name_zh FROM romanization_schemes ORDER BY id")]


def romanize(path, scheme, value):
    text = unicodedata.normalize("NFC", value.strip())
    with connect(path, readonly=True) as db:
        rows = sourced(db, "s.*", "romanization_schemes s", "s.source_revision_id", "WHERE s.id=?", (scheme,))
        if not rows:
            return None, []
        elif scheme == "pinyin":
            results = sourced(db, "DISTINCT p.transcription",
                              """pronunciations p JOIN lexemes l ON l.id=p.lexeme_id
                                 JOIN source_revisions lr ON lr.id=l.source_revision_id""", "p.source_revision_id",
                              """WHERE p.notation='pinyin' AND lr.source_id='cc-cedict'
                                 AND l.language_id='cmn'
                                 AND (l.lemma_key=? OR l.id IN
                                   (SELECT lexeme_id FROM word_forms WHERE form_key=?))
                                 ORDER BY p.transcription LIMIT 12""", (search_key(text), search_key(text)))
            return rows[0], results
        elif 1 <= len(text) <= 2:
            result = db.execute("SELECT romanized FROM romanization_units WHERE scheme_id=? AND original=?",
                                (scheme, text)).fetchone()
            if result:
                return rows[0], [{"transcription": result[0]}]
        return rows[0], []


def character_exercise(path, course, mode, *, after=-1):
    with connect(path, readonly=True) as db:
        candidates = [dict(row) for row in db.execute(
            """SELECT c.* FROM script_course_characters m JOIN script_characters c USING(codepoint)
               WHERE m.course_id=? AND m.codepoint>? AND c.category LIKE 'L%'
               ORDER BY m.codepoint LIMIT 4""", (course, after)
        )]
        if not candidates:
            return None
        answer = candidates[0]
        if mode == "spelling" and course in {"hiragana", "katakana"}:
            start, end = (0x3041, 0x3096) if course == "hiragana" else (0x30A1, 0x30F6)
            short = db.execute(
                """SELECT original,romanized FROM romanization_units
                   WHERE scheme_id='hepburn' AND length(original)=1 AND unicode(original)>?
                     AND unicode(original) BETWEEN ? AND ? ORDER BY unicode(original) LIMIT 1""",
                (after, start, end)
            ).fetchone()
            if not short:
                return None
            return {"prompt": f"请用本课程的单个假名拼写 {short['romanized']}。",
                    "answer": short["original"], "options": [], "after": ord(short["original"])}
        glyph = chr(answer["codepoint"])
        if mode == "spelling":
            return {"prompt": f"请输入 {answer['name']}（U+{answer['codepoint']:04X}）。",
                    "answer": glyph, "options": [], "after": answer["codepoint"]}
        return {"prompt": f"请选择 {answer['name']}。", "answer": glyph,
                "options": sorted(chr(item["codepoint"]) for item in candidates),
                "after": answer["codepoint"]}


RELATIONS = """
    WITH neighbors(id,revision) AS (
        SELECT to_sentence_id,source_revision_id FROM sentence_links WHERE from_sentence_id=:anchor
        UNION SELECT from_sentence_id,source_revision_id FROM sentence_links WHERE to_sentence_id=:anchor
    ), paths(id,via,first_revision,second_revision,depth) AS (
        SELECT id,NULL,revision,NULL,1 FROM neighbors
        UNION ALL
        SELECT l.to_sentence_id,n.id,n.revision,l.source_revision_id,2
        FROM neighbors n JOIN sentence_links l ON l.from_sentence_id=n.id WHERE :allow_indirect
        UNION ALL
        SELECT l.from_sentence_id,n.id,n.revision,l.source_revision_id,2
        FROM neighbors n JOIN sentence_links l ON l.to_sentence_id=n.id WHERE :allow_indirect
    ), candidates AS (
        SELECT s.*,p.via,p.first_revision,p.second_revision,p.depth,
               row_number() OVER (PARTITION BY s.id ORDER BY p.depth,p.via,p.first_revision,p.second_revision) AS rank
        FROM paths p JOIN sentences s ON s.id=p.id
        WHERE s.id<>:anchor AND s.language_id IN ({languages})
    )
"""


def sentence_links(db, anchor, languages, *, allow_indirect=True):
    if not languages:
        return []
    args = {f"lang{i}": value for i, value in enumerate(dict.fromkeys(languages))}
    selected = ",".join(":" + param for param in args)
    args.update(anchor=anchor, allow_indirect=allow_indirect)
    return [dict(row) for row in db.execute(
        RELATIONS.format(languages=selected) + f"""
        SELECT c.*,{SOURCE_COLUMNS},via.text AS via_text,via.external_id AS via_external_id,
               r1.upstream_version AS first_version,r2.upstream_version AS second_version,
               r1.license_id AS first_license,r2.license_id AS second_license,
               first.homepage AS direct_homepage,second.homepage AS second_homepage,
               first.name AS first_source_name,second.name AS second_source_name
        FROM candidates c LEFT JOIN sentences via ON via.id=c.via
        {SOURCE_JOINS.format(revision="c.source_revision_id")}
        JOIN source_revisions r1 ON r1.id=c.first_revision JOIN sources first ON first.id=r1.source_id
        LEFT JOIN source_revisions r2 ON r2.id=c.second_revision LEFT JOIN sources second ON second.id=r2.source_id
        WHERE c.rank=1 ORDER BY c.language_id,c.depth,c.id
        """, args)]


def parallel_page(path, language, query, targets, *, require_all=False, allow_indirect=True, annotated=False,
                  after=""):
    query = search_key(query.strip())
    selected = tuple(target for target in dict.fromkeys(targets) if target != language)
    rows = []
    with connect(path, readonly=True) as db:
        if require_all and selected:
            slots = ",".join("?" for _ in selected)
            available = db.execute(
                f"""SELECT count(*) FROM languages l WHERE l.id IN ({slots})
                    AND EXISTS(SELECT 1 FROM sentences s WHERE s.language_id=l.id)""", selected
            ).fetchone()[0]
            if available != len(selected):
                return []
        candidates = db.execute(
            """SELECT s.*,EXISTS(SELECT 1 FROM sentence_tokens t WHERE t.sentence_id=s.id) AS has_annotation
               FROM sentences s WHERE s.language_id=? AND s.id>? AND
               (?='' OR instr(COALESCE(s.text_key,s.text),?)>0) AND
               (NOT ? OR EXISTS(SELECT 1 FROM sentence_tokens t WHERE t.sentence_id=s.id))
               ORDER BY s.id""", (language, after, query, query, annotated)
        )
        for candidate in candidates:
            if require_all and selected:
                links = sentence_links(db, candidate["id"], selected, allow_indirect=allow_indirect)
                if {row["language_id"] for row in links} != set(selected):
                    continue
            rows.append(dict(candidate))
            if len(rows) > PAGE_SIZE:
                break
    return rows


def sentence_lessons(db, sentence):
    return sourced(db, "g.topic_id,g.text,n.limit_text,n.exception_text",
                   "grammar_notes n JOIN grammar_rules g ON g.id=n.rule_id", "g.source_revision_id",
                   "WHERE n.example_sentence_id=? AND n.kind='lesson' ORDER BY g.id", (sentence,))


def sentence_detail(path, sentence, languages=(), *, allow_indirect=True):
    with connect(path, readonly=True) as db:
        examples = sourced(
            db, "s.*,a.method,a.limitation,a.origin,a.romanization",
            "sentences s LEFT JOIN sentence_annotation a ON a.sentence_id=s.id", "s.source_revision_id",
            "WHERE s.id=?", (sentence,)
        )
        if not examples:
            return None, [], []
        tokens = [
            {**dict(row), "features": json.loads(row["features_json"]),
             "role": ROLE_NAMES.get((row["relation"] or "").split(":")[0], "")}
            for row in db.execute(
                """SELECT t.*,d.head_position,d.relation,x.romanization,g.gloss,g.rule_id
                   FROM sentence_tokens t LEFT JOIN syntax_dependencies d
                     ON d.sentence_id=t.sentence_id AND d.dependent_position=t.position
                   LEFT JOIN sentence_token_readings x ON x.sentence_id=t.sentence_id AND x.position=t.position
                   LEFT JOIN sentence_token_glosses g ON g.sentence_id=t.sentence_id AND g.position=t.position
                   WHERE t.sentence_id=? ORDER BY t.position""", (sentence,)
            )
        ]
        examples[0]["lessons"] = sentence_lessons(db, sentence)
        examples[0]["reading"] = db.execute("SELECT collection_id,position FROM reading_units WHERE sentence_id=? "
                                            "ORDER BY collection_id LIMIT 1", (sentence,)).fetchone()
        targets = tuple(code for code in languages if code != examples[0]["language_id"])
        return examples[0], tokens, sentence_links(db, sentence, targets, allow_indirect=allow_indirect)


def articles(path):
    with connect(path, readonly=True) as db:
        return sourced(db, "a.*", "knowledge_articles a", "a.source_revision_id", "ORDER BY a.position")


def article_links(path, article):
    with connect(path, readonly=True) as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM knowledge_article_links WHERE article_id=? ORDER BY title,page,target", (article,))]
