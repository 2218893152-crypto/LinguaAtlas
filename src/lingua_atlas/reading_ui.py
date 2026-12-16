"""Parallel reading and pronunciation reference pages."""

from functools import partial
from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QMenu, QMessageBox, QSpinBox, QTextBrowser,
    QToolButton, QWidget,
)

from lingua_atlas import reading
from lingua_atlas.appearance import THEMES
from lingua_atlas.speech import SpeechRequest
from lingua_atlas.ui_common import button, choose, clear, combo, label, panel, rtl, scroll

LAYOUTS = (("single", "单语"), ("dual", "双语"), ("multi", "多语"))
MASTERY_NAMES = ("未标记", "初识", "熟悉", "掌握")


def reader_options(data):
    layout = data.get("layout", "multi")
    font = data.get("font", 16)
    spacing = data.get("space", 145)
    base = data.get("base", "")
    targets = data.get("targets", [])
    return {"layout": layout if layout in dict(LAYOUTS) else "multi",
            "font": max(12, min(35, font)) if type(font) is int else 16,
            "space": max(110, min(240, spacing)) if type(spacing) is int else 145,
            "base": base if isinstance(base, str) else "",
            "targets": [i for i in targets if isinstance(i, str)] if isinstance(targets, list) else [],
            "highlight": bool(data.get("highlight", True))}


class ReaderPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.options = reader_options(host.setting("reader_options", {}))
        self.wanted = host.setting("reader_book", "")
        profiles = reading.library(host.paths)
        self.book = None
        self.rows = []
        self.mask = set()
        self.addresses = []
        self.current_position = 1
        self.busy = False
        self.loading = False
        surface = panel(self, (20, 14, 20, 11), 7)
        header = QHBoxLayout()
        header.addWidget(label("平行阅读", "pageTitle"))
        header.addStretch(1)
        self.import_button = button("导入本地文本", self.choose_file)
        header.addWidget(self.import_button)
        surface.addLayout(header)
        self.library = combo(((r["id"], f"{r['title']} · {r['category']}") for r in profiles), "阅读资料")
        self.library.currentIndexChanged.connect(self.open_book)
        surface.addWidget(self.library)
        self.source_note = label("", "caption", wrap=True)
        surface.addWidget(self.source_note)

        self.layouts = combo(LAYOUTS, "阅读布局")
        choose(self.layouts, self.options["layout"])
        self.layouts.currentIndexChanged.connect(self.preferences)
        self.base = combo((), "主语言")
        self.base.currentIndexChanged.connect(self.preferences)
        self.targets = QToolButton(text="对照语言")
        self.targets.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.target_menu = QMenu(self.targets)
        self.targets.setMenu(self.target_menu)
        self.target_actions = {}
        self.cover = QToolButton(text="遮盖")
        self.cover.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.cover_menu = QMenu(self.cover)
        self.cover.setMenu(self.cover_menu)
        self.font = QSpinBox()
        self.font.setRange(12, 35)
        self.font.setValue(self.options["font"])
        self.font.setSuffix(" pt")
        self.font.setAccessibleName("字号")
        self.font.valueChanged.connect(self.appearance)
        self.spacing = QSpinBox()
        self.spacing.setRange(110, 240)
        self.spacing.setSingleStep(5)
        self.spacing.setValue(self.options["space"])
        self.spacing.setSuffix(" %")
        self.spacing.setAccessibleName("行距")
        self.spacing.valueChanged.connect(self.appearance)
        self.highlights = QCheckBox("高亮未标记词")
        self.highlights.setChecked(self.options["highlight"])
        self.highlights.toggled.connect(self.appearance)
        row = QHBoxLayout()
        for widget in (self.layouts, self.base, self.targets, self.cover, label("字号"), self.font,
                       label("行距"), self.spacing, self.highlights):
            row.addWidget(widget)
        row.addStretch(1)
        surface.addLayout(row)

        self.content = QTextBrowser()
        self.content.setOpenLinks(False)
        self.content.setOpenExternalLinks(False)
        self.content.setAccessibleName("阅读正文")
        self.content.anchorClicked.connect(self.link)
        surface.addWidget(self.content, 1)

        pager = QHBoxLayout()
        self.previous_button = button("上一页", partial(self.move, -reading.PAGE_SIZE))
        self.next_button = button("下一页", partial(self.move, reading.PAGE_SIZE))
        self.goto = QSpinBox()
        self.goto.setAccessibleName("阅读位置")
        self.goto.setPrefix("第 ")
        self.goto.setSuffix(" 段起")
        self.goto.setKeyboardTracking(False)
        self.goto.valueChanged.connect(self.go_to)
        self.position_label = label("", "subtle")
        self.speak_button = button("朗读本页", self.speak)
        self.slow_button = button("慢速朗读", partial(self.speak, slow=True))
        for widget in (self.previous_button, self.next_button, self.goto, self.position_label):
            pager.addWidget(widget)
        pager.addStretch(1)
        pager.addWidget(self.speak_button)
        pager.addWidget(self.slow_button)
        surface.addLayout(pager)

    def load(self):
        if self.book:
            self.request()
        elif self.library.count():
            choose(self.library, self.wanted)
            if not self.book:
                self.open_book()
        else:
            self.content.setPlainText("本地书库为空。可导入有权使用的文本。")
            self.source_note.clear()
            for control in (self.previous_button, self.next_button, self.goto, self.speak_button, self.slow_button):
                control.setEnabled(False)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择有权使用的本地阅读文件", "",
                                             "阅读文件 (*.txt *.csv *.tsv *.epub)")
        if not path:
            return
        language, accepted = self.host.choose_language("选择文本语言", "单语 TXT 或 EPUB 的语言。CSV／TSV 使用表内语言列。")
        if not accepted:
            return
        message = ("请确认你有权在本机使用此文本。CSV／TSV 表头须为 group,language,text，"
                   "或 group,language,variety,text。")
        if QMessageBox.question(self, "导入授权", message) == QMessageBox.StandardButton.Yes:
            self.import_file(Path(path), language, licensed=True)

    def import_file(self, file, language, *, licensed):
        if self.busy or self.host.personal_busy:
            return
        self.busy = True
        self.import_button.setEnabled(False)
        self.source_note.setText("正在解析本地文件…")
        self.host.queries.request("reading-import", partial(reading.import_reading, self.host.paths, file, language,
                                                            licensed=licensed), self.imported)

    def imported(self, key, error):
        self.busy = False
        self.import_button.setEnabled(True)
        self.host.flush_user_writes()
        if error:
            self.source_note.setText("导入失败 · " + error)
            return
        with QSignalBlocker(self.library):
            self.library.clear()
            for row in reading.library(self.host.paths):
                self.library.addItem(f"{row['title']} · {row['category']}", row["id"])
            choose(self.library, key)
        self.open_book()

    def open_book(self):
        key = self.library.currentData()
        if not key:
            return
        self.book = reading.reading_book(self.host.paths, key)
        if not self.book:
            return
        self.wanted = key
        self.host.set_setting("reader_book", key)
        languages = self.book["languages"]
        self.mask.clear()
        self.loading = True
        self.base.clear()
        for lang in languages:
            self.base.addItem(self.host.languages.get(lang, lang), lang)
        default = self.options["base"] if self.options["base"] in languages else (
            "en" if "en" in languages else languages[0]
        )
        choose(self.base, default)
        self.target_menu.clear()
        self.cover_menu.clear()
        self.target_actions = {}
        for lang in languages:
            item = self.target_menu.addAction(self.host.languages.get(lang, lang))
            item.setCheckable(True)
            item.setChecked(not self.options["targets"] or lang in self.options["targets"])
            item.toggled.connect(self.preferences)
            self.target_actions[lang] = item
            mask_item = self.cover_menu.addAction("遮盖 " + self.host.languages.get(lang, lang))
            mask_item.setCheckable(True)
            mask_item.toggled.connect(partial(self.toggle_mask, lang))
        self.current_position = min(reading.position(self.host.paths, key), self.book["total"])
        self.goto.setRange(1, self.book["total"])
        self.goto.setValue(self.current_position)
        self.goto.setEnabled(True)
        self.loading = False
        self.request()

    def selected_languages(self):
        base = self.base.currentData()
        if not base:
            return ()
        other = [lang for lang, item in self.target_actions.items() if lang != base and item.isChecked()]
        preset = self.layouts.currentData()
        return (base,) if preset == "single" else (base, *other)

    def apply_languages(self):
        langs = self.selected_languages()
        return langs[:2] if self.layouts.currentData() == "dual" else langs

    def preferences(self):
        if self.loading or not self.book:
            return
        self.options.update(layout=self.layouts.currentData(), base=self.base.currentData(),
                            targets=[lang for lang, item in self.target_actions.items() if item.isChecked()])
        self.host.set_setting("reader_options", self.options)
        self.request()

    def appearance(self):
        if self.loading:
            return
        self.options.update(font=self.font.value(), space=self.spacing.value(), highlight=self.highlights.isChecked())
        self.host.set_setting("reader_options", self.options)
        self.draw()

    def toggle_mask(self, lang, hidden):
        if hidden:
            self.mask.add(lang)
            if self.host.speech.active:
                self.host.speech.stop()
        else:
            self.mask.discard(lang)
        self.draw()

    def request(self):
        if not self.book:
            return
        key = self.book["id"]
        self.speak_button.setEnabled(False)
        self.slow_button.setEnabled(False)
        self.host.queries.invalidate("reader-dictionary")
        self.host.queries.request(
            "reading-page", partial(reading.reading_page, self.host.paths, key, self.current_position,
                                    self.apply_languages()), self.received,
        )

    def received(self, result, error):
        if error:
            self.rows = []
            self.source_note.setText("读取失败 · " + error)
            self.content.clear()
            return
        self.book, self.rows = result
        if not self.book:
            self.source_note.setText("本地书库中暂无此阅读材料。")
            self.content.clear()
            return
        self.draw()

    def go_to(self, position):
        if self.loading or not self.book:
            return
        if self.host.user_import_pending():
            with QSignalBlocker(self.goto):
                self.goto.setValue(self.current_position)
            return
        self.current_position = position
        reading.save_position(self.host.paths, self.book["id"], position)
        self.request()

    def move(self, diff):
        self.goto.setValue(max(1, min(self.goto.maximum(), self.current_position + diff)))

    def _link(self, kind, value, caption):
        self.addresses.append((kind, value))
        colors = THEMES[self.host.appearance]
        style = "color:" + colors["text" if kind == "word" else "muted"]
        return f'<a style="{style}" href="read:{len(self.addresses)-1}">{escape(caption)}</a>'

    def _words(self, row):
        source = row["text"]
        cursor, result = 0, []
        for begin, end, level in row["words"]:
            result.append(escape(source[cursor:begin]))
            word = source[begin:end]
            link = self._link("word", (row["language_id"], word), word)
            if self.highlights.isChecked():
                palette = THEMES[self.host.appearance]
                color = tuple(palette[key] for key in ("alternate", "hover", "selection", "border"))[level]
                link = link.replace('style="', f'title="{MASTERY_NAMES[level]}" style="background:{color};', 1)
            result.append(link)
            cursor = end
        result.append(escape(source[cursor:]))
        return "".join(result)

    def draw(self):
        if not self.book:
            return
        self.addresses = []
        langs = self.apply_languages()
        self.targets.setText(f"对照语言 · {max(0, len(langs) - 1)}")
        by_group = {}
        for row in self.rows:
            by_group.setdefault(row["position"], {})[row["language_id"]] = row
        palette = THEMES[self.host.appearance]
        muted = palette["muted"]
        label_cell = "".join(f'<th style="color:{palette["text"]}">{escape(self.host.languages[lang])}</th>' for lang in langs)
        table_width = "100%" if len(langs) <= 3 else str(len(langs) * 225)
        html = [f'<table width="{table_width}" cellspacing="0" cellpadding="9">'
                f'<tr><th>段落</th>{label_cell}</tr>']
        for position, group in by_group.items():
            anchor = next(iter(group.values()))["anchor"]
            html.append(f'<tr><td width="82" style="color:{muted}">{escape(anchor)}</td>')
            for lang in langs:
                row = group.get(lang)
                background = palette["surface" if position % 2 else "alternate"]
                col_width = f"{92 // max(1, len(langs))}%" if len(langs) <= 3 else "216"
                html.append(f'<td valign="top" width="{col_width}" bgcolor="{background}">')
                if lang in self.mask:
                    html.append(f'<span style="color:{muted}">已遮盖</span>')
                elif row is None:
                    html.append(f'<span style="color:{muted}">暂无对应段落</span>')
                else:
                    direction = "rtl" if rtl(row["text"]) else "ltr"
                    align = "right" if direction == "rtl" else "left"
                    html.append(f'<p dir="{direction}" align="{align}" style="font-size:{self.font.value()}pt;'
                                f'line-height:{self.spacing.value()}%;white-space:pre-wrap">{self._words(row)}</p>')
                    html.append(self._link("speak", row, "朗读此段"))
                    if row["sentence_id"]:
                        html.append("　" + self._link("example", row["sentence_id"], "逐句对照"))
                html.append("</td>")
            html.append("</tr>")
        html.append("</table>")
        self.content.setHtml("".join(html))
        if not by_group:
            self.content.setPlainText("此处暂无可阅读的对齐段落。")
        self.previous_button.setEnabled(self.current_position > 1)
        self.next_button.setEnabled(self.current_position + reading.PAGE_SIZE <= self.book["total"])
        self.position_label.setText(f"{self.current_position}–{min(self.current_position+reading.PAGE_SIZE-1,self.book['total'])}"
                                    f" ／ {self.book['total']} 段")
        speakable = any(row["language_id"] not in self.mask for row in self.rows)
        self.speak_button.setEnabled(speakable)
        self.slow_button.setEnabled(speakable)
        if self.book["private"]:
            detail = ("私人文本 · 授权由导入者确认 · " + self.book["method"] + " · 未经人工校对")
        else:
            credit = dict.fromkeys(
                f"{r['source_name']} · {r['license_id']} · {r['attribution'] or ''} · {r['homepage']}"
                for r in self.rows if r["source_name"]
            )
            detail = f"{self.book['method']} · {self.book['verification']}\n" + "\n".join(credit)
        if self.highlights.isChecked():
            detail += "\n词形颜色显示已记录的掌握度；独立义项见词典详情。"
        self.source_note.setText(detail)
        self.source_note.setToolTip(detail)

    def _requests(self):
        order = {lang: index for index, lang in enumerate(self.apply_languages())}
        return sorted((row for row in self.rows if row["language_id"] not in self.mask),
                      key=lambda row: (row["position"], order[row["language_id"]]))

    @staticmethod
    def voice(row):
        return SpeechRequest(row["language_id"], row["text"], row["variety_tag"], sentence_id=row["sentence_id"])

    def speak(self, *, slow=False):
        self.host.speech.start([self.voice(row) for row in self._requests()], slow=slow)

    def link(self, url):
        value = url.toString()
        if not value.startswith("read:") or not value[5:].isdigit():
            return
        index = int(value[5:])
        if index >= len(self.addresses):
            return
        kind, data = self.addresses[index]
        if kind == "word":
            self.host.reading_lookup(*data)
        elif kind == "speak":
            self.host.speech.start([self.voice(data)])
        else:
            self.host.open_sentence(data)


class ArticulationDiagram(QWidget):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.setMinimumHeight(178)
        self.setAccessibleName("普通话四声示意" if kind == "tones" else "口腔侧视发音部位")

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(8, 3)
        painter.setFont(QFont(painter.font().family(), 11))
        painter.setPen(QPen(self.palette().windowText().color(), 2))
        if self.kind == "tones":
            for i, (legend, heights) in enumerate((
                ("一声 高平", (45, 45, 45)), ("二声 上升", (111, 81, 45)),
                ("三声 降升", (90, 122, 64)), ("四声 下降", (45, 86, 124)),
            )):
                x = i * max(90, min(150, (self.width() - 25)//4))
                painter.drawLine(QPointF(x + 10, 132), QPointF(x + 65, 132))
                painter.drawPolyline([QPointF(x + 10 + j*24, height) for j, height in enumerate(heights)])
                painter.drawText(QRectF(x + 5, 141, 116, 22), legend)
            return
        outline = QPainterPath(QPointF(24, 85))
        outline.cubicTo(40, 38, 113, 23, 208, 41)
        outline.cubicTo(263, 50, 281, 84, 267, 146)
        outline.lineTo(110, 146)
        outline.cubicTo(70, 145, 44, 132, 24, 107)
        painter.drawPath(outline)
        tongue = QPainterPath(QPointF(64, 126))
        points = {"bilabial": ((24, 96), (99, 94), (158, 112), "双唇"),
                  "alveolar": ((82, 50), (82, 50), (178, 129), "齿龈"),
                  "velar": ((216, 53), (158, 115), (216, 53), "软腭")}
        (x, y), (x1, y1), (x2, y2), title = points[self.kind]
        tongue.cubicTo(x1, y1, x2, y2, 246, 122)
        painter.setPen(QPen(self.palette().windowText().color(), 3))
        painter.drawPath(tongue)
        painter.setBrush(self.palette().windowText())
        painter.drawEllipse(QPointF(x, y), 5, 5)
        painter.drawLine(QPointF(x, y), QPointF(x + 28, y - 20))
        painter.drawText(QRectF(x + 31, y - 28, 60, 20), title)
        painter.drawText(QRectF(142, 131, 78, 20), "舌位侧视")


class PhoneticsPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        outer = panel(self)
        outer.addWidget(label("文字与发音", "pageTitle"))
        row = QHBoxLayout()
        self.language = combo([("", "全部语言"), *host.languages.items()], "发音资料语言")
        self.language.currentIndexChanged.connect(self.load)
        row.addWidget(self.language)
        row.addWidget(button("查看本机语音覆盖", self.coverage))
        row.addStretch(1)
        outer.addLayout(row)
        body = QWidget()
        self.body = panel(body, (10, 10, 10, 8))
        outer.addWidget(scroll(body), 1)

    def load(self):
        clear(self.body)
        rows = reading.phonetics(self.host.paths.content, self.language.currentData() or None)
        if not rows:
            self.body.addWidget(label("暂无该语言的已核验发音课程。", "subtle"))
        for row in rows:
            self.body.addWidget(label(row["title"], "section"))
            self.body.addWidget(label(row["body"], wrap=True))
            if row["diagram"]:
                self.body.addWidget(ArticulationDiagram(row["diagram"]))
            self.body.addWidget(label(f"{row['source_name']} · {row['license_id']} · {row['homepage']}", "caption", wrap=True))
        self.body.addStretch(1)

    def coverage(self):
        requests = [SpeechRequest(code, "") for code in self.host.languages]
        self.host.queries.request("speech-coverage", partial(self.host.speech.service.coverage, requests), self.show_coverage)

    def show_coverage(self, values, error):
        clear(self.body)
        self.body.addWidget(label("本机合成语音覆盖", "section"))
        self.body.addWidget(label("显示未指定地区时可选择的语音代码。已授权录音按具体词条或句子另行匹配。", wrap=True))
        if error:
            self.body.addWidget(label(error, wrap=True))
        else:
            for code, voice in zip(self.host.languages, values, strict=True):
                title = self.host.languages[code]
                self.body.addWidget(label(f"{title}  ·  {voice or '暂无本机语音'}"))
        self.body.addStretch(1)
