"""Create bounded practice items from local licensed records and explicit rules."""

from itertools import chain
import random
import re
from collections import defaultdict
from dataclasses import replace

from lingua_atlas.catalog import search_key
from lingua_atlas.database import connect
from lingua_atlas.knowledge import sentence_links
from lingua_atlas.learning import CLASSICAL, LEVELS, Question, Scope, Target, normalize_answer, review_queue

LEVEL_NAMES = ("文字与发音入门", "零基础常用表达", "基础生活交流", "日常独立交流",
               "进阶语言运用", "高级阅读与表达", "专业及学术语言")
CLASSIC_CODES = {"la", "grc", "lzh"}
DAILY = {"daily", "family", "food", "home", "transport", "shopping", "time", "body"}
SPECIALIZED = {"finance", "technical", "engineering", "chemistry", "physics", "research", "politics", "health"}
WORDS = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
AGREEMENT = re.compile(r"\b(he|she|it) is\b", re.IGNORECASE)
ORDINARY_SPACE = {"en", "fr", "de", "es", "pt", "it", "ru", "la", "eo"}


def frequency_level(zipf, lemma, topic=""):
    if topic in SPECIALIZED:
        return "L6"
    if zipf is not None:
        if zipf >= 5:
            return "L1"
        if zipf >= 4:
            return "L2"
        if zipf >= 3:
            return "L3"
        if zipf >= 2:
            return "L4"
        return "L5"
    if topic in DAILY:
        return "L2"
    return ""


def _ref(row):
    return f"{row['source_name']} · {row['license_id']} · {row['upstream_version']} · {row['url']}"


SOURCE = """JOIN source_revisions r ON r.id={rev} JOIN sources u ON u.id=r.source_id"""
ATTRIBUTION = "u.name AS source_name,r.license_id,r.upstream_version,r.artifact_url AS url"


def _language_rows(content, scope, language, cap, *, sense_ids=()):
    topic = scope.topic.removeprefix("v:") if scope.topic else ""
    if scope.topic.startswith("g:"):
        return []
    # Start with narrow vocabulary topics or corpus frequency when selected.
    args = [language]
    criteria = ("l.language_id=? AND s.gloss_key IS NOT NULL AND length(s.gloss) BETWEEN 2 AND 250 "
                "AND length(l.lemma) BETWEEN 2 AND 48 AND substr(l.lemma,1,1) NOT GLOB '[0-9]'")
    uses_freq = (scope.minimum_zipf is not None or scope.maximum_zipf is not None
                 or bool(scope.difficulty) or (language == "en" and not topic))
    written = {"ja": ("ぁ", "龯"), "cmn": ("㐀", "龯"), "arb": ("ء", "ۿ")}
    if language in written:
        lower, upper = written[language]
        criteria += " AND substr(l.lemma,1,1) BETWEEN ? AND ?"
        args.extend((lower, upper))
    if sense_ids:
        criteria += " AND s.id IN (" + ",".join("?" for _ in sense_ids) + ")"
        args.extend(sense_ids)
    if uses_freq and not topic and not sense_ids:
        tables = "frequency_data f CROSS JOIN lexemes l ON l.id=f.lexeme_id JOIN senses s ON s.lexeme_id=l.id"
        criteria += """ AND f.metric='zipf' AND (f.scope='lexeme' OR EXISTS(
          SELECT 1 FROM word_forms w WHERE w.id=f.form_id AND w.form_key=l.lemma_key))"""
        freq = "f.value"
        ordering = "f.value DESC,l.lemma_key,s.ordinal,s.id"
    elif topic:
        tables = ("sense_topics t CROSS JOIN senses s ON s.id=t.sense_id JOIN lexemes l ON l.id=s.lexeme_id")
        criteria += " AND t.topic_id=?"
        args += [topic]
        freq = """(SELECT max(f.value) FROM frequency_data f WHERE f.lexeme_id=l.id AND f.metric='zipf'
                   AND (f.scope='lexeme' OR EXISTS(SELECT 1 FROM word_forms w WHERE w.id=f.form_id
                                                  AND w.form_key=l.lemma_key)))"""
        ordering = "l.lemma_key,s.id"
    else:
        tables = "lexemes l CROSS JOIN senses s ON s.lexeme_id=l.id"
        freq = """(SELECT max(f.value) FROM frequency_data f WHERE f.lexeme_id=l.id AND f.metric='zipf'
                   AND (f.scope='lexeme' OR EXISTS(SELECT 1 FROM word_forms w WHERE w.id=f.form_id
                                                  AND w.form_key=l.lemma_key)))"""
        ordering = "l.lemma_key,l.id,s.ordinal"
    if scope.minimum_zipf is not None:
        criteria += f" AND ({freq})>=?"
        args.append(scope.minimum_zipf)
    if scope.maximum_zipf is not None:
        criteria += f" AND ({freq})<?"
        args.append(scope.maximum_zipf)
    if scope.difficulty and not topic and not sense_ids:
        intervals = {"L1": (5, 10), "L2": (4, 5), "L3": (3, 4), "L4": (2, 3), "L5": (0, 2)}
        if scope.difficulty not in intervals:
            return []
        criteria += f" AND ({freq})>=? AND ({freq})<?"
        args.extend(intervals[scope.difficulty])
    sql = f"""
      SELECT s.id,s.lexeme_id,s.concept_id,s.gloss,s.gloss_language_id,l.language_id,l.lemma,l.variety_tag,l.pos,
             {freq} AS zipf,{ATTRIBUTION}
      FROM {tables} {SOURCE.format(rev="COALESCE(s.gloss_source_revision_id,s.source_revision_id)")}
      WHERE {criteria} ORDER BY {ordering} LIMIT ?
    """
    order = []
    for item in content.execute(sql, (*args, cap)):
        row = dict(item, topic=topic)
        row["difficulty"] = frequency_level(row["zipf"], row["lemma"], topic)
        if not scope.difficulty or scope.difficulty == row["difficulty"]:
            order.append(row)
    return order


def _target(row):
    return Target("sense", row["id"], row["language_id"], row["lemma"], row.get("difficulty", ""), row.get("topic", ""))


def _sense_pool(content, user, scope):
    additional = []
    if scope.priority in {"wrong", "unmastered"}:
        # Explicitly add previously studied candidates which may be outside the bounded default sample.
        table = ("SELECT DISTINCT e.content_id FROM error_records e WHERE e.content_type='sense' ORDER BY e.occurred_at DESC"
                 if scope.priority == "wrong" else
                 "SELECT r.content_id FROM study_records r WHERE r.content_type='sense' "
                 "AND COALESCE(json_extract(r.state_json,'$.mastery'),0)<3 ORDER BY r.created_at DESC")
        additional = [row[0] for row in user.execute(table + " LIMIT 150")]
    scopes = [scope]
    if not scope.topic and scope.difficulty in {"L2", "L6"}:
        topics = DAILY if scope.difficulty == "L2" else SPECIALIZED
        scopes.extend(replace(scope, topic="v:" + topic) for topic in sorted(topics))
    rows = []
    for lang in scope.languages:
        for selected in scopes:
            rows.extend(_language_rows(content, selected, lang, 190 if not selected.topic or scope.topic else 35))
            if additional:
                rows.extend(_language_rows(content, selected, lang, len(additional), sense_ids=additional))
    unique = {row["id"]: row for row in rows}
    return list(unique.values())


def _choice(kind, target, prompt, answer, options, source, rng, *, audio=None, reference=""):
    sentence = kind in {"listening", "cross"}
    accepted = normalize_answer(answer, target.language, sentence=sentence)
    seen = {accepted}
    candidates = []
    for item in options:
        key = normalize_answer(item, target.language, sentence=sentence)
        if key and key not in seen:
            seen.add(key)
            candidates.append(item)
    if not candidates:
        return None
    options = [answer, *candidates[:3]]
    rng.shuffle(options)
    return Question(kind, target, prompt, (answer,), source, tuple(options), audio=audio, reference=reference)


def _meaning(content, row, options, rng):
    lemma, lang, gloss_lang = row["lemma"], row["language_id"], row["gloss_language_id"]
    aliases = content.execute("""
        SELECT sense.id AS id,sense.concept_id,sense.gloss
        FROM lexemes l JOIN senses sense ON sense.lexeme_id=l.id
        WHERE l.language_id=? AND l.lemma_key=?
        """, (lang, search_key(lemma))).fetchall()
    known_glosses = {normalize_answer(x["gloss"], gloss_lang) for x in aliases}
    concepts = {x["concept_id"] for x in aliases if x["concept_id"]}
    deny_ids = {x["id"] for x in aliases}
    # Remove explicit lexical relations and sense translations, including direct same-language alternatives.
    for key in tuple(deny_ids):
        for item in content.execute("""
          SELECT target FROM (
             SELECT to_sense_id AS target FROM lexical_relations WHERE from_sense_id=?
             UNION SELECT from_sense_id FROM lexical_relations WHERE to_sense_id=?
             UNION SELECT to_sense_id FROM translations WHERE from_sense_id=?
             UNION SELECT from_sense_id FROM translations WHERE to_sense_id=?
          )""", (key, key, key, key)):
            deny_ids.add(item[0])
    candidates = []
    included = set()
    for other in options:
        text = normalize_answer(other["gloss"], gloss_lang)
        if (other["id"] not in deny_ids and other["concept_id"] not in concepts
                and text not in known_glosses and text not in included):
            candidates.append(other["gloss"])
            included.add(text)
            if len(candidates) == 3:
                break
    return _choice("meaning", _target(row), f"「{lemma}」收录的义项中，哪条释义有来源依据？（释义语言 {gloss_lang}）",
                   row["gloss"], candidates, _ref(row), rng)


def _spelling(content, row):
    word = row["lemma"]
    if len(word) < 2 or len(word) > 40:
        return None
    # Check alternate sourced headwords that share both the displayed clue and first character.
    same = content.execute("""
       SELECT DISTINCT l.lemma FROM senses s JOIN lexemes l ON l.id=s.lexeme_id
       WHERE l.language_id=? AND s.gloss_key=? AND s.gloss_language_id=? AND substr(l.lemma_key,1,1)=?
       ORDER BY l.lemma LIMIT 50
       """, (row["language_id"], search_key(row["gloss"]), row["gloss_language_id"], search_key(word[0])[:1]))
    accepted = tuple(dict.fromkeys((word, *(x[0] for x in same))))
    return Question("spelling", _target(row),
                    f"补出词头。「{word[0]}…」\n{row['gloss']} ({row['gloss_language_id']})",
                    accepted, _ref(row), reference_language=row["language_id"])


def _cards(content, row, languages, fields):
    related = defaultdict(list)
    if "related" in fields and len(languages) > 1:
        peers = content.execute("""
          SELECT l.language_id,l.lemma,'直接对应' AS evidence
          FROM translations t JOIN senses s ON s.id=t.to_sense_id
          JOIN lexemes l ON l.id=s.lexeme_id WHERE t.from_sense_id=?
          UNION
          SELECT l.language_id,l.lemma,'直接对应'
          FROM translations t JOIN senses s ON s.id=t.from_sense_id
          JOIN lexemes l ON l.id=s.lexeme_id WHERE t.to_sense_id=?
          UNION
          SELECT l.language_id,l.lemma,'同概念对应'
          FROM senses anchor JOIN senses peer ON peer.concept_id=anchor.concept_id
          JOIN lexemes l ON l.id=peer.lexeme_id WHERE anchor.id=? AND anchor.concept_id IS NOT NULL
          ORDER BY 1,2,3""", (row["id"], row["id"], row["id"]))
        for language, lemma, evidence in peers:
            if language != row["language_id"] and language in languages and len(related[language]) < 4:
                related[language].append(f"{lemma}（{evidence}）")
    sounds = [f"{x[0]} · {x[1]}" for x in content.execute(
        "SELECT notation,transcription FROM pronunciations WHERE lexeme_id=? AND transcription IS NOT NULL "
        "ORDER BY notation,id LIMIT 4", (row["lexeme_id"],))]
    back = [row["gloss"]] if "gloss" in fields else []
    if "head" in fields:
        back.insert(0, row["lemma"])
    if "ipa" in fields:
        back.extend(sounds or ["暂无已核验音标／转写"])
    if "related" in fields:
        back.extend(f"{code} · " + ("、".join(dict.fromkeys(related[code])) or "暂无已核验对应")
                    for code in languages if code != row["language_id"])
    text = row["lemma"] if "head" not in fields else row["gloss"]
    audio = dict(language=row["language_id"], variety=row["variety_tag"], text=row["lemma"], lexeme_id=row["lexeme_id"])
    return Question("card", _target(row), text, ("\n".join(back) or row["gloss"],), _ref(row), audio=audio)


def _classical_cards(content, langs):
    for language in langs:
        if language not in CLASSIC_CODES:
            continue
        for row in content.execute(f"""
            SELECT n.*,{ATTRIBUTION} FROM etymology_nodes n {SOURCE.format(rev="n.source_revision_id")}
            WHERE n.language_id=? ORDER BY n.id LIMIT 20
        """, (language,)):
            target = Target("etymology", row["id"], language, row["spelling"], "", "词源")
            yield Question("card", target, row["spelling"], (row["sense_label"],), _ref(row), reference=row["note"])


def _sentence_pool(content, langs):
    for language in langs:
        sql = f"""SELECT s.*,{ATTRIBUTION} FROM sentences s {SOURCE.format(rev="s.source_revision_id")}
                  WHERE s.language_id=? AND length(s.text) BETWEEN 10 AND 190
                  ORDER BY s.id LIMIT 130"""
        yield from (dict(row) for row in content.execute(sql, (language,)))


def _sentence_target(row, topic=""):
    return Target("sentence", row["id"], row["language_id"], row["text"], "", topic)


def _audio(row):
    return dict(language=row["language_id"], variety=row["variety_tag"], text=row["text"], sentence_id=row["id"])


def _listen(content, langs, service, rng):
    query = f"""SELECT s.*,{ATTRIBUTION} FROM sentences s {SOURCE.format(rev="s.source_revision_id")}
                JOIN audio_assets a ON a.id=s.audio_id WHERE s.language_id=?
                AND a.kind='human' ORDER BY s.id LIMIT 80"""
    for language in langs:
        native = [dict(r) for r in content.execute(query, (language,))]
        candidates = native if len(native) >= 2 else list(_sentence_pool(content, (language,)))[:28]
        if not candidates:
            continue
        for row in [*native, *candidates]:
            words = WORDS.findall(row["text"].casefold())
            if not words:
                continue
            # Distinct utterances that have no shared first or last lexical word.
            peers = [x["text"] for x in candidates if x["id"] != row["id"] and WORDS.findall(x["text"].casefold())
                     and (tokens := WORDS.findall(x["text"].casefold()))[0] != words[0] and tokens[-1] != words[-1]]
            request = _audio(row)
            if peers and service and service.coverage([_speech_request(request)])[0] is not None:
                yield _choice("listening", _sentence_target(row), f"听音后选出原句（{language}）",
                              row["text"], peers, _ref(row), rng, audio=request)


def _speech_request(args):
    from lingua_atlas.speech import SpeechRequest
    return SpeechRequest(**args)


def _order(row, rng):
    language, text = row["language_id"], row["text"]
    if language not in ORDINARY_SPACE or not 4 <= len(text.split()) <= 12:
        return None
    tiles = text.split()
    permuted = tiles.copy()
    rng.shuffle(permuted)
    if permuted == tiles:
        permuted = permuted[1:] + permuted[:1]
    return Question("order", _sentence_target(row), "用词块复原资料中的原句。其他合理语序可在对照后自评。",
                    (text,), _ref(row), tiles=tuple(permuted), reference_language=language)


def _grammar(content, scope, *, corrections_only=False):
    if scope.topic.startswith("v:"):
        return
    for language in scope.languages:
        clauses = " AND g.topic_id=?" if scope.topic.startswith("g:") else ""
        args = (language, scope.topic[2:]) if clauses else (language,)
        query = f"""SELECT g.id,g.language_id,g.topic_id,g.text,n.exercise_prompt,n.exercise_answer,s.text AS example,
                    {ATTRIBUTION} FROM grammar_notes n JOIN grammar_rules g ON g.id=n.rule_id
                    LEFT JOIN sentences s ON s.id=n.example_sentence_id
                    {SOURCE.format(rev="g.source_revision_id")}
                    WHERE g.language_id=? AND n.exercise_answer IS NOT NULL {clauses} ORDER BY g.id LIMIT 100"""
        for row in content.execute(query, args):
            if corrections_only:
                continue
            prompt = row["exercise_prompt"] + ("\n" + row["example"] if row["example"] else "")
            target = Target("grammar", row["id"], language, row["topic_id"], "", row["topic_id"])
            yield Question("grammar", target, prompt, (row["exercise_answer"],), _ref(row),
                           reference=row["text"], reference_language=language)
    if "en" not in scope.languages or scope.topic not in {"", "g:agreement", "g:modifier-attachment"}:
        return
    strunk = content.execute(f"""SELECT e.id,g.topic_id, g.language_id,{ATTRIBUTION}
          FROM grammar_rules g JOIN grammar_notes n ON n.rule_id=g.id JOIN sentences e ON e.id=n.example_sentence_id
          {SOURCE.format(rev="g.source_revision_id")}
          WHERE g.id='lesson:strunk-1919-rule7'""").fetchone()
    if strunk and scope.topic in {"", "g:modifier-attachment"}:
        yield Question("correction",
                       Target("grammar", "lesson:strunk-1919-rule7", "en", "句首修饰语", "", strunk["topic_id"]),
                       "请改写原版教材给出的悬垂修饰语例句，使到达芝加哥的人在句中明确。\n"
                       "On arriving in Chicago, his friends met him at the station.",
                       ("When he arrived in Chicago, his friends met him at the station.",
                        "On his arrival in Chicago, his friends met him at the station."), _ref(strunk),
                       reference="两句都让到达芝加哥的人指向 he，而不是 his friends。", reference_language="en")
    if scope.topic == "g:modifier-attachment":
        return
    sql = f"""SELECT s.*,{ATTRIBUTION} FROM sentences s {SOURCE.format(rev="s.source_revision_id")}
              WHERE s.language_id='en' AND (instr(s.text_key,' he is ')>0 OR instr(s.text_key,' she is ')>0
              OR instr(s.text_key,' it is ')>0) ORDER BY s.id LIMIT 36"""
    for row in content.execute(sql):
        text = row["text"]
        if not AGREEMENT.search(text):
            continue
        wrong = AGREEMENT.sub(lambda match: f"{match[1]} [are]", text, count=1)
        target = _sentence_target(row, "agreement")
        yield Question("correction", target,
                       f"练习用变体 · 修正其中一处有标记的单数主语与动词搭配。\n{wrong}",
                       (text,), _ref(row), reference="原句在此处用 is，与第三人称单数主语一致。", reference_language="en")


def _translated(content, scope, rng):
    langs = scope.languages
    if len(langs) < 2:
        return
    first_groups = defaultdict(list)
    # Use direct observations in each direction. Pick a bounded set per language, then round-robin.
    for language in langs:
        slots = ",".join("?" for _ in langs)
        sql = f"""
          SELECT s.*,{ATTRIBUTION} FROM sentences s {SOURCE.format(rev="s.source_revision_id")}
          WHERE s.language_id=? AND (
                EXISTS(SELECT 1 FROM sentence_links e JOIN sentences t ON t.id=e.to_sentence_id
                      WHERE e.from_sentence_id=s.id AND t.language_id<>? AND t.language_id IN ({slots}))
                OR EXISTS(SELECT 1 FROM sentence_links e JOIN sentences t ON t.id=e.from_sentence_id
                      WHERE e.to_sentence_id=s.id AND t.language_id<>? AND t.language_id IN ({slots})))
          ORDER BY s.id LIMIT 28
          """
        rows = [dict(row) for row in content.execute(sql, (language, language, *langs, language, *langs))]
        rng.shuffle(rows)
        for row in rows:
            links = sentence_links(content, row["id"], tuple(x for x in langs if x != language), allow_indirect=False)
            alternatives = defaultdict(list)
            for link in links:
                alternatives[link["language_id"]].append(link)
            for target_code, answers in alternatives.items():
                if not answers:
                    continue
                display = tuple(dict.fromkeys(a["text"] for a in answers))
                citation = _ref(row) + "\n" + "\n".join(dict.fromkeys(
                    f"{a['first_source_name']} · {a['first_license']} · {a['direct_homepage']}" for a in answers
                ))
                # Grade speaking/writing in the requested target language only.
                target = _sentence_target(answers[0])
                first_groups[language].append(Question(
                    "translation", target, f"译成目标语言（{language} → {target_code}）\n{row['text']}",
                    display, citation, reference_language=target_code,
                ))
    if first_groups:
        for i in range(max(len(a) for a in first_groups.values())):
            for language in langs:
                if i < len(first_groups.get(language, ())):
                    yield first_groups[language][i]


def _identify(content, langs, rng):
    values = set(langs)
    if "ja" in values:
        for row in _sentence_pool(content, ("ja",)):
            if len(re.findall(r"[ぁ-ゖァ-ヺ]", row["text"])) >= 5:
                alternatives = [lang for lang in langs if lang != "ja"]
                if alternatives:
                    yield _choice("identify", _sentence_target(row), f"辨认含有假名的原句所属语言。\n{row['text']}",
                                  "ja", alternatives, _ref(row), rng)
    if "ru" in values:
        for row in _sentence_pool(content, ("ru",)):
            if len(re.findall(r"[А-Яа-яЁё]", row["text"])) >= 8:
                alternatives = [lang for lang in langs if lang in ORDINARY_SPACE and lang != "ru"]
                if alternatives:
                    yield _choice("identify", _sentence_target(row), f"辨认这条带西里尔文字的原句。\n{row['text']}",
                                  "ru", alternatives, _ref(row), rng)
    if "arb" in values:
        for row in _sentence_pool(content, ("arb",)):
            if len(re.findall(r"[ء-ي]", row["text"])) >= 8:
                alternatives = [lang for lang in langs if lang in ORDINARY_SPACE]
                if alternatives:
                    yield _choice("identify", _sentence_target(row), f"辨认这条原句所属语言。\n{row['text']}",
                                  "arb", alternatives, _ref(row), rng)


RELATION_CHOICES = {"cognate": "有历史同源证据", "borrowing": "记录为借词或回借", "spelling": "记录为拼写相似"}


def _cognates(content, langs, rng):
    sql = f"""SELECT e.*,a.spelling AS a,b.spelling AS b,a.language_id AS lang_a,b.language_id AS lang_b,
              a.sense_label AS label_a,b.sense_label AS label_b,{ATTRIBUTION}
              FROM etymology_edges e JOIN etymology_nodes a ON a.id=e.origin_id
              JOIN etymology_nodes b ON b.id=e.target_id {SOURCE.format(rev="e.source_revision_id")}
              WHERE e.kind IN ('cognate','borrowing','spelling') ORDER BY e.origin_id,e.target_id,e.kind"""
    for row in content.execute(sql):
        if row["lang_a"] not in langs or row["lang_b"] not in langs:
            continue
        target = Target("etymology", row["origin_id"], row["lang_a"], row["a"], "", "词源")
        pair = f"{row['a']}（{row['label_a']}）与 {row['b']}（{row['label_b']}）"
        yield _choice("cognate", target, f"资料如何标注这条关系？\n{pair}", RELATION_CHOICES[row["kind"]],
                      RELATION_CHOICES.values(), _ref(row), rng, reference=row["note"])


def _cross(content, langs, rng):
    if len(langs) < 3:
        return
    # Three source-backed texts in a shared anchor group. No invented translations as distractors.
    for a in langs:
        candidates = list(_sentence_pool(content, (a,)))
        rng.shuffle(candidates)
        for row in candidates[:42]:
            links = sentence_links(content, row["id"], tuple(x for x in langs if x != a), allow_indirect=False)
            groups = defaultdict(list)
            for link in links:
                groups[link["language_id"]].append(link)
            if len(groups) < 2:
                continue
            b, c = [lang for lang in langs if lang in groups][:2]
            clue = groups[b][0]["text"]
            correct = groups[c][0]
            known = {normalize_answer(peer["text"], c, sentence=True) for peer in groups[c]}
            known.update(normalize_answer(peer["text"], c, sentence=True)
                         for peer in sentence_links(content, row["id"], (c,), allow_indirect=True))
            # An option must have no attested link to either displayed text.
            known.update(normalize_answer(peer["text"], c, sentence=True)
                         for peer in sentence_links(content, groups[b][0]["id"], (c,), allow_indirect=True))
            others = [x["text"] for x in _sentence_pool(content, (c,))
                      if normalize_answer(x["text"], c, sentence=True) not in known
                      and not (set(WORDS.findall(x["text"].casefold())) & set(WORDS.findall(correct["text"].casefold())))]
            target = _sentence_target(correct)
            prompt = f"选出有同一资料锚点的 {c} 原句。\n{a} · {row['text']}\n{b} · {clue}"
            question = _choice("cross", target, prompt, correct["text"], others, _ref(row),
                               rng, reference=f"直接句对 · {correct['first_source_name']} · {correct['direct_homepage']}")
            if question:
                yield replace(question, reference_language=c)


def generate(paths, kind, scope, *, speech=None, fields=("gloss", "ipa", "related")):
    if kind not in {"meaning", "spelling", "listening", "order", "correction", "translation",
                    "identify", "cognate", "cross", "grammar", "card"}:
        raise ValueError("未知题型")
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        available = {row[0] for row in content.execute("SELECT id FROM languages")}
        langs = tuple(dict.fromkeys(x for x in scope.languages if x in available))
        if not langs:
            return [], "请选择目录中的语言。"
        scope = replace(scope, languages=langs)
        limit = max(1, min(scope.count, 40))
        if ((scope.minimum_zipf is not None or scope.maximum_zipf is not None or scope.difficulty)
                and kind not in {"meaning", "spelling", "card"}):
            return [], "词频和内部词汇难度适用于词义、拼写、闪卡。当前题型没有可核验的同口径标签。"
        if scope.topic and not ((scope.topic.startswith("v:") and kind in {"meaning", "spelling", "card"})
                               or (scope.topic.startswith("g:") and kind in {"grammar", "correction"})):
            return [], "此题型当前未连接所选知识点。可选择词汇题的主题、语法题的知识点或全部内容。"
        rng = random.Random(scope.seed)
        if kind in {"meaning", "spelling", "card"}:
            pool = _sense_pool(content, user, scope)
            rng.shuffle(pool)
            if scope.priority:
                pool.sort(key=lambda r: _priority(user, _target(r), scope.priority))
            peers = defaultdict(list)
            for row in pool:
                peers[(row["language_id"], row["pos"], row["gloss_language_id"])].append(row)
            if kind == "meaning":
                questions = (_meaning(content, row, peers[row["language_id"],row["pos"],row["gloss_language_id"]], rng)
                             for row in pool)
            elif kind == "spelling":
                questions = (_spelling(content, row) for row in pool)
            else:
                questions = (_cards(content, row, langs, fields) for row in pool)
                if not (scope.topic or scope.difficulty or scope.minimum_zipf is not None or scope.maximum_zipf is not None):
                    questions = chain(questions, _classical_cards(content, langs))
        elif kind in {"grammar", "correction"}:
            questions = _grammar(content, scope, corrections_only=kind == "correction")
        elif kind == "translation":
            questions = _translated(content, scope, rng)
        elif kind == "order":
            questions = (_order(row, rng) for row in _sentence_pool(content, langs))
        elif kind == "listening":
            questions = _listen(content, langs, speech, rng)
        elif kind == "identify":
            questions = _identify(content, langs, rng)
        elif kind == "cognate":
            questions = _cognates(content, langs, rng)
        else:
            questions = _cross(content, langs, rng)
        viewed, output = set(), []
        cap = limit * 5 if scope.priority else limit
        for question in questions:
            if question is not None and (question.target.id, question.prompt) not in viewed:
                viewed.add((question.target.id, question.prompt))
                output.append(question)
            if len(output) >= cap:
                break
        if scope.priority:
            output.sort(key=lambda q: _priority(user, q.target, scope.priority))
        output = output[:limit]
        if not output:
            required = {"translation": "同组至少两种语言有直接句对", "identify": "需要可区分文字的两个选中语言",
                        "cognate": "需要现有的跨语言词源边", "cross": "需要至少三种语言共享源锚点",
                        "listening": "需要已核验声音和同一语言的明确选项", "order": "需要带空格且词块数量合理的原句",
                        "correction": "当前规则匹配英语第三人称单数", "grammar": "需要有练习正文的语法课"}
            return [], "所选范围没有可生成的题目。" + required.get(kind, "需要词汇、义项以及与筛选匹配的来源。")
        return output, (f"此范围仅生成 {len(output)} 道有依据的题目。" if len(output) < limit else "")


def _priority(user, target, priority):
    if priority == "wrong":
        row = user.execute("SELECT 1 FROM error_records WHERE content_type=? AND content_id=? LIMIT 1",
                           (target.kind, target.id)).fetchone()
        return 0 if row else 1
    if priority == "unmastered":
        row = user.execute("""SELECT COALESCE(json_extract(state_json,'$.mastery'),0) FROM study_records
                           WHERE content_type=? AND content_id=?""", (target.kind, target.id)).fetchone()
        return 1 if row and row[0] == 3 else 0
    return 0


def review_cards(paths, language="", *, fields=("gloss", "ipa", "related")):
    questions, missing = [], []
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        rows = review_queue(user, language=language, limit=45)
        for row in rows:
            key, kind = row["content_id"], row["content_type"]
            target = Target(kind, key, row["language_id"], row["label"], row["difficulty"] or "", row["topic"] or "")
            question = _review_card(content, user, target, fields)
            if question:
                questions.append(question)
            else:
                missing.append(key)
    return questions[:40], missing


def _review_card(content, user, target, fields):
    kind, key = target.kind, target.id
    language = target.language
    if kind == "sense":
        from lingua_atlas.workbench_data import sense_ref
        ref = sense_ref(content, user, key)
        if ref:
            return _cards(content, {**dict(ref), "source_name": "用户词表／词典",
                                    "license_id": "以词条来源为准", "upstream_version": "", "url": "",
                                    "difficulty": target.difficulty, "topic": target.topic}, (language,), fields)
        return None
    if kind == "grammar":
        return next((replace(q, kind="card") for q in _grammar(content, Scope((language,), "g:" + target.topic))
                     if q.target.id == key), None)
    if kind == "etymology":
        row = content.execute("SELECT spelling,sense_label,note FROM etymology_nodes WHERE id=?", (key,)).fetchone()
        if row:
            return Question("card", target, row["spelling"], (row["sense_label"],), "词根词源", reference=row["note"])
        return None
    if kind == "sentence":
        row = content.execute("SELECT * FROM sentences WHERE id=?", (key,)).fetchone()
        if row:
            return Question("card", target, "听原句，尝试复述后翻面。", (row["text"],), row["source_revision_id"], audio=_audio(row))
    return None


def curriculum(paths, language, level):
    with connect(paths.content, readonly=True) as db:
        glossary = db.execute("SELECT 1 FROM lexemes WHERE language_id=? LIMIT 1", (language,)).fetchone()
        sentences = db.execute("SELECT 1 FROM sentences WHERE language_id=? LIMIT 1", (language,)).fetchone()
        books = [tuple(row) for row in db.execute("""
             SELECT DISTINCT c.id,c.title FROM reading_collections c JOIN reading_units u ON u.collection_id=c.id
             WHERE u.language_id=? ORDER BY c.id LIMIT 6""", (language,))]
        grammar = db.execute("""SELECT g.topic_id,t.name_zh FROM grammar_rules g JOIN grammar_notes n ON n.rule_id=g.id
              JOIN grammar_topics t ON t.id=g.topic_id WHERE g.language_id=? AND n.exercise_answer IS NOT NULL
              ORDER BY g.id LIMIT 6""", (language,)).fetchall()
        actual = []
        if level in {"L0", CLASSICAL[0]}:
            return [("script", "文字课程", ""), ("phonetics", "发音方法与本机覆盖", "")]
        if level in {"L1", "L2", CLASSICAL[1]} and glossary:
            scope = Scope((language,), difficulty=level if level in LEVELS else "", count=1)
            if _language_rows(db, scope, language, 1):
                actual.append(("drill", "词频支持的词汇练习" if level in LEVELS else "古典核心词汇", ""))
        if level == CLASSICAL[1]:
            for row in db.execute("SELECT id,spelling FROM etymology_nodes WHERE language_id=? ORDER BY id LIMIT 6",
                                  (language,)):
                actual.append(("roots", row["spelling"], row["id"]))
        if level == "L2" and glossary:
            for topic in sorted(DAILY):
                if _language_rows(db, Scope((language,), topic="v:" + topic), language, 1):
                    name = db.execute("SELECT label_zh FROM vocabulary_topics WHERE id=?", (topic,)).fetchone()[0]
                    actual.append(("topic", name, topic))
        if level in {"L1", "L3", "L4", "L5"} and sentences:
            actual.append(("sentences", "有来源的句段", ""))
        if level in {"L3", "L4", "L5", "L6", CLASSICAL[2]}:
            actual.extend(("reader", title, book) for book, title in books
                          if level != "L6" or book == "strunk-1919-rule7")
            if level != "L6":
                actual.extend(("grammar", row[1], row[0]) for row in grammar)
        if level == "L6" and glossary:
            for topic in sorted(SPECIALIZED):
                if _language_rows(db, Scope((language,), topic="v:" + topic), language, 1):
                    name = db.execute("SELECT label_zh FROM vocabulary_topics WHERE id=?", (topic,)).fetchone()[0]
                    actual.append(("topic", name, topic))
        return actual
