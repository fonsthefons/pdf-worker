#!/usr/bin/env bash
# Install pdf-worker on this Mac. Safe to re-run: what is in place is skipped.
#   ./install.sh            the CLI, OCR (Tesseract) and Word/PDF export (Pandoc)
#   ./install.sh --paddle   also the PaddleOCR-VL engine (.venv-paddle, ~2 GB of models on first use)
set -uo pipefail
cd "$(dirname "$0")"

if [ ! -x /opt/homebrew/bin/brew ]; then
  echo "!! Homebrew not found: run mac-setup first (~/Documents/programs/mac-setup)."; exit 1
fi
eval "$(/opt/homebrew/bin/brew shellenv)"

# 0. toolbox: the sibling repo with the shared install helpers, the word check (toolbox.text) and Apple Vision (toolbox.ocr)
TB=../toolbox
[ -d "$TB" ] || git clone git@github.com:fonsthefons/toolbox.git "$TB" || exit 1
source "$TB/scripts/install-lib.sh"
need_uv

# 1. ai-client: the sibling repo for AI calls, Apple Vision, MLX-VLM and the word check
AI=../ai-client
clone_sibling ai-client
[ -x "$AI/.venv/bin/python" ] || try "ai-client install" "$AI/install.sh"

# 1b. ./ui.sh (tasks as a browser page) runs toolbox.panel from ../toolbox (installed above)

# 2. Tools: Tesseract (OCR), Pandoc (Word and PDF export), epubcheck (one test)
need_brew tesseract; need_brew pandoc; need_brew epubcheck
[ -d "$(brew --prefix)/share/tessdata" ] && ls "$(brew --prefix)/share/tessdata" | grep -q '^spa' ||
  try "brew: tesseract-lang" brew install tesseract-lang

# 3. .venv (uv picks a Python that satisfies pyproject's 3.11+)
venv_uv
# [paddle] is only pymupdf-fonts (small); the tests need it too
try "pip: ai-client + toolbox + pdf-worker[dev,ocr,paddle]" pip_uv -q -e "$AI" -e "$TB" -e '.[dev,ocr,paddle]'

# 4. Folders for `pdf-worker process`, and scratch/ (tests put tmp_path in scratch/pytest); all gitignored
mkdir -p file_conversion/file_inbox file_conversion/file_outbox file_conversion/file_work scratch/tmp

# 5. Optional: PaddleOCR-VL in its own Python 3.12 venv (README: OCR)
if [ "${1:-}" = "--paddle" ]; then
  need_brew python3.12 python@3.12
  [ -x .venv-paddle/bin/python ] || try ".venv-paddle" uv venv --python python3.12 .venv-paddle
  try "paddlepaddle" uv pip install --python .venv-paddle/bin/python -q paddlepaddle==3.2.1 \
    -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
  try "paddleocr + mlx-vlm" uv pip install --python .venv-paddle/bin/python -q "paddleocr[doc-parser]" "mlx-vlm>=0.3.11" pymupdf
fi

# 6. Smoke test (the full fast suite takes ~8 min: .venv/bin/pytest -m "not integration")
try "pdf-worker runs" .venv/bin/pdf-worker help

echo
cat <<'EOF'

EXTRA STEPS (by hand):
  • ai-client must sit next to this repo (../ai-client). Its .env holds GROQ_API_KEY (model-assisted review)
    Check: ../ai-client/.venv/bin/python -m ai_client
  • toolbox must sit next to this repo (../toolbox). Its data/ holds the word lists and data/decisions.tsv
    (your review decisions, shared by every book). Check: ../toolbox/.venv/bin/python -m toolbox.text.check status
  • test_pdfs/ is not in git (large, copyrighted): copy it from the old Mac for the integration tests
    (README: Development lists the files).
  • find-book: optional extra sites and an OpenAlex key in ~/.config/pdf-worker/find-book.toml.
  • Kindle highlights: the Kindle files come off over MTP (quit Calibre/OpenMTP first; README: Highlights).
  • --engine paddle: run ./install.sh --paddle once; the first run downloads ~2 GB to ~/.cache/pdf-worker/paddle.
EOF
summary
