"""Regression coverage for offline audio selection and private parallel reading."""

import json
import tempfile
import unittest
import wave
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile

from lingua_atlas import reading
from lingua_atlas.catalog import search_key
from lingua_atlas.database import SCHEMA_VERSIONS, DatabasePaths, connect, initialize, migrate
from lingua_atlas.packs import file_hash
from lingua_atlas.speech import Clip, PlaybackQueue, SpeechRequest, SpeechService, Unavailable, Voice


class LocalVoice:
    def __init__(self, code, *, usable=True):
        self.code = code
        self.usable = usable
        self.calls = []

    def inventory(self):
        return {self.code: Voice(self.code, "fixture")}

    def render(self, request, voice, target):
        self.calls.append((request, voice))
        if not self.usable:
            raise ValueError("unavailable fixture audio")
        wav_fixture(target)
        return Clip(target, self.code, voice.name)


def wav_fixture(path):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8_000, 0, "NONE", ""))
        audio.writeframes(b"\0" * 16)


class ReadingAudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = DatabasePaths.in_directory(self.root)
        initialize(self.paths)

    def test_voice_precedence_variant_isolation_and_tampered_recording(self):
        local = self.root / "fixture.wav"
        wav_fixture(local)
        with connect(self.paths.content) as db, db:
            db.execute("INSERT INTO licenses VALUES ('CC-BY-4.0','test','https://example.com','fixture')")
            db.execute("INSERT INTO sources VALUES ('fixture','fixture','https://example.com')")
            db.execute("""INSERT INTO source_revisions VALUES
                       ('fixture','fixture','CC-BY-4.0','v1','https://example.com',?,'fixture')""", ("1"*64,))
            db.execute("""INSERT INTO audio_assets VALUES
                       ('clip','fixture','CC-BY-4.0','fixture.wav','human','fixture speaker',1,?)""", (file_hash(local),))
            db.execute("""INSERT INTO sentences (id,language_id,variety_tag,text,text_key,source_revision_id,audio_id)
                          VALUES ('fixture','en','en-US','Test',?,'fixture','clip')""", (search_key("Test"),))
        sapi, rules = LocalVoice("en-us"), LocalVoice("en-us")
        service = SpeechService(self.paths.content, sapi=sapi, espeak=rules)
        target = self.root / "emitted.wav"
        request = SpeechRequest("en", "Test", "en-US", sentence_id="fixture")
        self.assertEqual(service.prepare(request, target).kind, "授权真人录音")
        self.assertFalse(sapi.calls)
        local.write_bytes(b"changed")
        self.assertEqual(service.prepare(request, target).kind, "en-us")
        self.assertEqual(len(sapi.calls), 1)
        self.assertFalse(rules.calls)
        sapi.usable = False
        service.prepare(request, target)
        self.assertEqual(len(rules.calls), 1)
        for request in (SpeechRequest("en", "Test", "en-GB"), SpeechRequest("cmn", "测试", "cmn-Hant-TW"),
                        SpeechRequest("la", "Test", "la-Latn-x-church"), SpeechRequest("wuu", "测试")):
            with self.assertRaises(Unavailable):
                service.prepare(request, target)
        self.assertEqual(len(rules.calls), 1)

    def test_repeats_preserve_language_order_and_stop(self):
        queue = PlaybackQueue()
        one = SpeechRequest("en", "test")
        two = SpeechRequest("ja", "試験")
        queue.start((one, two), 3)
        self.assertEqual([queue.next() for _ in range(6)], [one, two] * 3)
        self.assertIsNone(queue.next())
        queue.start((one, two), 3)
        queue.clear()
        self.assertIsNone(queue.next())

    def test_private_import_alignment_and_preserved_study_state(self):
        file = self.root / "parallel.tsv"
        file.write_text("group\tlanguage\tvariety\ttext\nstart\tcmn\tcmn-Hans-CN\t中文。\n"
                        "start\ten\ten-US\tEnglish.\nmore\tcmn\t\t下一段。\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "有权"):
            reading.import_reading(self.paths, file, "cmn", licensed=False)
        identifier = reading.import_reading(self.paths, file, "cmn", licensed=True)
        self.assertEqual(reading.import_reading(self.paths, file, "en", licensed=True), identifier)
        book, rows = reading.reading_page(self.paths, identifier, 1, ("cmn", "en"))
        self.assertTrue(book["private"])
        self.assertEqual([(row["anchor"], row["language_id"]) for row in rows],
                         [("start", "cmn"), ("start", "en"), ("more", "cmn")])
        reading.save_position(self.paths, identifier, 2)
        self.assertEqual(reading.position(self.paths, identifier), 2)
        file.write_text("group,language,text\n1,bad,text\n", encoding="utf-8")
        other = file.with_suffix(".csv")
        file.rename(other)
        with self.assertRaisesRegex(ValueError, "语言"):
            reading.import_reading(self.paths, other, "en", licensed=True)
        self.assertEqual(len(reading.library(self.paths)), 1)
        with connect(self.paths.user) as user:
            with user:
                user.execute("""INSERT INTO study_records VALUES
                             ('study-1','sense','sense-1','now','{"next_test":17}')""")
                user.execute("INSERT INTO sense_annotations VALUES ('sense-1','我改的','[]',1)")
            reading.set_mastery(user, "sense-1", 2)
            self.assertEqual(reading.mastery(user, "sense-1"), 2)
            self.assertEqual(json.loads(user.execute("SELECT state_json FROM study_records").fetchone()[0]),
                             {"mastery": 2, "next_test": 17})
            self.assertEqual(user.execute("SELECT favorite FROM sense_annotations").fetchone()[0], 1)

    def test_epub_extracts_spine_without_loading_links_and_rejects_unsafe_xml(self):
        path = self.root / "reading.epub"
        def create(data, *, encrypted=False):
            with ZipFile(path, "w") as archive:
                archive.writestr("mimetype", "application/epub+zip")
                archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile '
                                 'full-path="PUB/book.opf" /></rootfiles></container>')
                archive.writestr("PUB/book.opf", '<package><manifest><item id="one" href="content.xhtml" '
                                 'media-type="application/xhtml+xml"/></manifest><spine><itemref idref="one"/>'
                                 '</spine></package>')
                archive.writestr("PUB/content.xhtml", data)
                if encrypted:
                    archive.writestr("META-INF/encryption.xml", "<encryption/>")
        create('<!DOCTYPE html><html><body><p>第一段<i>正文</i>。<img src="https://example.org/p" /></p>'
               '<script>discard me</script><p>第二段</p></body></html>')
        identifier = reading.import_reading(self.paths, path, "cmn", licensed=True)
        self.assertEqual([row["text"] for row in reading.reading_page(self.paths, identifier, 1, ("cmn",))[1]],
                         ["第一段正文。", "第二段"])
        create('<!DOCTYPE x [<!ENTITY other SYSTEM "file:///tmp/secret">]><html><body>&other;</body></html>')
        with self.assertRaisesRegex(ValueError, "实体"):
            reading.import_reading(self.paths, path, "cmn", licensed=True)
        create("<html><body><p>test</p></body></html>", encrypted=True)
        with self.assertRaisesRegex(ValueError, "加密"):
            reading.import_reading(self.paths, path, "cmn", licensed=True)

    def test_migrate_populated_v3_user_profile(self):
        user_path = self.root / "previous-v3.sqlite3"
        with patch.dict("lingua_atlas.database.SCHEMA_VERSIONS", {"user": 3}):
            migrate(user_path, "user")
        with connect(user_path) as db, db:
            db.execute("""INSERT INTO study_records VALUES ('old','sense','opaque:sense','2024-12-01',
                          '{"mastery":1,"future":42}')""")
            db.execute("INSERT INTO review_schedule VALUES ('old','2025-01-01','custom','{}')")
            db.execute("INSERT INTO sense_annotations VALUES ('opaque:sense','保留','[]',1)")
        migrate(user_path, "user")
        with connect(user_path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSIONS["user"])
            self.assertEqual(reading.mastery(db, "opaque:sense"), 1)
            self.assertEqual(db.execute("SELECT due_at FROM review_schedule").fetchone()[0], "2025-01-01")
            self.assertEqual(db.execute("SELECT corrected_gloss FROM sense_annotations").fetchone()[0], "保留")
            self.assertEqual(db.execute("SELECT count(*) FROM reading_imports").fetchone()[0], 0)

    def test_token_ranges_keep_rtl_marks_and_script_boundaries(self):
        sample = "مُطهِّر والحياة — Paris银行"
        self.assertEqual([sample[a:b] for a,b in reading._text_tokens(sample)],
                         ["مُطهِّر", "والحياة", "Paris", "银行"])


if __name__ == "__main__":
    unittest.main()
