"""Resolve licensed recordings and synthesize offline with explicitly matched voices."""

import base64
import json
import locale
import os
import re
import shutil
import subprocess
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

from lingua_atlas.catalog import search_key
from lingua_atlas.database import connect
from lingua_atlas.packs import file_hash

VOICE_CODES = {
    "cmn": ("cmn-latn-pinyin",), "en": ("en-us", "en-gb"), "ja": ("ja",), "ko": ("ko",),
    "fr": ("fr-fr", "fr"), "de": ("de",), "es": ("es",), "pt": ("pt-pt", "pt"),
    "it": ("it",), "ru": ("ru",), "yue": ("yue",), "arb": ("ar",), "hi": ("hi",),
    "bn": ("bn",), "ur": ("ur",), "id": ("id",), "vi": ("vi",), "th": ("th",),
    "tr": ("tr",), "fa": ("fa",), "pa": ("pa",), "ta": ("ta",), "te": ("te",), "mr": ("mr",),
    "sw": ("sw",), "fil": ("fil",), "am": ("am",), "ms": ("ms",), "nl": ("nl",),
    "la": ("la",), "grc": ("grc",), "eo": ("eo",),
}
REGIONAL = {
    "en-gb": ("en-gb",), "en-us": ("en-us",), "pt-pt": ("pt-pt", "pt"), "pt-br": ("pt-br",),
    "cmn-hans-cn": ("cmn-latn-pinyin",), "cmn-hant-tw": (), "yue-hant-hk": (),
    "yue-hans-cn": (), "pa-guru-in": ("pa",), "pnb-arab-pk": (), "pes-arab-ir": ("fa",),
    "la-latn-x-classic": ("la",), "la-latn-x-church": (),
    "cmn-latn-x-pinyin": ("cmn-latn-pinyin",), "ha-arab": (), "ms-arab": (), "tl-latn-ph": (),
}
SAPI_LOCALES = {
    "cmn": ("zh-cn", "zh-tw"), "en": ("en-us", "en-gb"), "ja": ("ja-jp",), "ko": ("ko-kr",),
    "fr": ("fr-fr",), "de": ("de-de",), "es": ("es-es", "es-mx"), "pt": ("pt-pt", "pt-br"),
    "it": ("it-it",), "ru": ("ru-ru",), "yue": ("zh-hk",), "hi": ("hi-in",), "nl": ("nl-nl",),
    "tr": ("tr-tr",), "pl": ("pl-pl",), "vi": ("vi-vn",), "th": ("th-th",), "id": ("id-id",),
}
SAPI_REGIONAL = {"cmn-hans-cn": ("zh-cn",), "cmn-hant-tw": ("zh-tw",), "yue-hant-hk": ("zh-hk",),
                 "en-us": ("en-us",), "en-gb": ("en-gb",), "pt-pt": ("pt-pt",), "pt-br": ("pt-br",)}
TRADITIONS = {"la": "eSpeak NG 古典拉丁语读法近似", "grc": "eSpeak NG 古希腊语读法近似"}
HUMAN_LICENSES = {"CC-BY-2.0-FR", "CC-BY-3.0", "CC-BY-4.0", "CC-BY-SA-4.0", "CC0-1.0", "Public-Domain"}


@dataclass(frozen=True)
class SpeechRequest:
    language: str
    text: str
    variety: str | None = None
    sentence_id: str | None = None
    lexeme_id: str | None = None


@dataclass(frozen=True)
class Voice:
    code: str
    name: str
    token: str = ""


@dataclass(frozen=True)
class Clip:
    path: Path
    kind: str
    voice: str
    citation: str = ""


class Unavailable(ValueError):
    pass


class PlaybackQueue:
    """Track a single ordered sequence. Repeat counts complete passes of that sequence."""

    def __init__(self):
        self.clear()

    def start(self, requests, repeats):
        self.items = tuple(requests)
        self.index = 0
        self.set_repeats(repeats)

    def set_repeats(self, value):
        self.repeats = max(1, min(value, 5))

    def next(self):
        if self.index >= len(self.items) * self.repeats:
            return None
        value = self.items[self.index % len(self.items)]
        self.index += 1
        return value

    def clear(self):
        self.items = ()
        self.index = 0
        self.repeats = 1


def permitted_codes(language, variety, generic, specific):
    tag = (variety or "").casefold()
    if tag in specific:
        return specific[tag]
    if tag in REGIONAL or "-x-" in tag or (tag and tag.split("-")[0] != language):
        return ()
    # Language-script tags (e.g. ja-Jpan) do not change the requested spoken variety.
    if any(len(part) in {2, 3} for part in tag.split("-")[1:]):
        return ()
    return generic.get(language, ())


def _run(arguments, *, env=None, input=None, timeout=15):
    return subprocess.run(arguments, input=input, capture_output=True, timeout=timeout,
                          env=env, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _inside(root, name):
    file = (root / name).resolve()
    if file.is_relative_to(root.resolve()) and file.is_file():
        return file
    return None


class ESpeak:
    def __init__(self, directory):
        self.environment = os.environ.copy()
        self.arguments = []
        root = directory / "voice-engine"
        if sys.platform == "win32":
            locations = [root / "espeak-ng.exe"]
            if getattr(sys, "frozen", False):
                packaged = Path(sys.executable).resolve().parent / "voice-engine/espeak-ng.exe"
                locations.insert(0, packaged)
            if os.environ.get("ProgramFiles"):
                locations.append(Path(os.environ["ProgramFiles"]) / "eSpeak NG" / "espeak-ng.exe")
        else:
            locations = [root / "usr/bin/espeak-ng"]
            data = sorted(root.glob("usr/lib/*/espeak-ng-data"))
            if data:
                parent = data[0].parent.resolve()
                self.environment["LD_LIBRARY_PATH"] = str(parent)
                self.environment["ESPEAK_DATA_PATH"] = str(parent)
                if locations[0].is_file():
                    self.arguments = [str(locations[0].resolve()), f"--path={parent}"]
        executable = next((str(file.resolve()) for file in locations if file.is_file()), None)
        executable = executable or shutil.which("espeak-ng")
        if executable and not self.arguments:
            self.arguments = [executable]
            parent = Path(executable).parent
            if sys.platform == "win32" and (parent / "espeak-ng-data").is_dir():
                self.arguments.append(f"--path={parent}")
        self.voices = None

    def inventory(self):
        if self.voices is not None:
            return self.voices
        self.voices = {}
        if self.arguments:
            try:
                rows = _run([*self.arguments, "--voices"], env=self.environment).stdout.decode("utf-8").splitlines()
            except (OSError, subprocess.SubprocessError, UnicodeError):
                rows = []
            for row in rows:
                fields = row.split()
                if len(fields) >= 5 and fields[0].isdigit():
                    self.voices.setdefault(fields[1].lower(), Voice(fields[1], fields[3].replace("_", " "), fields[4]))
        return self.voices

    def render(self, request, voice, target):
        _run([*self.arguments, "-v", voice.token, "-b", "1", "-w", str(target), "--stdin"],
             env=self.environment, input=request.text.encode("utf-8"), timeout=35)
        return Clip(target, "规则式合成 · eSpeak NG", f"{voice.name} ({voice.code})",
                    TRADITIONS.get(request.language, ""))


SAPI_LOCAL = r"""
$ErrorActionPreference = 'Stop'
$sp = New-Object -ComObject SAPI.SpVoice
$voices = $sp.GetVoices()
$local = @()
for ($i = 0; $i -lt $voices.Count; $i++) {
  $v = $voices.Item($i)
  if ($v.Id -match '^HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Speech\\Voices\\Tokens\\TTS_MS_[A-Z-]+_[A-Z]+_11\.0$' -and
      $v.GetAttribute('Vendor') -eq 'Microsoft') {
    $local += $v
  }
}
"""
SAPI_LIST = SAPI_LOCAL + r"""
@($local | ForEach-Object {
  @{ token=$_.Id; name=$_.GetDescription(); lcid=$_.GetAttribute('Language') }
}) | ConvertTo-Json -Depth 2 -Compress
"""
SAPI_RENDER = SAPI_LOCAL + r"""
$payload = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::ReadLine())) | ConvertFrom-Json
$voice = $local | Where-Object { $_.Id -eq $payload.token } | Select-Object -First 1
if (!$voice) { throw 'The installed local voice is unavailable.' }
$file = New-Object -ComObject SAPI.SpFileStream
$file.Open($payload.path,3,$false)
try {
  $sp.Voice = $voice
  $sp.AudioOutputStream = $file
  [void]$sp.Speak([string]$payload.text,16)
} finally { $file.Close() }
"""


class SAPI:
    def __init__(self):
        self.shell = None
        self.voices = None
        if sys.platform == "win32":
            root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
            shell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if shell.is_file():
                self.shell = str(shell)

    def _invoke(self, script, payload=None):
        prelude = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false);\n"
        encoded = base64.b64encode((prelude + script).encode("utf-16-le")).decode("ascii")
        body = (base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + b"\n"
                if payload else b"")
        return _run([self.shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    input=body, timeout=35).stdout.decode("utf-8").strip()

    def inventory(self):
        if self.voices is not None:
            return self.voices
        self.voices = {}
        if self.shell:
            try:
                payload = json.loads(self._invoke(SAPI_LIST) or "[]")
                for row in ([payload] if isinstance(payload, dict) else payload):
                    lcid = int(row["lcid"].split(";")[0], 16)
                    code = locale.windows_locale.get(lcid, "").replace("_", "-").lower()
                    if code:
                        self.voices.setdefault(code, Voice(code, row["name"], row["token"]))
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                pass
        return self.voices

    def render(self, request, voice, target):
        self._invoke(SAPI_RENDER, {"token": voice.token, "text": request.text, "path": str(target)})
        return Clip(target, "本机合成 · Windows SAPI", f"{voice.name} ({voice.code})")


class SpeechService:
    def __init__(self, content, *, sapi=None, espeak=None):
        self.content = content
        self.directory = content.parent
        self.sapi = sapi or SAPI()
        self.espeak = espeak or ESpeak(self.directory)

    def recording(self, request):
        with connect(self.content, readonly=True) as db:
            fields = """SELECT a.*,src.name AS source,r.artifact_url
                        FROM audio_assets a JOIN source_revisions r ON r.id=a.source_revision_id
                        JOIN sources src ON src.id=r.source_id """
            if request.sentence_id:
                rows = db.execute(fields + """
                    JOIN sentences s ON s.audio_id=a.id WHERE s.id=? AND s.language_id=?
                    AND s.text_key=? AND (s.variety_tag=? OR (s.variety_tag IS NULL AND ? IS NULL))""",
                                  (request.sentence_id, request.language, search_key(request.text),
                                   request.variety, request.variety))
            elif request.lexeme_id:
                rows = db.execute(fields + """
                    JOIN pronunciations p ON p.audio_id=a.id JOIN lexemes l ON l.id=p.lexeme_id
                    WHERE l.id=? AND l.language_id=? AND l.lemma_key=?
                    AND (p.variety_tag=? OR (p.variety_tag IS NULL AND ? IS NULL)) ORDER BY a.id""",
                                  (request.lexeme_id, request.language, search_key(request.text),
                                   request.variety, request.variety))
            else:
                return None
            for row in rows:
                if row["kind"] != "human" or row["license_id"] not in HUMAN_LICENSES or not row["speaker_attribution"]:
                    continue
                file = _inside(self.directory, row["relative_path"])
                if (file and file.suffix.lower() in {".wav", ".mp3", ".ogg", ".opus", ".flac"}
                        and file.stat().st_size <= 30_000_000 and file_hash(file) == row["sha256"]):
                    return Clip(file, "授权真人录音", request.variety or request.language,
                                f"{row['speaker_attribution']} · {row['source']} · {row['license_id']} · {row['artifact_url']}")
        return None

    def synth_options(self, request):
        for engine, generic, specific in ((self.sapi, SAPI_LOCALES, SAPI_REGIONAL),
                                           (self.espeak, VOICE_CODES, REGIONAL)):
            codes = permitted_codes(request.language, request.variety, generic, specific)
            if codes:
                installed = engine.inventory()
                voice = next((installed[code] for code in codes if code in installed), None)
                if voice is not None:
                    yield engine, voice

    def coverage(self, requests):
        result = []
        for request in requests:
            recording = self.recording(request)
            choice = next(self.synth_options(request), None) if not recording else None
            result.append(recording.kind if recording else (choice[1].code if choice else None))
        return result

    def prepare(self, request, target):
        if not request.text.strip() or len(request.text) > 4_000 or "\0" in request.text:
            raise Unavailable("无可朗读文本或超过单段限长")
        if clip := self.recording(request):
            return clip
        failed = False
        for engine, voice in self.synth_options(request):
            try:
                target.unlink(missing_ok=True)
                clip = engine.render(request, voice, target)
                with wave.open(str(target), "rb") as wav:
                    if wav.getnframes() <= 0 or wav.getframerate() <= 0:
                        raise ValueError("empty PCM")
                return clip
            except (OSError, subprocess.SubprocessError, ValueError, EOFError, wave.Error):
                failed = True
        tag = request.variety or request.language
        raise Unavailable(f"{tag} 的本机语音无法生成音频" if failed else f"{tag} 暂无授权录音或本机语音")
