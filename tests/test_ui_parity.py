"""ui.json tasks build the same argv as the CLI's defaults, except what they list under `intended`."""
import json
from pathlib import Path

from toolbox.panel import parity

TASKS = json.loads((Path(__file__).parent.parent / "ui.json").read_text("utf-8"))
# ui.json is the list form ui.sh passes with pdf_worker.cli:build_parser; wrap it as one program.
UI = {"programs": {"pdf-worker": {"cmd": ".venv/bin/pdf-worker", "parser": "pdf_worker.cli:build_parser"}}, "tasks": TASKS}


def test_ui_parity():
    assert parity.check(UI) == []
