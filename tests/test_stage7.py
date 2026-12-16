"""Stage 7 compressed offline packages and field coverage."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from lingua_atlas.database import DatabasePaths, connect
from lingua_atlas.packs import install_pack, load_pack, prepare_pack, uninstall_pack
from lingua_atlas.quality import quality_report
from scripts.build_data_packs import PackWriter


class CompressedPackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = DatabasePaths.in_directory(self.root / "data")

    def make_pack(self, version, lemma):
        folder = self.root / str(version)
        folder.mkdir()
        with PackWriter(folder, compressed=True) as writer:
            rev = writer.add_source(
                {"version": str(version), "sha256": hashlib.sha256(lemma.encode()).hexdigest(),
                 "url": "https://example.org/fixture"},
                "test-compression", "Compression fixture", "https://example.org/", "CC0-1.0",
                "Synthetic packaging test fixture.",
            )
            writer.add("lexemes", id="fixture:1", language_id="fr", lemma=lemma, pos="n", source_revision_id=rev)
            writer.add("senses", id="fixture:s", lexeme_id="fixture:1", gloss="测试",
                       gloss_language_id="cmn", ordinal=1, source_revision_id=rev)
            writer.finish("compressed-fixture", version, {"fr", "cmn"})
        return folder

    def test_compressed_install_upgrade_and_remove_preserve_profile(self):
        pack = load_pack(self.make_pack(1, "test"))
        stage = self.root / "staging"
        self.assertEqual(install_pack(self.paths, pack, stage), "installed")
        self.assertEqual(install_pack(self.paths, pack, stage), "unchanged")
        before = self.paths.user.read_bytes()
        update = load_pack(self.make_pack(2, "mise à jour"))
        self.assertEqual(install_pack(self.paths, update, stage), "upgraded")
        with connect(self.paths.content, readonly=True) as db:
            self.assertEqual(db.execute("SELECT lemma FROM lexemes").fetchone()[0], "mise à jour")
            french = next(row for row in quality_report(db)["languages"] if row["id"] == "fr")
            self.assertEqual((french["effective_lexemes"], french["coverage"]["chinese_gloss"]), (1, 1.0))
        self.assertTrue(uninstall_pack(self.paths, "compressed-fixture"))
        self.assertEqual(self.paths.user.read_bytes(), before)

    def test_rejects_false_expanded_size(self):
        folder = self.make_pack(1, "test")
        path = folder / "manifest.json"
        manifest = json.loads(path.read_bytes())
        manifest["files"][0]["expanded_bytes"] -= 1
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ValueError):
            prepare_pack(load_pack(folder), self.root / "staging")

    def test_rejects_truncated_gzip_even_if_encoded_hash_matches(self):
        folder = self.make_pack(1, "test")
        path = folder / "manifest.json"
        manifest = json.loads(path.read_bytes())
        asset = manifest["files"][0]
        payload = folder / asset["name"]
        truncated = payload.read_bytes()[:-6]
        payload.write_bytes(truncated)
        asset["bytes"], asset["sha256"] = len(truncated), hashlib.sha256(truncated).hexdigest()
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid gzip asset"):
            prepare_pack(load_pack(folder), self.root / "staging")
