#!/bin/sh
# Job Desk: the local web app over me/vacancies.xlsx. Press Ctrl+C to stop it.
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python run.py app "$@"
fi
if command -v python3 >/dev/null 2>&1; then
  exec python3 run.py app "$@"
fi
exec python run.py app "$@"
