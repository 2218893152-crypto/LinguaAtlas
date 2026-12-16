"""Three-column home, navigation and offline vocabulary workbench."""

from functools import partial
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLineEdit, QMainWindow,
    QMessageBox, QSizePolicy, QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QWidget,
)

from lingua_atlas.appearance import THEMES, apply_theme
from lingua_atlas.catalog import list_languages, search_key
from lingua_atlas.catalog_ui import LanguageDirectory
from lingua_atlas.compare_ui import ComparisonPage
from lingua_atlas.database import SCHEMA_VERSIONS, connect
from lingua_atlas.dictionary_ui import AnnotationDialog, DictionaryPage, Inspector, SensePicker
from lingua_atlas.knowledge import source_for_course
from lingua_atlas.learning import home_overview, pin_sense
from lingua_atlas.learning_storage import automatic_backup
from lingua_atlas.learning_ui import StudyPage
from lingua_atlas.knowledge_ui import GrammarPage, ParallelPage, PediaPage, RootsPage, ScriptPage, STAGE4_PAGES
from lingua_atlas.packs import install_pack, load_pack, uninstall_pack
from lingua_atlas.personal import import_glossary
from lingua_atlas.reading import set_mastery
from lingua_atlas.reading_ui import PhoneticsPage, ReaderPage
from lingua_atlas.speech import SpeechRequest
from lingua_atlas.speech_ui import SpeechBar
from lingua_atlas.ui_common import Queries, button, cell, choose, clear, combo, label, panel, scroll, shortcut, table
from lingua_atlas.workbench_data import (
    Lookup, combinations, families, mark_recent, read_entry, read_history, read_setting, run_lookup,
    save_annotation, save_combination, save_setting, set_correspondence,
)

PAGES = (
    ("home", "首页"), ("languages", "我的语言"), ("compare", "多语言对照"),
    ("dictionary", "词汇词典"), ("topics", "主题词汇"), *STAGE4_PAGES,
    ("reader", "平行阅读"), ("phonetics", "发音教学"), ("study", "学习与练习"), ("private", "私人词表"), ("packs", "语言包管理"),
    ("settings", "设置"),
)
STUDY_NAV = {"cards": "学习卡片", "practice": "专项测试", "review": "错题与复习", "statistics": "学习统计"}


def local_counts(path):
    with connect(path, readonly=True) as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table_name}").fetchone()[0]
                     for table_name in ("lexemes", "senses", "language_packs"))


def installed_packs(path):
    with connect(path, readonly=True) as db:
        return [dict(row) for row in db.execute(
            """SELECT p.id,p.version,m.installed_bytes,
                      (SELECT group_concat(language_id, ' · ') FROM (
                         SELECT language_id FROM language_pack_members WHERE pack_id=p.id ORDER BY language_id
                       )) AS languages,
                      (SELECT group_concat(license_id, ', ') FROM (
                         SELECT DISTINCT r.license_id FROM pack_sources ps
                         JOIN source_revisions r ON r.source_id=ps.source_id
                         WHERE ps.pack_id=p.id ORDER BY r.license_id
                       )) AS licenses
               FROM language_packs p
               JOIN pack_manifests m ON m.pack_id=p.id ORDER BY p.id"""
        )]


def install_from_directory(paths, directory, digest, staging):
    pack = load_pack(Path(directory), expected_sha256=digest or None)
    return pack.manifest["id"], install_pack(paths, pack, staging)


class Workbench(QMainWindow):
    def __init__(self, paths):
        super().__init__()
        self.paths = paths
        self.setWindowTitle("Lingua Atlas · 语言图谱")
        self.resize(1390, 840)
        self.setMinimumSize(920, 610)
        self.active_page = ""
        self.appearance = self.setting("appearance", "light")
        if self.appearance not in THEMES:
            self.appearance = "light"
        self.detail_hidden = False
        self.context = None
        self.queries = Queries(self)
        self.package_busy = False
        self.personal_busy = False
        self.deferred_settings = {}
        self.deferred_recent = {}
        with connect(paths.content, readonly=True) as db:
            self.languages = {row["id"]: row["name_zh"] for row in list_languages(db)}
            self.topic_rows = [dict(row) for row in db.execute(
                "SELECT id,label_zh,parent_id FROM vocabulary_topics ORDER BY parent_id,label_zh,id"
            )]
        self.family_rows = families()
        root = QWidget()
        self.setCentralWidget(root)
        chrome = panel(root, (0, 0, 0, 0), 0)
        banner = QFrame(objectName="topbar")
        top = QHBoxLayout(banner)
        top.setContentsMargins(24, 12, 20, 12)
        top.setSpacing(12)
        top.addWidget(label("Lingua Atlas", "brand"))
        top.addWidget(label("语言图谱", "subtle"))
        top.addSpacing(28)
        self.global_search = QLineEdit(placeholderText="全局搜索词条或词形   Ctrl+L", objectName="globalSearch")
        self.global_search.setAccessibleName("全局搜索")
        self.global_search.setMaxLength(256)
        self.global_search.setClearButtonEnabled(True)
        self.global_search.returnPressed.connect(self.search_global)
        top.addWidget(self.global_search, 1)
        top.addWidget(button("搜索", self.search_global, primary=True))
        self.details_button = button("折叠详情", self.toggle_inspector)
        top.addWidget(self.details_button)
        chrome.addWidget(banner)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setAccessibleName("导航、工作区及详情区域")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(1)
        chrome.addWidget(self.splitter, 1)
        sidebar = QFrame(objectName="sidebar")
        sidebar.setMinimumWidth(154)
        sidebar.setMaximumWidth(185)
        nav = panel(sidebar, (8, 10, 8, 10), 2)
        self.nav = {}
        for page, title in PAGES:
            action = button(title, partial(self.navigate, page))
            action.setCheckable(True)
            nav.addWidget(action)
            self.nav[page] = action
            if page == "study":
                for key, text in STUDY_NAV.items():
                    item = button(text, partial(self.open_study_nav, key))
                    item.setCheckable(True)
                    item.setContentsMargins(8, 0, 0, 0)
                    self.nav[key] = item
                    nav.addWidget(item)
        nav.addStretch(1)
        nav.addWidget(label("本地词库 · 离线", "subtle"))
        navigation = self.navigation = scroll(sidebar)
        navigation.setMinimumWidth(154)
        navigation.setMaximumWidth(185)
        navigation.setFrameShape(QFrame.Shape.NoFrame)
        navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.splitter.addWidget(navigation)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.stack.setAccessibleName("工作区")
        self.splitter.addWidget(self.stack)
        self.home = self.build_home()
        self.catalog = LanguageDirectory(paths)
        self.compare_page = ComparisonPage(self, self.setting("comparison", {}))
        options = [(row["id"], ("　" if row["parent_id"] else "") + row["label_zh"]) for row in self.topic_rows]
        self.dictionary = DictionaryPage(paths, self.languages, self.family_rows, options, self.queries)
        self.dictionary.configure(**self.setting("lookup", {}))
        self.dictionary.entry_requested.connect(self.inspect)
        self.dictionary.preferences_changed.connect(partial(self.set_setting, "lookup"))
        self.topics = self.build_topics()
        self.roots_page, self.grammar_page = RootsPage(self), GrammarPage(self)
        self.script_page, self.parallel_page, self.pedia_page = ScriptPage(self), ParallelPage(self), PediaPage(self)
        self.knowledge_pages = dict(zip((key for key, _ in STAGE4_PAGES), (
            self.roots_page, self.grammar_page, self.script_page, self.parallel_page, self.pedia_page
        ), strict=True))
        self.reader = ReaderPage(self)
        self.phonetics = PhoneticsPage(self)
        self.study = StudyPage(self)
        self.private = DictionaryPage(paths, self.languages, self.family_rows, (), self.queries, private=True)
        self.private.entry_requested.connect(self.inspect)
        self.import_button = button("导入词表", self.import_personal, primary=True)
        self.private.actions.addWidget(self.import_button)
        self.packs = self.build_packs()
        self.pages = dict(zip((key for key, _ in PAGES),
                              (self.home, self.catalog, self.compare_page, self.dictionary,
                               self.topics, *self.knowledge_pages.values(), self.reader, self.phonetics,
                               self.study, self.private, self.packs, self.build_settings()), strict=True))
        for widget in self.pages.values():
            self.stack.addWidget(widget)

        self.inspector_frame = QFrame(objectName="inspector")
        self.inspector_frame.setAccessibleName("词条详情和来源")
        self.inspector_frame.setMinimumWidth(250)
        self.inspector_frame.setMaximumWidth(435)
        right = panel(self.inspector_frame, (0, 0, 0, 0), 0)
        self.inspector = Inspector(self)
        right.addWidget(self.inspector, 1)
        self.splitter.addWidget(self.inspector_frame)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([168, 865, 350])
        self.speech = SpeechBar(self)
        chrome.addWidget(self.speech)
        footer = QFrame(objectName="topbar")
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(18, 6, 18, 6)
        self.status = label("", "subtle", wrap=True)
        foot.addWidget(self.status, 1)
        foot.addWidget(label(f"内容库 v{SCHEMA_VERSIONS['content']}  ·  用户库 v{SCHEMA_VERSIONS['user']}", "caption"))
        chrome.addWidget(footer)
        self.keys = [
            shortcut(self, "Ctrl+L", self.global_search.setFocus),
            shortcut(self, "Ctrl+1", partial(self.navigate, "home")),
            shortcut(self, "Ctrl+2", partial(self.navigate, "dictionary")),
            shortcut(self, "Ctrl+3", partial(self.navigate, "compare")),
            shortcut(self, "Ctrl+H", self.mask_shortcut),
            shortcut(self, "F4", self.toggle_inspector),
            shortcut(self, "F6", self.focus_next_region),
            shortcut(self, "Ctrl+,", partial(self.navigate, "settings")),
        ]
        self.set_appearance(self.appearance, persist=False)
        self.navigate(self.setting("page", "home"), keep_history=True)

    def build_settings(self):
        page = QWidget()
        box = panel(page)
        box.addWidget(label("设置", "pageTitle"))
        box.addWidget(label("外观", "section"))
        self.theme_selection = combo((("light", "浅色"), ("dark", "深色")), "界面主题")
        choose(self.theme_selection, self.appearance)
        self.theme_selection.currentIndexChanged.connect(
            lambda _: self.set_appearance(self.theme_selection.currentData()))
        box.addWidget(self.theme_selection, 0, Qt.AlignmentFlag.AlignLeft)
        box.addWidget(label("键盘", "section"))
        box.addWidget(label("Ctrl+L 全局搜索 · Ctrl+1 首页 · Ctrl+2 词典 · Ctrl+3 对照\n"
                            "Ctrl+H 对照遮盖 · F4 展开或折叠详情 · F6 切换焦点区域\n"
                            "Tab 或 Shift+Tab 移动焦点 · 回车或空格激活控件", wrap=True))
        box.addWidget(label("本地资料目录", "section"))
        box.addWidget(label(str(self.paths.user.parent), wrap=True, direction_text="/"))
        box.addStretch()
        return page

    def set_appearance(self, theme, *, persist=True):
        self.appearance = theme
        apply_theme(QApplication.instance(), theme)
        self.reader.draw()
        self.study.plot.update()
        if persist:
            self.set_setting("appearance", theme)

    def open_study_nav(self, key):
        self.navigate("study", load=False)
        if key == "cards":
            self.study.open_mode("card")
        else:
            self.study.tabs.setCurrentIndex({"practice": 1, "review": 2, "statistics": 3}[key])
        self.study.refresh_tab()
        for entry in ("study", *STUDY_NAV):
            self.nav[entry].setChecked(entry == key)
        self.navigation.ensureWidgetVisible(self.nav[key])

    def focus_next_region(self):
        regions = [(self.global_search, self.global_search),
                   (self.navigation, self.nav.get(self.active_page, self.nav["home"])),
                   (self.stack, None)]
        if self.inspector_frame.isVisible():
            regions.append((self.inspector_frame, None))
        focused = QApplication.focusWidget()
        index = next((i for i, (root, _focus) in enumerate(regions)
                      if root is focused or root.isAncestorOf(focused)), -1) if focused else -1
        for offset in range(1, len(regions) + 1):
            root, target = regions[(index + offset) % len(regions)]
            target = target or next((item for item in root.findChildren(QWidget)
                                     if item.isVisible() and item.isEnabled()
                                     and item.focusPolicy() & Qt.FocusPolicy.TabFocus), None)
            if target is not None:
                target.setFocus(Qt.FocusReason.TabFocusReason)
                break

    def setting(self, key, default):
        with connect(self.paths.user, readonly=True) as db:
            value = read_setting(db, key, default)
        return value if isinstance(value, type(default)) else default

    def set_setting(self, key, value):
        if self.user_import_pending():
            self.deferred_settings[key] = value
            return
        with connect(self.paths.user) as db:
            save_setting(db, key, value)

    def saved_combinations(self):
        with connect(self.paths.user, readonly=True) as db:
            return combinations(db)

    def store_combination(self, title, state):
        if not self.allow_user_edit():
            return False
        try:
            with connect(self.paths.user) as db:
                save_combination(db, title, state)
        except ValueError as error:
            QMessageBox.warning(self, "语言组合", str(error))
            return False
        return True

    def delete_combination(self, title):
        if not self.allow_user_edit():
            return
        with connect(self.paths.user) as db, db:
            db.execute("DELETE FROM workbench_combinations WHERE name=?", (title,))

    def navigate(self, page, *, keep_history=False, load=True):
        if page not in self.pages:
            page = "home"
        previous = self.active_page
        self.active_page = page
        self.stack.setCurrentWidget(self.pages[page])
        for key, action in self.nav.items():
            action.setChecked(key == page)
        self.navigation.ensureWidgetVisible(self.nav[page])
        if previous != page:
            self.queries.invalidate("inspector")
            self.queries.invalidate("reader-dictionary")
            self.context = None
            self.inspector.message("选择词条查看独立义项和来源。")
        self.update_inspector()
        if not keep_history:
            self.set_setting("page", page)
        if not load:
            return
        if page == "home":
            self.refresh_home()
        elif page == "compare":
            self.compare_page.request()
        elif page in {"dictionary", "private"}:
            lookup = self.pages[page]
            if lookup.active_request is None or self.status.text() == "语言包已更新":
                lookup.run()
            elif lookup.rows:
                row = max(0, lookup.results.currentRow())
                self.inspect(lookup.rows[row]["id"], "")
        elif page == "packs":
            self.refresh_packs()
        elif page == "reader":
            self.reader.load()
        elif page == "phonetics":
            self.phonetics.load()
        elif page == "study":
            self.study.refresh_tab()
        elif page in self.knowledge_pages:
            self.knowledge_pages[page].load()

    def choose_language(self, title, question):
        items = list(self.languages.values())
        chosen, accepted = QInputDialog.getItem(self, title, question, items, 0, False)
        return (next(code for code, name in self.languages.items() if name == chosen), True) if accepted else (None, False)

    def reading_lookup(self, language, word):
        self.detail_hidden = False
        self.update_inspector()
        self.queries.invalidate("inspector")
        self.inspector.message("正在词典中查找此词形…")
        request = Lookup(word, (language,), "exact")
        self.queries.request("reader-dictionary", partial(run_lookup, self.paths, request),
                             partial(self.reading_found, language, word))

    def reading_found(self, language, word, response, error):
        self.inspector.message(error or "本地词典暂无该词形。")
        if response and response[0]:
            row = min(response[0], key=lambda item: (item["lemma"] != word,
                                                     search_key(item["lemma"]) != search_key(word)))
            self.inspect(row["id"], context={"reader_lookup": (language, word)})

    def reading_mastery(self, sense, level):
        if self.allow_user_edit():
            with connect(self.paths.user) as db:
                set_mastery(db, sense, level)
            self.reader.request()

    def speak_term(self, row, *, slow=False):
        self.speech.start([SpeechRequest(row["language_id"], row["lemma"], row.get("variety_tag"),
                                         lexeme_id=row.get("lexeme_id", row["id"]))], slow=slow)

    def open_reading_sentence(self, key, position):
        self.navigate("reader", load=False)
        self.reader.wanted = key
        if self.reader.library.currentData() == key:
            self.reader.load()
        else:
            choose(self.reader.library, key)
        self.reader.goto.setValue(position)

    def open_word(self, language, word):
        self.navigate("dictionary", load=False)
        self.dictionary.configure(text=word, language=language, mode="exact", topic="", family="", pos="",
                                  difficulty="", zipf=None)
        self.dictionary.run()

    def open_sentence(self, identifier):
        self.navigate("parallel", load=False)
        self.parallel_page.open(identifier)

    def open_grammar(self, topic, language=""):
        self.navigate("grammar", load=False)
        self.grammar_page.focus_topic(topic, language)

    def open_knowledge(self, page, target="", language=""):
        if not target:
            self.navigate(page)
            return
        if page == "roots":
            self.navigate(page, load=False)
            if language:
                self.roots_page.lookup(language, target)
            else:
                self.roots_page.open(target)
        elif page == "grammar":
            self.open_grammar(target, language)
        elif page == "scripts":
            self.navigate(page, load=False)
            if language:
                self.script_page.focus_course(source_for_course(language), target, language)
            else:
                self.script_page.focus_course(target)
        elif page == "parallel":
            if language:
                self.navigate(page, load=False)
                self.parallel_page.lookup(language, target)
            else:
                self.open_sentence("pud:" + target)
        elif page == "pedia":
            self.navigate(page, load=False)
            self.pedia_page.open(target)

    def update_inspector(self):
        supported = self.active_page in {"dictionary", "private", "compare", "reader"}
        self.inspector_frame.setVisible(supported and not self.detail_hidden)
        self.details_button.setVisible(supported)
        self.details_button.setText("展开详情" if self.detail_hidden else "折叠详情")

    def toggle_inspector(self):
        if self.active_page in {"dictionary", "private", "compare", "reader"}:
            self.detail_hidden = not self.detail_hidden
            self.update_inspector()

    def mask_shortcut(self):
        if self.active_page == "compare":
            self.compare_page.toggle_hidden()

    def search_global(self):
        self.navigate("dictionary", load=False)
        self.dictionary.configure(mode="text", text=self.global_search.text(), language="",
                                  family="", topic="", pos="", zipf=None, difficulty="")
        self.dictionary.run()

    def open_concept(self, concept_id):
        self.navigate("dictionary", load=False)
        self.dictionary.configure(text=concept_id, mode="concept", language="", family="", topic="", pos="",
                                  difficulty="", zipf=None)
        self.dictionary.run()

    def open_topic(self, topic):
        self.navigate("dictionary", load=False)
        self.dictionary.configure(text="", mode="text", topic=topic, language="", family="", pos="",
                                  difficulty="", zipf=None)
        self.dictionary.run()

    def open_compare(self, sense_id, language):
        self.navigate("compare", load=False)
        self.compare_page.set_origin(sense_id, language)

    def inspect(self, lexeme_id, sense_id="", *, context=None):
        self.context = context
        if not lexeme_id:
            self.queries.invalidate("inspector")
            self.inspector.message("当前结果为空。")
            return
        self.inspector.message("正在读取本地词条…")
        self.queries.request("inspector", partial(read_entry, self.paths, lexeme_id, wanted=sense_id or None),
                             partial(self.finish_inspection, sense_id, False))

    def finish_inspection(self, sense_id, append, entry, error):
        if error:
            self.inspector.message("读取词条失败 · " + error)
            return
        self.inspector.context = self.context
        self.inspector.show_entry(entry, sense_id or None, append=append)
        if self.inspector.active:
            self.visit(self.inspector.active["id"])

    def load_more_senses(self):
        entry, active = self.inspector.entry, self.inspector.active
        if entry and entry["more_senses"]:
            self.queries.request("inspector", partial(read_entry, self.paths, entry["id"], after=entry["more_senses"]),
                                 partial(self.finish_inspection, active["id"] if active else "", True))

    def visit(self, sense_id):
        if self.user_import_pending():
            self.deferred_recent[sense_id] = None
            return
        with connect(self.paths.user) as db:
            mark_recent(db, sense_id)

    def hide_inspected_answer(self, hidden, base):
        if self.active_page == "compare":
            # A selection may still be in flight while its answer is hidden.
            self.queries.invalidate("inspector")
            if self.speech.active:
                self.speech.stop()
            if self.inspector.entry and self.inspector.entry["language_id"] in hidden:
                self.inspector.message("目标答案已遮盖。")
            elif not self.inspector.entry:
                self.inspector.message("选择已显示的答案查看详情。")
            else:
                self.inspector.render_sense()

    def user_import_pending(self):
        return (self.personal_busy or bool(getattr(getattr(self, "reader", None), "busy", False))
                or bool(getattr(getattr(self, "study", None), "busy", False)))

    def allow_user_edit(self):
        if self.user_import_pending():
            self.status.setText("私人数据正在导入，完成后可保存编辑。")
            return False
        return True

    def pin_active_sense(self):
        if not self.inspector.active or not self.allow_user_edit():
            return
        try:
            pin_sense(self.paths, self.inspector.active["id"])
        except ValueError as error:
            self.status.setText(str(error))
        else:
            self.status.setText("已加入待复习队列。")

    def open_learning(self):
        self.navigate("study")
        self.study.open_reviews()

    def backup_on_start(self):
        self.queries.request("user-auto-backup", partial(automatic_backup, self.paths), self.backup_status)

    def backup_status(self, _path, error):
        if error:
            self.status.setText("自动备份失败 · " + error)

    def toggle_favorite(self):
        if not self.allow_user_edit():
            return
        sense = self.inspector.active
        if sense:
            state = sense["annotation"]
            with connect(self.paths.user) as db:
                save_annotation(db, sense["id"], state["corrected_gloss"], state["labels"], not state["favorite"])
            self.refresh_inspection()
            self.status.setText("收藏已更新")

    def edit_annotation(self):
        if not self.allow_user_edit():
            return
        sense = self.inspector.active
        if not sense:
            return
        previous = sense["annotation"]
        dialog = AnnotationDialog(self, previous)
        if dialog.exec():
            tags = dialog.tags.text().replace("，", ",").split(",")
            try:
                with connect(self.paths.user) as db:
                    save_annotation(db, sense["id"], dialog.gloss.toPlainText(), tags, previous["favorite"])
            except ValueError as error:
                QMessageBox.warning(self, "保存修正", str(error))
                return
            self.refresh_inspection()
            self.status.setText("已保存到私人词表")

    def refresh_inspection(self):
        entry, sense = self.inspector.entry, self.inspector.active
        if entry:
            self.inspect(entry["id"], sense["id"] if sense else "", context=self.context)
        if self.active_page == "compare":
            self.compare_page.request()

    def add_correspondence(self):
        if not self.allow_user_edit():
            return
        origin = self.inspector.active
        if not origin:
            return
        dialog = SensePicker(self, self.inspector.entry["language_id"], "查找要关联的目标义项")
        if dialog.exec():
            self.write_correspondence(origin["id"], dialog.value, add=True)

    def remove_correspondence(self):
        if self.context and self.context.get("personal_link") and self.compare_page.sense_id:
            self.write_correspondence(self.compare_page.sense_id, self.context["id"], add=False)

    def write_correspondence(self, origin, target, *, add):
        if not self.allow_user_edit():
            return
        try:
            with connect(self.paths.content, readonly=True) as content, connect(self.paths.user) as user:
                set_correspondence(content, user, origin, target, add=add)
        except ValueError as error:
            QMessageBox.warning(self, "我的对应", str(error))
            return
        if not add and self.context and self.context.get("kind") == "personal":
            self.context = None
        self.refresh_inspection()
        self.status.setText("已保存我的对应" if add else "已移除我的对应")

    def build_home(self):
        surface = QWidget()
        box = panel(surface, (30, 25, 30, 22), 18)
        hero = QFrame(objectName="hero")
        card = panel(hero, (25, 22, 25, 22), 9)
        card.addWidget(label("离线学习工作台", "caption"))
        card.addWidget(label("查词，对照独立义项", "feature", wrap=True))
        card.addWidget(label("基于词形、词频与语义概念探索已安装的多语言词库。", "subtle", wrap=True))
        actions = QHBoxLayout()
        actions.addWidget(button("打开词汇词典", partial(self.navigate, "dictionary"), primary=True))
        actions.addWidget(button("打开多语言对照", partial(self.navigate, "compare")))
        actions.addStretch(1)
        card.addLayout(actions)
        self.home_review = button("今日复习", self.open_learning)
        card.addWidget(self.home_review, 0, Qt.AlignmentFlag.AlignLeft)
        self.home_study = label("", "subtle", wrap=True)
        card.addWidget(self.home_study)
        box.addWidget(hero)
        counts = QHBoxLayout()
        self.home_figures = []
        for title in ("词元记录", "义项", "已安装语言包"):
            frame = QFrame(objectName="paper")
            stat = panel(frame, (14, 10, 14, 10), 4)
            value = label("…", "bigNumber")
            self.home_figures.append(value)
            stat.addWidget(value)
            stat.addWidget(label(title, "subtle"))
            counts.addWidget(frame, 1)
        box.addLayout(counts)
        self.frequent = QHBoxLayout()
        box.addWidget(label("常用语言", "section"))
        box.addLayout(self.frequent)
        history_frame = QFrame(objectName="paper")
        history_layout = panel(history_frame, (15, 12, 15, 12), 9)
        history_layout.addWidget(label("最近浏览", "section"))
        recent = QWidget()
        self.recent = panel(recent, (0, 0, 0, 0), 4)
        history_layout.addWidget(recent)
        history_layout.addWidget(label("已收藏义项", "section"))
        favorites = QWidget()
        self.favorites = panel(favorites, (0, 0, 0, 0), 4)
        history_layout.addWidget(favorites)
        box.addWidget(history_frame)
        self.all_home_languages = QWidget()
        languages_grid = QGridLayout(self.all_home_languages)
        languages_grid.setContentsMargins(0, 0, 0, 0)
        for index, (language, name) in enumerate(self.languages.items()):
            languages_grid.addWidget(button(name, partial(self.open_language, language)), index // 5, index % 5)
        self.all_home_languages.hide()
        toggle = button(f"内置语言列表 · {len(self.languages)}",
                        lambda: self.all_home_languages.setVisible(not self.all_home_languages.isVisible()))
        box.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
        box.addWidget(self.all_home_languages)
        box.addStretch(1)
        return scroll(surface)

    def refresh_home(self):
        clear(self.frequent)
        scope = [self.compare_page.state["base"], *self.compare_page.state["targets"][:5]]
        for language in scope:
            self.frequent.addWidget(button(self.languages[language], partial(self.open_language, language)))
        self.frequent.addStretch(1)
        self.queries.request("home-stats", partial(local_counts, self.paths.content), self.home_counts)
        self.queries.request("home-history", partial(read_history, self.paths), self.home_history)
        self.queries.request("home-study", partial(home_overview, self.paths), self.home_study_loaded)

    def home_study_loaded(self, result, error):
        if result:
            due, rows = result
            self.home_review.setText(f"今日复习 · {due} 项到期")
            entries = "、".join(f"{label}（{self.languages.get(code, code)}）" for code, label, _ in rows)
            self.home_study.setText("最近学习 · " + entries if entries else "")
        elif error:
            self.status.setText(error)

    def home_counts(self, counts, error):
        for value, widget in zip(counts or ("—", "—", "—"), self.home_figures, strict=True):
            widget.setText(f"{value:,}" if isinstance(value, int) else value)
        if error:
            self.status.setText(error)

    def home_history(self, data, error):
        for box, rows in zip((self.recent, self.favorites), data or ([], []), strict=True):
            clear(box)
            if not rows:
                box.addWidget(label(error or "暂无记录", "subtle"))
            for row in rows:
                title = f"{row['lemma']}  ·  {self.languages[row['language_id']]}"
                action = button(title, partial(self.open_saved_sense, row))
                action.setToolTip("<p>" + escape(row["gloss"]) + "</p>")
                box.addWidget(action)

    def open_saved_sense(self, row):
        self.navigate("private" if row["lexeme_id"].startswith("personal:") else "dictionary", load=False)
        self.inspect(row["lexeme_id"], row["id"])

    def open_language(self, language):
        self.navigate("dictionary", load=False)
        self.dictionary.configure(text="", language=language, mode="text", topic="", family="", pos="",
                                  difficulty="", zipf=None)
        self.dictionary.run()

    def build_topics(self):
        page = QWidget()
        box = panel(page)
        box.addWidget(label("主题词汇", "pageTitle"))
        tree = QTreeWidget()
        tree.setHeaderLabels(("主题",))
        nodes = {row["id"]: QTreeWidgetItem((row["label_zh"],)) for row in self.topic_rows}
        for row in self.topic_rows:
            item = nodes[row["id"]]
            item.setData(0, Qt.ItemDataRole.UserRole, row["id"])
            if row["parent_id"] in nodes:
                nodes[row["parent_id"]].addChild(item)
            else:
                tree.addTopLevelItem(item)
        tree.expandAll()
        tree.setCurrentItem(tree.topLevelItem(0))
        tree.itemActivated.connect(lambda item, _column: self.open_topic(item.data(0, Qt.ItemDataRole.UserRole)))
        box.addWidget(tree, 1)
        action = button("查看主题词汇", lambda: self.open_topic(tree.currentItem().data(0, Qt.ItemDataRole.UserRole))
                        if tree.currentItem() else None, primary=True)
        box.addWidget(action, 0, Qt.AlignmentFlag.AlignRight)
        return page

    def import_personal(self):
        if not self.allow_user_edit():
            return
        path, _ = QFileDialog.getOpenFileName(self, "导入私人词表", str(Path.home()),
                                             "词表 (*.csv *.tsv *.json *.jsonl)")
        if path:
            self.personal_busy = True
            self.import_button.setEnabled(False)
            self.status.setText("正在导入私人词表…")
            self.queries.request("personal-import", partial(import_glossary, self.paths, Path(path)), self.imported)

    def imported(self, count, error):
        self.personal_busy = False
        self.import_button.setEnabled(True)
        self.flush_user_writes()
        self.status.setText(error or f"私人词表新增 {count} 条释义")
        if self.active_page == "private":
            self.private.run()

    def flush_user_writes(self):
        for key, value in self.deferred_settings.items():
            self.set_setting(key, value)
        for sense_id in self.deferred_recent:
            self.visit(sense_id)
        self.deferred_settings.clear()
        self.deferred_recent.clear()

    def build_packs(self):
        page = QWidget()
        box = panel(page)
        box.addWidget(label("语言包管理", "pageTitle"))
        actions = QHBoxLayout()
        self.install_button = button("安装／升级本地包", self.install_package, primary=True)
        self.remove_pack_button = button("卸载所选包", self.remove_package)
        self.remove_pack_button.setEnabled(False)
        actions.addWidget(self.install_button)
        actions.addWidget(self.remove_pack_button)
        actions.addStretch(1)
        box.addLayout(actions)
        self.pack_capacity = label("", "caption", wrap=True)
        box.addWidget(self.pack_capacity)
        self.pack_table = table(("已安装包", "版本", "资料语言", "许可证", "包容量"))
        self.pack_table.setAccessibleName("已安装的离线语言包")
        self.pack_table.currentItemChanged.connect(self.update_pack_buttons)
        box.addWidget(self.pack_table, 1)
        self.pack_status = label("", "caption", wrap=True)
        box.addWidget(self.pack_status)
        return page

    def refresh_packs(self):
        self.queries.request("installed-packs", partial(installed_packs, self.paths.content), self.show_packs)

    def show_packs(self, packs, error):
        self.pack_table.setRowCount(len(packs or ()))
        for row, pack in enumerate(packs or ()):
            for col, text in enumerate((pack["id"], pack["version"], pack["languages"] or "—",
                                        pack["licenses"] or "—", f"{pack['installed_bytes'] / 1048576:,.1f} MiB")):
                self.pack_table.setItem(row, col, cell(text, pack["id"]))
        if packs:
            self.pack_table.selectRow(0)
        if not error:
            database = self.paths.content.stat().st_size
            payload = sum(pack["installed_bytes"] for pack in packs or ())
            self.pack_capacity.setText(f"内容库 {database / 1048576:,.1f} MiB（含索引） · "
                                       f"登记的离线载荷 {payload / 1048576:,.1f} MiB")
        if error or not packs:
            self.pack_status.setText(error or "当前暂无已登记的语言包。")
        self.update_pack_buttons()

    def update_pack_buttons(self, *_):
        self.install_button.setEnabled(not self.package_busy)
        self.remove_pack_button.setEnabled(not self.package_busy and self.pack_table.currentItem() is not None)

    def install_package(self):
        directory = QFileDialog.getExistingDirectory(self, "选择包含 manifest.json 的语言包目录")
        if not directory:
            return
        digest, accepted = QInputDialog.getText(self, "校验语言包", "可信清单 SHA-256（可选）")
        if accepted:
            self.package_busy = True
            self.update_pack_buttons()
            self.pack_status.setText("正在验证和安装本地包…")
            self.queries.request("package-operation", partial(
                install_from_directory, self.paths, directory, digest.strip(), self.paths.content.parent / "pack-staging"
            ), self.package_finished)

    def remove_package(self):
        item = self.pack_table.currentItem()
        if not item:
            return
        pack_id = item.data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(self, "卸载本地包", f"卸载「{pack_id}」的本地内容？") == QMessageBox.StandardButton.Yes:
            self.package_busy = True
            self.update_pack_buttons()
            self.pack_status.setText("正在卸载…")
            self.queries.request("package-operation", partial(uninstall_pack, self.paths, pack_id),
                                 self.package_finished)

    def package_finished(self, result, error):
        self.package_busy = False
        self.update_pack_buttons()
        if error:
            self.pack_status.setText(error)
        else:
            self.pack_status.setText("语言包操作完成")
            self.status.setText("语言包已更新")
            self.dictionary.active_request = None
            self.refresh_packs()

    def closeEvent(self, event):
        if self.package_busy or self.user_import_pending():
            self.status.setText("本地数据正在处理，完成后可关闭窗口。")
            event.ignore()
        else:
            self.queries.shutdown()
            self.speech.close_audio()
            super().closeEvent(event)
