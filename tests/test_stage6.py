"""Boundary, persistence and safety checks for study sessions."""

import csv
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from lingua_atlas import learning as study, learning_storage as storage
from lingua_atlas.database import DatabasePaths, connect, initialize, migrate
from lingua_atlas.learning_content import curriculum, generate

START = datetime(2024, 2, 28, 23, 59, 45, tzinfo=timezone.utc)
TARGET = study.Target("sense", "fixture:financial-bank", "en", "bank", "L2", "finance")


class LearningTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = DatabasePaths.in_directory(self.root)
        initialize(self.paths)

    def test_sm2_reference_intervals_and_time_zone_boundaries(self):
        state, first = study.review_after(study.Review(), 5, START)
        self.assertEqual(state, study.Review(1, 1, 2.6))
        self.assertEqual(first, datetime(2024, 2, 29, 23, 59, 45, tzinfo=timezone.utc))
        state, second = study.review_after(state, 4, first)
        self.assertEqual((state.interval, second), (6, first + timedelta(days=6)))
        state, third = study.review_after(state, 4, second)
        self.assertEqual((state.interval, third), (16, second + timedelta(days=16)))
        state, retry = study.review_after(state, 2, third)
        self.assertEqual((state.repetitions, state.interval, state.ease), (0, 1, 2.6))
        self.assertEqual(retry, third + timedelta(days=1))
        floor, _ = study.review_after(study.Review(0, 1, 1.37), 3, START)
        self.assertEqual(floor.ease, 1.3)
        local = datetime(2024, 3, 9, 10, tzinfo=ZoneInfo("America/New_York"))
        _, due = study.review_after(study.Review(), 5, local)
        self.assertEqual(due, datetime(2024, 3, 10, 15, tzinfo=timezone.utc))
        with self.assertRaisesRegex(ValueError, "时区"):
            study.review_after(study.Review(), 5, datetime(2024, 2, 28))
        with self.assertRaisesRegex(ValueError, "0 到 5"):
            study.review_after(study.Review(), True, START)

    def test_answer_normalization_and_unconfirmed_translation(self):
        translation = study.Question("translation", TARGET, "法语例子",
                                     ("L’été est arrivé.", "L'été est venu."), "fixture", reference_language="fr")
        self.assertEqual(study.evaluate(translation, "  Ｌ’ÉTÉ EST ARRIVÉ!"), "correct")
        self.assertEqual(study.evaluate(translation, "l'ete est arrivé"), "reference")
        self.assertEqual(study.evaluate(translation, "  "), "empty")
        self.assertEqual(study.normalize_answer("IĞDIR", "tr"), "ığdır")
        chinese = replace(translation, answers=("轮到谁了？", "輪到誰了？"), reference_language="cmn")
        self.assertEqual(study.evaluate(chinese, "輪到 誰了"), "correct")
        session = study.save_session(self.paths, "translation", [translation])
        with connect(self.paths.user) as db:
            self.assertEqual(study.stored_session(db)[2], 0)
        unconfirmed = study.grade_session(self.paths, session, 0, "l'été commence", moment=START)
        self.assertEqual(unconfirmed, {"outcome": "reference"})
        with connect(self.paths.user) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM test_history").fetchone()[0], 0)
        result = study.grade_session(self.paths, session, 0, "l'été commence", moment=START, rating=4, elapsed=2500)
        self.assertEqual(result["outcome"], "correct")
        with self.assertRaisesRegex(ValueError, "换题"):
            study.grade_session(self.paths, session, 0, "l'été commence", moment=START, rating=2)
        info = study.stats(self.paths, "en", moment=START)
        self.assertEqual((info["attempts"], info["correct"], info["automatic_correct"], info["ms"]), (1, 1, 0, 2500))

    def test_separate_senses_and_languages_wrong_book_and_due_cutoff(self):
        wrong = study.Question("meaning", TARGET, "Choose", ("financial institution",), "fixture")
        river = replace(wrong, target=replace(TARGET, id="fixture:river-bank", topic="geography"), answers=("river slope",))
        french = replace(wrong, target=replace(TARGET, id="fixture:banque", language="fr", label="banque"))
        identifier = study.save_session(self.paths, "meaning", [wrong, river, french])
        for i, answer in enumerate(("shore", "river slope", "financial institution")):
            study.grade_session(self.paths, identifier, i, answer, moment=START, elapsed=1200)
        with connect(self.paths.user, readonly=True) as user:
            self.assertEqual(study.stored_session(user)[2], 3)
            self.assertEqual(study.due_count(user, START + timedelta(hours=23,minutes=59)), 0)
            self.assertEqual(study.due_count(user, START + timedelta(days=1)), 3)
            en_due = study.review_queue(user, moment=START + timedelta(days=1), language="en")
            self.assertEqual([q["content_id"] for q in en_due], ["fixture:financial-bank", "fixture:river-bank"])
            self.assertEqual((en_due[0]["correct"], en_due[0]["wrong"]), (0, 1))
            self.assertEqual(study.wrong_answers(user, "en")[0]["content_id"], TARGET.id)
            self.assertFalse(study.wrong_answers(user, "fr"))
        english, french = (study.stats(self.paths, lang, moment=START) for lang in ("en", "fr"))
        self.assertEqual((english["correct"], english["incorrect"], english["errors"]), (1, 1, 1))
        self.assertEqual(english["weak"], [("en", "finance", 1, 0)])
        self.assertEqual((french["correct"], french["incorrect"], french["errors"]), (1, 0, 0))
        self.assertEqual(study.retention(10, 10), .9)

    def test_failed_recall_goes_to_wrong_book_without_automatic_grade(self):
        card = study.Question("card", TARGET, "Bank", ("银行",), "fixture")
        identifier = study.save_session(self.paths, "review", [card])
        result = study.grade_session(self.paths, identifier, 0, "", rating=2, moment=START)
        self.assertEqual((result["outcome"], result["mastery"]), ("incorrect", 1))
        info = study.stats(self.paths, "en", moment=START)
        self.assertEqual((info["incorrect"], info["automatic_incorrect"], info["errors"]), (1, 0, 1))

    def test_backup_restore_validates_before_changing_live_database(self):
        session = study.save_session(self.paths, "review", [study.Question("card", TARGET, "Bank", ("银行",), "fixture")])
        study.grade_session(self.paths, session, 0, "", rating=4, moment=START)
        with connect(self.paths.user) as db, db:
            db.execute("INSERT INTO user_settings VALUES ('custom','42')")
            db.execute("INSERT INTO sense_annotations VALUES ('fixture:financial-bank','=formula','[]',1)")
        auto = storage.automatic_backup(self.paths, START)
        self.assertEqual(storage.automatic_backup(self.paths, START), auto)
        with connect(self.paths.user) as db, db:
            db.execute("UPDATE user_settings SET value_json='51' WHERE key='custom'")
        impostor = self.root / "impostor.sqlite3"
        with connect(impostor) as db, db:
            db.execute("CREATE TABLE wrong(v TEXT)")
        with self.assertRaisesRegex(ValueError, "不是"):
            storage.restore_user(self.paths, impostor)
        with connect(self.paths.user) as db:
            self.assertEqual(db.execute("SELECT value_json FROM user_settings").fetchone()[0], "51")
        keeper = storage.restore_user(self.paths, auto)
        self.assertTrue(keeper.is_file())
        with connect(self.paths.user) as db:
            self.assertEqual(db.execute("SELECT value_json FROM user_settings").fetchone()[0], "42")
            self.assertEqual(study.stored_session(db)[2], 1)
        with connect(keeper, readonly=True) as prior:
            self.assertEqual(prior.execute("SELECT value_json FROM user_settings").fetchone()[0], "51")

    def test_restore_old_profile_and_export_study_records(self):
        old = self.root / "v4.sqlite3"
        with patch.dict("lingua_atlas.database.SCHEMA_VERSIONS", {"user": 4}):
            migrate(old, "user")
        with connect(old) as db, db:
            db.execute("INSERT INTO sense_annotations VALUES ('old:sense','=1+1','[]',1)")
            db.execute("INSERT INTO user_settings VALUES ('old','true')")
        storage.restore_user(self.paths, old)
        group = storage.create_collection(self.paths, "自定义收藏夹")
        storage.add_favorite_member(self.paths, group, "old:sense")
        export = self.root / "收藏.csv"
        self.assertEqual(storage.export_csv(self.paths, export, "favorites", collection=group), 1)
        with export.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(next(csv.DictReader(stream))["gloss"], "'=1+1")
        storage.save_plan(self.paths, "ja", 15, 20, "语法")
        with connect(self.paths.user) as db:
            self.assertEqual(storage.plans(db)[0]["daily_items"], 15)
            self.assertEqual(storage.collections(db)[0]["members"], 1)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)

    def test_empty_curriculum_and_specific_insufficient_scope(self):
        self.assertIsInstance(curriculum(self.paths, "la", study.CLASSICAL[0]), list)
        self.assertEqual(curriculum(self.paths, "la", study.CLASSICAL[2]), [])
        results, reason = generate(self.paths, "listening", study.Scope(("fil",), count=5))
        self.assertFalse(results)
        self.assertIn("已核验声音", reason)
        results, reason = generate(self.paths, "translation", study.Scope(("ja",), minimum_zipf=4))
        self.assertFalse(results)
        self.assertIn("没有可核验", reason)


if __name__ == "__main__":
    unittest.main()
