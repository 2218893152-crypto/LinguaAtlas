import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from lingua_atlas.catalog import language_details, list_languages, sample_rows, search_key
from lingua_atlas.database import APPLICATION_IDS, SCHEMA_VERSIONS, DatabasePaths, connect, initialize, migrate
from scripts.import_cedict import MANIFEST, SAMPLE, import_sample


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="lingua atlas # ")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.paths = DatabasePaths.in_directory(self.directory)

    def test_concurrent_initialization_and_catalog(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(initialize, [self.paths, self.paths]))
        with connect(self.paths.content, readonly=True) as db:
            languages = list_languages(db)
            self.assertEqual(len(languages), 38)
            self.assertEqual(db.execute("SELECT count(*) FROM language_varieties").fetchone()[0], 55)
            self.assertEqual(sum(row["tier"] == "core" for row in languages), 13)
            self.assertEqual(sum(row["tier"] == "extended" for row in languages), 21)
            self.assertEqual(sum(row["tier"] == "classical" for row in languages), 4)
            _, punjabi = language_details(db, "pa")
            self.assertEqual({row["tag"]: row["direction"] for row in punjabi},
                             {"pa-Guru-IN": "ltr", "pnb-Arab-PK": "rtl"})
            _, egyptian = language_details(db, "arz")
            self.assertEqual(egyptian[0]["tag"], "arz-Arab-EG")
            _, mandarin = language_details(db, "cmn")
            self.assertEqual({row["tag"] for row in mandarin},
                             {"cmn-Hans-CN", "cmn-Hant-TW", "cmn-Latn-x-pinyin"})
            self.assertFalse(sample_rows(db, "cmn"))
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                db.execute("DELETE FROM languages")

    def test_sqlite_separation_version_foreign_keys_and_content_replacement(self):
        initialize(self.paths)
        for kind, path in (("content", self.paths.content), ("user", self.paths.user)):
            with self.subTest(kind=kind), connect(path) as db:
                self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], APPLICATION_IDS[kind])
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSIONS[kind])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with connect(self.paths.content) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("SELECT * FROM user_settings")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO language_varieties VALUES ('qa', 'absent', 'Latn', '', NULL, NULL)")
        with connect(self.paths.user) as db, db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("SELECT * FROM languages")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO review_schedule VALUES ('missing', '2026-12-10', 'fsrs', '{}')")
            db.execute("INSERT INTO user_settings VALUES ('catalog_language', '\"en\"')")
        self.paths.content.rename(self.directory / "content.previous.sqlite3")
        initialize(self.paths)
        with connect(self.paths.user, readonly=True) as db:
            self.assertEqual(db.execute("SELECT value_json FROM user_settings").fetchone()[0], '"en"')

    def test_unrecognized_or_newer_db_is_preserved(self):
        initialize(self.paths)
        with self.assertRaises(ValueError):
            migrate(self.paths.content, "user")
        with connect(self.paths.content) as db, db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(ValueError, "exceeds supported"):
            migrate(self.paths.content, "content")
        with connect(self.paths.content, readonly=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_migration_rolls_back_schema_and_version_together(self):
        initialize(self.paths)
        migration_folder = self.directory / "migrations"
        migration_folder.mkdir()
        current = SCHEMA_VERSIONS["content"]
        (migration_folder / f"content_{current + 1:03d}.sql").write_text(
            "CREATE TABLE rollback_probe (id TEXT PRIMARY KEY);\nINSERT INTO missing_table VALUES (1);\n",
            encoding="utf-8",
        )
        with patch("lingua_atlas.database.DATA", self.directory), patch.dict(
            "lingua_atlas.database.SCHEMA_VERSIONS", {"content": current + 1}
        ), self.assertRaises(sqlite3.OperationalError):
            migrate(self.paths.content, "content")
        with connect(self.paths.content, readonly=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], current)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name = 'rollback_probe'").fetchone())

    def test_real_sample_idempotence_fts_and_attribution(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        expected = {"lexemes": 256, "word_forms": 512, "senses": 426, "pronunciations": 256}
        self.assertEqual(import_sample(SAMPLE, self.directory, manifest), expected)
        self.assertEqual(import_sample(SAMPLE, self.directory, manifest), expected)
        with connect(self.paths.content, readonly=True) as db:
            row = db.execute(
                """SELECT l.lemma, r.sha256, r.license_id, e.external_id
                   FROM lexemes l JOIN source_revisions r ON r.id = l.source_revision_id
                   JOIN external_lexeme_ids e ON e.lexeme_id = l.id
                   ORDER BY l.lemma_key LIMIT 1"""
            ).fetchone()
            self.assertEqual(row["sha256"], manifest["upstream_sha256"])
            self.assertEqual(row["license_id"], "CC-BY-SA-4.0")
            self.assertTrue(row["external_id"].startswith("ts:"))
            fts_query = '"' + search_key(row["lemma"]).replace('"', '""') + '"'
            fts = db.execute("SELECT rowid FROM lexeme_fts WHERE lexeme_fts MATCH ?", (fts_query,)).fetchall()
            self.assertTrue(fts)
            self.assertEqual(len(sample_rows(db, "cmn", limit=2)), 2)
            self.assertFalse(sample_rows(db, "en"))
            self.assertEqual(db.execute("SELECT count(*) FROM translations").fetchone()[0], 0)
        self.assertEqual(search_key("E\u0301"), "é")

    def test_tampered_sample_rejected_before_database_creation(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        sample = self.directory / "tampered.txt"
        sample.write_bytes(SAMPLE.read_bytes() + b"\n")
        self.assertNotEqual(hashlib.sha256(sample.read_bytes()).hexdigest(), manifest["sample_sha256"])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            import_sample(sample, self.directory, manifest)
        self.assertFalse(self.paths.content.exists())


class DesktopTests(unittest.TestCase):
    def test_native_window_launches_and_filters(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            import_sample(SAMPLE, path, json.loads(MANIFEST.read_text(encoding="utf-8")))
            result = subprocess.run(
                [sys.executable, "-m", "lingua_atlas", "--data-dir", directory, "--smoke-test"],
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Desktop smoke test passed", (path / "lingua-atlas.log").read_text())
