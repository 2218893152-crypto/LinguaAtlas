"""One playback surface shared by the dictionary, comparisons and reader."""

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PySide6.QtCore import Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import QHBoxLayout, QSlider, QWidget

from lingua_atlas.speech import PlaybackQueue, SpeechService
from lingua_atlas.ui_common import button, combo, label


class SpeechBar(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.service = SpeechService(host.paths.content)
        self.folder = TemporaryDirectory(prefix="lingua-atlas-audio-", ignore_cleanup_errors=True)
        self.queue = PlaybackQueue()
        self.messages = []
        self.active = False
        self.item = None
        self.clip = None
        self.media = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.media.setAudioOutput(self.output)
        self.media.mediaStatusChanged.connect(self._media_status)
        self.media.errorOccurred.connect(self._error)
        self.media.playbackStateChanged.connect(self._state)
        chrome = QHBoxLayout(self)
        chrome.setContentsMargins(18, 4, 18, 4)
        self.details = label("", "caption", wrap=True)
        chrome.addWidget(self.details, 1)
        self.pause = button("暂停", self._pause)
        self.stop_button = button("停止", self.stop)
        self.rates = combo((("0.6", "0.6× 慢速"), ("0.8", "0.8×"),
                            ("1", "1×"), ("1.2", "1.2×"), ("1.5", "1.5×")), "速度")
        self.rates.setCurrentIndex(2)
        self.rates.currentIndexChanged.connect(self._rate)
        self.repeats = combo(((count, f"重复 {count} 遍") for count in (1, 2, 3, 5)), "重复遍数")
        self.repeats.currentIndexChanged.connect(lambda: self.queue.set_repeats(self.repeats.currentData()))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("音量")
        self.volume.setToolTip("音量")
        self.volume.setRange(0, 100)
        self.volume.setValue(75)
        self.volume.setMaximumWidth(110)
        self.volume.valueChanged.connect(self._volume)
        self._volume(75)
        for widget in (self.pause, self.stop_button, self.rates, self.repeats, label("音量"), self.volume):
            chrome.addWidget(widget)
        self.hide()

    def _rate(self):
        self.media.setPlaybackRate(float(self.rates.currentData()))

    def _volume(self, value):
        self.output.setVolume(value / 100)

    def _state(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.pause.setText("暂停" if playing else "继续")
        self.pause.setEnabled(self.clip is not None and state != QMediaPlayer.PlaybackState.StoppedState)

    def _pause(self):
        if self.media.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.media.pause()
        elif self.clip and self.active:
            self.media.play()

    def start(self, requests, *, slow=False):
        self.stop()
        self.show()
        self.messages = []
        if slow:
            self.rates.setCurrentIndex(0)
        if not requests:
            self.details.setText("当前没有可朗读内容。")
            return
        if not QMediaDevices.audioOutputs():
            self.details.setText("未检测到可用的本地音频输出设备。")
            return
        self.queue.start(requests, self.repeats.currentData())
        self.active = True
        self._next()

    def stop(self):
        self.host.queries.invalidate("speech-prepare")
        self.active = False
        self.queue.clear()
        self.item = None
        self._release()
        self.pause.setEnabled(False)
        self.details.setText("已停止。")

    def _release(self):
        old = self.clip
        self.clip = None
        self.media.stop()
        self.media.setSource(QUrl())
        if old is not None and old.path.parent == Path(self.folder.name):
            try:
                old.path.unlink(missing_ok=True)
            except OSError:
                pass  # Win32 media backends may release their read handle after the next event.

    def _next(self):
        if not self.active:
            return
        self._release()
        self.item = self.queue.next()
        if self.item is None:
            self.active = False
            self.details.setText(" · ".join(dict.fromkeys(self.messages)) or "朗读完成。")
            return
        self.details.setText(f"正在准备本地语音 · {self.item.variety or self.item.language}")
        self.host.queries.request(
            "speech-prepare", partial(self.service.prepare, self.item, Path(self.folder.name) / (uuid4().hex + ".wav")),
            self._prepared,
        )

    def _prepared(self, clip, error):
        if not self.active:
            return
        if error or not clip:
            self.messages.append(error or "暂无可用语音")
            self._next()
            return
        self.clip = clip
        text = f"{clip.kind} · {clip.voice}"
        if clip.citation:
            text += "\n" + clip.citation
        self.details.setText(text)
        self.details.setToolTip(text)
        self.media.setSource(QUrl.fromLocalFile(str(clip.path.resolve())))
        self._rate()
        self.media.play()

    def _media_status(self, status):
        if self.active and self.clip and status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._next()

    def _error(self, _code, message):
        if self.active and self.clip:
            self.messages.append("本地音频播放失败 · " + message)
            self._next()

    def close_audio(self):
        self.stop()
        self.folder.cleanup()
