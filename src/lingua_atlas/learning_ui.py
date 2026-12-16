"""Native learning routes, exercises, due cards and local study records."""

import json
from functools import partial
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QPointF, QSignalBlocker, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QSpinBox, QTabWidget, QToolButton, QWidget,
)

from lingua_atlas import learning, learning_content as materials, learning_storage as storage
from lingua_atlas.database import connect
from lingua_atlas.knowledge import source_for_course
from lingua_atlas.speech import SpeechRequest
from lingua_atlas.ui_common import button, cell, choose, clear, combo, label, panel, scroll, table


def record_details(value):
    try:
        details = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return details if isinstance(details, dict) else {}


def row_buttons(box, *widgets):
    line = QHBoxLayout()
    for widget in widgets:
        line.addWidget(widget)
    line.addStretch(1)
    box.addLayout(line)


def populate(view, rows):
    view.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for col, item in enumerate(values):
            view.setItem(row, col, cell(str(item)))
    if rows:
        view.selectRow(0)


def display_time(value):
    return (value or "—")[:16].replace("T", " ")


def review_dashboard(paths, language):
    learning._legacy_context(paths)
    with connect(paths.user, readonly=True) as user:
        return learning.review_queue(user, language=language), learning.wrong_answers(user, language)


def profile_dashboard(paths, collection):
    with connect(paths.user, readonly=True) as user:
        data = storage.plans(user)
        today = {row[0]: (row[1], row[2]) for row in user.execute("""
             SELECT c.language_id,count(*),sum(COALESCE(json_extract(h.result_json,'$.duration_ms'),0))
             FROM test_history h JOIN study_context c ON h.study_record_id=c.study_record_id
             WHERE date(h.completed_at)=date('now') GROUP BY c.language_id""")}
        for plan in data:
            plan["done"], plan["ms"] = today.get(plan["language_id"], (0, 0))
        return data, storage.collections(user), list(storage.favorite_rows(paths, collection, limit=1000))


def _study_stats(paths, language):
    return learning.stats(paths, language)


class RetentionPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.interval = 0
        self.setMinimumHeight(129)
        self.setAccessibleName("根据选中卡片复习间隔估算保持率")

    def set_interval(self, interval):
        self.interval = interval
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(self.palette().windowText().color())
        if not self.interval:
            painter.drawText(12, 27, "选择有已验证调度的卡片可查看估算曲线。")
            return
        x, y, width, height = 42, 26, max(100, self.width() - 85), 65
        painter.drawLine(x, y, x, y + height)
        painter.drawLine(x, y + height, x + width, y + height)
        for point, value in ((0, "0"), (.5, str(self.interval)), (1, str(2*self.interval))):
            painter.drawText(int(x + point*width), y + height + 19, value)
        painter.drawText(3, y + 4, "100%")
        painter.drawText(3, y + height, "75%")
        painter.drawText(x, 15, "估计保持率 · 最近复习后经过的天数")
        painter.setPen(QPen(self.palette().windowText().color(), 2))
        painter.drawPolyline([
            QPointF(x + width * j / 32, y + height * (1 - learning.retention(self.interval, self.interval * j / 16)) / .25)
            for j in range(33)
        ])


class StudyPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host, self.paths = host, host.paths
        self.languages = host.languages
        self.busy = False
        self.session_id = ""
        self.items = []
        self.index = 0
        self.displayed = None
        self.grade = None
        self.review_rows = []
        self.error_rows = []
        self.collection_items = []
        self.profile_rows = []
        self.restore_pending = False
        self.mode = "practice"
        outer = panel(self, (22, 13, 22, 13), 7)
        outer.addWidget(label("学习与练习", "pageTitle"))
        self.tabs = QTabWidget()
        self.tabs.addTab(self._routes(), "学习路线")
        self.tabs.addTab(self._practice(), "专项练习")
        self.tabs.addTab(self._reviews(), "复习与错题")
        self.tabs.addTab(self._statistics(), "学习统计")
        self.tabs.addTab(self._profile(), "计划与用户资料")
        self.tabs.currentChanged.connect(self.refresh_tab)
        outer.addWidget(self.tabs, 1)
        self.status = label("", "caption", wrap=True)
        outer.addWidget(self.status)

    def _routes(self):
        body = QWidget()
        layout = panel(body, spacing=9)
        self.route_language = combo(self.languages.items(), "学习语言")
        choose(self.route_language, "en")
        self.route_level = combo((), "软件内部学习等级")
        row_buttons(layout, label("语言"), self.route_language, label("学习路线"), self.route_level)
        self.route_summary = label("", wrap=True)
        layout.addWidget(self.route_summary)
        links = QWidget()
        self.route_links = panel(links, (0, 0, 0, 0), 5)
        layout.addWidget(links)
        layout.addWidget(label("学习模式", "section"))
        for choices in (
            (("自由浏览", self.free_browse), ("遮盖背诵", partial(self.open_mode, "mask")),
             ("单词闪卡", partial(self.open_mode, "card")), ("间隔重复", self.open_reviews)),
            (("跨语言联想", partial(self.open_mode, "association")), ("平行文本阅读", partial(self.host.navigate, "reader")),
             ("语法专项", partial(self.open_mode, "grammar")), ("自由探索", partial(self.host.navigate, "pedia"))),
        ):
            row_buttons(layout, *(button(title, action) for title, action in choices))
        layout.addStretch()
        self.route_language.currentIndexChanged.connect(self.configure_levels)
        self.route_level.currentIndexChanged.connect(self.show_route)
        return scroll(body)

    def configure_levels(self):
        lang = self.route_language.currentData()
        with QSignalBlocker(self.route_level):
            self.route_level.clear()
            if lang in materials.CLASSIC_CODES:
                for item in learning.CLASSICAL:
                    self.route_level.addItem(item, item)
            else:
                for level, title in zip(learning.LEVELS, materials.LEVEL_NAMES, strict=True):
                    self.route_level.addItem(f"{level} · {title}", level)
        self.show_route()

    def show_route(self):
        lang, level = self.route_language.currentData(), self.route_level.currentData()
        self.route_summary.setText("古典入门路线，采用有来源的文字、课程和文献。" if lang in materials.CLASSIC_CODES
                                   else "L0–L6 为开放的内部路线。词频练习使用现有语料指标；主题、语法和阅读遵循资料覆盖。")
        clear(self.route_links)
        self.host.queries.request("learning-route", partial(materials.curriculum, self.paths, lang, level),
                                  partial(self.render_route, lang, level))

    def render_route(self, language, level, result, error):
        clear(self.route_links)
        if not result:
            self.route_links.addWidget(label(error or f"{self.languages[language]} · {level} 暂无可编排资料。", "subtle"))
        for kind, title, value in result or ():
            self.route_links.addWidget(button(title, partial(self.route_action, language, level, kind, value)),
                                       0, Qt.AlignmentFlag.AlignLeft)

    def route_action(self, lang, level, kind, key):
        if kind == "script":
            self.host.navigate("scripts", load=False)
            self.host.script_page.focus_course(source_for_course(lang))
        elif kind == "phonetics":
            self.host.navigate("phonetics")
            choose(self.host.phonetics.language, lang)
        elif kind == "drill":
            self.open_mode("spelling", languages=(lang,))
            if level in learning.LEVELS:
                choose(self.difficulty, level)
        elif kind == "topic":
            self.host.open_topic(key)
            self.host.dictionary.configure(language=lang)
            self.host.dictionary.run()
        elif kind == "sentences":
            self.host.open_knowledge("parallel", " ", lang)
        elif kind == "reader":
            self.host.open_reading_sentence(key, 1)
        elif kind == "roots":
            self.host.open_knowledge("roots", key)
        elif kind == "grammar":
            self.host.open_grammar(key, lang)

    def free_browse(self):
        self.host.open_language(self.route_language.currentData())

    def _practice(self):
        body = QWidget()
        layout = panel(body, spacing=8)
        self.kind = combo(((i, learning.TITLES[i]) for i in (*learning.QUESTION_TYPES, "grammar", "card")),
                          "题型")
        self.scope_menu = QToolButton(text="测试语言")
        self.scope_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.scope_menu)
        use_combo = menu.addAction("采用多语言对照中的组合")
        use_combo.triggered.connect(self.use_comparison_scope)
        menu.addSeparator()
        self.checks = {}
        for code, title in self.languages.items():
            action = menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(code in {"en", "cmn", "ja", "fr", "de"})
            action.toggled.connect(self.update_scope_title)
            self.checks[code] = action
        self.scope_menu.setMenu(menu)
        self.update_scope_title()
        with connect(self.paths.content, readonly=True) as db:
            topics = [("v:" + r["id"], "词汇 · " + r["label_zh"]) for r in self.host.topic_rows]
            topics.extend(("g:" + code, "语法 · " + title) for code, title in db.execute(
                "SELECT id,name_zh FROM grammar_topics ORDER BY name_zh,id"))
            topics.append(("g:agreement", "语法 · 主谓一致"))
        self.topic = combo([("", "全部知识点"), *topics], "知识点")
        self.topic.setMaximumWidth(150)
        self.difficulty = combo([("", "全部难度"), *((i, i) for i in learning.LEVELS)], "内部难度")
        self.frequency = combo(((None, "全部词频"), ((5.0, None), "Zipf ≥ 5"), ((4.0, 5.0), "4 ≤ Zipf < 5"),
                               ((3.0, 4.0), "3 ≤ Zipf < 4"), ((None, 3.0), "Zipf < 3")), "词频范围")
        self.priority = combo((("", "正常顺序"), ("wrong", "错题优先"), ("unmastered", "未掌握优先")), "优先方式")
        self.limit = QSpinBox()
        self.limit.setAccessibleName("题量")
        self.limit.setRange(1, 40)
        self.limit.setValue(10)
        self.limit.setSuffix(" 题")
        self.start_button = button("开始练习", self.start, primary=True)
        self.field_menu = QToolButton(text="闪卡字段")
        self.field_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.field_menu)
        self.fields = {}
        for code, text in (("head", "词头"), ("gloss", "释义"), ("ipa", "音标／转写"), ("related", "所选语言对应")):
            item = menu.addAction(text)
            item.setCheckable(True)
            item.setChecked(code != "head")
            self.fields[code] = item
        self.field_menu.setMenu(menu)
        row_buttons(layout, self.kind, self.scope_menu, self.topic, self.difficulty)
        row_buttons(layout, self.frequency, self.priority, self.limit, self.field_menu, self.start_button)
        self.question_area = QWidget()
        self.question_box = panel(self.question_area, (7, 7, 7, 7), 8)
        layout.addWidget(scroll(self.question_area), 1)
        return body

    def update_scope_title(self):
        self.scope_menu.setText(f"测试语言 · {sum(a.isChecked() for a in self.checks.values())}")

    def use_comparison_scope(self):
        state = self.host.compare_page.state
        self.pick_languages((state["base"], *state["targets"]))

    def pick_languages(self, languages):
        for code, item in self.checks.items():
            item.setChecked(code in languages)

    def open_mode(self, mode, *, languages=()):
        self.tabs.setCurrentIndex(1)
        self.mode = mode
        choose(self.kind, {"mask": "card", "association": "cognate"}.get(mode, mode))
        if languages:
            self.pick_languages(languages)
        if mode == "association":
            if len(self.selected_languages()) < 2:
                self.pick_languages(("en", "de", "la"))
            self.status.setText("选定语种后开始，可练习同源、借词和形似关系。词根详情可沿源条目探索。")
        elif mode == "mask":
            self.status.setText("可选择语种与要遮盖的字段，翻面后自评掌握度。平行文本的分语言遮盖在阅读页。")
        self.start_button.setText("开始背诵" if mode == "mask" else "开始练习")

    def selected_languages(self):
        order = [self.host.compare_page.state["base"], *self.host.compare_page.state["targets"], *self.languages]
        return tuple(code for code in dict.fromkeys(order) if self.checks[code].isChecked())

    def scope(self):
        min_zipf, max_zipf = self.frequency.currentData() or (None, None)
        return learning.Scope(self.selected_languages(), self.topic.currentData(), self.difficulty.currentData(),
                              min_zipf, max_zipf, self.limit.value(), self.priority.currentData(),
                              int(monotonic() * 1000))

    def picked_fields(self):
        return tuple(name for name, item in self.fields.items() if item.isChecked())

    def start(self):
        if self.busy or not self.host.allow_user_edit():
            return
        kind = self.kind.currentData()
        scope, fields = self.scope(), self.picked_fields()
        self.start_button.setEnabled(False)
        self.status.setText("正在从本地资料挑选可验证的题目…")
        self.host.queries.request(
            "learning-generate", partial(materials.generate, self.paths, kind, scope,
                                         speech=self.host.speech.service, fields=fields),
            partial(self.start_received, "mask" if self.mode == "mask" and kind == "card" else kind),
        )

    def start_received(self, mode, result, error):
        self.start_button.setEnabled(True)
        if error or not result:
            self.status.setText(error or "无法生成练习")
            return
        items, reason = result
        self.status.setText(reason or f"已载入 {len(items)} 道题。")
        if not items:
            return
        self.begin_session(mode, items)

    def begin_session(self, mode, items):
        self.session_id = learning.save_session(self.paths, mode, items)
        self.mode, self.items, self.index = mode, items, 0
        self.tabs.setCurrentIndex(1)
        self.render_question()

    def resume(self):
        with connect(self.paths.user, readonly=True) as user:
            saved = learning.stored_session(user)
        if saved:
            self.session_id, self.mode, self.index, self.items = saved
            self.render_question()
        else:
            self.render_question()

    def render_question(self):
        clear(self.question_box)
        self.grade = None
        self.displayed = None
        if self.index >= len(self.items):
            self.question_box.addWidget(label("本次练习已完成。" if self.items else "选好题型和语言，即可开始练习。",
                                               "section"))
            self.question_box.addStretch()
            return
        question = self.items[self.index]
        self.displayed = question
        code = question.target.language
        self.question_box.addWidget(label(f"{self.index + 1}／{len(self.items)} · {learning.TITLES[question.kind]}",
                                          "caption"))
        self.question_box.addWidget(label(question.prompt, "section", wrap=True))
        self._reset_clock()
        self.answer = None
        self.listbox = None
        if question.audio:
            row_buttons(self.question_box,
                        button("离线播放", partial(self.host.speech.start, [SpeechRequest(**question.audio)])),
                        button("慢速", partial(self.host.speech.start, [SpeechRequest(**question.audio)], slow=True)))
        if question.choices or question.tiles:
            self.listbox = QListWidget()
            self.listbox.setMaximumHeight(205)
            self.listbox.setAccessibleName("选择答案" if question.choices else "排序词块")
            for value in question.choices or question.tiles:
                display = self.languages.get(value, value) if question.kind == "identify" else value
                item = QListWidgetItem(display)
                item.setData(Qt.ItemDataRole.UserRole, value)
                self.listbox.addItem(item)
            self.question_box.addWidget(self.listbox)
            if question.tiles:
                self.listbox.setDragDropMode(QListWidget.DragDropMode.InternalMove)
                row_buttons(self.question_box, button("上移", partial(self.move_tile, -1)),
                            button("下移", partial(self.move_tile, 1)))
        elif question.kind != "card":
            self.answer = QLineEdit(placeholderText="输入答案")
            self.answer.setMaxLength(4000)
            self.answer.returnPressed.connect(self.submit)
            self.question_box.addWidget(self.answer)
        self.submit_button = button("翻到背面" if question.kind == "card" else "提交答案", self.submit,
                                    primary=True)
        self.skip_button = button("跳过", self.skip)
        row_buttons(self.question_box, self.submit_button, self.skip_button)
        response = QWidget()
        self.response = panel(response, (0, 0, 0, 0), 8)
        self.question_box.addWidget(response)
        self.question_box.addStretch()

    def _reset_clock(self):
        self.started = monotonic()

    def move_tile(self, delta):
        row = self.listbox.currentRow()
        if row >= 0 and 0 <= row + delta < self.listbox.count():
            item = self.listbox.takeItem(row)
            self.listbox.insertItem(row + delta, item)
            self.listbox.setCurrentItem(item)

    def current_answer(self):
        if self.answer is not None:
            return self.answer.text()
        if self.displayed.tiles:
            return " ".join(self.listbox.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.listbox.count()))
        if self.listbox is not None and self.listbox.currentItem():
            return self.listbox.currentItem().data(Qt.ItemDataRole.UserRole)
        return ""

    def submit(self):
        if not self.displayed or self.grade is not None:
            return
        self.status.clear()
        if self.displayed.kind == "card":
            self.finish_response(self.displayed, "", "reference")
            return
        self.grade_answer(self.current_answer())

    def grade_answer(self, answer, *, rating=None):
        if not self.host.allow_user_edit():
            return
        try:
            result = learning.grade_session(self.paths, self.session_id, self.index, answer,
                                           rating=rating, elapsed=round((monotonic() - self.started) * 1000))
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.grade = result if result["outcome"] != "reference" else None
        self.finish_response(self.displayed, answer, result["outcome"])

    def finish_response(self, question, answer, outcome):
        clear(self.response)
        messages = {"correct": "答案已保存。", "incorrect": "本题已记录在错题本。",
                    "review": "已安排下次复习。", "reference": "对照参考答案后自评。"}
        self.response.addWidget(label(messages[outcome], "section"))
        for value in question.answers:
            if question.kind == "identify":
                value = self.languages.get(value, value)
            self.response.addWidget(label(value, wrap=True))
        if question.reference:
            self.response.addWidget(label(question.reference, wrap=True))
        self.response.addWidget(label(question.source, "caption", wrap=True))
        self.submit_button.setEnabled(False)
        if outcome == "reference":
            actions = [button(name, partial(self.grade_answer, answer, rating=grade))
                       for grade, name in learning.RATINGS]
            row_buttons(self.response, *actions)
        else:
            self.skip_button.setEnabled(False)
            self.response.addWidget(label("下次复习 · " + display_time(self.grade["due_at"]) + " UTC", "caption"))
            self.response.addWidget(button("下一题", self.next_question, primary=True), 0, Qt.AlignmentFlag.AlignLeft)

    def next_question(self):
        self.index += 1
        self.render_question()

    def skip(self):
        if self.host.allow_user_edit():
            learning.skip_session(self.paths, self.session_id, self.index)
            self.next_question()

    def _reviews(self):
        body = QWidget()
        layout = panel(body, spacing=6)
        self.review_language = combo([("", "所有语言"), *self.languages.items()], "复习语言")
        self.review_language.currentIndexChanged.connect(self.refresh_reviews)
        row_buttons(layout, self.review_language, button("开始到期复习", self.review_start, primary=True),
                    button("错题优先练习", self.practice_error))
        self.due = table(("语言", "到期条目", "下次复习 · UTC", "稳定间隔／易度", "掌握", "学习／对／错"))
        self.due.itemSelectionChanged.connect(self.plot_review)
        layout.addWidget(self.due, 2)
        self.plot = RetentionPlot()
        layout.addWidget(self.plot)
        layout.addWidget(label("最近错题", "section"))
        self.errors = table(("语言", "原记录", "题型", "时间 · UTC"))
        layout.addWidget(self.errors, 2)
        row_buttons(layout, button("查看错题详情", self.inspect_error))
        return body

    def open_reviews(self):
        self.tabs.setCurrentIndex(2)
        self.refresh_reviews()

    def refresh_reviews(self):
        self.host.queries.request("learning-review", partial(review_dashboard, self.paths,
                                                             self.review_language.currentData()), self.render_reviews)

    def render_reviews(self, data, error):
        if error:
            self.status.setText(error)
            return
        self.review_rows, self.error_rows = data
        with QSignalBlocker(self.due):
            populate(self.due, [(self.languages.get(r["language_id"], r["language_id"]), r["label"],
                                 display_time(r["due_at"]), self.describe_review(r), r["mastery"] or "未标记",
                                 f"{r['attempts']}／{r['correct']}／{r['wrong']}")
                                for r in self.review_rows])
            for pos, review in enumerate(self.review_rows):
                self.due.item(pos, 5).setToolTip(
                    f"最近学习 · {display_time(review['last_review'])} UTC；"
                    f"最近正确 · {display_time(review['last_correct'])} UTC"
                )
        self.plot_review()
        populate(self.errors, [(self.languages.get(r["language_id"], r["language_id"]), r["label"],
                                learning.TITLES.get(record_details(r["detail_json"]).get("type"), "既有错题"),
                                display_time(r["occurred_at"])) for r in self.error_rows])
        self.status.setText(f"当前到期队列 {len(self.review_rows)} 项，显示最近 {len(self.error_rows)} 条错题。")

    @staticmethod
    def describe_review(row):
        if row["algorithm_version"] != learning.ALGORITHM:
            return "旧调度"
        state = learning.Review.read(row["state_json"])
        return f"{state.interval} 天 · {state.ease:.2f}" if state.interval else "待初次复习"

    def plot_review(self):
        row = self.due.currentRow()
        if 0 <= row < len(self.review_rows):
            entry = self.review_rows[row]
            self.plot.set_interval(learning.Review.read(entry["state_json"]).interval
                                   if entry["algorithm_version"] == learning.ALGORITHM else 0)
        else:
            self.plot.set_interval(0)

    def review_start(self):
        if self.host.allow_user_edit():
            self.host.queries.request("learning-review-cards",
                                     partial(materials.review_cards, self.paths, self.review_language.currentData(),
                                             fields=self.picked_fields()), self.review_generated)

    def review_generated(self, result, error):
        if error:
            self.status.setText(error)
            return
        questions, missing = result
        self.status.setText(f"暂缺内容 {len(missing)} 项，保留原复习记录。" if missing else "开始复习已到期条目。")
        if not questions:
            self.status.setText("当前没有可练习的到期内容。" + (f"缺少原资料 {len(missing)} 项。" if missing else ""))
            return
        self.begin_session("review", questions)

    def practice_error(self):
        row = self.errors.currentRow()
        if not 0 <= row < len(self.error_rows):
            self.status.setText("请选择错题。")
            return
        error = self.error_rows[row]
        kind = record_details(error["detail_json"]).get("type", "meaning")
        self.open_mode(kind if kind in learning.TITLES else "meaning")
        choose(self.priority, "wrong")
        if kind not in {"translation", "identify", "cross", "cognate"}:
            self.pick_languages((error["language_id"],))

    def inspect_error(self):
        row = self.errors.currentRow()
        if not 0 <= row < len(self.error_rows):
            self.status.setText("请选择错题。")
            return
        error = record_details(self.error_rows[row]["detail_json"])
        QMessageBox.information(self, "错题详情", "\n\n".join([
            error.get("prompt", ""), "当时的答案 · " + error.get("entry", ""),
            "参考答案 · " + " / ".join(error.get("reference", ())), error.get("source", "")
        ]))

    def _statistics(self):
        body = QWidget()
        layout = panel(body)
        self.stats_language = combo([("", "跨语种记录合计"), *self.languages.items()], "统计语言")
        self.stats_language.currentIndexChanged.connect(self.refresh_stats)
        row_buttons(layout, self.stats_language, button("刷新统计", self.refresh_stats))
        self.figures = label("", "section", wrap=True)
        layout.addWidget(self.figures)
        self.weak = label("", "caption", wrap=True)
        layout.addWidget(self.weak)
        self.distribution = table(("语言", "内容", "内部难度", "已学习", "已掌握"))
        layout.addWidget(self.distribution, 1)
        self.days = table(("UTC 日期", "语言", "知识点", "练习", "正确", "错误", "时间"))
        layout.addWidget(self.days, 1)
        self.latest = table(("最近学习 · UTC", "语言", "条目", "题型"))
        layout.addWidget(self.latest, 1)
        return body

    def refresh_stats(self):
        self.host.queries.request("learning-stats", partial(_study_stats, self.paths, self.stats_language.currentData()),
                                  self.render_stats)

    def render_stats(self, info, error):
        if error:
            self.status.setText(error)
            return
        total = sum(r["total"] for r in info["subjects"] if r["content_type"] == "sense")
        mastery = sum(r["mastered"] or 0 for r in info["subjects"] if r["content_type"] == "sense")
        ratio = info["automatic_correct"] + info["automatic_incorrect"]
        accuracy = f"{100*info['automatic_correct']/ratio:.1f}%" if ratio else "—"
        held = info["estimated_retention"]
        predicted = f"{held:.0%}" if held is not None else "—"
        self.figures.setText(f"已学习义项 {total}　已掌握 {mastery}　到期 {info['due']}　错题 {info['errors']}\n"
                             f"自动判分正确率 {accuracy}　练习 {info['ms']/60000:.1f} 分钟　估计保持率 {predicted}")
        topics = ["%s · %s 错 %d 次" % (self.languages.get(code, code), topic, wrong)
                  for code, topic, wrong, _correct in info["weak"]]
        self.weak.setText("薄弱知识点 · " + "、".join(topics) if topics else "暂无按知识点归类的错题。")
        kinds = {"sense": "词汇义项", "grammar": "语法课", "sentence": "句子", "etymology": "词源"}
        populate(self.distribution, [(self.languages.get(r["language_id"], r["language_id"]),
                                     kinds.get(r["content_type"], r["content_type"]), r["difficulty"],
                                     r["total"], r["mastered"] or 0) for r in info["subjects"]])
        populate(self.days, [(r["day"] or "—", self.languages.get(r["language_id"], r["language_id"]), r["topic"] or "—",
                             r["attempts"], r["correct"], r["incorrect"], f"{r['ms']/60000:.1f}m")
                            for r in info["rows"][:180]])
        populate(self.latest, [(display_time(r["completed_at"]), self.languages.get(r["language_id"], r["language_id"]),
                                r["label"], learning.TITLES.get(record_details(r["result_json"]).get("type"), "旧记录"))
                               for r in info["latest"]])

    def _profile(self):
        body = QWidget()
        layout = panel(body, spacing=7)
        layout.addWidget(label("自定义计划", "section"))
        self.plan_language = combo(self.languages.items(), "计划语言")
        self.plan_language.currentIndexChanged.connect(self.plan_fields)
        self.plan_items = QSpinBox()
        self.plan_items.setRange(1, 500)
        self.plan_items.setValue(10)
        self.plan_items.setSuffix(" 项／天")
        self.plan_minutes = QSpinBox()
        self.plan_minutes.setRange(1, 720)
        self.plan_minutes.setValue(10)
        self.plan_minutes.setSuffix(" 分钟／天")
        self.focus = QLineEdit(placeholderText="主题或知识点")
        self.focus.setMaxLength(240)
        row_buttons(layout, self.plan_language, self.plan_items, self.plan_minutes, self.focus,
                    button("保存计划", self.save_plan))
        self.plan_overview = label("", wrap=True)
        layout.addWidget(self.plan_overview)
        layout.addWidget(label("自定义收藏夹", "section"))
        self.collection_view = combo([("", "全部收藏")], "当前收藏夹")
        self.collection_view.currentIndexChanged.connect(self.refresh_profile)
        row_buttons(layout, self.collection_view, button("新建收藏夹", self.new_collection),
                    button("收录到指定收藏夹", self.add_collection_member),
                    button("从此收藏夹移除", self.remove_collection_member))
        layout.addWidget(label("列表显示前 1,000 条，CSV 导出包含所选收藏夹中的全部义项。", "caption"))
        self.favorite_view = table(("语言", "词条", "义项"))
        self.favorite_view.cellDoubleClicked.connect(self.open_favorite)
        layout.addWidget(self.favorite_view, 1)
        self.profile_buttons = [
            button("保存用户备份", self.save_backup), button("从备份恢复", self.select_backup),
            button("导出收藏 CSV", partial(self.export_file, "favorites")),
            button("导出错题 CSV", partial(self.export_file, "errors")),
        ]
        row_buttons(layout, *self.profile_buttons)
        layout.addWidget(label("用户库 · " + str(self.paths.user), "caption", wrap=True))
        return body

    def plan_fields(self):
        language = self.plan_language.currentData()
        entry = next((i for i in self.profile_rows if i["language_id"] == language), None) or {}
        self.plan_items.setValue(entry.get("daily_items", 10))
        self.plan_minutes.setValue(entry.get("daily_minutes", 10))
        self.focus.setText(entry.get("focus", ""))

    def save_plan(self):
        if self.host.allow_user_edit():
            storage.save_plan(self.paths, self.plan_language.currentData(), self.plan_items.value(),
                              self.plan_minutes.value(), self.focus.text())
            self.refresh_profile()
            self.status.setText("计划已保存。")

    def refresh_profile(self):
        key = self.collection_view.currentData() or ""
        self.host.queries.request("learning-profile", partial(profile_dashboard, self.paths, key),
                                  partial(self.render_profile, key))

    def render_profile(self, key, result, error):
        if error:
            self.status.setText(error)
            return
        self.profile_rows, self.collection_items, self.saved_favorites = result
        self.plan_fields()
        self.plan_overview.setText("　".join(
            f"{self.languages.get(p['language_id'], p['language_id'])} · UTC 今日 {p['done']}/{p['daily_items']} 项"
            f"、{p['ms']/60000:.1f}/{p['daily_minutes']} 分钟" + (" · " + p["focus"] if p["focus"] else "") for p in self.profile_rows
        ) or "暂无自定义计划")
        with QSignalBlocker(self.collection_view):
            self.collection_view.clear()
            self.collection_view.addItem("全部收藏", "")
            for item in self.collection_items:
                self.collection_view.addItem(f"{item['title']} · {item['members']}", item["id"])
            choose(self.collection_view, key)
        populate(self.favorite_view, [(self.languages.get(row["language_id"], row["language_id"]),
                                       row["lemma"] or "原内容暂不可用", row["gloss"]) for row in self.saved_favorites])

    def open_favorite(self, row, _column):
        favorite = self.saved_favorites[row]
        if favorite["lexeme_id"]:
            self.host.open_saved_sense(favorite)
        else:
            self.status.setText("原内容暂不可用，收藏 ID 仍保留。")

    def new_collection(self):
        if not self.host.allow_user_edit():
            return
        title, ok = QInputDialog.getText(self, "新建收藏夹", "名称")
        if ok:
            try:
                storage.create_collection(self.paths, title)
            except ValueError as error:
                self.status.setText(str(error))
            else:
                self.refresh_profile()

    def add_collection_member(self):
        row = self.favorite_view.currentRow()
        if row < 0 or not self.collection_items or not self.host.allow_user_edit():
            self.status.setText("请先创建收藏夹并选择已收藏义项。")
            return
        items = {c["title"]: c["id"] for c in self.collection_items}
        title, ok = QInputDialog.getItem(self, "移动或收录", "收藏夹", list(items), 0, False)
        if ok:
            try:
                storage.add_favorite_member(self.paths, items[title], self.saved_favorites[row]["id"])
            except ValueError as error:
                self.status.setText(str(error))
            else:
                self.refresh_profile()

    def remove_collection_member(self):
        row, collection = self.favorite_view.currentRow(), self.collection_view.currentData()
        if row >= 0 and collection and self.host.allow_user_edit():
            storage.remove_favorite_member(self.paths, collection, self.saved_favorites[row]["id"])
            self.refresh_profile()
        else:
            self.status.setText("请从指定收藏夹选择一条义项。")

    def save_backup(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存用户库备份", "lingua-atlas-user.sqlite3", "SQLite (*.sqlite3)")
        if path:
            self.profile_operation(partial(storage.backup_user, self.paths, Path(path), replace=True))

    def select_backup(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择用户库备份", "", "SQLite (*.sqlite3)")
        if not path:
            return
        if QMessageBox.question(self, "恢复用户库", "程序将先保留恢复前备份，再使用所选用户数据。恢复完成后窗口关闭。"
                                ) == QMessageBox.StandardButton.Yes:
            self.restore_pending = True
            self.profile_operation(partial(storage.restore_user, self.paths, Path(path)))

    def export_file(self, kind):
        path, _ = QFileDialog.getSaveFileName(self, "导出本地 CSV", kind + ".csv", "CSV (*.csv)")
        if path:
            self.profile_operation(partial(storage.export_csv, self.paths, Path(path), kind,
                                           collection=self.collection_view.currentData() or ""))

    def profile_operation(self, operation):
        if not self.host.allow_user_edit():
            self.restore_pending = False
            return
        self.busy = True
        for control in self.profile_buttons:
            control.setEnabled(False)
        self.host.queries.request("learning-files", operation, self.profile_done)

    def profile_done(self, result, error):
        self.busy = False
        for control in self.profile_buttons:
            control.setEnabled(True)
        if self.restore_pending and not error:
            self.restore_pending = False
            self.host.deferred_settings.clear()
            self.host.deferred_recent.clear()
            QMessageBox.information(self, "恢复完成", f"恢复前的备份已保存到\n{result}")
            self.host.close()
            return
        self.restore_pending = False
        self.host.flush_user_writes()
        self.status.setText(error or f"已完成 · {result}")

    def refresh_tab(self, *_):
        index = self.tabs.currentIndex()
        if index == 0:
            self.configure_levels() if self.route_level.count() == 0 else self.show_route()
        elif index == 1:
            if not self.session_id:
                self.resume()
        elif index == 2:
            self.refresh_reviews()
        elif index == 3:
            self.refresh_stats()
        else:
            self.refresh_profile()
