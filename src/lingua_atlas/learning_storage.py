"""Local study plans, collection export and verified user database snapshots."""

import csv
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from lingua_atlas.database import APPLICATION_IDS, DATA, SCHEMA_VERSIONS, _execute_migration, connect, migrate
from lingua_atlas.learning import time_now
from lingua_atlas.workbench_data import sense_ref

BACKUP_DIRECTORY = "backups"


def plans(user):
    return [dict(row) for row in user.execute("SELECT * FROM learning_plans ORDER BY language_id")]


def save_plan(paths, language, items, minutes, focus):
    with connect(paths.user) as db, db:
        db.execute("""INSERT INTO learning_plans VALUES (?,?,?,?) ON CONFLICT(language_id)
                   DO UPDATE SET daily_items=excluded.daily_items,daily_minutes=excluded.daily_minutes,
                                 focus=excluded.focus""", (language, items, minutes, focus[:240]))


def collections(user):
    return [dict(r) for r in user.execute("""
      SELECT c.id,c.title,count(m.sense_id) AS members FROM favorite_collections c
      LEFT JOIN favorite_members m ON m.collection_id=c.id GROUP BY c.id ORDER BY c.title,c.id
    """)]


def create_collection(paths, title):
    title = title.strip()
    if not 0 < len(title) <= 80:
        raise ValueError("收藏夹名称需为 1–80 个字符")
    with connect(paths.user) as db, db:
        identifier = uuid4().hex
        db.execute("INSERT INTO favorite_collections VALUES (?,?) ON CONFLICT(title) DO NOTHING", (identifier, title))
        return db.execute("SELECT id FROM favorite_collections WHERE title=?", (title,)).fetchone()[0]


def favorite_rows(paths, collection="", *, limit=-1):
    with connect(paths.user, readonly=True) as user, connect(paths.content, readonly=True) as content:
        rows = user.execute("""
           SELECT s.sense_id,s.corrected_gloss FROM sense_annotations s WHERE s.favorite=1
           AND (?='' OR EXISTS(SELECT 1 FROM favorite_members m WHERE m.collection_id=? AND m.sense_id=s.sense_id))
           ORDER BY s.sense_id LIMIT ?
        """, (collection, collection, limit))
        for row in rows:
            ref = sense_ref(content, user, row["sense_id"])
            item = dict(ref) if ref else {"id": row["sense_id"], "lemma": "", "language_id": "", "gloss": "",
                                         "lexeme_id": ""}
            item["gloss"] = row["corrected_gloss"] or item["gloss"]
            yield item


def add_favorite_member(paths, collection, sense):
    with connect(paths.user) as db, db:
        row = db.execute("SELECT favorite FROM sense_annotations WHERE sense_id=?", (sense,)).fetchone()
        if not row or not row[0]:
            raise ValueError("请先在词典中收藏此义项")
        db.execute("INSERT INTO favorite_members VALUES (?,?) ON CONFLICT DO NOTHING", (collection, sense))


def remove_favorite_member(paths, collection, sense):
    with connect(paths.user) as db, db:
        db.execute("DELETE FROM favorite_members WHERE collection_id=? AND sense_id=?", (collection, sense))


def export_csv(paths, destination, kind, *, collection=""):
    if destination.resolve() in {paths.content.resolve(), paths.user.resolve()} or destination.is_symlink():
        raise ValueError("请使用独立的 CSV 文件路径")
    if kind == "favorites":
        headers = ("language_id", "id", "lemma", "gloss")
        data = ((item["language_id"], item["id"], item["lemma"], item["gloss"])
                for item in favorite_rows(paths, collection))
    elif kind == "errors":
        headers = ("language_id", "content_type", "content_id", "occurred_at", "detail_json")
        with connect(paths.user, readonly=True) as user:
            data = user.execute("""
                 SELECT COALESCE(c.language_id,''),e.content_type,e.content_id,e.occurred_at,e.detail_json
                 FROM error_records e LEFT JOIN study_records s
                   ON s.content_id=e.content_id AND s.content_type=e.content_type
                 LEFT JOIN study_context c ON c.study_record_id=s.id
                 ORDER BY e.occurred_at DESC,e.id DESC
            """).fetchall()
    else:
        raise ValueError("未知导出类型")
    draft = destination.with_name("." + uuid4().hex + ".csv.part")
    try:
        with draft.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(headers)
            count = 0
            for item in data:
                writer.writerow([_safe_csv(key) for key in item])
                count += 1
        draft.replace(destination)
    finally:
        draft.unlink(missing_ok=True)
    return count


def _safe_csv(value):
    text = str(value) if value is not None else ""
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def _schema(db):
    return [tuple(r) for r in db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    )]


def _validate_snapshot(db):
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_IDS["user"]:
        raise ValueError("文件不是本应用的用户数据库备份")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 1 <= version <= SCHEMA_VERSIONS["user"]:
        raise ValueError("备份包含未知的用户库版本")
    schema = _schema(db)
    with closing(sqlite3.connect(":memory:")) as trusted:
        for i in range(1, version + 1):
            resource = DATA.joinpath("migrations", f"user_{i:03d}.sql")
            _execute_migration(trusted, resource.read_text(encoding="utf-8"))
        if schema != _schema(trusted):
            raise ValueError("备份结构与程序保存的用户库结构不符")
    db.execute("PRAGMA trusted_schema=ON")
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("用户库备份完整性或外键验证失败")


def backup_user(paths, destination, *, replace=False):
    destination = Path(destination)
    if destination.resolve() in {paths.user.resolve(), paths.content.resolve()} or destination.is_symlink():
        raise ValueError("备份应使用独立的 SQLite 文件路径")
    if destination.exists() and not replace:
        raise FileExistsError("备份文件已经存在")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".snapshot-", dir=destination.parent) as temp:
        staging = Path(temp) / "user.sqlite3"
        staging.touch(mode=0o600)
        with connect(paths.user, readonly=True) as current, connect(staging) as snapshot:
            current.backup(snapshot)
            _validate_snapshot(snapshot)
        staging.replace(destination)
    return destination


def automatic_backup(paths, moment=None):
    today = (moment or time_now()).date()
    folder = paths.user.parent / BACKUP_DIRECTORY / "automatic"
    day = folder / f"auto-user-{today.isoformat()}.sqlite3"
    if day.exists():
        return day
    backup_user(paths, day)
    # Only rotate app-generated snapshots with this exact prefix and ISO date shape.
    existing = sorted(p for p in folder.glob("auto-user-????-??-??.sqlite3") if p.is_file() and not p.is_symlink())
    for old in existing[:-7]:
        old.unlink(missing_ok=True)
    return day


def restore_user(paths, origin):
    origin = Path(origin)
    if origin.resolve() in {paths.user.resolve(), paths.content.resolve()} or not origin.is_file():
        raise ValueError("请选择单独保存的用户备份文件")
    directory = paths.user.parent
    with TemporaryDirectory(prefix=".restore-", dir=directory) as temp:
        staging = Path(temp) / "user.sqlite3"
        staging.touch(mode=0o600)
        with connect(origin, readonly=True) as source, connect(staging) as candidate:
            _validate_snapshot(source)
            source.backup(candidate)
        migrate(staging, "user")
        with connect(staging, readonly=True) as candidate:
            _validate_snapshot(candidate)
            keeper = directory / BACKUP_DIRECTORY / f"pre-restore-user-{uuid4().hex}.sqlite3"
            backup_user(paths, keeper)
            with connect(paths.user) as snapshot:
                candidate.backup(snapshot)
    return keeper
