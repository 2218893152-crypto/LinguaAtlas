"""Language catalog retained alongside the workbench."""

import unicodedata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QLineEdit, QListWidget, QListWidgetItem, QSplitter, QVBoxLayout, QWidget

from lingua_atlas.catalog import language_details, list_languages, sample_rows, search_key
from lingua_atlas.database import connect
from lingua_atlas.ui_common import clear, label, panel, scroll

TIERS = {"core": "核心语言", "extended": "全球主流语言", "classical": "古典语言与人工语言"}


class LanguageDirectory(QWidget):
    def __init__(self, paths):
        super().__init__()
        self.paths = paths
        with connect(paths.content, readonly=True) as db:
            self.languages = list_languages(db)

        layout = panel(self, (0, 0, 0, 0), 0)
        columns = QSplitter(Qt.Orientation.Horizontal)
        columns.setChildrenCollapsible(False)
        columns.setHandleWidth(1)
        layout.addWidget(columns, 1)

        directory = QFrame(objectName="directory")
        directory.setMinimumWidth(175)
        directory_layout = QVBoxLayout(directory)
        directory_layout.setContentsMargins(16, 20, 16, 14)
        directory_layout.setSpacing(9)
        directory_layout.addWidget(label("语言目录", "section"))
        self.filter_box = QLineEdit(placeholderText="筛选语言名称或代码")
        self.filter_box.setAccessibleName("筛选语言目录")
        self.filter_box.setClearButtonEnabled(True)
        directory_layout.addWidget(self.filter_box)
        self.count_label = label("", "subtle")
        directory_layout.addWidget(self.count_label)
        self.language_list = QListWidget()
        self.language_list.setAccessibleName("语言目录")
        directory_layout.addWidget(self.language_list, 1)
        columns.addWidget(directory)

        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(28, 24, 28, 20)
        self.content_layout.setSpacing(11)
        center = scroll(content)
        center.setMinimumWidth(190)
        columns.addWidget(center)

        archive = QFrame(objectName="archive")
        self.archive_layout = QVBoxLayout(archive)
        self.archive_layout.setContentsMargins(16, 24, 16, 20)
        self.archive_layout.setSpacing(8)
        side = scroll(archive)
        side.setMinimumWidth(150)
        columns.addWidget(side)
        columns.setStretchFactor(1, 1)
        columns.setSizes([235, 670, 255])

        self.filter_box.textChanged.connect(self.populate)
        self.language_list.currentItemChanged.connect(self.show_language)
        self.populate("")

    def populate(self, query):
        previous = self.language_list.currentItem()
        selected = previous.data(Qt.ItemDataRole.UserRole) if previous else None
        needle = search_key(query.strip())
        self.language_list.blockSignals(True)
        self.language_list.clear()
        selected_row = 0
        for language in self.languages:
            if needle not in search_key(f"{language['name_zh']} {language['id']}"):
                continue
            item = QListWidgetItem(language["name_zh"])
            item.setData(Qt.ItemDataRole.UserRole, language["id"])
            self.language_list.addItem(item)
            if language["id"] == selected:
                selected_row = self.language_list.count() - 1
        self.language_list.blockSignals(False)
        self.count_label.setText(f"{self.language_list.count()} / {len(self.languages)} 种语言")
        if self.language_list.count():
            self.language_list.setCurrentRow(selected_row)
        else:
            self.show_language(None)

    def show_language(self, item, _previous=None):
        clear(self.content_layout)
        clear(self.archive_layout)
        self.archive_layout.addWidget(label("语言档案", "section"))
        if item is None:
            self.content_layout.addWidget(label("未找到匹配的语言", "section"))
            self.content_layout.addStretch()
            self.archive_layout.addStretch()
            self.native_label = None
            self.sample_count = 0
            return

        language_id = item.data(Qt.ItemDataRole.UserRole)
        with connect(self.paths.content, readonly=True) as db:
            language, varieties = language_details(db, language_id)
            samples = sample_rows(db, language_id, limit=6)

        self.content_layout.addWidget(label(language["name_zh"], "feature", wrap=True))
        self.native_label = label(language["native_name"], "native", wrap=True)
        classes = map(unicodedata.bidirectional, language["native_name"])
        first_strong = next((kind for kind in classes if kind in {"L", "R", "AL"}), "L")
        direction = Qt.LayoutDirection.LeftToRight if first_strong == "L" else Qt.LayoutDirection.RightToLeft
        self.native_label.setLayoutDirection(direction)
        self.native_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.content_layout.addWidget(self.native_label)
        self.native_label.setVisible(language["native_name"] != language["name_zh"])
        if language["description"]:
            self.content_layout.addWidget(label(language["description"], "subtle", wrap=True))
        self.content_layout.addSpacing(12)
        self.content_layout.addWidget(label("文字与变体", "section"))
        for variant in varieties:
            row = QGridLayout()
            row.setColumnStretch(0, 1)
            row.addWidget(label(variant["name_zh"], wrap=True), 0, 0)
            row.addWidget(label(variant["script"], "subtle", wrap=True), 0, 1)
            row.addWidget(label(variant["tag"], "subtle"), 1, 0, 1, 2)
            self.content_layout.addLayout(row)

        for title, value in (
            ("目录分组", TIERS[language["tier"]]),
            ("语言标识", language["id"]),
            ("ISO 639-3", language["iso639_3"]),
        ):
            self.archive_layout.addSpacing(7)
            self.archive_layout.addWidget(label(title, "subtle"))
            self.archive_layout.addWidget(label(value, wrap=True))

        self.sample_count = len(samples)
        if samples:
            self.content_layout.addSpacing(12)
            self.content_layout.addWidget(label("已导入样本", "section"))
            for sample in samples:
                self.content_layout.addWidget(label(sample["lemma"] + "   " + sample["transcription"], wrap=True))
                self.content_layout.addWidget(label(sample["gloss"], "subtle", wrap=True))
            self.archive_layout.addSpacing(12)
            self.archive_layout.addWidget(label("样本来源", "section"))
            for field in ("source_name", "upstream_version", "license_name", "license_url", "attribution"):
                self.archive_layout.addWidget(label(samples[0][field], wrap=True))
        else:
            self.content_layout.addSpacing(10)
            self.content_layout.addWidget(label("此语言暂无已导入的样本。", "subtle", wrap=True))
        self.content_layout.addStretch()
        self.archive_layout.addStretch()
