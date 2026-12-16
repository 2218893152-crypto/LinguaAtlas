"""Convert licensed, pinned upstream snapshots to reproducible language packs."""

import argparse
import bz2
import gzip
import json
import re
import sqlite3
import tarfile
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path

from lingua_atlas.catalog import search_key
from lingua_atlas.packs import DATA_TABLES, file_hash, revision_id, stable_hash
from scripts.import_cedict import MANIFEST as CEDICT_MANIFEST, digest_key, parse_entries, require_header

PINS = Path(__file__).resolve().parents[1] / "docs/evidence/stage2-source-pins.json"
WORDNET = {
    "en": ("WordNet", "Princeton WordNet via OMW", "Latn"),
    "ja": ("LicenseRef-Japanese-WordNet", "Japanese WordNet via OMW", "Jpan"),
    "arb": ("CC-BY-SA-3.0", "Arabic WordNet via OMW", "Arab"),
}
TOPICS = {
    "noun.animal": "plants-animals", "noun.plant": "plants-animals", "noun.body": "body",
    "noun.food": "food", "noun.time": "time", "noun.shape": "colors", "noun.feeling": "social",
}


# Each curated topic is tied to a verified Princeton synset, not a text match.
TOPIC_ANCHORS = {
    "sleep.v.01": "daily", "toothbrush.n.01": "daily", "kinship.n.02": "family",
    "apple.n.01": "produce", "river.n.01": "geography", "weather.n.01": "weather",
    "seven.n.01": "numbers", "shirt.n.01": "clothes", "furniture.n.01": "home",
    "bus.n.01": "transport", "hotel.n.01": "travel", "shopping.n.01": "shopping",
    "medicine.n.02": "health", "school.n.03": "education", "teacher.n.01": "jobs",
    "commerce.n.01": "commerce", "finance.n.03": "finance", "history.n.03": "history",
    "law.n.02": "politics", "philosophy.n.02": "philosophy", "mathematics.n.01": "math",
    "physics.n.01": "physics", "chemistry.n.01": "chemistry", "biology.n.01": "biology",
    "computer.n.01": "computing", "engineering.n.02": "engineering", "literature.n.01": "arts",
    "music.n.01": "music", "computer_game.n.01": "games", "sport.n.01": "sports",
    "research.n.01": "research", "emoticon.n.01": "internet", "smiley.n.01": "internet",
    "flame.v.03": "internet", "slang.n.01": "slang", "jargon.n.03": "technical",
}
DC_ID = "{https://globalwordnet.github.io/schemas/dc/}identifier"


class PackWriter:
    def __init__(self, directory, *, compressed=False):
        self.directory = directory
        self.compressed = compressed
        self.stack = ExitStack()
        self.streams = {}
        self.counts = Counter()
        self.expanded_bytes = Counter()
        self.sources = []

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return self.stack.__exit__(*error)

    def add_source(self, artifact, source_id, name, homepage, license_id, attribution):
        source = dict(id=source_id, name=name, homepage=homepage, version=artifact["version"],
                      url=artifact["url"], sha256=artifact["sha256"], license=license_id,
                      attribution=attribution)
        self.sources.append(source)
        return revision_id(source)

    def add(self, entity, **fields):
        if entity not in self.streams:
            path = self.directory / (f"{entity}.jsonl.gz" if self.compressed else f"{entity}.jsonl")
            raw = self.stack.enter_context(path.open("wb"))
            if self.compressed:
                raw = self.stack.enter_context(gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0))
            self.streams[entity] = raw
        file = self.streams[entity]
        record = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        file.write(record)
        self.expanded_bytes[entity] += len(record)
        self.counts[entity] += 1

    def finish(self, package_id, version, languages):
        self.stack.close()
        files = []
        for entity in DATA_TABLES:
            if self.counts[entity]:
                name = f"{entity}.jsonl.gz" if self.compressed else f"{entity}.jsonl"
                path = self.directory / name
                files.append(dict(name=name, bytes=path.stat().st_size, sha256=file_hash(path), rows=self.counts[entity]))
                if self.compressed:
                    files[-1]["expanded_bytes"] = self.expanded_bytes[entity]
        manifest = dict(format=1, id=package_id, version=version, content_schema=2,
                        languages=sorted(languages), sources=self.sources, files=files)
        (self.directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )


def verified(cache, artifacts, key):
    entry = artifacts[key]
    path = cache / entry["file"]
    if path.stat().st_size != entry["bytes"] or file_hash(path) != entry["sha256"]:
        raise ValueError(f"Upstream size or SHA-256 mismatch: {key}")
    return path


def cedict(writer, cache, artifacts, scratch):
    archive = verified(cache, artifacts, "cedict")
    expected = json.loads(CEDICT_MANIFEST.read_text(encoding="utf-8"))
    revision = writer.add_source(artifacts["cedict"], "cc-cedict", "CC-CEDICT · MDBG",
                                 "https://www.mdbg.net/chinese/dictionary?page=cc-cedict",
                                 "CC-BY-SA-4.0", expected["attribution"])
    headers = {}
    total = 0
    with closing(sqlite3.connect(scratch / "dedup.sqlite3")) as seen, seen, gzip.open(
        archive, "rt", encoding="utf-8"
    ) as source:
        seen.execute("CREATE TABLE seen(id TEXT PRIMARY KEY, senses INTEGER NOT NULL)")
        seen.execute("CREATE TABLE glosses(id TEXT PRIMARY KEY)")
        for entry in parse_entries(source, headers):
            total += 1
            key = entry.source_key
            lexeme_id = f"cc-cedict:{key}"
            if seen.execute("INSERT OR IGNORE INTO seen VALUES (?,0)", (key,)).rowcount:
                writer.add("lexemes", id=lexeme_id, language_id="cmn", lemma=entry.simplified,
                           original_spelling=entry.simplified, source_revision_id=revision)
                writer.add("external_lexeme_ids", source_id="cc-cedict", external_id=f"ts:{key}", lexeme_id=lexeme_id)
                for script, form in (("Hans", entry.simplified), ("Hant", entry.traditional)):
                    writer.add("word_forms", id=f"{lexeme_id}:{script}", lexeme_id=lexeme_id,
                               script_code=script, form=form, source_revision_id=revision)
                writer.add("pronunciations", id=f"{lexeme_id}:pinyin", lexeme_id=lexeme_id,
                           variety_tag="cmn-Latn-x-pinyin", notation="pinyin", transcription=entry.pinyin,
                           source_revision_id=revision)
            ordinal = seen.execute("SELECT senses FROM seen WHERE id=?", (key,)).fetchone()[0]
            for gloss in entry.glosses:
                sense_id = f"{lexeme_id}:sense:{digest_key(gloss)}"
                if seen.execute("INSERT OR IGNORE INTO glosses VALUES (?)", (sense_id,)).rowcount:
                    ordinal += 1
                    writer.add("senses", id=sense_id, lexeme_id=lexeme_id, gloss_language_id="en", gloss=gloss,
                               ordinal=ordinal, source_revision_id=revision)
            seen.execute("UPDATE seen SET senses=? WHERE id=?", (ordinal, key))
    require_header(headers, expected)
    if total != int(headers["entries"]) or total != expected["upstream_entries"]:
        raise ValueError("CC-CEDICT row count differs from the pinned snapshot")
    print(f"CC-CEDICT: scanned {total} records; {total-writer.counts['lexemes']} duplicate entry keys")
    return {"cmn"}


def wordnet_records(path, language, wanted):
    with tarfile.open(path, "r:xz") as archive:
        member = archive.getmember(f"omw-{language}/omw-{language}.xml")
        if not member.isfile() or member.size > 150_000_000:
            raise ValueError("Unsafe WordNet XML member")
        with archive.extractfile(member) as data:
            stack = []
            for event, element in ET.iterparse(data, events=("start", "end")):
                if event == "start":
                    stack.append(element)
                    if element.tag == "Lexicon" and (
                        element.get("language") != language or element.get("version") != "2.0"
                    ):
                        raise ValueError("Unexpected WordNet language or version")
                else:
                    if element.tag == wanted:
                        yield element
                    if element.tag in {"Synset", "LexicalEntry"}:
                        stack[-2].remove(element)
                        element.clear()
                    stack.pop()


def wordnet(writer, cache, artifacts, scratch):
    import msgpack

    wheel_path = verified(cache, artifacts, "wordfreq")
    notice = verified(cache, artifacts, "wordfreq-notice").read_text(encoding="utf-8")
    frequency_source = writer.add_source(
        artifacts["wordfreq"], "wordfreq", "wordfreq · Robyn Speer", "https://github.com/rspeer/wordfreq",
        "CC-BY-SA-4.0", notice
    )
    with zipfile.ZipFile(wheel_path) as wheel, wheel.open("wordfreq/data/small_en.msgpack.gz") as member:
        with gzip.GzipFile(fileobj=member) as stream:
            bins = msgpack.unpack(stream, raw=False)
    if bins[0] != {"format": "cB", "version": 1}:
        raise ValueError(f"Unsupported wordfreq format: {bins[0]!r}")
    frequencies = {word: 9 - index / 100 for index, words in enumerate(bins[1:]) for word in words}
    with closing(sqlite3.connect(scratch / "wordnet.sqlite3")) as index, index:
        index.execute("""CREATE TABLE synsets (
                         id TEXT PRIMARY KEY, language TEXT, ili TEXT, definition TEXT, lexfile TEXT, sense_label TEXT
                         ) WITHOUT ROWID""")
        index.execute("CREATE INDEX ili_english ON synsets(ili) WHERE language='en'")
        index.execute("CREATE TABLE entries(id TEXT PRIMARY KEY, senses INTEGER DEFAULT 0)")
        index.execute("CREATE TABLE seen_senses(lexeme TEXT, synset TEXT, PRIMARY KEY(lexeme,synset)) WITHOUT ROWID")
        index.execute("CREATE TABLE used_concepts(id TEXT PRIMARY KEY)")
        wordnet_source = {}
        archives = {}
        for language, (license_id, name, script) in WORDNET.items():
            tag = f"omw-{language}"
            archives[language] = path = verified(cache, artifacts, tag)
            with tarfile.open(path, "r:xz") as archive:
                notice_member = archive.getmember(f"{tag}/LICENSE")
                if not notice_member.isfile() or notice_member.size > 32000:
                    raise ValueError("Unexpected WordNet license member")
                notice = archive.extractfile(notice_member).read().decode("utf-8").strip()
            wordnet_source[language] = writer.add_source(
                artifacts[tag], tag, name, "https://omwn.org/", license_id, notice
            )
            for node in wordnet_records(path, language, "Synset"):
                definition = node.findtext("Definition")
                ili = node.get("ili", "")
                index.execute("INSERT INTO synsets VALUES (?,?,?,?,?,?)",
                              (node.get("id"), language, ili if re.fullmatch(r"i[0-9]+", ili) else None,
                               definition.strip() if definition else None, node.get("lexfile"), node.get(DC_ID)))
        present = {row[0] for row in index.execute(
            "SELECT sense_label FROM synsets WHERE language='en'"
        ) if row[0] in TOPIC_ANCHORS}
        if present != TOPIC_ANCHORS.keys():
            raise ValueError(f"Unverified WordNet topic anchors: {sorted(TOPIC_ANCHORS.keys()-present)}")
        for language, (_, _, script) in WORDNET.items():
            revision = wordnet_source[language]
            source_id = f"omw-{language}"
            omitted = 0
            for entry in wordnet_records(archives[language], language, "LexicalEntry"):
                lemma_node = entry.find("Lemma")
                if lemma_node is None:
                    raise ValueError(f"Missing Lemma: {entry.get('id')}")
                original = lemma_node.attrib["writtenForm"]
                lemma = unicodedata.normalize("NFC", original)
                pos = lemma_node.attrib["partOfSpeech"]
                lexeme_id = source_id + ":" + stable_hash(language, lemma, pos)
                fresh = index.execute("INSERT OR IGNORE INTO entries(id) VALUES (?)", (lexeme_id,)).rowcount
                if fresh:
                    writer.add("lexemes", id=lexeme_id, language_id=language, lemma=lemma, pos=pos,
                               original_spelling=original, source_revision_id=revision)
                    form_id = f"{lexeme_id}:head"
                    writer.add("word_forms", id=form_id, lexeme_id=lexeme_id, script_code=script,
                               form=lemma, source_revision_id=revision)
                    key = search_key(lemma)
                    if language == "en" and key in frequencies:
                        writer.add("frequency_data", id=f"{lexeme_id}:wordfreq-small-en", lexeme_id=lexeme_id,
                                   form_id=form_id, metric="zipf", value=frequencies[key], scope="form",
                                   corpus="wordfreq small_en multi-corpus", corpus_version="3.1.1",
                                   source_revision_id=frequency_source)
                    seen_forms = {lemma}
                    for form in entry.findall("Form"):
                        text = unicodedata.normalize("NFC", form.attrib["writtenForm"])
                        if text in seen_forms:
                            continue
                        seen_forms.add(text)
                        tags = [dict(category=tag.attrib.get("category"), value=tag.text) for tag in form.findall("Tag")]
                        writer.add("word_forms", id=f"{lexeme_id}:{stable_hash(text)}", lexeme_id=lexeme_id,
                                   script_code=script, form=text, features_json=json.dumps({"source_tags": tags},
                                   ensure_ascii=False), source_revision_id=revision)
                writer.add("external_lexeme_ids", source_id=source_id, external_id=entry.attrib["id"], lexeme_id=lexeme_id)
                ordinal = index.execute("SELECT senses FROM entries WHERE id=?", (lexeme_id,)).fetchone()[0]
                for sense in entry.findall("Sense"):
                    synset_id = sense.attrib["synset"]
                    source_row = index.execute(
                        """SELECT s.ili,s.definition,s.lexfile,e.definition,e.lexfile,coalesce(e.sense_label,s.sense_label)
                           FROM synsets s LEFT JOIN synsets e ON e.ili=s.ili AND e.language='en'
                           WHERE s.id=? ORDER BY e.id LIMIT 1""", (synset_id,)
                    ).fetchone()
                    if source_row is None:
                        raise ValueError(f"Dangling WordNet synset: {synset_id}")
                    ili, native_definition, lexfile, english_definition, english_lexfile, sense_label = source_row
                    definition = native_definition or english_definition
                    if not definition:
                        omitted += 1
                        continue
                    if not index.execute("INSERT OR IGNORE INTO seen_senses VALUES (?,?)",
                                         (lexeme_id, synset_id)).rowcount:
                        continue
                    concept_id = f"ili:{ili}" if ili and english_definition else None
                    if concept_id and index.execute("INSERT OR IGNORE INTO used_concepts VALUES (?)",
                                                    (concept_id,)).rowcount:
                        writer.add("concepts", id=concept_id, label=ili, external_id=ili,
                                   description=english_definition, source_revision_id=wordnet_source["en"])
                    ordinal += 1
                    sense_id = f"{source_id}:{sense.attrib['id']}"
                    writer.add("senses", id=sense_id, lexeme_id=lexeme_id, concept_id=concept_id,
                               gloss_language_id=language if native_definition else "en", gloss=definition,
                               gloss_source_revision_id=revision if native_definition else wordnet_source["en"],
                               ordinal=ordinal, source_revision_id=revision, external_id=sense.attrib["id"])
                    tag = lexfile or english_lexfile
                    topics = {}
                    if tag in TOPICS:
                        topics[TOPICS[tag]] = f"WordNet lexicographer file: {tag}"
                    if sense_label in TOPIC_ANCHORS:
                        topics[TOPIC_ANCHORS[sense_label]] = f"Curated WordNet synset: {sense_label}"
                    for topic_id, evidence in topics.items():
                        writer.add("sense_topics", sense_id=sense_id, topic_id=topic_id,
                                   source_revision_id=wordnet_source["en"], evidence=evidence)
                index.execute("UPDATE entries SET senses=? WHERE id=?", (ordinal, lexeme_id))
            print(f"{language}: {omitted} source senses lacked a usable original or ILI-linked English definition")
    return set(WORDNET)


def wikidata(writer, cache, artifacts, scratch):
    language_ids = {"en": "Q1860", "fr": "Q150", "de": "Q188", "ms": "Q9237"}
    claims = []
    sense_owners = {}
    for identifier, language in (("L3354", "en"), ("L1410619", "en"), ("L15448", "fr"),
                                 ("L34791", "de"), ("L184988", "ms")):
        path = verified(cache, artifacts, identifier)
        lexeme = json.loads(path.read_text(encoding="utf-8"))["entities"][identifier]
        if lexeme["language"] != language_ids[language] or lexeme["lastrevid"] != int(artifacts[identifier]["version"]):
            raise ValueError(f"Unexpected Wikidata revision or language: {identifier}")
        revision = writer.add_source(
            artifacts[identifier], "wikidata-lexemes", "Wikidata Lexemes · CC0",
            "https://www.wikidata.org/wiki/Wikidata:Lexicographical_data", "CC0-1.0",
            f"Wikidata contributors, {identifier} revision {lexeme['lastrevid']}; Wikidata structured data under CC0 1.0."
        )
        lemma = lexeme["lemmas"][language]["value"]
        lexeme_id = f"wikidata:{identifier}"
        writer.add("lexemes", id=lexeme_id, language_id=language, lemma=lemma, original_spelling=lemma,
                   pos="n" if lexeme["lexicalCategory"] == "Q1084" else None, source_revision_id=revision)
        writer.add("external_lexeme_ids", source_id="wikidata-lexemes", lexeme_id=lexeme_id, external_id=identifier)
        for form in lexeme["forms"]:
            for tag, representation in sorted(form["representations"].items()):
                if tag not in {language, f"{language}-arab"}:
                    continue
                writer.add("word_forms", id=f"wikidata:{form['id']}:{tag}", lexeme_id=lexeme_id,
                           script_code="Arab" if tag.endswith("-arab") else "Latn", form=representation["value"],
                           features_json=json.dumps({"wikidata": form["grammaticalFeatures"]}),
                           source_revision_id=revision)
        for ordinal, sense in enumerate(lexeme["senses"], 1):
            gloss = sense["glosses"].get(language) or sense["glosses"].get("en")
            if not gloss:
                continue
            native = sense["id"]
            sense_id = f"wikidata:{native}"
            sense_owners[native] = language
            writer.add("senses", id=sense_id, lexeme_id=lexeme_id, gloss=gloss["value"],
                       gloss_language_id=gloss["language"], external_id=native, ordinal=ordinal,
                       source_revision_id=revision)
            for claim in sense.get("claims", {}).get("P5972", ()):
                if claim.get("rank") != "deprecated":
                    target = claim["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
                    if target:
                        claims.append((native, target, revision))
    for origin, target, revision in sorted(set(claims)):
        if target in sense_owners and sense_owners[origin] != sense_owners[target]:
            writer.add("translations", id=f"wikidata:P5972:{origin}:{target}", from_sense_id=f"wikidata:{origin}",
                       to_sense_id=f"wikidata:{target}", source_revision_id=revision)
    return set(language_ids)


def tatoeba(writer, cache, artifacts, scratch):
    scopes = {"cmn": "cmn", "jpn": "ja", "fra": "fr"}
    valid = {}
    revisions = {}
    texts = set()
    notice = ("Tatoeba contributors. Original authors and sentence IDs are preserved. "
              "The package selects a subset and normalizes text to Unicode NFC. "
              "Licensed under CC BY 2.0 France, https://creativecommons.org/licenses/by/2.0/fr/.")
    for upstream, language in scopes.items():
        key = f"tatoeba-{upstream}"
        path = verified(cache, artifacts, key)
        revisions[language] = writer.add_source(artifacts[key], "tatoeba", "Tatoeba",
                                                "https://tatoeba.org/en/downloads", "CC-BY-2.0-FR", notice)
        accepted = 0
        with bz2.open(path, "rt", encoding="utf-8") as file:
            for row in file:
                fields = row.rstrip("\r\n").split("\t")
                if len(fields) != 6 or fields[1] != upstream:
                    continue
                raw_id, _, text, author, _, _ = fields
                text = unicodedata.normalize("NFC", text)
                if (not raw_id.isascii() or not raw_id.isdecimal() or author in ("", "\\N")
                        or "\ufffd" in text or "\0" in text or not 2 <= len(text) <= 300):
                    continue
                key = (language, search_key(text))
                if key in texts:
                    continue
                texts.add(key)
                valid[int(raw_id)] = (language, text, author)
                accepted += 1
                if accepted == 45_000:
                    break
        print(f"Tatoeba {language}: {accepted} eligible source sentences")
    path = verified(cache, artifacts, "tatoeba-links")
    links_revision = writer.add_source(artifacts["tatoeba-links"], "tatoeba", "Tatoeba",
                                       "https://tatoeba.org/en/downloads", "CC-BY-2.0-FR", notice)
    edges = set()
    scanned = 0
    with tarfile.open(path, "r|bz2") as archive:
        member = next(iter(archive))
        if member.name != "links.csv" or not member.isfile() or member.size > 650_000_000:
            raise ValueError("Unexpected Tatoeba links archive")
        with archive.extractfile(member) as file:
            for line in file:
                scanned += 1
                first, second = map(int, line.split(b"\t"))
                if first in valid and second in valid and valid[first][0] != valid[second][0]:
                    edges.add((min(first, second), max(first, second)))
                if len(edges) >= 36_000:
                    break
    chosen = {item for pair in edges for item in pair}
    for language in scopes.values():
        # Retain a small number of untranslated records to exercise data gaps.
        chosen.update([key for key, record in valid.items() if key not in chosen and record[0] == language][:100])
    for key in sorted(chosen):
        language, text, author = valid[key]
        writer.add("sentences", id=f"tatoeba:{key}", language_id=language, text=text, external_id=str(key),
                   contributor_attribution=author, source_revision_id=revisions[language])
    for first, second in sorted(edges):
        writer.add("sentence_links", id=f"tatoeba:{first}:{second}", from_sentence_id=f"tatoeba:{first}",
                   to_sentence_id=f"tatoeba:{second}", source_revision_id=links_revision)
    print(f"Tatoeba: scanned {scanned} upstream link records; included {len(edges)} cross-language direct links")
    return set(scopes.values())


BUILDERS = {"cedict": cedict, "wordnet": wordnet, "wikidata": wikidata, "tatoeba": tatoeba}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=BUILDERS)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--pins", type=Path, default=PINS)
    args = parser.parse_args()
    artifacts = json.loads(args.pins.read_text(encoding="utf-8"))["artifacts"]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-pack-", dir=args.output.parent) as work:
        scratch = Path(work)
        stage = scratch / "pack"
        stage.mkdir()
        with PackWriter(stage) as writer:
            languages = BUILDERS[args.kind](writer, args.cache, artifacts, scratch)
            writer.finish(args.kind, args.version, languages)
            print(json.dumps(writer.counts, sort_keys=True))
        if args.output.exists():
            from lingua_atlas.packs import load_pack
            digest = file_hash(stage / "manifest.json")
            load_pack(args.output, expected_sha256=digest)
            print(f"Identical verified pack: {args.output}")
        else:
            stage.rename(args.output)
    print(f"manifest sha256 {file_hash(args.output / 'manifest.json')}")


if __name__ == "__main__":
    main()
