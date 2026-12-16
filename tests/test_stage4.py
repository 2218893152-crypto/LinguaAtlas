"""Fast regressions for knowledge schemas and query semantics."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from lingua_atlas import knowledge as data
from lingua_atlas.catalog import search_key
from lingua_atlas.database import DatabasePaths, connect, initialize
from scripts.import_knowledge import pud_sentences, verified_files


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = DatabasePaths.in_directory(Path(tmp.name))
        initialize(self.paths)

    def test_parallel_pagination_coverage_and_evidence(self):
        with connect(self.paths.content) as db, db:
            db.execute("INSERT INTO licenses VALUES ('test','test','https://example.com/','fixture')")
            db.execute("INSERT INTO sources VALUES ('test','test corpus','https://example.com/')")
            db.execute("INSERT INTO source_revisions VALUES ('test','test','test','1','https://example.com/',?,'fixture')",
                       ("0" * 64,))
            db.executemany("""INSERT INTO sentences (id,language_id,text,source_revision_id,external_id,text_key)
                             VALUES (?,? ,?,'test',?,?)""", (
                (key, lang, text, key, search_key(text))
                for key, lang, text in (("01", "ja", "囲碁",), ("02", "en", "Go",), ("03", "cmn", "围棋",),
                                        ("04", "cmn", "圍棋",), ("05", "ja", "囲碁の試験",))
            ))
            db.executemany("INSERT INTO sentence_links VALUES (?,?,?,'test')",
                           (("01-02", "01", "02"), ("02-03", "02", "03"), ("01-03", "01", "03"),
                            ("02-04", "02", "04")))
        example, tokens, links = data.sentence_detail(self.paths.content, "01", ("en", "cmn"))
        self.assertEqual(example["source_name"], "test corpus")
        self.assertEqual(tokens, [])
        self.assertEqual([(row["id"], row["depth"], row["via"]) for row in links],
                         [("03", 1, None), ("04", 2, "02"), ("02", 1, None)])
        self.assertEqual(links[1]["first_revision"], "test")
        self.assertEqual(links[1]["second_revision"], "test")
        self.assertEqual([r["id"] for r in data.parallel_page(
            self.paths.content, "ja", "囲碁", ("en", "cmn"), require_all=True)], ["01"])
        self.assertEqual([r["id"] for r in data.parallel_page(
            self.paths.content, "ja", "囲碁", ("en", "cmn"), after="01")], ["05"])
        self.assertFalse(data.parallel_page(self.paths.content, "ja", "囲碁", (), annotated=True))

    def test_knowledge_schema_keeps_evidence_types_distinct(self):
        with connect(self.paths.content) as db, db:
            db.execute("INSERT INTO licenses VALUES ('test','test','https://example.com/','fixture')")
            db.execute("INSERT INTO sources VALUES ('test','test','https://example.com/')")
            db.execute("INSERT INTO source_revisions VALUES ('test','test','test','1','https://example.com/',?,'fixture')",
                       ("0" * 64,))
            db.executemany("INSERT INTO etymology_nodes VALUES (?,NULL,?,?,?,?,'test')",
                           ((item, item, item, "fixture", "fixture") for item in ("a", "b")))
            for kind, certainty in (("mnemonic", "attested"), ("disputed", "attested"),
                                    ("cognate", "comparison"), ("cognate", "uncertain")):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO etymology_edges VALUES ('a','b',?,?,'test','fixture')",
                               (kind, certainty))
            db.execute("INSERT INTO etymology_edges VALUES ('a','b','spelling','comparison','test','fixture')")
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
        self.assertEqual(data.root_graph(self.paths.content, "b")[1][0]["peer_id"], "a")
        with connect(self.paths.user, readonly=True) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='etymology_nodes'").fetchone())

    def test_corpus_parser_rejects_cycles_and_cache_rejects_digest_mismatch(self):
        path = self.paths.content.parent / "test.conllu"
        prefix = "# sent_id = w01001\n# text = 語\n"
        path.write_text(prefix + "1\t語\t語\tNOUN\t_\t_\t0\troot\t_\t_\n\n", encoding="utf-8")
        self.assertEqual(next(pud_sentences(path))[3][0][3], "NOUN")
        path.write_text(prefix + "1\t語\t語\tNOUN\t_\t_\t0\troot\t_\t_\n"
                        "2\t語\t語\tNOUN\t_\t_\t3\tobj\t_\t_\n"
                        "3\t語\t語\tNOUN\t_\t_\t2\tobj\t_\t_\n\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cycle"):
            list(pud_sentences(path))
        pins = {path.name: {"file": path.name, "bytes": path.stat().st_size, "sha256": "0" * 64}}
        with self.assertRaisesRegex(ValueError, "changed upstream"):
            verified_files(path.parent, pins)


if __name__ == "__main__":
    unittest.main()
