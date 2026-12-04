"""ui.json tasks build the CLI's default argv, except what they list under `intended`."""

import json
from pathlib import Path

from toolbox.panel import parity

TASKS = json.loads((Path(__file__).parent.parent / "ui.json").read_text("utf-8"))
# ui.json is the list form ui.sh passes with pdf_worker.cli:build_parser; wrap it as one program.
PROGRAM = {"cmd": ".venv/bin/pdf-worker", "parser": "pdf_worker.cli:build_parser"}
UI = {"programs": {"pdf-worker": PROGRAM}, "tasks": TASKS}


def test_ui_parity():
    assert parity.check(UI) == []
