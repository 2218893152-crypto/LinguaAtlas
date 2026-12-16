"""Install the built-in language catalog and expose bounded catalog queries."""

import csv
import unicodedata
from pathlib import Path

from lingua_atlas.database import DATA, connect


def search_key(value: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def install_catalog(path: Path):
    with DATA.joinpath("scripts.tsv").open(encoding="utf-8", newline="") as script_file:
        scripts = list(csv.reader(script_file, delimiter="\t"))
    with DATA.joinpath("languages.tsv").open(encoding="utf-8", newline="") as language_file:
        languages = list(csv.reader(language_file, delimiter="\t"))
    # A complete catalog is immutable here; startup can leave it open read-only.
    required = {
        "SELECT code FROM scripts": {row[0].casefold() for row in scripts},
        "SELECT id FROM languages": {row[0] for row in languages},
        "SELECT tag FROM language_varieties": {
            variant.split(",", 1)[0].casefold() for row in languages for variant in row[-1].split(";")
        },
    }
    with connect(path, readonly=True) as db:
        if all(keys <= {row[0].casefold() for row in db.execute(query)} for query, keys in required.items()):
            return
    with connect(path) as db, db:
        db.executemany(
            "INSERT INTO scripts VALUES (?, ?, ?) ON CONFLICT(code) DO NOTHING", scripts
        )
        for position, row in enumerate(languages, start=1):
            language_id, iso639_3, name, native, tier, description, variants = row
            db.execute(
                """INSERT INTO languages
                   (id, position, name_zh, native_name, iso639_3, tier, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                (language_id, position, name, native, iso639_3, tier, description),
            )
            for variant in variants.split(";"):
                tag, script, label, *qualifiers = variant.split(",")
                region, period = (qualifiers + [None, None])[:2]
                db.execute(
                    """INSERT INTO language_varieties
                       (tag, language_id, script_code, name_zh, region, period)
                       VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(tag) DO NOTHING""",
                    (tag, language_id, script, label, region or None, period),
                )


def list_languages(db):
    return db.execute(
        "SELECT id, position, name_zh, tier FROM languages ORDER BY position LIMIT 500"
    ).fetchall()


def language_details(db, language_id):
    language = db.execute("SELECT * FROM languages WHERE id = ?", (language_id,)).fetchone()
    if language is None:
        raise LookupError(language_id)
    varieties = db.execute(
        """SELECT v.tag, v.name_zh, v.region, v.period, s.name_zh AS script, s.direction
           FROM language_varieties v JOIN scripts s ON s.code = v.script_code
           WHERE v.language_id = ? ORDER BY v.tag LIMIT 100""",
        (language_id,),
    ).fetchall()
    return language, varieties


def sample_rows(db, language_id, *, limit=10):
    if not 1 <= limit <= 50:
        raise ValueError("Preview limit must be between 1 and 50")
    return db.execute(
        """SELECT l.lemma, s.gloss, p.transcription, u.name AS source_name,
                  n.name AS license_name, n.url AS license_url, COALESCE(r.attribution,n.attribution) AS attribution, r.upstream_version
           FROM lexemes l
           JOIN senses s ON s.lexeme_id = l.id AND s.ordinal = 1
           JOIN source_revisions r ON r.id = l.source_revision_id
           JOIN sources u ON u.id = r.source_id
           JOIN licenses n ON n.id = r.license_id
           LEFT JOIN pronunciations p ON p.lexeme_id = l.id AND p.notation = 'pinyin'
           WHERE l.language_id = ? AND u.id = 'cc-cedict'
           ORDER BY l.lemma_key, l.id LIMIT ?""",
        (language_id, limit),
    ).fetchall()
