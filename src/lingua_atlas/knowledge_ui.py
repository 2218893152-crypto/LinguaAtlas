"""Native pages for etymology, grammar, scripts, parallel sentences and topics."""

import unicodedata
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLineEdit, QMenu, QSplitter, QToolButton, QTreeWidget,
    QTreeWidgetItem, QWidget,
)

from lingua_atlas import knowledge as data
from lingua_atlas.speech import SpeechRequest
from lingua_atlas.ui_common import button, cell, choose, clear, combo, label, panel, scroll, table

STAGE4_PAGES = (
    ("roots", "词根词源"), ("grammar", "语法矩阵"), ("scripts", "文字系统"),
    ("parallel", "平行例句"), ("pedia", "语言专题"),
)
NO_DATA = "暂无可靠资料。"


def input_box(placeholder):
    field = QLineEdit()
    field.setPlaceholderText(placeholder)
    field.setAccessibleName(placeholder)
    return field


def selected(widget):
    row = widget.currentItem()
    return row.data(Qt.ItemDataRole.UserRole) if row else None


def show_rows(widget, rows):
    with QSignalBlocker(widget):
        widget.clearContents()
        widget.setRowCount(len(rows))
        for i, (key, values) in enumerate(rows):
            for j, value in enumerate(values):
                widget.setItem(i, j, cell(value, key))
        if rows:
            widget.selectRow(0)
    widget.itemSelectionChanged.emit()


def source(box, row):
    box.addWidget(label(data.source_card(row), "caption", wrap=True))
    if row.get("attribution"):
        box.addWidget(label(row["attribution"], "subtle", wrap=True))


def actions(box, *widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch(1)
    box.addLayout(row)


def details_split(box, results):
    split = QSplitter(Qt.Orientation.Vertical)
    split.setChildrenCollapsible(False)
    split.addWidget(results)
    details = QWidget()
    body = panel(details, (3, 9, 7, 6), 8)
    split.addWidget(scroll(details))
    split.setSizes([195, 405])
    box.addWidget(split, 1)
    return body


class KnowledgePage(QWidget):
    def __init__(self, host, key, title):
        super().__init__()
        self.host, self.key = host, key
        self.path = host.paths.content
        self.box = panel(self)
        self.box.addWidget(label(title, "pageTitle"))
        self.feedback = label("", "caption", wrap=True)
        self.box.addWidget(self.feedback)

    def submit(self, name, operation, callback):
        def delivered(result, error):
            if error:
                self.feedback.setText("读取本地数据失败 · " + error)
            else:
                self.feedback.clear()
                callback(result)

        self.host.queries.request(f"knowledge-{self.key}-{name}", operation, delivered)


class RootsPage(KnowledgePage):
    def __init__(self, host):
        super().__init__(host, "roots", "词根词源")
        self.field = input_box("搜索词根、词形或义项标签")
        self.lang = combo([("", "全部语言与祖形"), *host.languages.items()], "词源语言")
        self.go = button("查找", self.load, primary=True)
        actions(self.box, self.field, self.lang, self.go)
        self.field.returnPressed.connect(self.load)
        self.lang.currentIndexChanged.connect(self.load)
        self.results = table(("词形或祖形", "语言", "词义"))
        self.details = details_split(self.box, self.results)
        self.results.itemSelectionChanged.connect(self.inspect)

    def load(self):
        self.feedback.setText("正在查找词源…")
        self.submit("search", partial(data.root_search, self.path, self.field.text().strip(), self.lang.currentData()),
                    self.render_results)

    def render_results(self, rows):
        show_rows(self.results, [(row["id"], (row["spelling"], row["language"] or "历史语言／祖形", row["sense_label"]))
                                 for row in rows])
        if not rows:
            self.feedback.setText(NO_DATA)

    def inspect(self):
        if identifier := selected(self.results):
            self.open(identifier)
        else:
            clear(self.details)

    def open(self, identifier):
        self.submit("detail", partial(data.root_graph, self.path, identifier), self.render_graph)

    def lookup(self, language, term):
        self.field.setText(term)
        with QSignalBlocker(self.lang):
            choose(self.lang, language)
        self.load()

    def render_graph(self, response):
        row, edges = response
        clear(self.details)
        if not row:
            self.details.addWidget(label(NO_DATA))
            return
        self.details.addWidget(label(f"{row['spelling']}  ·  {row['sense_label']}", "section", wrap=True))
        self.details.addWidget(label(row["note"], wrap=True))
        source(self.details, row)
        if row["language_id"]:
            actions(self.details, button("查词典", partial(self.host.open_word, row["language_id"], row["spelling"])))
        self.details.addWidget(label("词源与学习关系", "section"))
        for edge in edges:
            left, right = (row["spelling"], edge["spelling"]) if row["id"] == edge["origin_id"] else (
                edge["spelling"], row["spelling"])
            directed = edge["kind"] in {"ancestor", "borrowing", "derivation", "affix", "semantic-change"}
            arrow = "→" if directed else "↔"
            relation = data.RELATION_NAMES[edge["kind"]]
            evidence = data.EVIDENCE_NAMES[edge["evidence_level"]]
            self.details.addWidget(label(f"{left}  {arrow}  {right}   ·   {relation}／{evidence}", "section", wrap=True))
            self.details.addWidget(label(edge["note"], wrap=True))
            source(self.details, edge)
            actions(self.details, button("查看 " + edge["spelling"], partial(self.open, edge["peer_id"])))
        self.details.addStretch(1)


class GrammarPage(KnowledgePage):
    def __init__(self, host):
        super().__init__(host, "grammar", "语法矩阵")
        self.topic = combo(data.grammar_topics(self.path), "语法知识点")
        choose(self.topic, "topic")
        self.language = combo([("", "全部语言"), *host.languages.items()], "语法语言")
        self.lessons_only = QCheckBox("仅显示有例句的课程")
        actions(self.box, self.topic, self.language, self.lessons_only)
        self.results = table(("语言／变体", "记录类型", "规则或类型学特征"))
        self.details = details_split(self.box, self.results)
        self.results.itemSelectionChanged.connect(self.inspect)
        self.topic.currentIndexChanged.connect(self.load)
        self.language.currentIndexChanged.connect(self.load)
        self.lessons_only.toggled.connect(self.load)
        self.rows = []

    def load(self):
        topic = self.topic.currentData()
        if not topic:
            self.feedback.setText(NO_DATA)
            return
        language = self.language.currentData()
        self.submit("matrix", partial(data.grammar_matrix, self.path, topic, (language,) if language else (),
                                      lesson_only=self.lessons_only.isChecked()), self.render)

    def focus_topic(self, topic, language=""):
        with QSignalBlocker(self.topic), QSignalBlocker(self.language):
            choose(self.topic, topic)
            choose(self.language, language)
        self.load()

    def render(self, rows):
        self.rows = rows
        show_rows(self.results, [(index, (row["language"] + (f" · {row['variety_tag']}" if row["variety_tag"] else ""),
                                         "讲解" if row["kind"] == "lesson" else "Grambank", row["text"]))
                                 for index, row in enumerate(rows)])
        self.feedback.setText(f"{len(rows):,} 条有来源记录" if rows else NO_DATA)

    def inspect(self):
        clear(self.details)
        index = selected(self.results)
        if index is None:
            return
        row = self.rows[index]
        self.details.addWidget(label(row["text"], "section", wrap=True))
        self.details.addWidget(label(row["limit_text"], wrap=True))
        if row["exception_text"]:
            self.details.addWidget(label(row["exception_text"], wrap=True))
        source(self.details, row)
        if row["example_sentence_id"]:
            self.details.addWidget(label(row["example"], "section", wrap=True))
            actions(self.details, button("逐词分析例句", partial(self.host.open_sentence, row["example_sentence_id"])))
        if row["exercise_prompt"]:
            answer = input_box("输入你的答案")
            feedback = label("", "caption")
            self.details.addWidget(label(row["exercise_prompt"], wrap=True))
            check = partial(self.check, answer, row["exercise_answer"], feedback)
            answer.returnPressed.connect(check)
            actions(self.details, answer, button("检查", check))
            self.details.addWidget(feedback)
        self.details.addStretch(1)

    @staticmethod
    def check(field, expected, feedback):
        actual = unicodedata.normalize("NFC", field.text().strip())
        feedback.setText("正确。" if actual == expected else "再看例句。原句写作 " + expected)


class ScriptPage(KnowledgePage):
    def __init__(self, host):
        super().__init__(host, "scripts", "文字系统")
        self.course = combo(data.scripts(self.path), "文字课程")
        self.field = input_box("查字符、Unicode 名称或 U+ 码位")
        actions(self.box, self.course, self.field, button("查找字符", self.load, primary=True))
        self.field.returnPressed.connect(self.load)
        self.course.currentIndexChanged.connect(self.load)
        self.intro = label("", wrap=True)
        self.box.addWidget(self.intro)
        self.results = table(("字符", "码位", "Unicode 16.0 名称", "类别／方向"))
        self.details = details_split(self.box, self.results)
        self.results.itemSelectionChanged.connect(self.inspect)
        self.char_after = -1
        self.practice_after = -1
        self.more = button("下一页字符", self.next_page)
        self.back = button("返回首屏", self.load)
        actions(self.box, self.back, self.more)
        self.scheme = combo(data.schemes(self.path), "转写方案")
        self.reading = input_box("输入单个假名、已收录拗音或汉字词")
        self.transliteration = label("", wrap=True)
        actions(self.box, self.scheme, self.reading, button("转写", self.transcribe))
        self.box.addWidget(self.transliteration)
        self.reading.returnPressed.connect(self.transcribe)
        self.scheme.currentIndexChanged.connect(self.transcribe)
        self.exercise_mode = combo((("identify", "辨认字符"), ("spelling", "拼写／输入字符")), "练习类型")
        self.practice = QWidget()
        self.practice_box = panel(self.practice, (0, 0, 0, 0))
        actions(self.box, self.exercise_mode, button("练习", self.exercise))
        self.box.addWidget(self.practice)
        self.exercise_mode.currentIndexChanged.connect(self.reset_practice)
        self.rows = []
        self.reading_context = ""

    def focus_course(self, course, term="", language=""):
        with QSignalBlocker(self.course), QSignalBlocker(self.scheme):
            choose(self.course, course)
            if language == "cmn":
                choose(self.scheme, "pinyin")
            elif language == "ja":
                choose(self.scheme, "hepburn")
        self.reading_context = language
        self.field.setText(term if len(term) == 1 else "")
        self.reading.setText(term)
        self.load()
        if term and language in {"cmn", "ja"}:
            self.transcribe()

    def reset_practice(self):
        self.practice_after = -1
        clear(self.practice_box)

    def load(self):
        self.reset_practice()
        self.char_after = -1
        self.next_page(reset=True)

    def next_page(self, *, reset=False):
        course = self.course.currentData()
        if not course:
            self.feedback.setText(NO_DATA)
            self.more.setEnabled(False)
            self.back.setEnabled(False)
            return
        after = -1 if reset else self.char_after
        self.submit("characters", partial(data.character_page, self.path, course, self.field.text(), after=after),
                    partial(self.render, after))

    def render(self, after, response):
        row, chars = response
        self.more.setEnabled(len(chars) > data.PAGE_SIZE)
        self.back.setEnabled(after != -1)
        self.rows = chars[:data.PAGE_SIZE]
        if self.rows:
            self.char_after = self.rows[-1]["codepoint"]
        self.intro.setText(row["overview"] + "\n" + row["practice"] + "\n" + data.source_card(row) if row else NO_DATA)
        show_rows(self.results, [
            (index, (chr(glyph["codepoint"]), f"U+{glyph['codepoint']:04X}", glyph["name"],
                     f"{glyph['category']} · {glyph['bidi']}"))
            for index, glyph in enumerate(self.rows)
        ])
        if not self.rows:
            self.feedback.setText(NO_DATA)

    def inspect(self):
        clear(self.details)
        index = selected(self.results)
        if index is None:
            return
        row = self.rows[index]
        letters = [chr(row[name]) if row[name] is not None else "—" for name in ("uppercase", "lowercase")]
        self.details.addWidget(label(f"{chr(row['codepoint'])}   U+{row['codepoint']:04X}  ·  {row['name']}",
                                     "section", wrap=True))
        suffix = " · 课程字符" if row["course_id"] else " · 课程外字符"
        self.details.addWidget(label(f"大写 {letters[0]}   小写 {letters[1]}{suffix}", wrap=True))
        self.details.addWidget(label("笔顺和国际音标暂无已核验记录。读法可用下方转写查询。", "subtle", wrap=True))
        language = self.reading_context or {
            "han": "cmn", "hiragana": "ja", "katakana": "ja", "arabic": "arb", "persian": "fa",
            "hangul": "ko", "cyrillic": "ru", "greek": "grc",
        }.get(self.course.currentData(), "en")
        actions(self.details, button("在词典中查字符", partial(self.host.open_word, language, chr(row["codepoint"]))))
        self.details.addStretch(1)

    def transcribe(self):
        if not self.reading.text().strip():
            self.transliteration.clear()
            return
        self.submit("romanization", partial(data.romanize, self.path, self.scheme.currentData(), self.reading.text()),
                    self.render_reading)

    def render_reading(self, response):
        scheme, readings = response
        if not scheme:
            self.transliteration.setText(NO_DATA)
            return
        text = "；".join(entry["transcription"] for entry in readings) or "当前方案没有可靠的对应读法。"
        attribution = data.source_card(readings[0]) if readings and readings[0].get("source_name") else data.source_card(scheme)
        self.transliteration.setText(f"{text}\n{scheme['scope']}\n{attribution}")

    def exercise(self):
        self.submit("exercise", partial(data.character_exercise, self.path, self.course.currentData(),
                                        self.exercise_mode.currentData(), after=self.practice_after),
                    self.render_exercise)

    def render_exercise(self, result):
        clear(self.practice_box)
        if result is None:
            self.practice_after = -1
            self.practice_box.addWidget(label("本轮结束，点击「练习」从头开始。" if self.course.currentData()
                                              else NO_DATA, wrap=True))
            return
        self.practice_after = result["after"]
        self.practice_box.addWidget(label(result["prompt"], wrap=True))
        feedback = label("", "caption")
        answer = result["answer"]
        if result["options"]:
            actions(self.practice_box, *(button(ch, lambda value=ch: feedback.setText(
                "正确。" if value == answer else "再观察字形后试一次。")) for ch in result["options"]))
        else:
            field = input_box("输入字符")
            check = partial(GrammarPage.check, field, answer, feedback)
            field.returnPressed.connect(check)
            actions(self.practice_box, field, button("检查", check))
        self.practice_box.addWidget(feedback)


class ParallelPage(KnowledgePage):
    def __init__(self, host):
        super().__init__(host, "parallel", "平行例句")
        self.field = input_box("搜索原句中的文字")
        self.base = combo(host.languages.items(), "例句基准语言")
        choose(self.base, "en")
        self.targets = QToolButton()
        self.targets.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.targets)
        self.target_actions = {}
        for lang, name in host.languages.items():
            entry = menu.addAction(name)
            entry.setCheckable(True)
            entry.setChecked(lang in {"en", "ja", "cmn", "arb"})
            entry.toggled.connect(self.load)
            self.target_actions[lang] = entry
        self.targets.setMenu(menu)
        self.field.returnPressed.connect(self.load)
        self.base.currentIndexChanged.connect(self.load)
        actions(self.box, self.base, self.field, button("查找", self.load, primary=True), self.targets)
        self.full = QCheckBox("仅显示覆盖所选语言的句组")
        self.indirect = QCheckBox("包含间接对应")
        self.indirect.setChecked(True)
        self.annotated = QCheckBox("仅显示有逐词标注的原句")
        for option in (self.full, self.indirect, self.annotated):
            option.toggled.connect(self.load)
        actions(self.box, self.full, self.indirect, self.annotated)
        self.results = table(("原始 ID", "原句", "逐词标注"))
        self.details = details_split(self.box, self.results)
        self.results.itemSelectionChanged.connect(self.inspect)
        self.back = button("上一页句子", self.previous_page)
        self.more = button("下一页句子", self.next_page)
        actions(self.box, self.back, self.more)
        self.cursors = [""]
        self.rows = []
        self.active_sentence = ""
        self.return_sentence = None

    def selected_targets(self):
        return tuple(lang for lang, item in self.target_actions.items()
                     if lang != self.base.currentData() and item.isChecked())

    def lookup(self, language, query):
        with QSignalBlocker(self.base):
            choose(self.base, language)
        self.field.setText(query)
        self.load()

    def load(self):
        self.cursors = [""]
        self.request()

    def request(self):
        targets = self.selected_targets()
        self.targets.setText(f"目标语言 · {len(targets)}")
        self.back.setEnabled(len(self.cursors) > 1)
        self.more.setEnabled(False)
        self.feedback.setText("正在查询例句…")
        self.submit("results", partial(data.parallel_page, self.path, self.base.currentData(), self.field.text(),
                                       targets, require_all=self.full.isChecked(), allow_indirect=self.indirect.isChecked(),
                                       annotated=self.annotated.isChecked(), after=self.cursors[-1]), self.render_results)

    def render_results(self, rows):
        self.rows = rows[:data.PAGE_SIZE]
        self.more.setEnabled(len(rows) > data.PAGE_SIZE)
        show_rows(self.results, [(row["id"], (row["external_id"] or row["id"], row["text"],
                                            "有" if row["has_annotation"] else "暂无")) for row in self.rows])
        if not rows:
            self.feedback.setText(NO_DATA)

    def previous_page(self):
        if len(self.cursors) > 1:
            self.cursors.pop()
            self.request()

    def next_page(self):
        if self.rows:
            self.cursors.append(self.rows[-1]["id"])
            self.request()

    def inspect(self):
        if sentence := selected(self.results):
            self.open(sentence, from_selection=True)
        else:
            self.host.queries.invalidate("knowledge-parallel-detail")
            self.active_sentence = ""
            clear(self.details)

    def open(self, sentence, *, from_selection=False, previous=None):
        if not from_selection:
            self.host.queries.invalidate("knowledge-parallel-results")
        self.active_sentence = sentence
        self.return_sentence = previous
        targets = tuple(lang for lang, item in self.target_actions.items() if item.isChecked())
        self.submit("detail", partial(data.sentence_detail, self.path, sentence, targets,
                                      allow_indirect=self.indirect.isChecked()), self.render_detail)

    def render_detail(self, response):
        row, tokens, links = response
        clear(self.details)
        if not row:
            self.details.addWidget(label(NO_DATA))
            return
        self.details.addWidget(label(row["text"], "section", wrap=True))
        self.details.addWidget(label(f"{self.host.languages[row['language_id']]} · 原始 ID {row['external_id'] or row['id']}",
                                     "caption", wrap=True))
        if row["origin"]:
            self.details.addWidget(label("PUD 原文语言 · " + self.host.languages.get(row["origin"], row["origin"]), "caption"))
        if row["romanization"]:
            self.details.addWidget(label("上游转写 · " + row["romanization"], wrap=True))
        source(self.details, row)
        speech = SpeechRequest(row["language_id"], row["text"], row["variety_tag"], sentence_id=row["id"])
        word_requests = [SpeechRequest(row["language_id"], t["surface"], row["variety_tag"]) for t in tokens
                         if t["upos"] not in {"PUNCT", "SYM"}]
        actions(self.details, button("朗读原句", partial(self.host.speech.start, [speech])),
                button("慢速朗读", partial(self.host.speech.start, [speech], slow=True)))
        if word_requests:
            actions(self.details, button("按 UD 词位逐词朗读", partial(self.host.speech.start, word_requests)))
        if row["reading"]:
            actions(self.details, button("在平行阅读中打开",
                                         partial(self.host.open_reading_sentence, *row["reading"])))
        self.details.addWidget(label("提交者 · " + (row["contributor_attribution"] or "来源未提供"), "caption", wrap=True))
        if self.return_sentence:
            actions(self.details, button("返回上一句", partial(self.open, self.return_sentence)))
        self.details.addWidget(label("译文与对应证据", "section"))
        if links:
            group = [speech, *(SpeechRequest(link["language_id"], link["text"], link["variety_tag"],
                                             sentence_id=link["id"]) for link in links)]
            actions(self.details, button("按显示顺序连续朗读", partial(self.host.speech.start, group)))
        present = set()
        for link in links:
            language = self.host.languages[link["language_id"]]
            relation = "直接对应" if link["depth"] == 1 else "间接对应"
            present.add(link["language_id"])
            self.details.addWidget(label(language + " · " + relation, "caption"))
            self.details.addWidget(label(link["text"], wrap=True))
            if link["depth"] == 2:
                self.details.addWidget(label(
                    f"经 {link['via_external_id'] or link['via']} · {link['via_text']}\n"
                    f"{link['first_source_name']} · {link['first_version']} · {link['first_license']}\n"
                    f"{link['second_source_name']} · {link['second_version']} · {link['second_license']}\n"
                    f"{link['direct_homepage']}\n{link['second_homepage']}", "subtle", wrap=True))
            else:
                self.details.addWidget(label(f"{link['first_source_name']} · {link['first_version']} · {link['first_license']}\n"
                                             + link["direct_homepage"], "subtle", wrap=True))
            source(self.details, link)
            actions(self.details, button("查看这句的标注与来源", partial(self.open, link["id"], previous=row["id"])),
                    button("朗读译文", partial(self.host.speech.start, [SpeechRequest(
                        link["language_id"], link["text"], link["variety_tag"], sentence_id=link["id"]
                    )])))
        missing = [self.host.languages[lang] for lang, item in self.target_actions.items()
                   if item.isChecked() and lang != row["language_id"] and lang not in present]
        if missing:
            self.details.addWidget(label("、".join(missing) + " · 暂无可靠对应资料", "subtle", wrap=True))
        elif not links:
            self.details.addWidget(label("可从「目标语言」选择对照范围。", "subtle", wrap=True))
        self.details.addWidget(label("逐词分析", "section"))
        if tokens:
            self.token_details(row, tokens)
        else:
            self.details.addWidget(label("暂无可靠分词、直译或依存标注。", "subtle", wrap=True))
        if row["lessons"]:
            self.details.addWidget(label("相关语法与使用说明", "section"))
            for lesson in row["lessons"]:
                self.details.addWidget(label(lesson["text"], wrap=True))
                self.details.addWidget(label(lesson["limit_text"], "subtle", wrap=True))
                source(self.details, lesson)
                actions(self.details, button("打开语法矩阵", partial(
                    self.host.open_grammar, lesson["topic_id"], row["language_id"]
                )))
        self.details.addWidget(label("整句国际音标暂无核验记录。", "subtle"))
        self.details.addStretch(1)

    def token_details(self, row, tokens):
        self.details.addWidget(label(row["method"] or "来源提供的词元标注", "caption"))
        if row["limitation"]:
            self.details.addWidget(label(row["limitation"], wrap=True))
        toggle = QCheckBox("显示语法成分映射")
        toggle.setChecked(True)
        colors = QCheckBox("成分辅助配色")
        actions(self.details, toggle, colors)
        self.details.addWidget(label("成分按 UD 标签作确定性映射，仅覆盖部分成分；树根可能是名词或形容词。",
                                     "subtle", wrap=True))
        grid = table(("原词／词形还原", "UPOS／形态特征", "依存／成分", "逐词提示／转写"))
        grid.setMinimumHeight(150)
        grid.setMaximumHeight(340)

        def fill():
            rendered = []
            for token in tokens:
                relation = token["relation"] or "—"
                if token["head_position"]:
                    relation += f" → #{token['head_position']}"
                if toggle.isChecked() and token["role"]:
                    relation += " · " + token["role"]
                morph = " | ".join(f"{key}={value}" for key, value in token["features"].items())
                rendered.append((token["lemma"] or token["surface"], (
                    f"{token['position']}. {token['surface']} / {token['lemma'] or '—'}",
                    " · ".join(filter(None, (token["upos"], morph))), relation,
                    " · ".join(filter(None, (token["gloss"] or "—", token["romanization"]))),
                )))
            show_rows(grid, rendered)
            if toggle.isChecked():
                muted = {"nsubj": "#e3ebef", "csubj": "#e3ebef", "obj": "#eee8de", "iobj": "#eee8de",
                         "root": "#e5ebe2", "amod": "#ece7ee", "advmod": "#ece7ee"}
                for index, token in enumerate(tokens):
                    if token["role"]:
                        item = grid.item(index, 2)
                        emphasis = item.font()
                        emphasis.setUnderline(True)
                        item.setFont(emphasis)
                        relation = token["relation"].split(":")[0]
                        item.setBackground(QColor(muted[relation]) if colors.isChecked() else grid.palette().alternateBase())
                        if colors.isChecked():
                            item.setForeground(QColor("#242424"))
            grid.resizeRowsToContents()

        toggle.toggled.connect(fill)
        colors.toggled.connect(fill)
        fill()
        self.details.addWidget(grid)
        actions(self.details, button("查所选词形", lambda: self.host.open_word(row["language_id"], selected(grid))
                                    if selected(grid) else None))
        monolingual = {"ja": "topic", "cmn": "aspect", "arb": "gender"}
        if row["language_id"] in monolingual:
            actions(self.details, button("查看相关语法",
                                         partial(self.host.open_grammar, monolingual[row["language_id"]],
                                                 row["language_id"])))


class PediaPage(KnowledgePage):
    def __init__(self, host):
        super().__init__(host, "pedia", "语言专题")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(("专题索引",))
        self.tree.currentItemChanged.connect(self.inspect)
        self.details = details_split(self.box, self.tree)
        self.rows = {}
        self.wanted = ""

    def load(self):
        self.submit("articles", partial(data.articles, self.path), self.render)

    def open(self, article):
        self.wanted = article
        self.load()

    def render(self, rows):
        self.rows = {row["id"]: row for row in rows}
        with QSignalBlocker(self.tree):
            self.tree.clear()
            selected_item = None
            for row in rows:
                branch = QTreeWidgetItem(self.tree, (row["title"],))
                branch.setData(0, Qt.ItemDataRole.UserRole, row["id"])
                preview = QTreeWidgetItem(branch, ("阅读与探索",))
                preview.setData(0, Qt.ItemDataRole.UserRole, row["id"])
                if row["id"] == self.wanted:
                    selected_item = branch
            if rows:
                branch = selected_item or self.tree.topLevelItem(0)
                branch.setExpanded(True)
                self.tree.setCurrentItem(branch)
        self.inspect(self.tree.currentItem(), None)

    def inspect(self, item, _previous):
        clear(self.details)
        if item is None:
            self.details.addWidget(label(NO_DATA))
            return
        key = item.data(0, Qt.ItemDataRole.UserRole)
        row = self.rows[key]
        self.details.addWidget(label(row["title"], "section"))
        self.details.addWidget(label(row["body"], wrap=True))
        source(self.details, row)
        self.submit("links", partial(data.article_links, self.path, key), self.render_links)

    def render_links(self, links):
        for row in links:
            self.details.addWidget(button(row["title"], partial(self.host.open_knowledge, row["page"], row["target"])),
                                   0, Qt.AlignmentFlag.AlignLeft)
        self.details.addStretch(1)
