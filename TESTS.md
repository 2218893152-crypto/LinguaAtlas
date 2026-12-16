# Tests and builds

From the repository root on Linux:

```sh
.venv/bin/python -m pip install -e '.[build,data]'
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
QT_QPA_PLATFORM=offscreen .venv/bin/python -m lingua_atlas --data-dir .local/smoke --smoke-test
.venv/bin/python -m build
```

The offscreen smoke test starts the desktop with a local profile. Full-content delivery tests and native Windows installer acceptance require separate inputs and environments.
