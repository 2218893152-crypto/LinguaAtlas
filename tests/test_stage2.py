import hashlib
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lingua_atlas.catalog import search_key
from lingua_atlas.database import SCHEMA_VERSIONS, DatabasePaths, connect, initialize
from lingua_atlas.lexicon import parallel_sentences, search, senses, translations
from lingua_atlas.packs import install_pack, load_pack, prepare_pack, uninstall_pack, verify_database
from lingua_atlas.personal import import_glossary
from lingua_atlas.quality import quality_report
from scripts.build_data_packs import PackWriter
from scripts.fetch_data import fetch


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.paths = DatabasePaths.in_directory(self.root / "data")
        self.state = self.root / "state"

    def pack(self, version=1, *, broken=False):
        root = self.root / f"fixture-{version}"
        root.mkdir()
        with PackWriter(root) as writer:
            # The bank/banque rows and sense edge are from the pinned CC0 fixture.
            # CJK, Arabic, shared concept and sentence rows below exercise schema behavior.
            revision = writer.add_source(
                {"version": str(version), "url": "https://www.wikidata.org/wiki/Lexeme:L3354",
                 "sha256": hashlib.sha256(str(version).encode()).hexdigest()},
                "test-fixture", "Test fixture", "https://www.wikidata.org/", "CC0-1.0",
                "Test fixture. Bank/banque excerpts from Wikidata. Other rows exercise indexing.",
            )
            fixture = Path(__file__).with_name("fixtures") / "bank-wikidata.json"
            writer.add("concepts", id="fixture:finance", label="financial institution", source_revision_id=revision)
            for entry in json.loads(fixture.read_text(encoding="utf-8")):
                identity = f"fixture:{entry['lexeme']}"
                writer.add("lexemes", id=identity, language_id=entry["language"], lemma=entry["lemma"],
                           pos="n", source_revision_id=revision)
                for ordinal, sense in enumerate(entry["senses"], 1):
                    writer.add("senses", id=f"fixture:{sense['id']}", lexeme_id=identity,
                               gloss_language_id=entry["language"], gloss=sense["gloss"], ordinal=ordinal,
                               concept_id="fixture:finance" if sense["id"] == "L3354-S1" else None,
                               source_revision_id=revision)
                    if "L15448-S1" in sense["translations"]:
                        writer.add("translations", id="fixture:direct", from_sense_id=f"fixture:{sense['id']}",
                                   to_sense_id="fixture:L15448-S1", source_revision_id=revision)
            if version == 1:
                writer.add("lexemes", id="fixture:CJK", language_id="cmn", lemma="中央银行", source_revision_id=revision)
                writer.add("word_forms", id="fixture:CJK-form", lexeme_id="fixture:CJK", form="中央銀行",
                           script_code="Hant", source_revision_id=revision)
            writer.add("lexemes", id="fixture:RTL", language_id="arb", lemma="مَصْرِف", source_revision_id=revision)
            for external in ("مُطهِّر", "مُطهِّر"):
                writer.add("external_lexeme_ids", source_id="test-fixture", external_id=external,
                           lexeme_id="fixture:RTL")
            writer.add("senses", id="fixture:RTL-sense", lexeme_id="fixture:missing" if broken else "fixture:RTL",
                       gloss_language_id="en", gloss="financial institution", concept_id="fixture:finance",
                       ordinal=1, source_revision_id=revision)
            for i, (language, text) in enumerate((("cmn", "你好"), ("fr", "Bonjour"), ("ja", "こんにちは")), 1):
                writer.add("sentences", id=f"fixture:{i}", language_id=language, text=text,
                           contributor_attribution="test fixture", source_revision_id=revision)
            for first, second in ((1, 2), (2, 3)):
                writer.add("sentence_links", id=f"fixture:edge-{first}", from_sentence_id=f"fixture:{first}",
                           to_sentence_id=f"fixture:{second}", source_revision_id=revision)
            writer.finish("fixture", version, {"arb", "cmn", "en", "fr", "ja"})
        return root

    def test_search_coverage_and_explicit_relationship_types(self):
        pack = load_pack(self.pack())
        self.assertEqual(install_pack(self.paths, pack, self.state), "installed")
        self.assertEqual(install_pack(self.paths, pack, self.state), "unchanged")
        with connect(self.paths.content, readonly=True) as db:
            for query in ("銀", "銀行", "央銀行"):
                self.assertEqual(search(db, "cmn", query)[0][0]["id"], "fixture:CJK")
            self.assertEqual(search(db, "cmn", "中央銀行", mode="exact")[0][0]["id"], "fixture:CJK")
            self.assertEqual(search(db, "arb", "مَصْرِف")[0][0]["id"], "fixture:RTL")
            self.assertEqual(search(db, "en", "river", mode="gloss")[0][0]["lemma"], "bank")
            self.assertFalse(search(db, "ko", "银行")[0])
            self.assertFalse(search(db, "en", '" AND *')[0])
            rows = senses(db, "fixture:L3354")
            self.assertEqual(len(rows), 3)
            self.assertIn("river", rows[1]["gloss"])
            self.assertEqual(translations(db, rows[0]["id"], "fr")[0]["kind"], "direct")
            self.assertEqual(translations(db, rows[0]["id"], "arb")[0]["kind"], "indirect")
            self.assertFalse(translations(db, rows[1]["id"], "fr"))
            self.assertEqual(parallel_sentences(db, "fixture:1", "fr")[0]["kind"], "direct")
            self.assertEqual(parallel_sentences(db, "fixture:1", "ja")[0]["kind"], "indirect")
            self.assertEqual(parallel_sentences(db, "fixture:1", "ja")[0]["via"], "fixture:2")
            self.assertEqual(len(quality_report(db)["languages"]), 38)
            self.assertEqual(db.execute("SELECT count(*) FROM external_lexeme_ids").fetchone()[0], 2)
        with connect(self.paths.content) as db, db:
            verify_database(db, full=True)

    def test_keyset_pages_have_no_duplicates(self):
        pack = load_pack(self.pack())
        install_pack(self.paths, pack, self.state)
        with connect(self.paths.content, readonly=True) as db:
            first, cursor = search(db, "en", limit=1)
            self.assertIsNone(cursor)
            self.assertEqual(len(first), 1)
        with connect(self.paths.content) as db, db:
            revision = db.execute("SELECT id FROM source_revisions").fetchone()[0]
            db.executemany(
                """INSERT INTO lexemes (id,language_id,lemma,lemma_key,source_revision_id)
                   VALUES (?,'en',?,?,?)""",
                [(f"page:{i}", item, search_key(item), revision) for i, item in enumerate(("bank", "bank", "bat"))],
            )
        with connect(self.paths.content, readonly=True) as db:
            found = []
            cursor = None
            while True:
                rows, cursor = search(db, "en", after=cursor, limit=1)
                found.extend(row["id"] for row in rows)
                if cursor is None:
                    break
            self.assertEqual(len(found), 4)
            self.assertEqual(len(found), len(set(found)))

    def test_upgrade_and_uninstall_preserve_user_state_and_remove_indices(self):
        first = load_pack(self.pack())
        second = load_pack(self.pack(2))
        install_pack(self.paths, first, self.state)
        with connect(self.paths.user) as user, user:
            user.execute("INSERT INTO study_records VALUES ('saved','lexeme','fixture:L3354','2026-12-10','{}')")
            user.execute("INSERT INTO review_schedule VALUES ('saved','2026-12-20','example','{}')")
            user.execute("INSERT INTO user_settings VALUES ('x','true')")
        before = self.paths.user.read_bytes()
        self.assertEqual(install_pack(self.paths, second, self.state), "upgraded")
        with connect(self.paths.content, readonly=True) as db:
            self.assertFalse(search(db, "cmn", "銀行")[0])
            self.assertEqual(search(db, "en", "bank")[0][0]["id"], "fixture:L3354")
        with self.assertRaisesRegex(ValueError, "Version must increase"):
            install_pack(self.paths, first, self.state)
        self.assertTrue(uninstall_pack(self.paths, "fixture"))
        self.assertFalse(uninstall_pack(self.paths, "fixture"))
        self.assertEqual(before, self.paths.user.read_bytes())
        with connect(self.paths.content, readonly=True) as db:
            self.assertFalse(search(db, "en", "bank")[0])
            self.assertEqual(db.execute("SELECT count(*) FROM source_revisions").fetchone()[0], 0)

    def test_missing_foreign_key_rejects_upgrade_and_preserves_checkpoint(self):
        first = load_pack(self.pack())
        install_pack(self.paths, first, self.state)
        broken = load_pack(self.pack(2, broken=True))
        with self.assertRaisesRegex(ValueError, "FOREIGN KEY"):
            prepare_pack(broken, self.state, batch_size=1)
        with connect(self.state / broken.digest / "staging.sqlite3", readonly=True) as staged:
            checkpoint = staged.execute("SELECT * FROM pack_checkpoints WHERE asset='senses.jsonl'").fetchone()
            self.assertEqual(checkpoint["rows_committed"], 4)
            self.assertFalse(checkpoint["finished"])
        with self.assertRaisesRegex(ValueError, "senses.jsonl, row 5"):
            install_pack(self.paths, broken, self.state)
        with connect(self.paths.content, readonly=True) as db:
            self.assertEqual(db.execute("SELECT version FROM language_packs").fetchone()[0], "1")
            self.assertTrue(search(db, "cmn", "銀行")[0])

    def test_interruption_resumes_from_committed_offset(self):
        pack = load_pack(self.pack())
        from lingua_atlas import packs
        actual_record = packs._record
        fails = []
        def interrupt(raw, table, fields):
            if table == "lexemes" and b"fixture:CJK" in raw and not fails:
                fails.append(True)
                raise OSError("test interruption")
            return actual_record(raw, table, fields)
        with patch.object(packs, "_record", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "interruption"):
                prepare_pack(pack, self.state, batch_size=1)
        stage = prepare_pack(pack, self.state, batch_size=1)
        with connect(stage, readonly=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM lexemes").fetchone()[0], 4)
            self.assertTrue(db.execute("SELECT min(finished) FROM pack_checkpoints").fetchone()[0])

    def test_digest_traversal_symlink_and_license_are_rejected(self):
        original = self.pack()
        with self.assertRaisesRegex(ValueError, "trusted pin"):
            load_pack(original, expected_sha256="0"*64)
        illegal = self.root / "illegal"
        shutil.copytree(original, illegal)
        path = illegal / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        modified = dict(manifest, files=[dict(manifest["files"][0], name="../escape.jsonl")])
        path.write_text(json.dumps(modified), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "asset path"):
            load_pack(illegal)
        modified = dict(manifest, sources=[dict(manifest["sources"][0], license="CC-BY-NC-4.0")])
        path.write_text(json.dumps(modified), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unapproved source"):
            load_pack(illegal)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        forms = illegal / "word_forms.jsonl"
        forms.write_bytes(forms.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Asset size"):
            load_pack(illegal)
        forms.unlink()
        try:
            forms.symlink_to(original / forms.name)
        except (OSError, NotImplementedError):
            # Some Windows test users cannot create symlinks. Missing files still fail closed.
            with self.assertRaises(ValueError):
                load_pack(illegal)
        else:
            with self.assertRaisesRegex(ValueError, "unsafe pack file"):
                load_pack(illegal)

    def test_migrate_prior_user_settings_and_preserve_personal_variants(self):
        with patch.dict("lingua_atlas.database.SCHEMA_VERSIONS", {"content": 1, "user": 1}):
            initialize(self.paths)
        with connect(self.paths.user) as user, user:
            user.execute("INSERT INTO user_settings VALUES ('view','true')")
        path = self.root / "user.csv"
        path.write_text("language,lemma,gloss_language,gloss\nen,BANK,fr,banque\nen,BANK,fr,berge\n", encoding="utf-8")
        self.assertEqual(import_glossary(self.paths, path), 2)
        self.assertEqual(import_glossary(self.paths, path), 0)
        path = self.root / "user.tsv"
        path.write_text("language\tlemma\tgloss_language\tgloss\nfr\tbanque\ten\tbank\n", encoding="utf-8")
        self.assertEqual(import_glossary(self.paths, path), 1)
        path = self.root / "user.json"
        path.write_text('[{"language":"arb","lemma":"مصرف","gloss_language":"en","gloss":"bank"}]', encoding="utf-8")
        self.assertEqual(import_glossary(self.paths, path), 1)
        with connect(self.paths.user, readonly=True) as user:
            self.assertEqual(user.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSIONS["user"])
            self.assertEqual(user.execute("SELECT value_json FROM user_settings").fetchone()[0], "true")
            self.assertEqual(user.execute("SELECT count(*) FROM personal_senses").fetchone()[0], 4)
        with connect(self.paths.content, readonly=True) as content:
            self.assertEqual(content.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSIONS["content"])
            self.assertFalse(content.execute("SELECT 1 FROM lexemes").fetchone())
            with self.assertRaises(sqlite3.OperationalError):
                content.execute("SELECT * FROM personal_senses")

    def test_resume_download_and_verified_cache(self):
        cache = self.root / "cache"
        cache.mkdir()
        blob = b"real data bytes for transport fixture"
        artifact = {"file": "fixture.tsv", "url": "https://example.org/fixture.tsv",
                    "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)}
        (cache / "fixture.tsv.part").write_bytes(blob[:5])
        class RangeResponse(io.BytesIO):
            status = 206
            url = artifact["url"]
            headers = {"Content-Range": f"bytes 5-{len(blob)-1}/{len(blob)}"}
        with patch("scripts.fetch_data.urlopen", return_value=RangeResponse(blob[5:])) as network:
            path, result = fetch(artifact, cache)
            self.assertEqual(network.call_args.args[0].get_header("Range"), "bytes=5-")
        self.assertEqual(path.read_bytes(), blob)
        self.assertEqual(result, "resumed")
        with patch("scripts.fetch_data.urlopen", side_effect=AssertionError("network called")):
            self.assertEqual(fetch(artifact, cache), (path, "cached"))
