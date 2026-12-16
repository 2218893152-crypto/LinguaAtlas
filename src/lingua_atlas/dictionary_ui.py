"""Native dictionary pages, sense selection and source inspection."""

from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLineEdit, QPlainTextEdit, QWidget,
)

from lingua_atlas.ui_common import (
    Queries, button, cell, choose, clear, combo, label, panel, scroll, table,
)
from lingua_atlas.workbench_data import KINDS, POS, Filters, Lookup, read_entry, run_lookup

MODES = (("text", "词头／词形"), ("exact", "精确词形"), ("gloss", "释义"), ("concept", "语义概念"))
DIFFICULTIES = (("", "全部难度"), ("common", "常见 ≥ 5"), ("intermediate", "中频 3.5–5"),
                ("rare", "低频 < 3.5"), ("unknown", "难度未知"))


def fit_filters(*widgets):
    for widget in widgets:
        widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        widget.setMinimumContentsLength(5)


class DictionaryPage(QWidget):
    entry_requested = Signal(str, str)
    preferences_changed = Signal(object)

    def __init__(self, paths, languages, families, topics, queries, *, private=False):
        super().__init__()
        self.paths, self.languages, self.families = paths, languages, families
        self.queries, self.private = queries, private
        self.channel = "personal-lookup" if private else "dictionary-lookup"
        self.active_request = None
        self.rows = []
        self.offsets = [None]
        self.next_cursor = None
        box = panel(self)
        top = QHBoxLayout()
        top.addWidget(label("私人词表" if private else "词汇词典", "pageTitle"))
        top.addStretch(1)
        self.actions = top
        box.addLayout(top)
        options = QHBoxLayout()
        self.text = QLineEdit(placeholderText="输入词头、词形或释义")
        self.text.setAccessibleName("词典检索")
        self.text.setMaxLength(256)
        self.text.setClearButtonEnabled(True)
        self.mode = combo(MODES[:3] if private else MODES, "检索方式")
        self.language = combo((("", "全部语言"), *languages.items()), "查询语言")
        fit_filters(self.mode, self.language)
        options.addWidget(self.text, 3)
        options.addWidget(self.mode)
        options.addWidget(self.language)
        options.addWidget(button("检索", self.run, primary=True))
        self.text.returnPressed.connect(self.run)
        box.addLayout(options)

        group_names = {row["family"]: row["label"] for row in families.values()}
        self.family = combo((("", "全部语系"), *sorted(group_names.items(), key=lambda row: row[1])), "语系筛选")
        self.topic = combo((("", "全部主题"), *topics), "主题筛选")
        self.pos = combo((("", "全部词性"), *POS.items()), "词性筛选")
        self.zipf = combo(((None, "全部词频"), (3.5, "Zipf ≥ 3.5"), (4.0, "Zipf ≥ 4"), (5.0, "Zipf ≥ 5")), "词频筛选")
        self.difficulty = combo(DIFFICULTIES, "难度筛选")
        self.difficulty.setToolTip("难度是基于实际词频的估计。缺少词频时标记为未知。")
        if not private:
            filters = QHBoxLayout()
            for widget in (self.family, self.topic, self.pos, self.zipf, self.difficulty):
                fit_filters(widget)
                filters.addWidget(widget, 1)
                widget.currentIndexChanged.connect(self.run)
            box.addLayout(filters)
        self.mode.currentIndexChanged.connect(self.run)
        self.language.currentIndexChanged.connect(self.run)

        self.results = table(("词条", "语言／词性", "释义预览", "数据来源"))
        self.results.setAccessibleName("词典结果")
        self.results.verticalHeader().setDefaultSectionSize(58)
        box.addWidget(self.results, 1)
        self.results.currentCellChanged.connect(self._selection)
        self.results.cellActivated.connect(lambda row, _column: self._selection(row))
        footer = QHBoxLayout()
        self.status = label("", "caption", wrap=True)
        self.previous = button("上一页", self.go_back)
        self.next = button("下一页", self.go_next)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        footer.addWidget(self.status, 1)
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        box.addLayout(footer)

    def focus_search(self):
        self.text.setFocus()
        self.text.selectAll()

    def state(self):
        fields = ("mode", "language", "family", "topic", "pos", "zipf", "difficulty")
        return {**{name: getattr(self, name).currentData() for name in fields}, "text": self.text.text()}

    def configure(self, **state):
        for name, value in state.items():
            if name == "text":
                self.text.setText(value if isinstance(value, str) else "")
            elif name in ("mode", "language", "family", "topic", "pos", "zipf", "difficulty"):
                widget = getattr(self, name)
                previous = widget.blockSignals(True)
                choose(widget, value)
                widget.blockSignals(previous)

    def run(self):
        code, family = self.language.currentData(), self.family.currentData()
        languages = tuple(lang for lang in self.languages if (not code or lang == code)
                          and (not family or self.families.get(lang, {}).get("family") == family))
        self.active_request = Lookup(
            text=self.text.text(), languages=languages, mode=self.mode.currentData(),
            filters=Filters(topic=self.topic.currentData(), pos=self.pos.currentData(),
                            minimum_zipf=self.zipf.currentData(), difficulty=self.difficulty.currentData()),
            private=self.private,
        )
        self.offsets = [None]
        self.preferences_changed.emit(self.state())
        self.load()

    def load(self):
        self.status.setText("正在查询本地词库…")
        self.next.setEnabled(False)
        self.previous.setEnabled(False)
        self.queries.request(self.channel, partial(run_lookup, self.paths, self.active_request, self.offsets[-1]),
                             self.render)

    def render(self, result, error):
        self.results.blockSignals(True)
        self.results.clearContents()
        self.rows, self.next_cursor = ([], None) if error else result
        self.results.setRowCount(len(self.rows))
        for index, hit in enumerate(self.rows):
            info = self.languages[hit["language_id"]]
            if hit["pos"]:
                info += " · " + POS.get(hit["pos"], hit["pos"])
            if hit["zipf"] is not None:
                info += f"\nZipf {hit['zipf']:.2f}"
            values = (hit["lemma"], info, hit["preview"] or "暂无释义", hit["source"])
            for column, text in enumerate(values):
                self.results.setItem(index, column, cell(text, hit["id"]))
        self.results.blockSignals(False)
        page = len(self.offsets)
        self.status.setText(f"查询失败 · {error}" if error else
                            f"第 {page} 页 · {len(self.rows)} 条" if self.rows else "当前范围暂无匹配词条")
        self.previous.setEnabled(page > 1)
        self.next.setEnabled(self.next_cursor is not None)
        if self.rows:
            self.results.selectRow(0)
        else:
            self.entry_requested.emit("", "")

    def go_next(self):
        if self.next_cursor is not None:
            self.offsets.append(self.next_cursor)
            self.load()

    def go_back(self):
        if len(self.offsets) > 1:
            self.offsets.pop()
            self.load()

    def _selection(self, row, *_previous):
        if 0 <= row < len(self.rows):
            self.entry_requested.emit(self.rows[row]["id"], "")


class SensePicker(QDialog):
    """Choose a specific sense from either of the local lexicons."""

    def __init__(self, host, language, title, *, text="", lock_language=False):
        super().__init__(host)
        self.setWindowTitle(title)
        self.resize(720, 460)
        self.host = host
        self.queries = Queries(self)
        self.matches = []
        self.cursor = None
        self.value = None
        self.token = None
        self.items = []
        self.offset = None
        layout = panel(self)
        layout.addWidget(label(title, "section"))
        options = QHBoxLayout()
        self.text = QLineEdit(text, placeholderText="查找词条")
        self.text.setMaxLength(256)
        self.language = combo(host.languages.items(), "义项语言")
        choose(self.language, language)
        self.language.setEnabled(not lock_language)
        self.scope = combo(((False, "官方词库"), (True, "私人词表")), "查找范围")
        options.addWidget(self.text, 1)
        options.addWidget(self.language)
        options.addWidget(self.scope)
        options.addWidget(button("检索", self.search, primary=True))
        layout.addLayout(options)
        self.results = table(("词条", "释义预览"))
        layout.addWidget(self.results, 1)
        line = QHBoxLayout()
        self.status = label("", "caption")
        line.addWidget(self.status, 1)
        self.next = button("下一页", self.next_page)
        self.next.setEnabled(False)
        line.addWidget(self.next)
        layout.addLayout(line)
        self.senses = combo((), "选择一个独立义项")
        fit_filters(self.senses)
        layout.addWidget(self.senses)
        self.more = button("更多义项", self.more_senses)
        self.more.setEnabled(False)
        layout.addWidget(self.more)
        self.actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.actions.button(QDialogButtonBox.StandardButton.Ok).setText("选用义项")
        self.actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.actions.accepted.connect(self.confirm)
        self.actions.rejected.connect(self.reject)
        layout.addWidget(self.actions)
        self.results.currentCellChanged.connect(self.select_entry)
        self.senses.currentIndexChanged.connect(self.toggle_accept)
        self.text.returnPressed.connect(self.search)
        self.language.currentIndexChanged.connect(self.search)
        self.scope.currentIndexChanged.connect(self.search)
        self.toggle_accept()
        self.text.setFocus()
        if text:
            self.search()

    def search(self):
        self.request = Lookup(self.text.text(), (self.language.currentData(),), private=bool(self.scope.currentData()))
        self.load(None)

    def load(self, after):
        self.results.setRowCount(0)
        self.queries.invalidate("picker-senses")
        self.senses.clear()
        self.more.setEnabled(False)
        self.next.setEnabled(False)
        self.status.setText("正在查询…")
        self.queries.request("picker", partial(run_lookup, self.host.paths, self.request, after), self.show_results)

    def next_page(self):
        if self.cursor:
            self.load(self.cursor)

    def show_results(self, result, error):
        self.items, self.cursor = ([], None) if error else result
        self.results.setRowCount(len(self.items))
        for i, row in enumerate(self.items):
            self.results.setItem(i, 0, cell(row["lemma"]))
            self.results.setItem(i, 1, cell(row["preview"]))
        self.next.setEnabled(bool(self.cursor))
        self.status.setText(error or (f"本页 {len(self.items)} 条" if self.items else "当前范围暂无匹配词条"))
        if self.items:
            self.results.selectRow(0)

    def select_entry(self, row, *_previous):
        self.senses.clear()
        self.more.setEnabled(False)
        self.offset = None
        if 0 <= row < len(self.items):
            self.token = self.items[row]["id"]
            self.queries.request("picker-senses", partial(read_entry, self.host.paths, self.token), self.show_senses)

    def more_senses(self):
        self.more.setEnabled(False)
        self.queries.request("picker-senses", partial(read_entry, self.host.paths, self.token, after=self.offset),
                             self.show_senses)

    def show_senses(self, entry, error):
        if error or not entry:
            self.status.setText(error or "该词条当前不可读取")
            return
        for sense in entry["senses"]:
            self.senses.addItem(sense["gloss_display"], sense["id"])
        self.offset = entry["more_senses"]
        self.more.setEnabled(bool(self.offset))
        self.toggle_accept()

    def toggle_accept(self):
        self.actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.senses.currentData()))

    def confirm(self):
        if self.senses.currentData():
            self.value = self.senses.currentData()
            self.accept()

    def done(self, result):
        self.queries.shutdown()
        super().done(result)


class Inspector(QWidget):
    """Render one independent sense and its authoring controls."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.entry = None
        self.active = None
        self.context = None
        content = QWidget()
        self.form = panel(content, (15, 12, 16, 18), 9)
        root = panel(self, (0, 0, 0, 0), 0)
        root.addWidget(scroll(content))
        self.message("选择词条查看独立义项和来源。")

    def message(self, text):
        self.entry = None
        self.active = None
        self.context = None
        clear(self.form)
        self.form.addWidget(label("词条详情", "section"))
        self.form.addWidget(label(text, "subtle", wrap=True))
        self.form.addStretch()

    def show_entry(self, entry, wanted=None, *, append=False):
        if not entry:
            self.message("该词条当前不可读取。")
            return
        if append and self.entry and self.entry["id"] == entry["id"]:
            known = {row["id"] for row in self.entry["senses"]}
            entry["senses"] = self.entry["senses"] + [row for row in entry["senses"] if row["id"] not in known]
        self.entry = entry
        selected = next((row for row in entry["senses"] if row["id"] == wanted), None)
        self.active = selected or next(iter(entry["senses"]), None)
        self.render()

    def _sense_clicked(self):
        sense_id = self.sense_combo.currentData()
        self.active = next((row for row in self.entry["senses"] if row["id"] == sense_id), None)
        self.render_sense()
        if self.active:
            self.host.visit(self.active["id"])

    def render(self):
        clear(self.form)
        entry = self.entry
        info = self.host.languages[entry["language_id"]]
        if entry["pos"]:
            info += " · " + POS.get(entry["pos"], entry["pos"])
        self.form.addWidget(label(info, "caption"))
        self.form.addWidget(label(entry["lemma"], "feature", wrap=True))
        audio = QHBoxLayout()
        audio.addWidget(button("朗读词条", partial(self.host.speak_term, entry)))
        audio.addWidget(button("慢速", partial(self.host.speak_term, entry, slow=True)))
        self.form.addLayout(audio)
        if entry.get("original_spelling") and entry["original_spelling"] != entry["lemma"]:
            self.form.addWidget(label("原始拼写 · " + entry["original_spelling"], "subtle", wrap=True,
                                      direction_text=entry["original_spelling"]))
        senses = entry["senses"]
        self.sense_combo = combo(((row["id"], row["gloss_display"]) for row in senses), "独立义项")
        fit_filters(self.sense_combo)
        self.form.addWidget(self.sense_combo)
        self.sense_combo.setVisible(bool(senses))
        if self.active:
            choose(self.sense_combo, self.active["id"])
        self.sense_combo.currentIndexChanged.connect(self._sense_clicked)
        if entry["more_senses"]:
            self.form.addWidget(button("载入更多义项", self.host.load_more_senses))
        sub = QWidget()
        self.body = panel(sub, (0, 2, 0, 0), 9)
        self.form.addWidget(sub)
        self.form.addWidget(label("继续探索", "section"))
        for page, title in (("roots", "查找词源"), ("grammar", "查看此语言的语法"),
                            ("scripts", "查看文字与转写"), ("parallel", "搜索包含此词的例句")):
            target = {"ja": "topic", "cmn": "aspect", "arb": "gender"}.get(entry["language_id"], "word-order")
            self.form.addWidget(button(title, partial(self.host.open_knowledge, page,
                                                       target if page == "grammar" else entry["lemma"],
                                                       entry["language_id"])))
        self.form.addStretch()
        self.render_sense()

    def render_sense(self):
        clear(self.body)
        sense, source = self.active, self.entry
        if sense:
            gloss_language = self.host.languages.get(sense["gloss_language_id"], sense["gloss_language_id"])
            mark = sense["annotation"]
            self.body.addWidget(label("我的释义修正" if mark["corrected_gloss"] else f"释义 · {gloss_language}", "section"))
            self.body.addWidget(label(sense["gloss_display"], wrap=True))
            if mark["corrected_gloss"]:
                self.body.addWidget(label(f"原释义 · {gloss_language} · {sense['gloss']}", "subtle", wrap=True))
            if mark["labels"]:
                self.body.addWidget(label("标签 · " + "、".join(mark["labels"]), "caption", wrap=True))
            if sense.get("topics"):
                self.body.addWidget(label("主题 · " + "、".join(sense["topics"]), "caption", wrap=True))
            if sense.get("concept_id"):
                self.body.addWidget(label("语义概念 · " + sense["concept_id"], "caption"))
                if sense.get("concept_description") and sense["concept_description"] != sense["gloss"]:
                    self.body.addWidget(label(sense["concept_description"], "subtle", wrap=True))
                self.body.addWidget(button("查看同一概念", partial(self.host.open_concept, sense["concept_id"])))
            if self.host.active_page == "reader":
                levels = combo(enumerate(("未标记", "初识", "熟悉", "掌握")), "义项掌握度")
                choose(levels, sense["mastery"])
                levels.currentIndexChanged.connect(lambda: self.host.reading_mastery(sense["id"], levels.currentData()))
                self.body.addWidget(levels)
                self.body.addWidget(button("查看同词形的词条", partial(self.host.open_word, source["language_id"],
                                                                       source["lemma"])))
            actions = QGridLayout()
            actions.addWidget(button("以此义项对照", partial(self.host.open_compare, sense["id"], source["language_id"]),
                                     primary=True), 0, 0, 1, 2)
            actions.addWidget(button("取消收藏" if mark["favorite"] else "收藏义项", self.host.toggle_favorite), 1, 0)
            actions.addWidget(button("修正与标签", self.host.edit_annotation), 1, 1)
            actions.addWidget(button("添加我的对应", self.host.add_correspondence), 2, 0, 1, 2)
            self.body.addLayout(actions)
            self.body.addWidget(button("加入待复习", self.host.pin_active_sense))
            hidden = (self.host.compare_page.state["hidden"] if self.host.active_page == "compare" else ())
            shown_links = [peer for peer in sense["personal_links"] if peer["language_id"] not in hidden]
            if shown_links:
                self.body.addWidget(label("我的对应", "section"))
                for peer in shown_links:
                    row = QHBoxLayout()
                    row.addWidget(button(f"{peer['lemma']} · {self.host.languages[peer['language_id']]}",
                                         partial(self.host.inspect, peer["lexeme_id"], peer["id"])), 1)
                    row.addWidget(button("移除", partial(self.host.write_correspondence, sense["id"], peer["id"],
                                                        add=False)))
                    self.body.addLayout(row)
        else:
            self.body.addWidget(label("当前词条暂无独立释义。", "subtle", wrap=True))

        if self.context and self.context.get("id") == (sense or {}).get("id"):
            kind = self.context.get("kind")
            if kind and kind != "base":
                self.body.addWidget(label("对应证据 · " + KINDS[kind], "section"))
            for evidence in self.context.get("evidence_sources", ()):
                self.body.addWidget(label(f"{evidence['name']} · {evidence['license_id']} · "
                                          f"{evidence['upstream_version']}", "caption", wrap=True))
                self.body.addWidget(label(evidence["artifact_url"], "subtle", wrap=True))
            if self.context.get("personal_link"):
                self.body.addWidget(button("移除我的对应", self.host.remove_correspondence))

        if source["forms"]:
            self.body.addWidget(label("收录词形", "section"))
            forms = "、".join(dict.fromkeys(row["form"] for row in source["forms"]))
            self.body.addWidget(label(forms, wrap=True))
        if source["pronunciations"]:
            self.body.addWidget(label("音标与转写", "section"))
            self.body.addWidget(label("、".join(f"{row['transcription']}  ({row['notation']})"
                                               for row in source["pronunciations"]), wrap=True))
        if source["frequency"]:
            self.body.addWidget(label("词频证据", "section"))
            for item in source["frequency"]:
                self.body.addWidget(label(f"{item['metric']} {item['value']:.2f} · "
                                          f"{item['corpus'] or ''} {item['corpus_version'] or ''}".strip(), wrap=True))

        card = QFrame(objectName="sourceBox")
        notes = panel(card, (11, 9, 11, 9), 5)
        notes.addWidget(label("数据来源", "section"))
        if source["private"]:
            notes.addWidget(label("私人词表"))
        else:
            notes.addWidget(label(source["source"]))
            detail = sense or source
            notes.addWidget(label(f"{detail['license_id']} · {detail['upstream_version']}", wrap=True))
            notes.addWidget(label(detail["artifact_url"], "subtle", wrap=True))
            if detail.get("gloss_artifact_url") and detail["gloss_artifact_url"] != detail["artifact_url"]:
                notes.addWidget(label("原始释义 · " + detail["gloss_license_id"], "caption", wrap=True))
                notes.addWidget(label(detail["gloss_artifact_url"], "subtle", wrap=True))
            if detail.get("attribution"):
                notes.addWidget(label(detail["attribution"], "subtle", wrap=True))
            review = {"unreviewed": "未校对", "reviewed": "已校对"}.get(source["review_status"], source["review_status"])
            notes.addWidget(label(f"审核状态 · {review}", "caption"))
        family = self.host.family_rows.get(source["language_id"])
        if family:
            notes.addWidget(label(f"语系 · {family['label']}", "caption"))
            notes.addWidget(label("Glottolog 5.2 · Hammarström、Forkel、Haspelmath、Bank · CC BY 4.0 · https://doi.org/10.5281/zenodo.15525250",
                                  "subtle", wrap=True))
        self.body.addWidget(card)


class AnnotationDialog(QDialog):
    def __init__(self, parent, state):
        super().__init__(parent)
        self.setWindowTitle("释义修正与标签")
        self.resize(460, 280)
        box = panel(self)
        fields = QFormLayout()
        self.gloss = QPlainTextEdit(state["corrected_gloss"])
        self.gloss.setPlaceholderText("输入个人释义。留空恢复原释义。")
        self.tags = QLineEdit("，".join(state["labels"]))
        self.tags.setPlaceholderText("用逗号分隔多个标签")
        fields.addRow("我的释义", self.gloss)
        fields.addRow("标签", self.tags)
        box.addLayout(fields)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Save).setText("保存修正")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        box.addWidget(controls)
