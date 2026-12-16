"""Offline answers, SM-2 review state, durable sessions and learning reports."""

import json
import math
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from lingua_atlas.database import connect
from lingua_atlas.packs import stable_hash
from lingua_atlas.workbench_data import sense_ref

ALGORITHM = "sm2-lingua-atlas-v1"
RATINGS = ((2, "再学一次"), (3, "勉强记住"), (4, "记住了"), (5, "轻松记住"))
LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5", "L6")
CLASSICAL = ("文字与发音传统", "核心词汇", "对照文献")
TITLES = {
    "meaning": "词义选择", "spelling": "拼写填空", "listening": "听力辨识", "order": "句子排序",
    "correction": "语法纠错", "translation": "双向翻译", "identify": "语言辨认",
    "cognate": "同源词辨认", "cross": "跨语言综合题", "grammar": "语法专项", "card": "闪卡",
}
QUESTION_TYPES = tuple(key for key in TITLES if key not in {"grammar", "card"})


@dataclass(frozen=True)
class Target:
    kind: str
    id: str
    language: str
    label: str
    difficulty: str = ""
    topic: str = ""


@dataclass(frozen=True)
class Question:
    kind: str
    target: Target
    prompt: str
    answers: tuple[str, ...]
    source: str
    choices: tuple[str, ...] = ()
    tiles: tuple[str, ...] = ()
    audio: dict | None = None
    reference: str = ""
    reference_language: str = ""

    @classmethod
    def unpack(cls, item):
        return cls(**{**item, "target": Target(**item["target"])})


@dataclass(frozen=True)
class Scope:
    languages: tuple[str, ...]
    topic: str = ""
    difficulty: str = ""
    minimum_zipf: float | None = None
    maximum_zipf: float | None = None
    count: int = 10
    priority: str = ""
    seed: int = 0


@dataclass(frozen=True)
class Review:
    repetitions: int = 0
    interval: int = 0
    ease: float = 2.5

    @classmethod
    def read(cls, raw):
        try:
            state = json.loads(raw)
            count, interval, ease = state["repetitions"], state["interval"], state["ease"]
            if type(count) is int and 0 <= count <= 1_000_000 and type(interval) is int and 0 <= interval <= 36_500:
                if type(ease) in (int, float) and math.isfinite(ease) and ease >= 1.3:
                    return cls(count, interval, ease)
        except (KeyError, TypeError, ValueError):
            pass
        return cls()


def time_now():
    return datetime.now(timezone.utc)


def timestamp(moment):
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("调度时间需包含时区")
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def review_after(previous, rating, moment):
    """SM-2 intervals in calendar-length UTC days; a failed card is due again in one day."""
    timestamp(moment)
    if type(rating) is not int or rating not in range(6):
        raise ValueError("SM-2 自评范围为 0 到 5")
    error = 5 - rating
    # The published formula says responses below 3 restart repetitions without changing EF.
    ease = previous.ease if rating < 3 else max(1.3, previous.ease + .1 - error * (.08 + error * .02))
    times = previous.repetitions + 1 if rating >= 3 else 0
    interval = 1 if times < 2 else 6 if times == 2 else min(
        36_500, math.ceil(min(36_500, previous.interval * previous.ease))
    )
    return Review(times, interval, round(ease, 2)), moment.astimezone(timezone.utc) + timedelta(days=interval)


WIDTH = {0x3000: 0x20, **{point: point - 0xFEE0 for point in range(0xFF01, 0xFF5F)}}
PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "。": ".", "、": ",",
                            "؟": "?", "،": ",", "；": ";", "‐": "-", "‑": "-"})


def normalize_answer(text, language="", *, sentence=False):
    value = unicodedata.normalize("NFC", text.translate(WIDTH).translate(PUNCTUATION))
    if language in {"tr", "az"}:
        value = value.translate(str.maketrans({"I": "ı", "İ": "i"}))
    value = unicodedata.normalize("NFC", value.casefold())
    value = " ".join(value.split())
    # Spaces between Han/kana words are optional in submitted sentences.
    if sentence and language in {"cmn", "ja", "yue", "lzh", "wuu", "nan"}:
        value = value.replace(" ", "")
    if sentence:
        value = value.strip(' .!?"«»「」『』')
    return value


def evaluate(question, answer):
    language = question.reference_language or question.target.language
    is_sentence = question.kind in {"translation", "order", "correction", "listening", "cross"}
    actual = normalize_answer(answer, language, sentence=is_sentence)
    accepted = {normalize_answer(text, language, sentence=is_sentence) for text in question.answers}
    if not actual:
        return "empty"
    if actual in accepted:
        return "correct"
    if question.kind in {"translation", "spelling", "correction", "order"}:
        return "reference"
    return "incorrect"


def ensure_study(user, target, moment):
    key = "study:" + stable_hash(target.kind, target.id)
    user.execute("""INSERT INTO study_records VALUES (?,?,?,?,'{}')
                    ON CONFLICT(content_type,content_id) DO NOTHING""",
                 (key, target.kind, target.id, timestamp(moment)))
    study = user.execute("SELECT id FROM study_records WHERE content_type=? AND content_id=?",
                         (target.kind, target.id)).fetchone()[0]
    user.execute("""
        INSERT INTO study_context VALUES (?,?,?,?,?)
        ON CONFLICT(study_record_id) DO UPDATE SET
          difficulty=COALESCE(study_context.difficulty,excluded.difficulty),
          topic=COALESCE(study_context.topic,excluded.topic)
        """, (study, target.language, target.difficulty or None, target.topic or None, target.label))
    row = user.execute("SELECT language_id FROM study_context WHERE study_record_id=?", (study,)).fetchone()
    if row[0] != target.language:
        raise ValueError("学习资料的实际语言与既有记录不同")
    return study


def _record(user, event, question, answer, outcome, rating, elapsed, moment, *, self_rated):
    if outcome not in {"correct", "incorrect", "review"}:
        raise ValueError("仅保存已确定或自评的练习答案")
    study = ensure_study(user, question.target, moment)
    row = user.execute("SELECT algorithm_version,state_json FROM review_schedule WHERE study_record_id=?",
                       (study,)).fetchone()
    before = Review.read(row[1]) if row and row[0] == ALGORITHM else Review()
    after, due = review_after(before, rating, moment)
    history = {"type": question.kind, "outcome": outcome, "self_rated": self_rated, "rating": rating,
               "duration_ms": max(0, min(600_000, int(elapsed))), "language": question.target.language,
               "topic": question.target.topic, "difficulty": question.target.difficulty,
               "prompt": question.prompt, "entry": answer[:4_000], "reference": list(question.answers),
               "source": question.source}
    user.execute("INSERT INTO test_history VALUES (?,?,?,?)",
                 (event, study, timestamp(moment), json.dumps(history, ensure_ascii=False)))
    user.execute("""INSERT INTO review_schedule VALUES (?,?,?,?)
                    ON CONFLICT(study_record_id) DO UPDATE SET
                    due_at=excluded.due_at,algorithm_version=excluded.algorithm_version,state_json=excluded.state_json""",
                 (study, timestamp(due), ALGORITHM, json.dumps(asdict(after))))
    if outcome == "incorrect":
        user.execute("INSERT INTO error_records VALUES (?,?,?,?,?,?)",
                     (event, event, question.target.kind, question.target.id, timestamp(moment),
                      json.dumps(history, ensure_ascii=False)))
    mastery = 1 if rating < 3 else min(3, 1 + after.repetitions)
    user.execute("""UPDATE study_records SET state_json=json_set(
                   CASE WHEN json_type(state_json)='object' THEN state_json ELSE json_object('prior',json(state_json)) END,
                   '$.mastery',?) WHERE id=?""", (mastery, study))
    return {"due_at": timestamp(due), "mastery": mastery, "outcome": outcome}


def stored_session(user):
    row = user.execute("SELECT * FROM learning_sessions WHERE slot='practice'").fetchone()
    return (row["id"], row["mode"], row["cursor"], [Question.unpack(i) for i in json.loads(row["questions_json"])]) if row else None


def save_session(paths, mode, questions):
    identifier = uuid4().hex
    with connect(paths.user) as user, user:
        user.execute(
            """INSERT INTO learning_sessions VALUES ('practice',?,?,0,?)
               ON CONFLICT(slot) DO UPDATE SET
               id=excluded.id,mode=excluded.mode,cursor=0,questions_json=excluded.questions_json""",
            (identifier, mode, json.dumps([asdict(q) for q in questions], ensure_ascii=False)),
        )
    return identifier


def grade_session(paths, identifier, index, answer, *, rating=None, elapsed=0, moment=None):
    moment = moment or time_now()
    with connect(paths.user) as user, user:
        user.execute("BEGIN IMMEDIATE")
        saved = stored_session(user)
        if not saved or saved[0] != identifier or saved[2] != index or index >= len(saved[3]):
            raise ValueError("当前练习已经换题或完成")
        question = saved[3][index]
        outcome = evaluate(question, answer) if question.kind != "card" else "reference"
        if outcome == "empty":
            raise ValueError("请先作答")
        manual = rating is not None
        if not manual and outcome == "reference":
            return {"outcome": "reference"}
        if manual:
            if type(rating) is not int or rating not in range(6):
                raise ValueError("SM-2 自评范围为 0 到 5")
            outcome = "incorrect" if rating < 3 else "review" if question.kind == "card" else "correct"
        else:
            rating = 4 if outcome == "correct" else 2
        event = f"practice:{identifier}:{index}"
        result = _record(user, event, question, answer, outcome, rating, elapsed, moment, self_rated=manual)
        user.execute("UPDATE learning_sessions SET cursor=? WHERE id=?", (index + 1, identifier))
    return result


def skip_session(paths, identifier, index):
    with connect(paths.user) as user, user:
        user.execute("UPDATE learning_sessions SET cursor=cursor+1 WHERE id=? AND cursor=?", (identifier, index))


def pin_sense(paths, sense):
    with connect(paths.content, readonly=True) as content, connect(paths.user) as user, user:
        ref = sense_ref(content, user, sense)
        if not ref:
            raise ValueError("当前词条资料不可用")
        user.execute("BEGIN IMMEDIATE")
        target = Target("sense", sense, ref["language_id"], ref["lemma"])
        study = ensure_study(user, target, time_now())
        user.execute("INSERT INTO review_schedule VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                     (study, timestamp(time_now()), ALGORITHM, json.dumps(asdict(Review()))))


def _legacy_context(paths):
    """Resolve older reader-only sense state without changing its due date or mastery."""
    with connect(paths.user) as user, connect(paths.content, readonly=True) as content:
        rows = user.execute("""SELECT r.id,r.content_id FROM study_records r
                 WHERE r.content_type='sense' AND NOT EXISTS(SELECT 1 FROM study_context c WHERE c.study_record_id=r.id)""")
        valid = []
        for row in rows:
            reference = sense_ref(content, user, row["content_id"])
            if reference:
                valid.append((row["id"], reference["language_id"], reference["lemma"]))
        with user:
            user.executemany("INSERT INTO study_context VALUES (?,?,NULL,NULL,?) ON CONFLICT DO NOTHING", valid)


def due_count(user, moment=None, language=""):
    return user.execute("""SELECT count(*) FROM review_schedule q JOIN study_context c ON c.study_record_id=q.study_record_id
        WHERE (?='' OR c.language_id=?) AND julianday(q.due_at)<=julianday(?)""",
                        (language, language, timestamp(moment or time_now()))).fetchone()[0]


def review_queue(user, *, moment=None, language="", limit=100):
    return [dict(row) for row in user.execute("""
      SELECT r.content_type,r.content_id,c.language_id,c.label,c.difficulty,c.topic,
             q.due_at,q.algorithm_version,q.state_json,
             json_extract(r.state_json,'$.mastery') AS mastery,
             (SELECT count(*) FROM test_history t WHERE t.study_record_id=r.id) AS attempts,
             (SELECT count(*) FROM test_history t WHERE t.study_record_id=r.id
                AND json_extract(t.result_json,'$.outcome')='correct') AS correct,
             (SELECT count(*) FROM test_history t WHERE t.study_record_id=r.id
                AND json_extract(t.result_json,'$.outcome')='incorrect') AS wrong,
             (SELECT max(completed_at) FROM test_history t WHERE t.study_record_id=r.id) AS last_review,
             (SELECT max(completed_at) FROM test_history t WHERE t.study_record_id=r.id
                AND json_extract(t.result_json,'$.outcome')='correct') AS last_correct,
             EXISTS(SELECT 1 FROM error_records e WHERE e.content_type=r.content_type AND e.content_id=r.content_id) AS errors
      FROM review_schedule q JOIN study_records r ON r.id=q.study_record_id
      JOIN study_context c ON c.study_record_id=r.id WHERE (?='' OR c.language_id=?)
      AND julianday(q.due_at)<=julianday(?) ORDER BY errors DESC,julianday(q.due_at),r.id LIMIT ?
      """, (language, language, timestamp(moment or time_now()), limit))]


def retention(interval, elapsed):
    return 0.9 ** (max(0, elapsed) / max(1, interval))


def stats(paths, language="", *, moment=None):
    now = moment or time_now()
    _legacy_context(paths)
    with connect(paths.user, readonly=True) as user:
        scope = (language, language)
        subjects = user.execute("""
          SELECT c.language_id,r.content_type,COALESCE(c.difficulty,'未分级') AS difficulty, count(*) AS total,
          sum(CASE WHEN COALESCE(json_extract(r.state_json,'$.mastery'),0)>=3 THEN 1 ELSE 0 END) AS mastered
          FROM study_context c JOIN study_records r ON r.id=c.study_record_id
          WHERE (?='' OR c.language_id=?) GROUP BY 1,2,3 ORDER BY 1,2,3""", scope).fetchall()
        results = user.execute("""
          WITH attempts AS (
             SELECT c.language_id,COALESCE(json_extract(t.result_json,'$.topic'),c.topic,'') AS topic,
             COALESCE(json_extract(t.result_json,'$.outcome'),'') AS outcome,
             COALESCE(json_extract(t.result_json,'$.duration_ms'),0) AS ms,
             COALESCE(json_extract(t.result_json,'$.self_rated'),0) AS self_rated,
             date(t.completed_at) AS day
             FROM test_history t JOIN study_context c ON c.study_record_id=t.study_record_id
             WHERE (?='' OR c.language_id=?)
          )
          SELECT language_id,topic,day,count(*) AS attempts,
           sum(outcome='correct') AS correct,sum(outcome='incorrect') AS incorrect,
           sum(CASE WHEN outcome='correct' AND NOT self_rated THEN 1 ELSE 0 END) AS automatic_correct,
           sum(CASE WHEN outcome='incorrect' AND NOT self_rated THEN 1 ELSE 0 END) AS automatic_incorrect,
           sum(ms) AS ms FROM attempts GROUP BY 1,2,3 ORDER BY day DESC,1,2
          """, scope).fetchall()
        errors = user.execute("""
           SELECT count(*) FROM error_records e JOIN study_records r
           ON r.content_type=e.content_type AND r.content_id=e.content_id
           JOIN study_context c ON c.study_record_id=r.id WHERE (?='' OR c.language_id=?)""", scope).fetchone()[0]
        scheduling = []
        for row in user.execute("""
              SELECT q.state_json,(julianday(?)-julianday(q.due_at)) AS overdue
              FROM review_schedule q JOIN study_context c ON q.study_record_id=c.study_record_id
              WHERE (?='' OR c.language_id=?) AND q.algorithm_version=?""",
                                (timestamp(now), *scope, ALGORITHM)):
            state = Review.read(row[0])
            if row[1] is not None and state.interval:
                scheduling.append(retention(state.interval, state.interval + row[1]))
        latest = user.execute("""SELECT t.completed_at,c.language_id,c.label,t.result_json
             FROM test_history t JOIN study_context c ON c.study_record_id=t.study_record_id
             WHERE (?='' OR c.language_id=?) ORDER BY t.completed_at DESC,t.id DESC LIMIT 25""", scope)
        totals = {key: sum(r[key] for r in results)
                  for key in ("attempts", "correct", "incorrect", "automatic_correct", "automatic_incorrect", "ms")}
        weaknesses = {}
        for row in results:
            if not row["topic"]:
                continue
            item = weaknesses.setdefault((row["language_id"], row["topic"]), [0, 0])
            item[0] += row["incorrect"]
            item[1] += row["correct"]
        weak = sorted(((lang, topic, wrong, correct) for (lang, topic), (wrong, correct) in weaknesses.items() if wrong),
                      key=lambda item: (-item[2], item[3], item[0], item[1]))[:8]
        return dict(totals, weak=weak, subjects=[dict(r) for r in subjects], rows=[dict(r) for r in results],
                    latest=[dict(r) for r in latest], due=due_count(user, now, language), errors=errors,
                    estimated_retention=sum(scheduling) / len(scheduling) if scheduling else None)


def wrong_answers(user, language="", *, limit=100):
    return [dict(r) for r in user.execute("""
        SELECT e.*,c.language_id,c.label FROM error_records e JOIN study_records r
        ON r.content_type=e.content_type AND r.content_id=e.content_id
        JOIN study_context c ON c.study_record_id=r.id WHERE (?='' OR c.language_id=?)
        ORDER BY e.occurred_at DESC,e.id DESC LIMIT ?""", (language, language, limit))]


def home_overview(paths):
    _legacy_context(paths)
    with connect(paths.user, readonly=True) as user:
        rows = user.execute("""SELECT c.language_id,c.label,t.completed_at
                        FROM test_history t JOIN study_context c ON c.study_record_id=t.study_record_id
                        ORDER BY t.completed_at DESC,t.id DESC LIMIT 4""").fetchall()
        return due_count(user), [tuple(row) for row in rows]
