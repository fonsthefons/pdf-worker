#!/usr/bin/env bash
# The task page for this repo (toolbox.panel, from ../toolbox).
exec "$(dirname "$0")/../toolbox/scripts/ui.sh" "$(dirname "$0")" pdf_worker.cli:build_parser --cmd .venv/bin/pdf-worker "$@"
