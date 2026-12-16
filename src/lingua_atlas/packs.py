"""Validate portable data files and publish verified packs in one SQLite commit."""

import gzip
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import zlib
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from lingua_atlas.catalog import install_catalog, search_key
from lingua_atlas.database import APPLICATION_IDS, SCHEMA_VERSIONS, connect, migrate

LOG = logging.getLogger(__name__)
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MANIFEST_LIMIT = 512_000
ROW_LIMIT = 1_048_576
PACK_LIMIT = 800_000_000
LICENSES = {
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC-BY-2.0-FR": "https://creativecommons.org/licenses/by/2.0/fr/",
    "CC-BY-3.0": "https://creativecommons.org/licenses/by/3.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-SA-3.0": "https://creativecommons.org/licenses/by-sa/3.0/",
    "CC-BY-SA-4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "WordNet": "https://wordnet.princeton.edu/license-and-commercial-use",
    "LicenseRef-Japanese-WordNet": "https://github.com/omwn/omw-data/blob/main/wns/jpn/LICENSE",
}

# Order defines foreign-key-safe insertion, with reverse order for removal.
DATA_TABLES = (
    "concepts", "lexemes", "external_lexeme_ids", "word_forms", "senses", "translations",
    "audio_assets", "pronunciations", "etymologies", "lexical_relations", "frequency_data",
    "grammar_topics", "grammar_rules", "reading_texts", "sentences", "sentence_links",
    "sentence_tokens", "syntax_dependencies", "text_alignments", "text_alignment_members",
    "sense_topics",
)
OWNERS = {
    "external_lexeme_ids": ("source_id", None),
    "sentence_tokens": ("sentence_id", "sentences"),
    "syntax_dependencies": ("sentence_id", "sentences"),
    "text_alignment_members": ("alignment_id", "text_alignments"),
}
NFC_FIELDS = frozenset({
    "lemma", "form", "gloss", "text", "label", "name_zh", "description", "title", "body",
    "surface", "transcription", "usage", "register",
})
DERIVED_KEYS = {
    "lexemes": ("lemma_key", "lemma"),
    "word_forms": ("form_key", "form"),
    "senses": ("gloss_key", "gloss"),
    "sentences": ("text_key", "text"),
}


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stable_hash(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated JSON key")
    return result


def read_json(value):
    return json.loads(value, object_pairs_hook=_unique_object)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _private_file(root, name):
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe pack file: {name}")
    return path


def _https(value):
    if not _text(value):
        return False
    url = urlsplit(value)
    return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None


@dataclass(frozen=True)
class Pack:
    root: Path
    manifest: dict
    digest: str

    @property
    def size(self):
        return sum(file["bytes"] for file in self.manifest["files"])


def revision_id(source):
    return f"{source['id']}:{source['sha256']}"


def load_pack(root: Path, *, expected_sha256=None):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Language pack must be a real directory")
    path = _private_file(root, "manifest.json")
    with path.open("rb") as stream:
        raw = stream.read(MANIFEST_LIMIT + 1)
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("Manifest exceeds size limit")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Manifest SHA-256 differs from trusted pin")

    manifest = read_json(raw)
    if not isinstance(manifest, dict) or set(manifest) != {
        "format", "id", "version", "content_schema", "languages", "sources", "files"
    }:
        raise ValueError("Invalid manifest fields")
    if (type(manifest["format"]) is not int or manifest["format"] != 1
            or type(manifest["content_schema"]) is not int
            or manifest["content_schema"] not in range(2, SCHEMA_VERSIONS["content"] + 1)):
        raise ValueError("Incompatible manifest or content schema")
    if (not _text(manifest["id"]) or not SLUG.fullmatch(manifest["id"])
            or type(manifest["version"]) is not int or not 1 <= manifest["version"] <= 2**31-1):
        raise ValueError("Invalid pack ID or version")
    languages = manifest["languages"]
    if (not isinstance(languages, list) or not languages or any(not _text(lang) for lang in languages)
            or len(set(languages)) != len(languages)):
        raise ValueError("Invalid pack languages")

    sources = manifest["sources"]
    if not isinstance(sources, list) or not sources or len(sources) > 128:
        raise ValueError("Invalid package sources")
    seen = set()
    origins = {}
    for source in sources:
        if (not isinstance(source, dict) or set(source) !=
                {"id", "name", "homepage", "version", "url", "sha256", "license", "attribution"}
                or not all(_text(value) for value in source.values())
                or not SLUG.fullmatch(source["id"]) or not DIGEST.fullmatch(source["sha256"])
                or source["license"] not in LICENSES or not _https(source["url"]) or not _https(source["homepage"])
                or len(source["attribution"]) > 32_768):
            raise ValueError("Invalid or unapproved source license or revision")
        origin = source["name"], source["homepage"]
        if origins.setdefault(source["id"], origin) != origin or revision_id(source) in seen:
            raise ValueError("Inconsistent or duplicate pack source")
        seen.add(revision_id(source))

    files = manifest["files"]
    if not isinstance(files, list) or not files or len(files) > len(DATA_TABLES):
        raise ValueError("Invalid pack files")
    names = {"manifest.json"}
    total = 0
    tables = set()
    for asset in files:
        if not isinstance(asset, dict) or not _text(asset.get("name")):
            raise ValueError("Invalid asset path")
        compressed = asset["name"].endswith(".jsonl.gz")
        fields = {"name", "bytes", "sha256", "rows"} | ({"expanded_bytes"} if compressed else set())
        table = asset["name"].removesuffix(".gz").removesuffix(".jsonl")
        if (set(asset) != fields or table not in DATA_TABLES or table in tables
                or asset["name"] not in {table + ".jsonl", table + ".jsonl.gz"}
                or not _text(asset["sha256"]) or not DIGEST.fullmatch(asset["sha256"])
                or type(asset["bytes"]) is not int or type(asset["rows"]) is not int
                or not 0 < asset["bytes"] <= PACK_LIMIT):
            raise ValueError("Invalid asset path, size, count, or digest")
        expanded = asset.get("expanded_bytes", asset["bytes"])
        if type(expanded) is not int or not 0 < asset["rows"] <= expanded <= PACK_LIMIT:
            raise ValueError("Invalid expanded asset size")
        tables.add(table)
        names.add(asset["name"])
        total += expanded
        if total > PACK_LIMIT:
            raise ValueError("Pack exceeds size limit")
    if {path.name for path in root.iterdir()} != names:
        raise ValueError("Pack contains missing or unlisted files")
    for asset in files:
        path = _private_file(root, asset["name"])
        if path.stat().st_size != asset["bytes"] or file_hash(path) != asset["sha256"]:
            raise ValueError(f"Asset size or SHA-256 mismatch: {asset['name']}")
    return Pack(root, manifest, digest)


def _register_sources(db, sources):
    for source in sources:
        license_id = source["license"]
        db.execute("INSERT INTO licenses VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
                   (license_id, license_id, LICENSES[license_id], source["attribution"]))
        db.execute("INSERT INTO sources VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
                   (source["id"], source["name"], source["homepage"]))
        db.execute(
            """INSERT INTO source_revisions
               (id,source_id,license_id,upstream_version,artifact_url,sha256,attribution)
               VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
            (revision_id(source), source["id"], license_id, source["version"], source["url"],
             source["sha256"], source["attribution"]),
        )


def _record(raw, table, columns):
    row = read_json(raw)
    if not isinstance(row, dict) or not row or not set(row).issubset(columns):
        raise ValueError("Unknown or missing record fields")
    derived = DERIVED_KEYS.get(table)
    if derived and derived[0] in row:
        raise ValueError("Search keys are generated by the importer")
    for name, value in row.items():
        if value is None:
            continue
        kind = columns[name]
        if kind == "TEXT" and _text(value):
            if name in NFC_FIELDS:
                row[name] = unicodedata.normalize("NFC", value)
        elif kind == "INTEGER" and type(value) is int:
            continue
        elif kind == "REAL" and type(value) in (int, float) and -1e100 < value < 1e100:
            continue
        else:
            raise ValueError(f"Invalid field: {name}")
    if derived:
        value = row.get(derived[1])
        if not _text(value) or (table in {"lexemes", "word_forms"} and len(value) > 512):
            raise ValueError(f"Missing or oversized field: {derived[1]}")
        row[derived[0]] = search_key(value)
    if table == "grammar_topics" and not _text(row.get("source_revision_id")):
        raise ValueError("Grammar topic requires source attribution")
    if table == "audio_assets":
        path = row.get("relative_path", "")
        if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,239}", path):
            raise ValueError("Unsafe audio metadata path")
    return row


def _copy_asset(db, table, path, asset, batch_size):
    columns = {row["name"]: row["type"] for row in db.execute(f"PRAGMA table_info({table})")}
    insert_statements = {}
    expanded = asset.get("expanded_bytes", asset["bytes"])
    source = gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")
    with source as stream:
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                checkpoint = db.execute("SELECT * FROM pack_checkpoints WHERE asset=?", (path.name,)).fetchone()
                if checkpoint and checkpoint["finished"]:
                    return
                count, offset = (checkpoint["rows_committed"], checkpoint["offset_committed"]) if checkpoint else (0, 0)
                stream.seek(offset)
                for _ in range(batch_size):
                    raw = stream.readline(ROW_LIMIT + 1)
                    if not raw:
                        break
                    try:
                        if len(raw) > ROW_LIMIT or stream.tell() > expanded:
                            raise ValueError("Record exceeds byte limit")
                        row = _record(raw, table, columns)
                        keys = tuple(sorted(row))
                        statement = insert_statements.get(keys)
                        if statement is None:
                            names = ",".join(keys)
                            placeholders = ",".join("?" for _ in keys)
                            statement = f"INSERT INTO {table} ({names}) VALUES ({placeholders})"
                            insert_statements[keys] = statement
                        db.execute(statement, tuple(row[key] for key in keys))
                    except (ValueError, sqlite3.Error, OverflowError) as error:
                        LOG.error("%s row %d rejected: %s", path.name, count + 1, error)
                        raise ValueError(f"{path.name}, row {count + 1}: {error}") from error
                    count += 1
                finished = stream.tell() == expanded
                if (count > asset["rows"] or (finished and (count != asset["rows"] or stream.read(1)))
                        or not raw and not finished):
                    raise ValueError(f"Asset row or byte count mismatch: {path.name}")
                db.execute("INSERT OR REPLACE INTO pack_checkpoints VALUES (?,?,?,?)",
                           (path.name, count, stream.tell(), int(finished)))
            if finished:
                return


def verify_database(db, *, full=False):
    check = "integrity_check" if full else "quick_check"
    if db.execute(f"PRAGMA {check}").fetchone()[0] != "ok":
        raise ValueError("SQLite integrity check failed")
    violation = db.execute("PRAGMA foreign_key_check").fetchone()
    if violation is not None:
        raise ValueError(f"Missing foreign key in {violation[0]}")
    for table in ("lexeme_fts", "content_fts"):
        db.execute(f"INSERT INTO {table}({table},rank) VALUES ('integrity-check',1)")


def prepare_pack(pack: Pack, state_dir: Path, *, batch_size=8000):
    if type(batch_size) is not int or not 1 <= batch_size <= 100_000:
        raise ValueError("Invalid batch size")
    stage = state_dir / pack.digest / "staging.sqlite3"
    expanded = sum(asset.get("expanded_bytes", asset["bytes"]) for asset in pack.manifest["files"])
    needed = max(32_000_000, expanded * 4)
    state_dir.mkdir(parents=True, exist_ok=True)
    if not stage.exists() and shutil.disk_usage(state_dir).free < needed:
        raise ValueError(f"Insufficient staging space: need {needed} bytes free")
    migrate(stage, "content")
    install_catalog(stage)
    assets = {asset["name"].split(".", 1)[0]: asset for asset in pack.manifest["files"]}
    with connect(stage) as db:
        db.execute("PRAGMA cache_size=-65536")
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            known = {row[0] for row in db.execute("SELECT id FROM languages")}
            if not set(pack.manifest["languages"]) <= known:
                raise ValueError("Unregistered language in manifest")
            _register_sources(db, pack.manifest["sources"])
        for table in DATA_TABLES:
            if table in assets:
                asset = assets[table]
                try:
                    _copy_asset(db, table, _private_file(pack.root, asset["name"]), asset, batch_size)
                except (gzip.BadGzipFile, EOFError, zlib.error) as error:
                    raise ValueError(f"Invalid gzip asset: {asset['name']}") from error
        load_pack(pack.root, expected_sha256=pack.digest)
        with db:
            for table in ("lexemes", "sentences", "reading_texts", "grammar_rules"):
                found = {row[0] for row in db.execute(f"SELECT DISTINCT language_id FROM {table}")}
                if not found <= set(pack.manifest["languages"]):
                    raise ValueError(f"Undeclared content language in {table}")
            if db.execute(
                """SELECT 1 FROM frequency_data f LEFT JOIN word_forms w ON w.id=f.form_id
                   WHERE f.scope='form' AND (w.id IS NULL OR f.lexeme_id <> w.lexeme_id)
                      OR f.scope='lexeme' AND w.id IS NOT NULL LIMIT 1"""
            ).fetchone():
                raise ValueError("Frequency scope differs from its word form")
            if db.execute(
                """SELECT 1 FROM external_lexeme_ids e JOIN lexemes l ON l.id=e.lexeme_id
                   JOIN source_revisions r ON r.id=l.source_revision_id WHERE e.source_id<>r.source_id LIMIT 1"""
            ).fetchone():
                raise ValueError("External lexeme ID belongs to a different source")
            verify_database(db)
    return stage


def _wipe_sources(db, source_ids):
    if not source_ids:
        return
    placeholders = ",".join("?" for _ in source_ids)
    revisions = f"SELECT id FROM source_revisions WHERE source_id IN ({placeholders})"
    for table in reversed(DATA_TABLES):
        field, parent = OWNERS.get(table, ("source_revision_id", None))
        if parent:
            selected = f"SELECT id FROM {parent} WHERE source_revision_id IN ({revisions})"
        elif field == "source_id":
            selected = placeholders
        else:
            selected = revisions
        db.execute(f"DELETE FROM {table} WHERE {field} IN ({selected})", source_ids)
    db.execute(f"DELETE FROM source_revisions WHERE source_id IN ({placeholders})", source_ids)
    db.execute(f"DELETE FROM sources WHERE id IN ({placeholders})", source_ids)


def _forget_pack(db, pack_id):
    sources = [row[0] for row in db.execute("SELECT source_id FROM pack_sources WHERE pack_id=?", (pack_id,))]
    db.execute("DELETE FROM language_pack_members WHERE pack_id=?", (pack_id,))
    db.execute("DELETE FROM language_packs WHERE id=?", (pack_id,))
    _wipe_sources(db, sources)


def _adopt_cedict(db, existing):
    if existing != {"cc-cedict"}:
        raise ValueError("Pack overlaps an existing unmanaged data source")
    if db.execute(
        """SELECT 1 FROM source_revisions WHERE source_id='cc-cedict'
           AND id NOT IN (SELECT id FROM incoming.source_revisions) LIMIT 1"""
    ).fetchone():
        raise ValueError("Cannot adopt a CC-CEDICT sample from a different snapshot")
    for table in ("lexemes", "word_forms", "senses", "pronunciations"):
        if db.execute(
            f"""SELECT 1 FROM {table} t JOIN source_revisions r ON r.id=t.source_revision_id
                WHERE r.source_id='cc-cedict' AND t.id NOT IN (SELECT id FROM incoming.{table}) LIMIT 1"""
        ).fetchone():
            raise ValueError(f"Incoming CC-CEDICT would lose existing {table}")
    _wipe_sources(db, ["cc-cedict"])


def install_pack(paths, pack: Pack, state_dir: Path):
    from lingua_atlas.database import initialize

    manifest = pack.manifest
    package_id = manifest["id"]
    if paths.content.is_file() and paths.user.is_file():
        with connect(paths.content, readonly=True) as existing:
            if (existing.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_IDS["content"]
                    and existing.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSIONS["content"]
                    and existing.execute("SELECT 1 FROM language_packs WHERE id=? AND sha256=?",
                                         (package_id, pack.digest)).fetchone()):
                return "unchanged"
    stage = prepare_pack(pack, state_dir)
    if stage.resolve() == paths.content.resolve():
        raise ValueError("Invalid staging database")
    initialize(paths)
    source_ids = {source["id"] for source in manifest["sources"]}
    stage_bytes = stage.stat().st_size
    if shutil.disk_usage(paths.content.parent).free < max(32_000_000, stage_bytes):
        raise ValueError("Insufficient destination disk space")
    tables = {asset["name"].split(".", 1)[0] for asset in manifest["files"]}
    with connect(paths.content) as db:
        db.execute("PRAGMA cache_size=-65536")
        db.execute("ATTACH DATABASE ? AS incoming", (stage.resolve().as_uri() + "?mode=ro",))
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT version,sha256 FROM language_packs WHERE id=?", (package_id,)).fetchone()
            if current and current["sha256"] == pack.digest:
                return "unchanged"
            if current and int(current["version"]) >= manifest["version"]:
                raise ValueError("Version must increase for an upgrade")
            for source in source_ids:
                owner = db.execute("SELECT pack_id FROM pack_sources WHERE source_id=?", (source,)).fetchone()
                if owner and owner["pack_id"] != package_id:
                    raise ValueError(f"Source already owned by a different pack: {source}")
            if current:
                _forget_pack(db, package_id)
            unmanaged = {row[0] for row in db.execute("SELECT id FROM sources")} & source_ids
            if unmanaged:
                _adopt_cedict(db, unmanaged)
            _register_sources(db, manifest["sources"])
            for table in DATA_TABLES:
                if table not in tables:
                    continue
                columns = ",".join(row["name"] for row in db.execute(f"PRAGMA main.table_info({table})"))
                db.execute(f"INSERT INTO main.{table} ({columns}) SELECT {columns} FROM incoming.{table}")
            db.execute("INSERT INTO language_packs VALUES (?,?,?,?,?)",
                       (package_id, str(manifest["version"]), manifest["content_schema"],
                        pack.digest, manifest["sources"][0]["license"]))
            db.executemany("INSERT INTO language_pack_members VALUES (?,?)",
                           [(package_id, language) for language in manifest["languages"]])
            db.executemany("INSERT INTO pack_sources VALUES (?,?)", [(package_id, source) for source in sorted(source_ids)])
            db.execute("INSERT INTO pack_manifests VALUES (?,?,?)",
                       (package_id, json.dumps(manifest, ensure_ascii=False), pack.size))
            verify_database(db)
    return "upgraded" if current else "installed"


def uninstall_pack(paths, package_id):
    with connect(paths.content) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM language_packs WHERE id=?", (package_id,)).fetchone():
            return False
        _forget_pack(db, package_id)
        verify_database(db)
        return True
