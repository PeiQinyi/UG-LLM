#!/bin/sh
# Run inside the project on a Linux GPU worker.
set -eu
cd "$(dirname "$0")/.."
if [ -x .venv/bin/uv ]; then PATH="$PWD/.venv/bin:$PATH"; export PATH; fi
command -v ffmpeg >/dev/null
command -v uv >/dev/null
mkdir -p inputs outputs logs models
if [ ! -x .venv/bin/python ]; then uv venv --python 3.12 .venv; fi
if [ ! -x .mineru/bin/python ]; then uv venv --python 3.12 .mineru; fi
uv pip install --python .venv/bin/python -r requirements/worker.lock
uv pip install --python .mineru/bin/python -r requirements/mineru.lock
.venv/bin/python -m scripts.models
uv pip check --python .venv/bin/python
uv pip check --python .mineru/bin/python
