"""Import user-authored glossary entries into the user database only."""

import csv
from pathlib import Path

from lingua_atlas.catalog import search_key
from lingua_atlas.database import connect, initialize
from lingua_atlas.packs import read_json, stable_hash

REQUIRED = frozenset(("language", "lemma", "gloss_language", "gloss"))
OPTIONAL = frozenset(("pos",))


def _rows(path: Path):
    suffix = path.suffix.lower()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if suffix in {".csv", ".tsv"}:
            reader = csv.DictReader(stream, delimiter="\t" if suffix == ".tsv" else ",")
            fields = reader.fieldnames or []
            if len(fields) != len(set(fields)) or not REQUIRED <= set(fields) <= REQUIRED | OPTIONAL:
                raise ValueError("Invalid personal glossary columns")
            yield from reader
        elif suffix == ".json":
            raw = stream.read(8_000_001)
            if len(raw) > 8_000_000:
                raise ValueError("JSON exceeds 8M characters; use JSONL for large files")
            rows = read_json(raw)
            if not isinstance(rows, list):
                raise ValueError("Personal JSON must be an array")
            yield from rows
        elif suffix == ".jsonl":
            for line in iter(lambda: stream.readline(65_537), ""):
                if len(line) > 65_536:
                    raise ValueError("Personal JSONL record exceeds limit")
                yield read_json(line)
        else:
            raise ValueError("Unsupported personal glossary format")


def import_glossary(paths, path):
    initialize(paths)
    with connect(paths.content, readonly=True) as content:
        languages = {row[0] for row in content.execute("SELECT id FROM languages")}
    added = 0
    with connect(paths.user) as user, user:
        user.execute("BEGIN IMMEDIATE")
        for number, row in enumerate(_rows(path), 1):
            if (not isinstance(row, dict) or not REQUIRED <= set(row) <= REQUIRED | OPTIONAL
                    or not all(isinstance(value, str) and "\0" not in value and len(value) <= 16_384
                               for value in row.values())):
                raise ValueError(f"Invalid personal row {number}")
            language, lemma, gloss_language, gloss = (row[key].strip() for key in
                                                        ("language", "lemma", "gloss_language", "gloss"))
            if language not in languages or gloss_language not in languages or not lemma or not gloss or len(lemma) > 512:
                raise ValueError(f"Unknown language or empty/oversized text in personal row {number}")
            pos = row.get("pos", "").strip()
            key = search_key(lemma)
            lexeme_id = "personal:" + stable_hash(language, key, pos)
            user.execute("INSERT INTO personal_lexemes VALUES (?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                         (lexeme_id, language, lemma, key, pos))
            sense_id = "personal:" + stable_hash(lexeme_id, gloss_language, gloss)
            added += user.execute("INSERT INTO personal_senses VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
                                  (sense_id, lexeme_id, gloss_language, gloss)).rowcount
    return added
