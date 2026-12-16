"""Independent-sense comparison, ordered language selections and three layouts."""

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QMessageBox, QTreeWidget, QTreeWidgetItem, QWidget,
)

from lingua_atlas.speech import SpeechRequest
from lingua_atlas.dictionary_ui import SensePicker, fit_filters
from lingua_atlas.ui_common import button, cell, choose, clear, combo, label, panel, rtl, scroll, shortcut, table
from lingua_atlas.workbench_data import EMPTY, KINDS, read_comparison

PRESETS = (
    ("中英日韩", ("cmn", "en", "ja", "ko")),
    ("英法德", ("en", "fr", "de")),
    ("英法德西意葡", ("en", "fr", "de", "es", "it", "pt")),
    ("中日韩越", ("cmn", "ja", "ko", "vi")),
    ("普通话、粤语、闽南语、文言文", ("cmn", "yue", "nan", "lzh")),
    ("英语、拉丁语、古希腊语", ("en", "la", "grc")),
    ("英语、印地语、乌尔都语、波斯语", ("en", "hi", "ur", "fa")),
    ("全部语言", ()),
)
LAYOUTS = (("horizontal", "横向表格"), ("vertical", "纵向列表"), ("cards", "独立卡片"))


def validated_configuration(configuration, languages):
    base = configuration.get("base")
    if base not in languages:
        base = "en" if "en" in languages else next(iter(languages))
    values = configuration.get("targets", ("cmn", "ja", "fr", "de"))
    values = values if isinstance(values, (tuple, list)) else ()
    targets = list(dict.fromkeys(code for code in values if isinstance(code, str) and code in languages and code != base))
    hidden = configuration.get("hidden", ())
    hidden = [code for code in targets if code in hidden] if isinstance(hidden, (list, tuple, set)) else []
    mode = configuration.get("layout")
    mode = mode if mode in dict(LAYOUTS) else "horizontal"
    return dict(base=base, targets=targets, hidden=hidden, layout=mode)


class TargetDialog(QDialog):
    def __init__(self, parent, languages, base, targets, hidden):
        super().__init__(parent)
        self.setWindowTitle("目标语言、顺序与遮盖")
        self.resize(520, 600)
        box = panel(self)
        box.addWidget(label("目标语言、顺序与遮盖", "section"))
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("目标语言选择和排序")
        self.tree.setHeaderLabels(("目标语言", "遮盖答案"))
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        order = [*targets, *(code for code in languages if code != base and code not in targets)]
        for code in order:
            row = QTreeWidgetItem((languages[code], ""))
            row.setData(0, Qt.ItemDataRole.UserRole, code)
            row.setCheckState(0, Qt.CheckState.Checked if code in targets else Qt.CheckState.Unchecked)
            row.setCheckState(1, Qt.CheckState.Checked if code in hidden else Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(row)
        box.addWidget(self.tree, 1)
        line = QHBoxLayout()
        line.addWidget(button("全选目标", partial(self.set_checked, True)))
        line.addWidget(button("清空目标", partial(self.set_checked, False)))
        line.addStretch(1)
        line.addWidget(button("上移", partial(self.move, -1)))
        line.addWidget(button("下移", partial(self.move, 1)))
        box.addLayout(line)
        self.keys = [shortcut(self, "Alt+Up", partial(self.move, -1)), shortcut(self, "Alt+Down", partial(self.move, 1))]
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Ok).setText("应用语言")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        box.addWidget(controls)
        self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def move(self, delta):
        row = self.tree.indexOfTopLevelItem(self.tree.currentItem())
        if row < 0 or not 0 <= row + delta < self.tree.topLevelItemCount():
            return
        item = self.tree.takeTopLevelItem(row)
        self.tree.insertTopLevelItem(row + delta, item)
        self.tree.setCurrentItem(item)

    def set_checked(self, checked):
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def selection(self):
        targets, hidden = [], []
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i)
            if row.checkState(0) == Qt.CheckState.Checked:
                code = row.data(0, Qt.ItemDataRole.UserRole)
                targets.append(code)
                if row.checkState(1) == Qt.CheckState.Checked:
                    hidden.append(code)
        return targets, hidden


class ComparisonPage(QWidget):
    def __init__(self, host, stored):
        super().__init__()
        self.host = host
        self.languages = host.languages
        self.state = validated_configuration(stored, host.languages)
        self.sense_id = stored.get("sense") if isinstance(stored.get("sense"), str) else None
        self.data = None
        self.preferred = ""
        self.waiting = False

        box = panel(self)
        heading = QHBoxLayout()
        heading.addWidget(label("多语言对照", "pageTitle"))
        heading.addStretch(1)
        self.layouts = combo(LAYOUTS, "对照布局")
        choose(self.layouts, self.state["layout"])
        heading.addWidget(self.layouts)
        box.addLayout(heading)

        controls = QHBoxLayout()
        controls.addWidget(label("基准语言", "caption"))
        self.base = combo(self.languages.items(), "基准语言")
        choose(self.base, self.state["base"])
        fit_filters(self.base)
        controls.addWidget(self.base)
        controls.addWidget(button("查找义项", self.choose_origin, primary=True))
        self.targets_button = button("", self.edit_targets)
        controls.addWidget(self.targets_button)
        self.hide_button = button("", self.toggle_hidden)
        controls.addWidget(self.hide_button)
        controls.addStretch(1)
        box.addLayout(controls)

        profiles = QHBoxLayout()
        self.presets = combo((), "语言组合")
        self.presets.setMinimumWidth(148)
        fit_filters(self.presets)
        profiles.addWidget(self.presets, 2)
        profiles.addWidget(button("应用组合", self.apply_profile))
        profiles.addWidget(button("保存组合", self.save_profile))
        self.remove_profile_button = button("删除我的组合", self.remove_profile)
        profiles.addWidget(self.remove_profile_button)
        profiles.addStretch(1)
        box.addLayout(profiles)
        self.origin_card = QFrame(objectName="sourceBox")
        origin_layout = panel(self.origin_card, (15, 9, 15, 9), 4)
        self.origin_title = label("", "section", wrap=True)
        self.origin_gloss = label("", "caption", wrap=True)
        origin_layout.addWidget(self.origin_title)
        origin_layout.addWidget(self.origin_gloss)
        box.addWidget(self.origin_card)
        self.status = label("", "caption", wrap=True)
        box.addWidget(self.status)
        self.canvas = QWidget()
        self.display = panel(self.canvas, (0, 0, 0, 0), 0)
        box.addWidget(self.canvas, 1)
        self.base.currentIndexChanged.connect(self.change_base)
        self.layouts.currentIndexChanged.connect(self.change_layout)
        self.presets.currentIndexChanged.connect(self.refresh_profile_action)
        self.refresh_profiles()
        self.update_controls()
        self.draw()

    def configuration(self):
        return {**self.state, "targets": list(self.state["targets"]), "hidden": list(self.state["hidden"])}

    def persist(self):
        self.host.set_setting("comparison", {**self.configuration(), "sense": self.sense_id})

    def update_controls(self):
        self.targets_button.setText(f"目标语言 · {len(self.state['targets'])}")
        self.hide_button.setText("显示已遮盖" if self.state["hidden"] else "遮盖目标答案")
        self.hide_button.setEnabled(bool(self.state["targets"]))
        self.refresh_profile_action()

    def refresh_profiles(self, selected=None):
        self.presets.blockSignals(True)
        self.presets.clear()
        for index, (title, _) in enumerate(PRESETS):
            self.presets.addItem(title, ("builtin", index))
        for name in self.host.saved_combinations():
            self.presets.addItem(f"{name} · 我的组合", ("custom", name))
        if selected:
            choose(self.presets, selected)
        self.presets.blockSignals(False)
        self.refresh_profile_action()

    def refresh_profile_action(self):
        value = self.presets.currentData()
        self.remove_profile_button.setVisible(bool(value and value[0] == "custom"))

    def apply_profile(self):
        selected = self.presets.currentData()
        if not selected:
            return
        kind, key = selected
        if kind == "builtin":
            _, members = PRESETS[key]
            members = members or tuple(self.languages)
            base = self.state["base"] if self.state["base"] in members else members[0]
            state = dict(base=base, targets=[lang for lang in members if lang != base], hidden=[],
                         layout=self.state["layout"])
        else:
            state = self.host.saved_combinations().get(key, {})
        current_base = self.state["base"]
        self.state = validated_configuration(state, self.languages)
        if current_base != self.state["base"]:
            self.sense_id = None
        self._sync()
        self.request()

    def save_profile(self):
        value = self.presets.currentData()
        current = value[1] if value and value[0] == "custom" else ""
        name, accepted = QInputDialog.getText(self, "保存语言组合", "组合名称", text=current)
        if not accepted:
            return
        title = name.strip()
        saved = self.host.saved_combinations()
        if title in saved and saved[title] != self.configuration() and QMessageBox.question(
            self, "更新语言组合", f"用当前设置更新「{title}」？",
        ) != QMessageBox.StandardButton.Yes:
            return
        if self.host.store_combination(title, self.configuration()):
            self.refresh_profiles(("custom", title))

    def remove_profile(self):
        selected = self.presets.currentData()
        if selected and selected[0] == "custom":
            if QMessageBox.question(self, "删除语言组合", f"删除已保存的「{selected[1]}」？") == QMessageBox.StandardButton.Yes:
                self.host.delete_combination(selected[1])
                self.refresh_profiles()

    def _sync(self):
        for widget, value in ((self.base, self.state["base"]), (self.layouts, self.state["layout"])):
            widget.blockSignals(True)
            choose(widget, value)
            widget.blockSignals(False)
        self.update_controls()

    def set_origin(self, sense_id, language):
        if language != self.state["base"]:
            self.swap_base(language)
        self.sense_id = sense_id
        self._sync()
        self.request()

    def swap_base(self, language):
        previous = self.state["base"]
        self.state["targets"] = [previous if code == language else code for code in self.state["targets"]]
        self.state["hidden"] = [code for code in self.state["hidden"] if code != language]
        self.state["base"] = language

    def change_base(self):
        language = self.base.currentData()
        if language != self.state["base"]:
            self.swap_base(language)
            self.sense_id = None
            self.update_controls()
            self.request()

    def choose_origin(self):
        current = self.data[0] if self.data else None
        dialog = SensePicker(self.host, self.state["base"], "查找基准义项",
                             text=current["lemma"] if current else "", lock_language=True)
        if dialog.exec():
            self.set_origin(dialog.value, self.state["base"])

    def edit_targets(self):
        dialog = TargetDialog(self, self.languages, self.state["base"], self.state["targets"], self.state["hidden"])
        if dialog.exec():
            self.state["targets"], hidden = dialog.selection()
            self.state["hidden"] = hidden
            self.host.hide_inspected_answer(hidden, self.state["base"])
            self.update_controls()
            self.request()

    def toggle_hidden(self):
        if not self.state["targets"]:
            return
        self.state["hidden"] = [] if self.state["hidden"] else self.state["targets"].copy()
        self.host.hide_inspected_answer(self.state["hidden"], self.state["base"])
        self.update_controls()
        self.persist()
        self.draw()

    def change_layout(self):
        self.state["layout"] = self.layouts.currentData()
        self.persist()
        self.draw()

    def request(self):
        self.persist()
        self.data = None
        self.waiting = bool(self.sense_id)
        self.draw()
        if self.sense_id:
            self.host.queries.request("comparison", partial(read_comparison, self.host.paths, self.sense_id,
                                                           self.state["targets"].copy()), self.received)
        else:
            self.host.queries.invalidate("comparison")

    def received(self, data, error):
        self.waiting = False
        self.data = data
        self.draw()
        if error:
            self.status.setText(f"对照查询失败 · {error}")

    def draw(self):
        clear(self.display)
        origin, related = self.data or (None, {})
        if not origin or origin["language_id"] != self.state["base"]:
            self.origin_title.setText(f"{self.languages[self.state['base']]} · 基准语言")
            self.origin_gloss.setText("选择一个独立义项开始对照。")
            self.status.setText("正在查询…" if self.waiting else
                                "所选义项当前不可读取" if self.sense_id else "")
            self.display.addStretch()
            return
        self.origin_title.setText(origin["lemma"])
        self.origin_title.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl(origin["lemma"]) else Qt.LayoutDirection.LeftToRight)
        gloss_lang = ("我的释义" if origin.get("corrected") else
                      self.languages.get(origin["gloss_language_id"], origin["gloss_language_id"]))
        self.origin_gloss.setText(f"{gloss_lang} · {origin['gloss']}")
        visible = sum(bool(related.get(lang)) for lang in self.state["targets"])
        self.status.setText(f"{len(self.state['targets'])+1} 种语言 · {visible} 种目标语言有对应")
        rows = [(origin["language_id"], [dict(origin, kind="base")])]
        rows.extend((language, related.get(language, [])) for language in self.state["targets"])
        layouts = {"horizontal": self.horizontal, "vertical": self.vertical, "cards": self.cards}
        speak = self.speech_requests(origin, related)
        self.display.addWidget(layouts[self.state["layout"]](rows))
        self.display.addWidget(button("连续朗读可见词条", partial(self.host.speech.start, speak)))

    def speech_requests(self, origin, related):
        rows = [(origin["language_id"], origin),
                *((lang, row) for lang in self.state["targets"] if lang not in self.state["hidden"]
                  for row in related.get(lang, ()))]
        return list(dict.fromkeys(SpeechRequest(lang, row["lemma"], row.get("variety_tag"),
                                               lexeme_id=row["lexeme_id"]) for lang, row in rows))

    def candidate_text(self, row):
        kind = "基准义项" if row["kind"] == "base" else KINDS[row["kind"]]
        gloss_language = ("我的释义" if row.get("corrected") else
                          self.languages.get(row["gloss_language_id"], row["gloss_language_id"]))
        return f"{row['lemma']}\n{row['gloss']}\n{kind} · {gloss_language}"

    def placeholder(self, language):
        return "答案已遮盖" if language in self.state["hidden"] else EMPTY

    def horizontal(self, rows):
        headers = [self.languages[lang] + (" · 基准" if i == 0 else "") for i, (lang, _) in enumerate(rows)]
        view = table(headers, stretch=False)
        view.setAccessibleName("横向义项对照")
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        view.horizontalHeader().setDefaultSectionSize(175)
        view.verticalHeader().setDefaultSectionSize(92)
        view.setRowCount(max(1, *(len(items) for lang, items in rows if lang not in self.state["hidden"])))
        for col, (language, items) in enumerate(rows):
            if language in self.state["hidden"] or not items:
                view.setItem(0, col, cell(self.placeholder(language)))
            else:
                for row, item in enumerate(items):
                    view.setItem(row, col, cell(self.candidate_text(item), item, direction_text=item["lemma"]))
        view.cellActivated.connect(partial(self.select_table, view))
        view.cellClicked.connect(partial(self.select_table, view))
        return view

    def vertical(self, rows):
        view = table(("对照语言", "词条", "目标义项", "关系"))
        view.setAccessibleName("纵向义项对照")
        view.verticalHeader().setDefaultSectionSize(52)
        for i, (language, items) in enumerate(rows):
            if language in self.state["hidden"] or not items:
                items = [None]
            for item in items:
                row = view.rowCount()
                view.insertRow(row)
                name = self.languages[language] + (" · 基准" if i == 0 else "")
                fields = (name, item["lemma"], item["gloss"], KINDS.get(item["kind"], "基准义项")) if item else (
                    name, "", self.placeholder(language), "",
                )
                for col, text in enumerate(fields):
                    view.setItem(row, col, cell(text, item))
        view.cellActivated.connect(partial(self.select_table, view))
        view.cellClicked.connect(partial(self.select_table, view))
        return view

    def cards(self, rows):
        surface = QWidget()
        grid = QGridLayout(surface)
        grid.setContentsMargins(0, 0, 6, 0)
        grid.setSpacing(10)
        for i, (language, items) in enumerate(rows):
            card = QFrame(objectName="targetCard")
            content = panel(card, (12, 10, 12, 12), 7)
            content.addWidget(label(self.languages[language] + (" · 基准" if i == 0 else ""), "section", wrap=True))
            if language in self.state["hidden"] or not items:
                content.addWidget(label(self.placeholder(language), "subtle", wrap=True))
            else:
                for item in items:
                    content.addWidget(label(item["gloss"], wrap=True))
                    text = item["lemma"] + " · " + KINDS.get(item["kind"], "基准义项")
                    action = button(text, partial(self.select, item))
                    action.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl(item["lemma"]) else Qt.LayoutDirection.LeftToRight)
                    content.addWidget(action)
            content.addStretch(1)
            grid.addWidget(card, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch((len(rows) + 1) // 2, 1)
        return scroll(surface)

    def select_table(self, view, row, col):
        item = view.item(row, col)
        if item and item.data(Qt.ItemDataRole.UserRole):
            self.select(item.data(Qt.ItemDataRole.UserRole))

    def select(self, item):
        self.host.inspect(item["lexeme_id"], item["id"], context=item)
