"""Verify cached Stage 4 sources and publish a reproducible offline knowledge snapshot."""

import argparse
import csv
import json
import re
import unicodedata
from collections import defaultdict
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from lingua_atlas.catalog import install_catalog, search_key
from lingua_atlas.database import DATA, connect, migrate
from lingua_atlas.packs import LICENSES, file_hash, stable_hash

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/evidence"
SNAPSHOT = "stage4-v1"
PUD = {
    "en": "English", "ja": "Japanese", "cmn": "Chinese", "arb": "Arabic",
    "fr": "French", "de": "German", "es": "Spanish", "ru": "Russian",
}
UPOS = set("ADJ ADP ADV AUX CCONJ DET INTJ NOUN NUM PART PRON PROPN PUNCT SCONJ SYM VERB X".split())
UNICODE_LICENSE = "Unicode-3.0"
REFERENCE_ONLY = "LicenseRef-Reference-Only"
GRAMBANK = "grambank-values.csv"
UCD = "UnicodeData.txt"


def verified_files(cache, pins):
    files = {}
    for name, item in pins.items():
        path = cache / name
        if (name != item["file"] or name != path.name or path.is_symlink()
                or not path.is_file() or path.stat().st_size != item["bytes"]
                or file_hash(path) != item["sha256"]):
            raise ValueError(f"Missing or changed upstream artifact: {name}")
        files[name] = path
    return files


def records(path):
    with path.open(encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def batches(iterable, size):
    iterator = iter(iterable)
    while rows := tuple(islice(iterator, size)):
        yield rows


def latin_reading(text):
    if text and all(not ch.isalpha() or "LATIN" in unicodedata.name(ch, "") for ch in text):
        return text
    return None


def pud_sentences(path):
    meta, words = {}, []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.rstrip("\n\r")
            if line.startswith("# "):
                key, sep, value = line[2:].partition(" = ")
                if sep:
                    meta[key] = unicodedata.normalize("NFC", value)
                continue
            if line:
                fields = unicodedata.normalize("NFC", line).split("\t")
                if len(fields) != 10:
                    raise ValueError(f"{path.name}: invalid CoNLL-U column count")
                position, word, lemma, upos, _, features, head, rel, _, misc = fields
                if re.fullmatch(r"[0-9]+[-.][0-9]+", position):
                    continue  # UD ranges and enhanced empty nodes do not enter the basic tree.
                if not (position.isdecimal() and head.isdecimal() and upos in UPOS and word and rel != "_"):
                    raise ValueError(f"{path.name}: invalid basic UD token {position}")
                morph = {} if features == "_" else dict(item.split("=", 1) for item in features.split("|"))
                translit = next((item[9:] for item in misc.split("|") if item.startswith("Translit=")), None)
                words.append((int(position), word, None if lemma == "_" else lemma, upos, morph, int(head),
                              rel, translit))
            elif words:
                key, value = meta["sent_id"], meta["text"]
                if not re.fullmatch(r"[nw][0-9]+", key) or not value or "\0" in value:
                    raise ValueError(f"{path.name}: invalid PUD sentence identifier or text")
                heads = {word[0]: word[5] for word in words}
                if (list(heads) != list(range(1, len(words) + 1))
                        or list(heads.values()).count(0) != 1):
                    raise ValueError(f"{path.name}: invalid UD positions or root for {key}")
                for token in words:
                    visited, head = {token[0]}, token[5]
                    while head:
                        if head in visited or head not in heads:
                            raise ValueError(f"{path.name}: cycle or missing head for {key}")
                        visited.add(head)
                        head = heads[head]
                yield key, value, latin_reading(meta.get("translit")), words
                meta, words = {}, []
    if words:
        raise ValueError(f"{path.name}: missing final CoNLL-U sentence delimiter")


def add_source(db, pins, name, *, title, homepage, version, license_id, attribution):
    source_id = "stage4-" + name.casefold().replace(".", "-")
    pin = pins[name]
    revision = f"{source_id}:{version}"
    licenses = {**LICENSES, UNICODE_LICENSE: "https://www.unicode.org/license.txt",
                REFERENCE_ONLY: "https://www.loc.gov/legal/"}
    db.execute("INSERT INTO licenses VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",
               (license_id, license_id, licenses[license_id], attribution))
    db.execute("INSERT INTO sources VALUES (?,?,?)", (source_id, title, homepage))
    db.execute(
        """INSERT INTO source_revisions
           (id,source_id,license_id,upstream_version,artifact_url,sha256,attribution) VALUES (?,?,?,?,?,?,?)""",
        (revision, source_id, license_id, version, pin["url"], pin["sha256"], attribution),
    )
    return revision


def register_sources(db, pins, files):
    refs = {}
    for lang, name in PUD.items():
        artifact = f"ud-{lang}.conllu"
        readme = files[f"ud-{lang}-README"].read_text(encoding="utf-8")
        license_text = files[f"ud-{lang}-LICENSE"].read_text(encoding="utf-8")
        if "License: CC BY-SA 3.0" not in readme or "Creative Commons" not in license_text:
            raise ValueError(f"PUD license evidence changed for {lang}")
        refs[artifact] = add_source(
            db, pins, artifact, title=f"Universal Dependencies {name} PUD",
            homepage=f"https://github.com/UniversalDependencies/UD_{name}-PUD", version="r2.16",
            license_id="CC-BY-SA-3.0",
            attribution="CoNLL 2017 PUD contributors, DFKI, Google and Universal Dependencies; upstream README for individual credits and text terms.",
        )
    if "Attribution 4.0 International" not in files["grambank-license"].read_text(encoding="utf-8"):
        raise ValueError("Missing Grambank attribution license")
    refs[GRAMBANK] = add_source(
        db, pins, GRAMBANK, title="Grambank", homepage="https://grambank.clld.org/",
        version="v1.0.3", license_id="CC-BY-4.0",
        attribution="Skirgård et al. (2023), Grambank v1.0.3 and individual feature/language coders.",
    )
    if "UNICODE LICENSE V3" not in files["ucd-license"].read_text(encoding="utf-8"):
        raise ValueError("Missing Unicode data license")
    refs[UCD] = add_source(
        db, pins, UCD, title="Unicode Character Database", homepage="https://www.unicode.org/ucd/",
        version="16.0.0", license_id=UNICODE_LICENSE, attribution="Copyright © Unicode, Inc. See Unicode License v3.",
    )
    for name in sorted(pins):
        if name.startswith("wikt-"):
            revision = json.loads(files[name].read_bytes())["parse"]
            if [str(revision["revid"])] != parse_qs(urlsplit(pins[name]["url"]).query).get("oldid"):
                raise ValueError(f"Wiktionary revision mismatch: {name}")
            refs[name] = add_source(
                db, pins, name, title=f"Wiktionary · {revision['title']}",
                homepage=f"https://en.wiktionary.org/wiki/Special:PermanentLink/{revision['revid']}",
                version=str(revision["revid"]), license_id="CC-BY-SA-4.0",
                attribution="Wiktionary contributors, credited at the page history; Chinese notes are adaptations.",
            )
        elif name.startswith("unicode-") and name != "unicode-pinyin.pdf":
            refs[name] = add_source(
                db, pins, name, title=f"Unicode 16.0 · {name.split('-')[1].split('.')[0]}",
                homepage=pins[name]["url"],
                version="16.0.0", license_id=REFERENCE_ONLY,
                attribution="The Unicode Standard, Unicode, Inc. Citation for independently worded lessons.",
            )
    refs["glottolog-languages.csv"] = add_source(
        db, pins, "glottolog-languages.csv", title="Glottolog", homepage="https://glottolog.org/",
        version="5.2", license_id="CC-BY-4.0",
        attribution="Hammarström, Forkel, Haspelmath & Bank (2025), Glottolog 5.2.",
    )
    for name, version, title, authors, license_id in (
        ("kana-alalc.pdf", "2022", "ALA–LC Japanese Romanization Table", "Library of Congress", REFERENCE_ONLY),
        ("kana-kunrei-table.html", "1954", "日本文化厅 · ローマ字のつづり方", "Agency for Cultural Affairs, Japan", REFERENCE_ONLY),
        ("unicode-pinyin.pdf", "2011", "ALA–LC Chinese Romanization Table", "Library of Congress", REFERENCE_ONLY),
        ("ud-ja-tokenization.html", "local-snapshot", "Universal Dependencies · Japanese", "Universal Dependencies contributors; citation for independently worded lessons.", REFERENCE_ONLY),
        ("ud-zh.html", "local-snapshot", "Universal Dependencies · Chinese", "Universal Dependencies contributors; citation for independently worded lessons.", REFERENCE_ONLY),
        ("ud-ar.html", "local-snapshot", "Universal Dependencies · Arabic", "Universal Dependencies contributors; citation for independently worded lessons.", REFERENCE_ONLY),
    ):
        refs[name] = add_source(db, pins, name, title=title, homepage=pins[name]["url"], version=version,
                                license_id=license_id, attribution=authors)
    return refs


def sentence_id(language, key):
    return f"pud:{language}:{key}"


def import_pud(db, files, refs):
    orders = {}
    original = {"01": "en", "02": "de", "03": "fr", "04": "it", "05": "es"}
    for language in PUD:
        artifact = f"ud-{language}.conllu"
        order = []
        for batch in batches(pud_sentences(files[artifact]), 200):
            for key, value, reading, tokens in batch:
                order.append(key)
                # The upstream terms explicitly describe redistribution of Wikipedia text;
                # news segments have no equivalent item-level license in the release.
                if not key.startswith("w"):
                    continue
                identifier = sentence_id(language, key)
                db.execute(
                    """INSERT INTO sentences (id,language_id,text,source_revision_id,
                       contributor_attribution,external_id,text_key) VALUES (?,?,?,?,?,?,?)""",
                    (identifier, language, value, refs[artifact], "PUD upstream contributors", key, search_key(value)),
                )
                db.execute("INSERT INTO sentence_annotation VALUES (?,?,?,?,?)",
                           (identifier, "上游 UD r2.16 · 基本依存",
                            "沿用各树库维护者的标签与分词；不等同逐词翻译。合并词范围、增强依存和空节点未导入。",
                            original.get(key[1:3]), reading))
                db.executemany("INSERT INTO sentence_tokens (sentence_id,position,surface,lemma,upos,features_json) "
                               "VALUES (?,?,?,?,?,?)",
                               ((identifier, pos, surface, lemma, upos, json.dumps(feat, ensure_ascii=False))
                                for pos, surface, lemma, upos, feat, *_ in tokens))
                db.executemany("INSERT INTO sentence_token_readings VALUES (?,?,?)",
                               ((identifier, pos, translit) for pos, *_, raw in tokens
                                if (translit := latin_reading(raw))))
                db.executemany("INSERT INTO syntax_dependencies VALUES (?,?,?,?)",
                               ((identifier, pos, head or None, rel) for pos, *_, head, rel, _trans in tokens))
        if len(order) != 1000 or len(set(order)) != 1000:
            raise ValueError(f"Invalid PUD segment count for {language}: {len(order)}")
        orders[language] = order
    baseline = orders.pop("en")
    for language, order in orders.items():
        if order != baseline:
            raise ValueError(f"PUD alignment mismatch for {language}")
        source = refs[f"ud-{language}.conllu"]
        db.executemany(
            """INSERT INTO sentence_links (id,from_sentence_id,to_sentence_id,source_revision_id)
               VALUES (?,?,?,?)""",
            ((f"pud-link:{language}:{key}", sentence_id("en", key), sentence_id(language, key), source)
             for key in order if key.startswith("w")),
        )


def import_grammar(db, files, refs, lessons):
    feature_topics = defaultdict(list)
    for name, title, features in lessons["grammar_topics"]:
        db.execute("INSERT INTO grammar_topics (id,name_zh,description) VALUES (?,?,?)", (name, title, title))
        for feature in features.split():
            feature_topics[feature].append(name)
    params = {row["ID"]: row["Name"] for row in records(files["grambank-parameters.csv"])}
    codes = {row["ID"]: row["Description"] for row in records(files["grambank-codes.csv"])}
    available = {row["ID"]: row["Name"] for row in records(files["grambank-languages.csv"])}
    with DATA.joinpath("families.tsv").open(encoding="utf-8", newline="") as stream:
        languages = {row["glottocode"]: row["id"] for row in csv.DictReader(stream, delimiter="\t")
                     if row["glottocode"] in available and row["id"] != "pa"}
    # Grambank codes these two varieties separately. Keep the variety in each rule.
    languages.update({key: "pa" for key in ("panj1256", "west2386") if key in available})
    variety = {"panj1256": "pa-Guru-IN", "west2386": "pnb-Arab-PK"}
    for row in records(files[GRAMBANK]):
        key, feature, code = row["Language_ID"], row["Parameter_ID"], row["Code_ID"]
        if key not in languages or feature not in feature_topics or code not in codes:
            continue
        for topic in feature_topics[feature]:
            language = languages[key]
            rid = f"gb:{row['ID']}:{topic}"
            value = {"present": "有", "absent": "无"}.get(codes[code], codes[code])
            note = f"{feature} · {available[key]} · {params[feature]} · {value}"
            published_comment = " · ".join(filter(None, (row["Source_comment"], row["Comment"])))
            db.execute("""INSERT INTO grammar_rules VALUES (?,?,?,?,?,?)""",
                       (rid, topic, language, variety.get(key), note, refs[GRAMBANK]))
            db.execute("INSERT INTO grammar_notes VALUES (?,?,?,?,?,?,?,?)",
                       (rid, "typology", row["ID"], "Grambank 类型学编码，解释范围受原问题和调查变体限制。",
                        published_comment or None, None, None, None))
    for key, topic, lang, example, source, explanation, limit, exception, prompt, answer in lessons["grammar_lessons"]:
        rid = f"lesson:{key}"
        db.execute("INSERT INTO grammar_rules VALUES (?,?,?,NULL,?,?)", (rid, topic, lang, explanation, refs[source]))
        db.execute("INSERT INTO grammar_notes VALUES (?,?,?,?,?,?,?,?)",
                   (rid, "lesson", key, limit, exception, sentence_id(lang, example), prompt, answer))
    for lang, example, position, gloss, lesson in lessons["token_glosses"]:
        db.execute("INSERT INTO sentence_token_glosses VALUES (?,?,?,?)",
                   (sentence_id(lang, example), position, gloss, f"lesson:{lesson}"))


def script_ranges(path):
    result = defaultdict(list)
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            text = line.split("#", 1)[0].strip()
            if not text:
                continue
            points, name = map(str.strip, text.split(";"))
            first, _, last = points.partition("..")
            result[name].append((int(first, 16), int(last or first, 16)))
    return result


def read_unicode(path):
    with path.open(encoding="utf-8") as stream:
        for row in stream:
            point, name, category, _, bidi, *rest = row.rstrip("\n").split(";")
            codepoint = int(point, 16)
            if name.endswith(", First>"):
                first = codepoint
            elif name.endswith(", Last>"):
                if name.startswith(("<CJK Ideograph", "<Hangul Syllable")):
                    for assigned in range(first, codepoint + 1):
                        algorithm = (f"CJK UNIFIED IDEOGRAPH-{assigned:X}" if name.startswith("<CJK")
                                     else unicodedata.name(chr(assigned)))
                        yield (assigned, algorithm, category, bidi, None, None)
            elif category not in {"Cc", "Cs", "Co"} and not name.startswith("<"):
                upper, lower = (int(value, 16) if value else None for value in rest[-3:-1])
                yield (codepoint, name, category, bidi, upper, lower)


def import_scripts(db, files, refs, lessons):
    ranges = script_ranges(files["Scripts.txt"])
    courses_by_script = defaultdict(list)
    for cid, title, code, direction, unicode_script, overview, practice, source in lessons["script_courses"]:
        db.execute("INSERT INTO script_courses VALUES (?,?,?,?,?,?,?)",
                   (cid, title, code, direction, overview, practice, refs[source]))
        courses_by_script[unicode_script].append(cid)
    members = defaultdict(list)
    for script, courses in courses_by_script.items():
        for start, end in ranges[script]:
            for point in range(start, end + 1):
                for cid in courses:
                    if cid != "persian" or 0x0600 <= point <= 0x06FF:
                        members[point].append(cid)
    for batch in batches(read_unicode(files[UCD]), 1000):
        db.executemany("INSERT INTO script_characters VALUES (?,?,?,?,?,?)", batch)
        db.executemany("INSERT INTO script_course_characters VALUES (?,?)",
                       ((course, row[0]) for row in batch for course in members.get(row[0], ())))
    scheme_scope = "仅按本表转写单个假名或已收录的拗音；连续读法、助词、长音、促音、汉字和历史拼写须另行核对。"
    db.executemany("INSERT INTO romanization_schemes VALUES (?,?,?,?,?)", (
        ("hepburn", "修正赫本式（基本假名）", "ja", scheme_scope, refs["kana-alalc.pdf"]),
        ("kunrei1954", "训令式（1954，第一表）", "ja", scheme_scope, refs["kana-kunrei-table.html"]),
        ("pinyin", "汉语拼音（词典读法）", "cmn",
         "仅查询 CC-CEDICT 的完整汉字词形；展示词典读法及声调数字，词义和上下文可能影响读音。",
         refs["unicode-pinyin.pdf"]),
    ))
    kana = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわん"
    hepburn = ("a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no "
               "ha hi fu he ho ma mi mu me mo ya yu yo ra ri ru re ro wa n").split()
    dakuten = "がぎぐげござじずぜぞだでどばびぶべぼぱぴぷぺぽ"
    voiced = "ga gi gu ge go za ji zu ze zo da de do ba bi bu be bo pa pi pu pe po".split()
    for scheme in ("hepburn", "kunrei1954"):
        units = dict(zip(kana + dakuten, hepburn + voiced, strict=True))
        if scheme == "kunrei1954":
            units.update(dict(zip("しちつふじ", "si ti tu hu zi".split(), strict=True)))
        stems = ("ky", "sh", "ch", "ny", "hy", "my", "ry", "gy", "j", "by", "py")
        if scheme == "kunrei1954":
            stems = ("ky", "sy", "ty", "ny", "hy", "my", "ry", "gy", "zy", "by", "py")
        for ch, stem in zip("きしちにひみりぎじびぴ", stems, strict=True):
            units.update({ch + small: stem + vowel for small, vowel in zip("ゃゅょ", "auo", strict=True)})
        units.update({original.translate({ord(ch): ord(ch) + 0x60 for ch in original}): romanized
                      for original, romanized in tuple(units.items())})
        db.executemany("INSERT INTO romanization_units VALUES (?,?,?)",
                       ((scheme, original, romanized) for original, romanized in units.items()))


def import_curated(db, refs, lessons):
    for key, language, spelling, sense, note, source in lessons["root_nodes"]:
        db.execute("INSERT INTO etymology_nodes VALUES (?,?,?,?,?,?,?)",
                   (key, language, spelling, search_key(spelling), sense, note, refs[source]))
    for origin, target, kind, certainty, source, note in lessons["root_edges"]:
        db.execute("INSERT INTO etymology_edges VALUES (?,?,?,?,?,?)",
                   (origin, target, kind, certainty, refs[source], note))
    for position, (key, title, body, source, links) in enumerate(lessons["articles"], 1):
        db.execute("INSERT INTO knowledge_articles VALUES (?,?,?,?,?)", (key, position, title, body, refs[source]))
        db.executemany("INSERT INTO knowledge_article_links VALUES (?,?,?,?)",
                       ((key, page, target, title) for page, target, title in links))


def install(content, cache, pins_path=EVIDENCE / "stage4-source-pins.json",
            lessons_path=EVIDENCE / "stage4-lessons.json"):
    pins = json.loads(pins_path.read_bytes())["artifacts"]
    files = verified_files(cache, pins)
    lesson_payload = lessons_path.read_bytes()
    snapshot = stable_hash(pins, lesson_payload.decode("utf-8"))
    lessons = json.loads(lesson_payload)
    migrate(content, "content")
    install_catalog(content)
    with connect(content) as db, db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT digest FROM knowledge_snapshot WHERE id=?", (SNAPSHOT,)).fetchone()
        if existing:
            if existing[0] != snapshot:
                raise ValueError("The installed snapshot has different checksums")
            return False
        refs = register_sources(db, pins, files)
        import_pud(db, files, refs)
        import_grammar(db, files, refs, lessons)
        import_curated(db, refs, lessons)
        import_scripts(db, files, refs, lessons)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Knowledge database has a foreign key violation")
        db.execute("INSERT INTO knowledge_snapshot VALUES (?,?)", (SNAPSHOT, snapshot))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache/stage4")
    args = parser.parse_args()
    print("Installed" if install(args.data_dir / "content.sqlite3", args.cache) else "Already installed", SNAPSHOT)


if __name__ == "__main__":
    main()
