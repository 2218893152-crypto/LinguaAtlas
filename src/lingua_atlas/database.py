"""Initialize and open the two independently versioned SQLite databases."""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

DATA = files("lingua_atlas").joinpath("data")

APPLICATION_IDS = {"content": 0x4C415443, "user": 0x4C415455}
SCHEMA_VERSIONS = {"content": 4, "user": 5}


@dataclass(frozen=True)
class DatabasePaths:
    content: Path
    user: Path

    @classmethod
    def in_directory(cls, directory: Path):
        return cls(directory / "content.sqlite3", directory / "user.sqlite3")


@contextmanager
def connect(path: Path, *, readonly=False):
    target = path.resolve().as_uri() + "?mode=ro" if readonly else path
    with closing(sqlite3.connect(target, uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def _execute_migration(db, text):
    # executescript commits any active transaction. Execute complete statements
    # individually so triggers, version markers and schema changes roll back together.
    statement = ""
    for line in text.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise sqlite3.OperationalError("Incomplete migration statement")


def migrate(path: Path, kind: str):
    application_id = APPLICATION_IDS[kind]
    latest = SCHEMA_VERSIONS[kind]
    if path.is_file():
        with connect(path, readonly=True) as current:
            if (current.execute("PRAGMA application_id").fetchone()[0] == application_id
                    and current.execute("PRAGMA user_version").fetchone()[0] == latest):
                return
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current_id = db.execute("PRAGMA application_id").fetchone()[0]
        current_version = db.execute("PRAGMA user_version").fetchone()[0]
        if current_id != application_id:
            existing_schema = db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            if current_id or current_version or existing_schema:
                raise ValueError(f"{path.name} is not a Lingua Atlas {kind} database")
            db.execute(f"PRAGMA application_id = {application_id}")
        if current_version > latest:
            raise ValueError(f"{path.name} schema {current_version} exceeds supported schema {latest}")
        for version in range(current_version + 1, latest + 1):
            migration = DATA.joinpath("migrations", f"{kind}_{version:03d}.sql")
            _execute_migration(db, migration.read_text(encoding="utf-8"))
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError(f"Foreign key violation after {kind} migration {version}")
            db.execute(f"PRAGMA user_version = {version}")
        if current_version < latest and db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.IntegrityError(f"SQLite integrity check failed on {path.name}")


def initialize(paths: DatabasePaths):
    from lingua_atlas.catalog import install_catalog

    if paths.content.resolve() == paths.user.resolve():
        raise ValueError("Content and user databases require different files")
    migrate(paths.content, "content")
    migrate(paths.user, "user")
    install_catalog(paths.content)
