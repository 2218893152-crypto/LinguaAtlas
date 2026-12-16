"""Validate an upstream CC-CEDICT snapshot and import the pinned stage-one sample."""

import argparse
import gzip
import hashlib
import heapq
import json
import re
from dataclasses import dataclass
from pathlib import Path

from lingua_atlas.catalog import search_key
from lingua_atlas.database import DatabasePaths, connect, initialize

EVIDENCE = Path(__file__).resolve().parents[1] / "docs" / "evidence"
MANIFEST = EVIDENCE / "cc-cedict-sample.json"
SAMPLE = EVIDENCE / "cc-cedict-sample.txt"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
SOURCE_URL = "https://www.mdbg.net/chinese/dictionary?page=cc-cedict"
ENTRY = re.compile(r"(?P<trad>\S+) (?P<simp>\S+) \[(?P<pinyin>[^\[\]]+)\] /(?P<gloss>.+)/")
MAX_LINE = 65536


@dataclass(frozen=True)
class Entry:
    traditional: str
    simplified: str
    pinyin: str
    glosses: tuple[str, ...]
    raw: str

    @property
    def source_key(self):
        # CC-CEDICT text has no upstream numeric ID.
        return digest_key(self.traditional, self.simplified, self.pinyin)


def digest_key(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def require_digest(path, expected):
    if sha256(path) != expected:
        raise ValueError(f"{path.name}: SHA-256 differs from the pinned snapshot")


def parse_entries(file, headers):
    line_number = 0
    while raw := file.readline(MAX_LINE + 1):
        line_number += 1
        if len(raw) > MAX_LINE:
            raise ValueError(f"CC-CEDICT line {line_number} exceeded {MAX_LINE} characters")
        line = raw.rstrip("\r\n")
        if line.startswith("#! "):
            key, value = line[3:].split("=", 1)
            headers[key] = value
        if not line or line.startswith("#"):
            continue
        match = ENTRY.fullmatch(line)
        if match is None:
            raise ValueError(f"Invalid CC-CEDICT record on line {line_number}")
        glosses = tuple(match["gloss"].split("/"))
        if any(not gloss for gloss in glosses):
            raise ValueError(f"Empty gloss on line {line_number}")
        yield Entry(match["trad"], match["simp"], match["pinyin"], glosses, line)


def require_header(headers, manifest):
    if (headers.get("license") != LICENSE_URL or headers.get("charset") != "UTF-8"
            or headers.get("format") != "ts" or headers.get("date") != manifest["upstream_date"]
            or headers.get("publisher") != "MDBG" or headers.get("version") != "1"
            or headers.get("subversion") != "0"):
        raise ValueError("Unexpected CC-CEDICT license, format or version header")


def prepare(archive, output, manifest):
    require_digest(archive, manifest["upstream_sha256"])
    headers = {}
    total = 0
    with gzip.open(archive, "rt", encoding="utf-8") as file:
        original_header = []
        while True:
            offset = file.tell()
            line = file.readline(MAX_LINE + 1)
            if not line.startswith("#"):
                file.seek(offset)
                break
            original_header.append(line)
            if line.startswith("#! "):
                key, value = line[3:].rstrip("\n").split("=", 1)
                headers[key] = value

        def ranked_entries():
            nonlocal total
            for entry in parse_entries(file, headers):
                total += 1
                yield entry

        chosen = heapq.nsmallest(manifest["sample_entries"], ranked_entries(),
                                 key=lambda entry: (entry.source_key, entry.raw))
    require_header(headers, manifest)
    if total != int(headers["entries"]) or total != manifest["upstream_entries"]:
        raise ValueError("Upstream record count differs from its header or manifest")
    if len({entry.source_key for entry in chosen}) != manifest["sample_entries"]:
        raise ValueError("Selected sample contains repeated source keys")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as file:
        file.write("# Lingua Atlas selected an unmodified subset of records from the MDBG snapshot.\n")
        file.write("# Records are sorted by SHA-256 of the traditional, simplified and pinyin fields.\n")
        for line in original_header:
            if line.startswith("#! entries="):
                line = f"#! entries={len(chosen)}"
            file.write(line.rstrip() + "\n")
        for entry in chosen:
            file.write(entry.raw + "\n")
    print(json.dumps({"upstream_entries_validated": total, "sample_entries": len(chosen),
                      "sample_bytes": output.stat().st_size, "sample_sha256": sha256(output)}))


def add_entry(db, entry, revision):
    key = entry.source_key
    lexeme_id = f"cc-cedict:{key}"
    db.execute(
        """INSERT INTO lexemes (id, language_id, lemma, lemma_key, source_revision_id)
           VALUES (?, 'cmn', ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
        (lexeme_id, entry.simplified, search_key(entry.simplified), revision),
    )
    db.execute(
        "INSERT INTO external_lexeme_ids VALUES ('cc-cedict', ?, ?) ON CONFLICT DO NOTHING",
        (f"ts:{key}", lexeme_id),
    )
    db.executemany(
        """INSERT INTO word_forms (id, lexeme_id, script_code, form, form_key, source_revision_id)
           VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
        [(f"{lexeme_id}:{script}", lexeme_id, script, form, search_key(form), revision)
         for script, form in (("Hans", entry.simplified), ("Hant", entry.traditional))],
    )
    db.executemany(
        """INSERT INTO senses (id, lexeme_id, gloss_language_id, gloss, ordinal, source_revision_id, gloss_key)
           VALUES (?, ?, 'en', ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
        [(f"{lexeme_id}:sense:{digest_key(gloss)}", lexeme_id, gloss, ordinal, revision, search_key(gloss))
         for ordinal, gloss in enumerate(dict.fromkeys(entry.glosses), start=1)],
    )
    db.execute(
        """INSERT INTO pronunciations
           (id, lexeme_id, variety_tag, notation, transcription, source_revision_id)
           VALUES (?, ?, 'cmn-Latn-x-pinyin', 'pinyin', ?, ?) ON CONFLICT(id) DO NOTHING""",
        (f"{lexeme_id}:pinyin", lexeme_id, entry.pinyin, revision),
    )


def import_sample(sample, directory, manifest):
    require_digest(sample, manifest["sample_sha256"])
    headers = {}
    with sample.open(encoding="utf-8") as file:
        entries = list(parse_entries(file, headers))
    require_header(headers, manifest)
    if len(entries) != int(headers["entries"]) or len(entries) != manifest["sample_entries"]:
        raise ValueError("Sample record count differs from the manifest")

    paths = DatabasePaths.in_directory(directory)
    initialize(paths)
    revision = "cc-cedict:" + manifest["upstream_sha256"]
    with connect(paths.content) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO licenses VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            ("CC-BY-SA-4.0", "CC BY-SA 4.0", LICENSE_URL, manifest["attribution"]),
        )
        db.execute("INSERT INTO sources VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                   ("cc-cedict", "CC-CEDICT · MDBG", SOURCE_URL))
        db.execute(
            """INSERT INTO source_revisions
               (id,source_id,license_id,upstream_version,artifact_url,sha256,attribution)
               VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
            (revision, "cc-cedict", "CC-BY-SA-4.0", manifest["upstream_date"],
             manifest["upstream_url"], manifest["upstream_sha256"], manifest["attribution"]),
        )
        for entry in entries:
            add_entry(db, entry, revision)
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Sample introduced invalid foreign keys")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Sample database integrity check failed")
        db.execute("INSERT INTO lexeme_fts(lexeme_fts, rank) VALUES ('integrity-check', 1)")
        return {
            table: db.execute(f"SELECT count(*) FROM {table} WHERE source_revision_id = ?", (revision,)).fetchone()[0]
            for table in ("lexemes", "word_forms", "senses", "pronunciations")
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("--archive", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    load = subs.add_parser("import")
    load.add_argument("--sample", type=Path, default=SAMPLE)
    load.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if args.action == "prepare":
        prepare(args.archive, args.output, manifest)
    else:
        print(json.dumps(import_sample(args.sample, args.data_dir, manifest)))


if __name__ == "__main__":
    main()
