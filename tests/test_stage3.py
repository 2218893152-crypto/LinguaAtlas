"""Workbench regressions using the Stage 2 bank fixture and isolated preferences."""

import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

import test_stage2
from lingua_atlas.compare_ui import TargetDialog
from lingua_atlas.database import DatabasePaths, connect
from lingua_atlas.packs import install_pack, load_pack
from lingua_atlas.personal import import_glossary
from lingua_atlas.ui_common import Queries, STYLE
from lingua_atlas.workbench_data import (
    Filters, Lookup, compare, dictionary_page, entry_details, families, history, run_lookup,
    save_annotation, set_correspondence,
)
from lingua_atlas.workbench_ui import Workbench


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.paths = DatabasePaths.in_directory(self.directory / "db")
        pack_dir = test_stage2.PipelineTests.pack(SimpleNamespace(root=self.directory))
        install_pack(self.paths, load_pack(pack_dir), self.directory / "state")

    def wait(self, predicate):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                self.app.processEvents()
                self.app.processEvents()
                return
            time.sleep(0.005)
        self.fail("Timed out waiting for the workbench")

    def window(self):
        widget = Workbench(self.paths)
        widget.show()
        self.app.processEvents()
        self.addCleanup(self.close, widget)
        return widget

    def close(self, widget):
        widget.queries.pool.waitForDone()
        self.app.processEvents()
        widget.close()
        self.app.processEvents()

    def press(self, parent, text):
        matching = [item for item in parent.findChildren(QPushButton)
                    if item.text() == text and item.isVisible() and item.isEnabled()]
        self.assertEqual(len(matching), 1, text)
        matching[0].click()

    def test_global_search_source_and_cjk_rtl(self):
        widget = self.window()
        widget.global_search.setText("ｂａｎｋ")
        self.press(widget, "搜索")
        self.wait(lambda: widget.inspector.active is not None and any(
            item.isVisible() and "CC0-1.0" in item.text() for item in widget.inspector.findChildren(QLabel)
        ))
        self.assertEqual(widget.dictionary.rows[0]["lemma"], "bank")
        self.assertEqual(widget.inspector.active["id"], "fixture:L3354-S1")
        text = {item.text() for item in widget.inspector.findChildren(QLabel) if item.isVisible()}
        self.assertIn("https://www.wikidata.org/wiki/Lexeme:L3354", text)
        self.assertIn("CC0-1.0 · 1", text)
        widget.global_search.setText("銀行")
        self.press(widget, "搜索")
        self.wait(lambda: widget.inspector.entry and widget.inspector.entry["lemma"] == "中央银行")
        widget.global_search.setText("مَصْرِف")
        self.press(widget, "搜索")
        def visible_rtl_headings():
            return [item for item in widget.inspector.findChildren(QLabel)
                    if item.text() == "مَصْرِف" and item.isVisible()]
        self.wait(lambda: widget.inspector.entry and widget.inspector.entry["language_id"] == "arb"
                  and visible_rtl_headings())
        headings = visible_rtl_headings()
        self.assertEqual(headings[0].layoutDirection(), Qt.LayoutDirection.RightToLeft)

    def test_all_languages_real_controls_order_mask_and_restart(self):
        widget = self.window()
        widget.open_compare("fixture:L3354-S1", "en")
        page = widget.compare_page
        self.wait(lambda: bool(page.data))
        page.presets.setCurrentIndex(7)
        self.press(page, "应用组合")
        self.wait(lambda: bool(page.data))
        self.assertEqual(len(page.state["targets"]), 37)
        self.assertTrue(page.data[1]["fr"][0]["kind"] == "direct")
        self.assertEqual(page.data[1]["arb"][0]["kind"], "indirect")
        for index, mode in enumerate(("horizontal", "vertical", "cards")):
            page.layouts.setCurrentIndex(index)
            rendered = page.display.itemAt(0).widget()
            self.assertEqual(page.state["layout"], mode)
            if mode == "horizontal":
                self.assertEqual(rendered.columnCount(), 38)
            elif mode == "vertical":
                self.assertIsInstance(rendered, QTableWidget)
                self.assertEqual(rendered.rowCount(), 38)
            else:
                self.assertEqual(len(rendered.findChildren(QLabel, "section")), 38)
        self.press(page, "遮盖目标答案")
        self.assertEqual(len(page.state["hidden"]), 37)
        self.assertFalse(any("banque" in item.text()
                             for item in page.display.itemAt(0).widget().findChildren(QPushButton)))
        self.press(page, "显示已遮盖")
        dialog = TargetDialog(page, widget.languages, "en", page.state["targets"], [])
        cmn, ja = dialog.tree.topLevelItem(0), dialog.tree.topLevelItem(1)
        self.assertEqual(cmn.data(0, Qt.ItemDataRole.UserRole), "cmn")
        ja.setCheckState(0, Qt.CheckState.Unchecked)
        dialog.tree.setCurrentItem(cmn)
        dialog.move(1)
        cmn.setCheckState(1, Qt.CheckState.Checked)
        targets, hidden = dialog.selection()
        self.assertEqual(len(targets), 36)
        self.assertNotIn("ja", targets)
        self.assertEqual(hidden, ["cmn"])
        ja.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(dialog.selection()[0][:2], ["ja", "cmn"])
        with patch.object(TargetDialog, "exec", return_value=1), patch.object(TargetDialog, "selection",
                                                                              return_value=(["ja", "cmn", "fr"], hidden)):
            self.press(page, "目标语言 · 37")
        self.wait(lambda: bool(page.data))
        self.assertEqual(page.state["targets"], ["ja", "cmn", "fr"])
        with patch("lingua_atlas.compare_ui.QInputDialog.getText", return_value=("回归组合", True)):
            self.press(page, "保存组合")
        self.assertEqual(widget.saved_combinations()["回归组合"]["hidden"], ["cmn"])
        self.close(widget)
        restarted = self.window()
        self.wait(lambda: bool(restarted.compare_page.data))
        self.assertEqual(restarted.active_page, "compare")
        self.assertEqual(restarted.compare_page.state["layout"], "cards")
        self.assertEqual(restarted.compare_page.state["targets"], ["ja", "cmn", "fr"])
        self.assertEqual(restarted.compare_page.state["hidden"], ["cmn"])
        restarted.open_compare("fixture:L3354-S2", "en")
        self.wait(lambda: bool(restarted.compare_page.data))
        self.assertEqual(restarted.compare_page.data[1]["fr"], [])
        index = restarted.compare_page.base.findData("ja")
        restarted.compare_page.base.setCurrentIndex(index)
        self.assertIsNone(restarted.compare_page.sense_id)
        self.assertEqual(restarted.compare_page.state["base"], "ja")

    def test_pagination_and_filters_with_private_isolation(self):
        with connect(self.paths.content) as db, db:
            revision = db.execute("SELECT id FROM source_revisions LIMIT 1").fetchone()[0]
            for number in range(80):
                word = f"term {number:03}"
                db.execute(
                    """INSERT INTO lexemes (id,language_id,lemma,lemma_key,pos,source_revision_id)
                       VALUES (?,'en',?,?,'n',?)""", (f"test:paging:{number}", word, word, revision),
                )
            db.execute("INSERT INTO frequency_data (id,lexeme_id,source_revision_id,metric,value) VALUES (?,?,?,'zipf',5.3)",
                       ("test:zipf", "fixture:L3354", revision))
            db.execute("INSERT INTO sense_topics VALUES (?,?,?,?)", ("fixture:L3354-S1", "finance", revision, "fixture"))
        with connect(self.paths.content, readonly=True) as db:
            observed = []
            after = None
            while True:
                rows, after = dictionary_page(db, Lookup("term", ("en", "fr")), limit=13, after=after)
                observed.extend(row["id"] for row in rows)
                if not after:
                    break
            self.assertEqual(len(observed), 80)
            self.assertEqual(observed, [f"test:paging:{index}" for index in range(80)])
            filtered, _ = dictionary_page(db, Lookup("", ("en",), filters=Filters(
                topic="commerce", pos="n", minimum_zipf=5, difficulty="common"
            )))
            self.assertEqual([row["id"] for row in filtered], ["fixture:L3354"])
            concept, _ = dictionary_page(db, Lookup("financial institution", ("en", "arb"), mode="concept"))
            self.assertEqual({row["id"] for row in concept}, {"fixture:L3354", "fixture:RTL"})
            by_id, _ = dictionary_page(db, Lookup("fixture:finance", ("en", "arb"), mode="concept"))
            self.assertEqual({row["id"] for row in by_id}, {"fixture:L3354", "fixture:RTL"})
        family_rows = families()
        self.assertEqual(len(family_rows), 38)
        self.assertEqual(family_rows["fr"]["family"], family_rows["en"]["family"])
        csv = self.directory / "notes.csv"
        csv.write_text("language,lemma,gloss_language,gloss\nfr,note,en,private note\n")
        self.assertEqual(import_glossary(self.paths, csv), 1)
        owner, _ = run_lookup(self.paths, Lookup("note", ("fr",), private=True))
        public, _ = run_lookup(self.paths, Lookup("note", ("fr",)))
        self.assertEqual(len(owner), 1)
        self.assertFalse(public)

    def test_annotations_and_correspondence_preserve_official_data(self):
        original = hashlib.sha256(self.paths.content.read_bytes()).hexdigest()
        widget = self.window()
        widget.open_saved_sense({"lexeme_id": "fixture:L3354", "id": "fixture:L3354-S2"})
        self.wait(lambda: widget.inspector.active and widget.inspector.active["id"] == "fixture:L3354-S2")
        with connect(self.paths.user) as user, connect(self.paths.content, readonly=True) as content:
            save_annotation(user, "fixture:L3354-S2", "河岸", ["自然", "自然"], True)
            set_correspondence(content, user, "fixture:L3354-S2", "fixture:L15448-S1", add=True)
            detail = entry_details(content, user, "fixture:L3354", wanted="fixture:L3354-S2")
            sense = next(row for row in detail["senses"] if row["id"] == "fixture:L3354-S2")
            self.assertEqual(sense["gloss_display"], "河岸")
            self.assertEqual(sense["annotation"]["labels"], ["自然"])
            self.assertEqual(sense["personal_links"][0]["id"], "fixture:L15448-S1")
            self.assertEqual(history(content, user, favorites=True)[0]["id"], "fixture:L3354-S2")
            base, aligned = compare(content, user, sense["id"], ["fr", "ja"])
            self.assertEqual(base["gloss"], "河岸")
            self.assertEqual(aligned["fr"][0]["kind"], "personal")
            self.assertEqual(aligned["ja"], [])
            with self.assertRaises(ValueError):
                set_correspondence(content, user, sense["id"], "absent", add=True)
            set_correspondence(content, user, sense["id"], "fixture:L15448-S1", add=False)
            self.assertFalse(compare(content, user, sense["id"], ["fr"])[1]["fr"])
        self.assertEqual(hashlib.sha256(self.paths.content.read_bytes()).hexdigest(), original)

    def test_near_synonym_is_distinct_from_direct_and_ili(self):
        # A small explicitly local test fixture exercising the stored relation type.
        with connect(self.paths.content) as db, db:
            revision = db.execute("SELECT id FROM source_revisions LIMIT 1").fetchone()[0]
            db.execute(
                """INSERT INTO lexemes (id,language_id,lemma,lemma_key,source_revision_id)
                   VALUES ('test:berge','fr','berge','berge',?)""", (revision,),
            )
            db.execute(
                """INSERT INTO senses (id,lexeme_id,gloss_language_id,gloss,ordinal,source_revision_id)
                   VALUES ('test:berge-sense','test:berge','fr','rive de cours d’eau',1,?)""", (revision,),
            )
            db.execute(
                """INSERT INTO lexical_relations VALUES
                   ('test:near','fixture:L3354-S2','test:berge-sense','near_synonym',?)""", (revision,),
            )
        with connect(self.paths.content, readonly=True) as content, connect(self.paths.user, readonly=True) as user:
            _, matches = compare(content, user, "fixture:L3354-S2", ["fr"])
            self.assertEqual(matches["fr"][0]["kind"], "near")
            self.assertTrue(matches["fr"][0]["evidence_sources"])

    def test_personal_import_and_edit_dialogs(self):
        widget = self.window()
        widget.navigate("private")
        filename = self.directory / "private.tsv"
        filename.write_text("language\tlemma\tgloss_language\tgloss\nfr\tnote\ten\tprivate entry\n")
        with patch("lingua_atlas.workbench_ui.QFileDialog.getOpenFileName", return_value=(str(filename), "")):
            self.press(widget, "导入词表")
        self.wait(lambda: widget.inspector.active and widget.inspector.active["gloss"] == "private entry")
        def edit_dialog(dialog):
            dialog.gloss.setPlainText("私人的说明")
            dialog.tags.setText("读书，常用")
            return 1
        with patch("lingua_atlas.workbench_ui.AnnotationDialog.exec", edit_dialog):
            self.press(widget, "修正与标签")
        self.wait(lambda: widget.inspector.active and widget.inspector.active["gloss_display"] == "私人的说明")
        self.assertEqual(widget.inspector.active["annotation"]["labels"], ["读书", "常用"])

    def test_local_package_controls(self):
        widget = self.window()
        widget.navigate("packs")
        self.wait(lambda: widget.pack_table.rowCount() == 1)
        pack = self.directory / "fixture-1"
        with (patch("lingua_atlas.workbench_ui.QFileDialog.getExistingDirectory", return_value=str(pack)),
              patch("lingua_atlas.workbench_ui.QInputDialog.getText",
                    return_value=(load_pack(pack).digest, True))):
            self.press(widget, "安装／升级本地包")
        self.wait(lambda: widget.pack_status.text() == "语言包操作完成")
        from PySide6.QtWidgets import QMessageBox
        with patch("lingua_atlas.workbench_ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.press(widget, "卸载所选包")
        self.wait(lambda: widget.pack_table.rowCount() == 0)
        with connect(self.paths.content, readonly=True) as content:
            self.assertEqual(content.execute("SELECT count(*) FROM lexemes").fetchone()[0], 0)

    def test_latest_background_result_only(self):
        jobs = Queries()
        seen = []
        jobs.request("poll", lambda: (time.sleep(0.05), "old")[1], lambda result, err: seen.append(result))
        jobs.request("poll", lambda: "middle", lambda result, err: seen.append(result))
        jobs.request("poll", lambda: "new", lambda result, err: seen.append(result))
        self.wait(lambda: bool(seen))
        self.assertEqual(seen, ["new"])

    def test_closing_discards_pending_queries_and_drains_running_workers(self):
        jobs = Queries()
        seen = []
        jobs.request("job", lambda: (time.sleep(0.04), 1)[1], lambda result, error: seen.append(result))
        jobs.request("job", lambda: 2, lambda result, error: seen.append(result))
        jobs.shutdown()
        self.app.processEvents()
        self.assertEqual(seen, [])
        self.assertFalse(jobs.active)
        self.assertFalse(jobs.pending)
