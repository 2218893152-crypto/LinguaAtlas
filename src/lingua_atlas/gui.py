"""Desktop application entry point."""

import argparse
import logging
import os
import sqlite3
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from lingua_atlas.database import DatabasePaths, initialize
from lingua_atlas.offline_seed import install_seed
from lingua_atlas.runtime_assets import configure_fonts
from lingua_atlas.workbench_ui import Workbench


def configure_logging(directory):
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "lingua-atlas.log", maxBytes=262144,
                                  backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger(__name__)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return logger


def smoke_test(app, window, screenshot=None):
    original = window.active_page
    window.navigate("languages", keep_history=True)
    catalog = window.catalog
    app.processEvents()
    if not window.isVisible() or catalog.language_list.count() != 38:
        raise RuntimeError("Expected a visible window with all 38 languages")
    catalog.filter_box.setText("埃及")
    app.processEvents()
    if (catalog.language_list.count() != 1 or catalog.native_label is None
            or catalog.native_label.layoutDirection() != Qt.LayoutDirection.RightToLeft):
        raise RuntimeError("Catalog filtering or RTL rendering setup failed")
    catalog.filter_box.setText("无匹配筛选项")
    if catalog.language_list.count() != 0:
        raise RuntimeError("Empty catalog filtering failed")
    catalog.filter_box.clear()
    if catalog.language_list.count() != 38:
        raise RuntimeError("Clearing the catalog filter failed")
    window.navigate(original, keep_history=True)
    window.queries.pool.waitForDone()
    app.processEvents()
    if screenshot is not None and not window.grab().save(str(screenshot)):
        raise RuntimeError("Cannot save desktop smoke-test screenshot")


def prepare_profile(app, directory, seed, *, quiet):
    if seed is None or (directory / "content.sqlite3").exists():
        return
    if quiet:
        install_seed(seed, directory)
        return
    progress = QProgressDialog("正在从本地安装学习资料…", "", 0, 100)
    progress.setWindowTitle("Lingua Atlas")
    progress.setCancelButton(None)
    progress.setAutoClose(False)
    progress.setMinimumDuration(350)

    def show_copied(copied, total):
        percent = copied * 100 // total
        if percent != progress.value():
            progress.setValue(percent)
            app.processEvents()

    try:
        install_seed(seed, directory, show_copied)
    finally:
        progress.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lingua Atlas · 语言图谱")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--seed-dir", type=Path, help="verified offline content directory for a fresh profile")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args(argv)
    if args.screenshot and not args.smoke_test:
        parser.error("--screenshot requires --smoke-test")
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Lingua Atlas")
    app.setOrganizationName("Lingua Atlas")
    app.setStyle("Fusion")
    default_directory = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        proposed = Path(os.environ["LOCALAPPDATA"]) / "LinguaAtlas"
        if (proposed / "user.sqlite3").is_file() or not (default_directory / "user.sqlite3").exists():
            default_directory = proposed
    directory = args.data_dir or default_directory
    seed = args.seed_dir
    if seed is None and sys.platform == "win32" and getattr(sys, "frozen", False):
        seed = Path(sys.executable).resolve().parent / "offline-data"
    try:
        logger = configure_logging(directory)
        prepare_profile(app, directory, seed, quiet=args.smoke_test)
        paths = DatabasePaths.in_directory(directory)
        initialize(paths)
        configure_fonts(app, directory if seed is None or (directory / "fonts/manifest.json").is_file() else seed)
        window = Workbench(paths)
        window.show()
        if not args.smoke_test:
            window.backup_on_start()
        if args.smoke_test:
            smoke_test(app, window, args.screenshot)
            window.close()
            app.processEvents()
            logger.info("Desktop smoke test passed")
            return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        logging.getLogger(__name__).error("Startup failed (%s)", type(error).__name__)
        if args.smoke_test:
            if sys.stderr is not None:
                print(str(error), file=sys.stderr)
        else:
            QMessageBox.critical(None, "Lingua Atlas", f"无法打开本地资料目录。\n{error}")
        return 1
    try:
        return app.exec()
    finally:
        window.queries.shutdown()
