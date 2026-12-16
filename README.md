# LinguaAtlas · 语言图谱

LinguaAtlas is an offline desktop workspace for multilingual learning. It includes a catalog of 38 languages and varieties, dictionary and comparison tools, parallel reading, pronunciation, exercises and spaced repetition. User progress is stored locally in SQLite.

这是 LinguaAtlas v1.0.0 的源码发行候选。仓库提供语言目录和 256 条 CC-CEDICT 示例词条。完整词典、语料、音频、字体和 Windows 安装包需单独取得。词典对照、阅读和练习的实际覆盖取决于已安装的内容包。发音取决于本机可用的语音后端。

## Run from source

Use Python 3.11–3.14 with SQLite FTS5. From a checkout:

```sh
python -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python scripts/import_cedict.py import --data-dir .local/sample
.venv/bin/python -m lingua_atlas --data-dir .local/sample
```

On Windows PowerShell, use `.\.venv\Scripts\python.exe` in place of `.venv/bin/python`. The sample import is optional. Without it, the application starts with its language catalog. Omit `--data-dir` to use Qt's application-local data directory.

## Development

See [testing and builds](TESTS.md), [contributing](CONTRIBUTING.md) and the [license scope](LICENSE_SCOPE.md). The core application runs offline after installation. Python dependencies are installed separately through pip. The included data tooling can use separately obtained inputs. Rebuilding the full historical content collection also requires resources outside this source distribution.
