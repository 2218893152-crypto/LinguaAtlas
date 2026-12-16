"""Offline reading materials, local imports, dictionary hints and study state."""

import csv
import hashlib
import io
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from lingua_atlas.catalog import search_key
from lingua_atlas.database import connect
from lingua_atlas.packs import stable_hash

PAGE_SIZE = 8
INPUT_LIMIT = 10_000_000
XML_LIMIT = 2_000_000
TEXT_LIMIT = 2_000
UNIT_LIMIT = 30_000
CHARS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]+")
DOTTED = re.compile(r"(?<=[。！？!?؟])\s*|(?<=[.])\s+(?=[^\W\d_])", re.UNICODE)


def _plain(text):
    return unicodedata.normalize("NFC", text).strip()


def paragraphs(text):
    """Preserve input paragraphs; split only oversized paragraphs at sentence/space boundaries."""
    for row in text.splitlines():
        line = _plain(row)
        if len(line) <= TEXT_LIMIT:
            if line:
                yield line
            continue
        for segment in DOTTED.split(line):
            while len(segment) > TEXT_LIMIT:
                at = segment.rfind(" ", 0, TEXT_LIMIT + 1)
                if at <= 0:
                    at = TEXT_LIMIT
                yield segment[:at].strip()
                segment = segment[at:].lstrip()
            if segment.strip():
                yield segment.strip()


def _xml(zipfile, name):
    info = zipfile.getinfo(name)
    if info.file_size > XML_LIMIT:
        raise ValueError("EPUB 单个文档过大")
    text = zipfile.read(info)
    # A plain HTML doctype is harmless. Internal subsets and external DTDs are disallowed.
    text = re.sub(br"<!DOCTYPE[ \t]+html[ \t]*>", b"", text, flags=re.IGNORECASE)
    if b"<!DOCTYPE" in text.upper() or b"<!ENTITY" in text.upper() or b"\x00" in text:
        raise ValueError("EPUB 只接受不含实体声明的 UTF-8 文档")
    return ElementTree.fromstring(text)


def _zip_path(base, href):
    url = urlsplit(href)
    part = unquote(url.path)
    if url.scheme or url.netloc or "\\" in part or "\0" in part:
        raise ValueError("EPUB 包含外部路径")
    path = PurePosixPath(part)
    if path.is_absolute() or ".." in path.parts or part == "":
        raise ValueError("EPUB 包含无效章节路径")
    return (base / path).as_posix()


def _elements(root, name):
    return (node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == name)


def epub_paragraphs(raw):
    """Read DRM-free XHTML in EPUB spine order, treating all markup as local plain text."""
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > 2000 or sum(info.file_size for info in members) > INPUT_LIMIT * 4:
                raise ValueError("EPUB 解压后的内容过大")
            if len({item.filename for item in members}) != len(members):
                raise ValueError("EPUB 包内存在重名文件")
            if "META-INF/encryption.xml" in archive.namelist():
                raise ValueError("EPUB 包中存在加密项，需提供有权使用的无加密版本")
            if archive.getinfo("mimetype").file_size != 20 or archive.read("mimetype") != b"application/epub+zip":
                raise ValueError("EPUB 类型声明无效")
            package_path = _zip_path(PurePosixPath(), next(_elements(
                _xml(archive, "META-INF/container.xml"), "rootfile")).attrib["full-path"])
            package = _xml(archive, package_path)
            base = PurePosixPath(package_path).parent
            items = {item.get("id"): item.get("href") for item in _elements(package, "item")
                     if item.get("media-type") == "application/xhtml+xml"}
            for reference in _elements(package, "itemref"):
                href = items.get(reference.get("idref"))
                if not href:
                    continue
                root = _xml(archive, _zip_path(base, href))
                chapter = next(_elements(root, "body"))
                for parent in chapter.iter():
                    for child in tuple(parent):
                        if child.tag.rsplit("}", 1)[-1] in {"script", "style", "iframe", "object", "svg"}:
                            parent.remove(child)
                blocks = [node for node in chapter.iter() if node.tag.rsplit("}", 1)[-1] in {
                    "p", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd",
                }]
                for node in blocks or [chapter]:
                    yield from paragraphs("".join(node.itertext()))
    except (BadZipFile, ElementTree.ParseError, KeyError, StopIteration, RuntimeError) as error:
        raise ValueError("无法读取 EPUB 的容器、目录或 XHTML 正文") from error


def delimited_rows(rows):
    for row in rows:
        if None in row or any(value is None for value in row.values()):
            raise ValueError("分隔文本的某行与表头列数不符")
        yield row["group"], row["language"], row.get("variety"), row["text"]


def import_reading(paths, file, language, *, licensed):
    if not licensed:
        raise ValueError("需要确认有权在本机导入该文本")
    suffix = file.suffix.lower()
    if suffix not in {".txt", ".csv", ".tsv", ".epub"}:
        raise ValueError("请选择 TXT、CSV、TSV 或 EPUB")
    with file.open("rb") as stream:
        raw = stream.read(INPUT_LIMIT + 1)
    if not raw or len(raw) > INPUT_LIMIT:
        raise ValueError("文本为空或超过 10 MB")
    with connect(paths.content, readonly=True) as db:
        codes = {r[0] for r in db.execute("SELECT id FROM languages")}
        tags = {r[0].casefold(): r[1] for r in db.execute("SELECT tag,language_id FROM language_varieties")}
    if language not in codes:
        raise ValueError("请选择目录中的语言")
    grouped = suffix in {".csv", ".tsv"}
    method = "采用文件中明确提供的对齐组" if grouped else "仅提取单语段落，保留文件章节顺序"
    if suffix == ".epub":
        source = ((str(n), language, None, txt) for n, txt in enumerate(epub_paragraphs(raw), 1))
    else:
        try:
            text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        except UnicodeError as error:
            raise ValueError("文本编码须为 UTF-8 或带 BOM 的 UTF-16") from error
        if grouped:
            rows = csv.DictReader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ",", strict=True)
            if rows.fieldnames not in (["group", "language", "text"], ["group", "language", "variety", "text"]):
                raise ValueError("表头须为 group,language,text 或 group,language,variety,text")
            source = delimited_rows(rows)
        else:
            source = ((str(n), language, None, txt) for n, txt in enumerate(paragraphs(text), 1))
    digest = hashlib.sha256(raw).hexdigest()
    identifier = "private-read:" + stable_hash(suffix, language if not grouped else "", digest)[:32]
    groups, seen = {}, set()
    with connect(paths.user) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM reading_imports WHERE id=?", (identifier,)).fetchone():
            return identifier
        db.execute("INSERT INTO reading_imports (id,title,format,sha256,method) VALUES (?,?,?,?,?)",
                   (identifier, file.stem[:240], suffix[1:].upper(), digest, method))
        try:
            for i, (anchor, code, tag, excerpt) in enumerate(source, 1):
                value = _plain(excerpt or "")
                anchor, code = (anchor or "").strip(), (code or "").strip()
                tag = (tag or "").strip() or None
                if (i > UNIT_LIMIT or not 0 < len(anchor) <= 120 or code not in codes or not value
                        or len(value) > TEXT_LIMIT or "\x00" in value or "\x00" in anchor
                        or (tag and tags.get(tag.casefold()) != code)):
                    raise ValueError(f"第 {i} 条文本、语言或对齐编号无效")
                pair = (anchor, code)
                if pair in seen:
                    raise ValueError(f"第 {i} 条重复使用同一语言和对齐组")
                seen.add(pair)
                position = groups.setdefault(anchor, len(groups) + 1)
                db.execute("INSERT INTO reading_import_units VALUES (?,?,?,?,?,?)",
                           (identifier, position, code, tag, anchor, value))
        except csv.Error as error:
            raise ValueError("CSV 或 TSV 引号格式有误") from error
        if not seen:
            raise ValueError("文件中没有可导入的正文")
    return identifier


def library(paths):
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        official = [dict(row) for row in content.execute("""SELECT id,title,category FROM reading_collections c WHERE EXISTS
            (SELECT 1 FROM reading_units u WHERE u.collection_id=c.id) ORDER BY id""")]
        private = [dict(row) for row in user.execute(
            "SELECT id,title,'私人' AS category FROM reading_imports ORDER BY added_at DESC,id LIMIT 500")]
    return official + private


def reading_book(paths, identifier):
    private = identifier.startswith("private-read:")
    with connect(paths.user if private else paths.content, readonly=True) as db:
        parent = "reading_imports" if private else "reading_collections"
        units = "reading_import_units" if private else "reading_units"
        book = db.execute(f"SELECT * FROM {parent} WHERE id=?", (identifier,)).fetchone()
        if not book:
            return None
        rows = db.execute(f"SELECT language_id,max(position) FROM {units} WHERE collection_id=? GROUP BY language_id",
                          (identifier,)).fetchall()
        if not rows:
            return None
        return {**dict(book), "languages": [row[0] for row in rows],
                "total": max((row[1] for row in rows), default=1), "private": private}


def position(paths, identifier):
    with connect(paths.user, readonly=True) as db:
        row = db.execute("SELECT position FROM reading_progress WHERE collection_id=?", (identifier,)).fetchone()
    return row[0] if row else 1


def save_position(paths, identifier, value):
    with connect(paths.user) as db, db:
        db.execute("""INSERT INTO reading_progress VALUES (?,?) ON CONFLICT(collection_id) DO UPDATE SET
                   position=excluded.position""", (identifier, value))


def mastery(user, sense_id):
    row = user.execute("SELECT state_json FROM study_records WHERE content_type='sense' AND content_id=?",
                       (sense_id,)).fetchone()
    return _mastery_level(row[0]) if row else 0


def _mastery_level(payload):
    state = json.loads(payload)
    value = state.get("mastery", 0) if isinstance(state, dict) else 0
    return value if type(value) is int and 0 <= value <= 3 else 0


def set_mastery(user, sense_id, level):
    if type(level) is not int or not 0 <= level <= 3:
        raise ValueError("掌握度必须在 0 到 3 之间")
    with user:
        user.execute("""INSERT INTO study_records VALUES (?,?,?,?,json_object('mastery',?))
                      ON CONFLICT(content_type,content_id) DO UPDATE SET
                      state_json=json_set(CASE WHEN json_type(study_records.state_json)='object'
                        THEN study_records.state_json ELSE json_object('prior',json(study_records.state_json))
                        END,'$.mastery',?)""",
                     ("study:" + stable_hash("sense", sense_id), "sense", sense_id,
                      datetime.now(timezone.utc).isoformat(), level, level))


def _text_tokens(text):
    """Reversible Unicode spans. Preserve combining marks with their preceding letters."""
    start = 0
    while start < len(text):
        if not text[start].isalpha():
            start += 1
            continue
        cjk = CHARS.fullmatch(text[start]) is not None
        end = start + 1
        while end < len(text):
            char = text[end]
            if unicodedata.category(char).startswith("M"):
                end += 1
            elif char.isalpha() and (CHARS.fullmatch(char) is not None) == cjk:
                end += 1
            elif (not cjk and char in "'’-" and end + 1 < len(text) and text[end + 1].isalpha()
                  and not CHARS.fullmatch(text[end + 1])):
                end += 1
            else:
                break
        yield start, end
        start = end


def lexical_annotations(content, user, language, text):
    ranges = list(_text_tokens(text))
    terms = set()
    for start, end in ranges:
        surface = text[start:end]
        if CHARS.fullmatch(surface):
            terms.update(search_key(text[i:j]) for i in range(start, end)
                         for j in range(i + 1, min(i + 8, end) + 1))
        else:
            terms.add(search_key(surface))
    found = {}
    keys = sorted(terms)
    for offset in range(0, len(keys), 300):
        batch = keys[offset:offset + 300]
        slots = ",".join("?" for _ in batch)
        rows = content.execute(f"""SELECT lemma_key,id FROM lexemes WHERE language_id=? AND lemma_key IN ({slots})
                                    UNION SELECT w.form_key,w.lexeme_id FROM word_forms w INDEXED BY word_forms_lookup
                                    CROSS JOIN lexemes l ON l.id=w.lexeme_id WHERE w.form_key IN ({slots}) AND l.language_id=?
                                    ORDER BY 1,2""", (language, *batch, *batch, language))
        for key, lexeme in rows:
            found.setdefault(key, set()).add(lexeme)
    level_by_lexeme = _lexeme_levels(content, user, sorted({value for items in found.values() for value in items}))
    for start, end in ranges:
        cjk = CHARS.fullmatch(text[start:end]) is not None
        while start < end:
            stop = end if not cjk else next(
                (stop for stop in range(min(start + 8, end), start, -1) if search_key(text[start:stop]) in found),
                start + 1,
            )
            key = search_key(text[start:stop])
            choices = found.get(key, ())
            yield start, stop, max((level_by_lexeme.get(i, 0) for i in choices), default=0)
            start = stop


def _lexeme_levels(content, user, lexemes):
    """Read only study records for possible local matches on the current page."""
    matches, levels = {}, {}
    for offset in range(0, len(lexemes), 300):
        batch = lexemes[offset:offset + 300]
        args = ",".join("?" for _ in batch)
        matches.update(content.execute(f"SELECT id,lexeme_id FROM senses WHERE lexeme_id IN ({args})", batch))
    keys = list(matches)
    for offset in range(0, len(keys), 300):
        batch = keys[offset:offset + 300]
        args = ",".join("?" for _ in batch)
        for sense, state in user.execute(
            f"SELECT content_id,state_json FROM study_records WHERE content_type='sense' AND content_id IN ({args})",
            batch,
        ):
            lexeme = matches[sense]
            levels[lexeme] = max(levels.get(lexeme, 0), _mastery_level(state))
    return levels


def reading_page(paths, identifier, start, languages):
    book = reading_book(paths, identifier)
    if not book:
        return None, []
    start = max(1, min(start, book["total"]))
    end = start + PAGE_SIZE
    with connect(paths.content, readonly=True) as content, connect(paths.user, readonly=True) as user:
        if book["private"]:
            records = user.execute("""SELECT *,NULL AS sentence_id,NULL AS source_name,NULL AS license_id,NULL AS homepage,
                                           NULL AS attribution,NULL AS upstream_version
                                      FROM reading_import_units WHERE collection_id=? AND position>=? AND position<?
                                      ORDER BY position,language_id""", (identifier, start, end))
        else:
            records = content.execute(
                """SELECT u.position,u.language_id,u.anchor,s.id AS sentence_id,s.variety_tag,s.text,
                          src.name AS source_name,src.homepage,r.license_id,r.attribution,r.upstream_version
                   FROM reading_units u JOIN sentences s ON u.sentence_id=s.id
                   JOIN source_revisions r ON r.id=s.source_revision_id JOIN sources src ON src.id=r.source_id
                   WHERE u.collection_id=? AND u.position>=? AND u.position<? ORDER BY u.position,u.language_id""",
                (identifier, start, end),
            )
        return book, [{**dict(row), "words": list(lexical_annotations(content, user, row["language_id"], row["text"]))}
                      for row in records if row["language_id"] in languages]


def phonetics(path, language=None):
    with connect(path, readonly=True) as db:
        return [dict(row) for row in db.execute(
            """SELECT l.*,s.name AS source_name,s.homepage,r.artifact_url,r.license_id
               FROM phonetics_lessons l JOIN source_revisions r ON r.id=l.source_revision_id
               JOIN sources s ON s.id=r.source_id WHERE (? IS NULL OR language_id=?) ORDER BY id""",
            (language, language),
        )]
