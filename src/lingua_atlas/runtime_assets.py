"""Register verified local fonts supplied with the offline data directory."""

from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

from lingua_atlas.packs import DIGEST, file_hash, read_json

FONT_FILES = (
    "NotoSansArabic-Regular.ttf",
    "NotoSansBengali-Regular.ttf",
    "NotoSansDevanagari-Regular.ttf",
    "NotoSansEthiopic-Regular.ttf",
    "NotoSansGurmukhi-Regular.ttf",
    "NotoSansTamil-Regular.ttf",
    "NotoSansTelugu-Regular.ttf",
    "NotoSansThai-Regular.ttf",
)


def register_fonts(data_directory):
    root = Path(data_directory) / "fonts"
    manifest = root / "manifest.json"
    if not manifest.is_file():
        return ()
    if manifest.is_symlink() or manifest.stat().st_size > 65536:
        raise ValueError("非法字体清单")
    meta = read_json(manifest.read_text(encoding="utf-8"))
    if not isinstance(meta, dict) or meta.get("format") != 1 or not isinstance(meta.get("fonts"), list):
        raise ValueError("未知字体清单版本")
    expected = {"NotoSansCJK-Regular.ttc", "NotoSans-Regular.ttf", *FONT_FILES}
    paths = []
    for entry in meta["fonts"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("file"), str)
                or type(entry.get("bytes")) is not int or not isinstance(entry.get("sha256"), str)
                or not DIGEST.fullmatch(entry["sha256"])):
            raise ValueError("非法字体清单条目")
        name = entry["file"]
        if name not in expected:
            raise ValueError("未知字体资源")
        expected.remove(name)
        path = root / name
        if (path.is_symlink() or not path.is_file()
                or path.stat().st_size != entry["bytes"] or not 0 < entry["bytes"] <= 50_000_000
                or file_hash(path) != entry["sha256"]):
            raise ValueError(f"本地字体资源校验失败 · {name}")
        paths.append(path)
    families = []
    for path in paths:
        family_id = QFontDatabase.addApplicationFont(str(path))
        found = QFontDatabase.applicationFontFamilies(family_id)
        if family_id < 0 or not found:
            raise ValueError(f"无法载入本地字体 · {path.name}")
        families.extend(found)
    return tuple(dict.fromkeys(families))


def configure_fonts(app, directory):
    families = register_fonts(directory)
    if families:
        font = QFont(app.font())
        preferred = ("Noto Sans", "Noto Sans CJK SC")
        font.setFamilies([family for family in preferred if family in families]
                         + [family for family in families if family not in preferred])
        app.setFont(font)
    return families
