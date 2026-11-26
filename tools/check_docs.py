"""Scan the delivery documents for stale numbers, working notes and unfilled placeholders.

USAGE
    uv run python tools/check_docs.py              # list every hit as file:line, exit 1 if any
    uv run python tools/check_docs.py --markers    # also list the <!-- CHECK --> markers that are still open

No eval run is needed: the rules are fixed strings and patterns, plus app/agent/models.yaml for the rule
«не тестировалось next to a model that models.yaml marks tested». Also run as a test: tools/test_check_docs.py.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ("README.md", "docs/FORM.md", "docs/ECONOMICS.md", "docs/PILOT.md", "docs/MODEL_CHOICE.md",
        "docs/DEPLOY.md", "docs/WEBIM.md")
# Placeholders that stay until the submit day (links that exist only then). Everything else in {{...}} is a miss.
ALLOWED_PLACEHOLDERS = {"COST_SHEET_URL", "REPO_URL", "STAND_URL", "MANAGER_TOKEN_FOR_JURY", "VIDEO_URL"}

# (pattern, why). Numbers of old runs and notes that must not reach a juror.
STALE = [
    (r"(?<![\d/])52/66(?!\d)", "pass ratio of an old run (52/66)"),
    (r"(?<![\d/])62/66(?!\d)", "pass ratio of an old run (62/66)"),
    (r"(?<![\d,.])57[,.]6(?!\d)", "closed share of an old run (57,6 %)"),
    (r"91[\s  ,]258", "tokens per dialog of an old run (91 258)"),
    (r"2cd443d", "commit of an old run (2cd443d)"),
    (r"187[\s  ]200", "rented GPU estimate replaced by the measured own contour (187 200 ₽)"),
    (r"NOT applied", "working note: the factory hook is applied in app/agent/llm_gigachat.py"),
    (r"the coordinator states", "working note of the coordinator"),
    (r"(?i)черновик[а-я]* сч[её]та", "an invoice draft is not built"),
    (r"(?i)в корзину", "the card links to the product page, not to the cart"),
    (r"(?i)WebIM[^.\n]{0,40}\(не сделано\)", "the Webim adapter is built (emulator-tested)"),
    (r"(?i)интеграци[яи] с WebIM[^.\n]{0,20}не сделан", "the Webim adapter is built (emulator-tested)"),
]
UNTESTED_RE = re.compile(r"(?i)не\s+тестировал|not tested")
NOT_ON_EVAL_RE = re.compile(r"(?i)не\s+прогонял|not run on (?:the )?eval|без замера на eval")
OWN_ALIASES = {"qwen3.8", "своя модель", "свои модели", "своя qwen", "свой контур", "своих моделей", "своя на gpu",
               "own gpu", "self-hosted"}


def tested_names(models_path: Path = ROOT / "app" / "agent" / "models.yaml") -> list[str]:
    """Lower-case names of every preset that models.yaml marks tested, with family aliases."""
    data = yaml.safe_load(models_path.read_text()) if models_path.exists() else {"presets": {}}
    names: set[str] = set()
    for key, p in (data.get("presets") or {}).items():
        if not p.get("tested"):
            continue
        model = str(p.get("model", ""))
        names |= {key.lower(), model.lower(), model.split("/")[-1].lower()}
        if p.get("provider") == "gigachat":
            names |= {"gigachat", "российские облач", "российских облач"}
        if p.get("provider") in ("llamacpp", "vllm", "ollama"):
            names |= OWN_ALIASES
    return sorted(n for n in names if len(n) >= 4)


def eval_names(root: Path = ROOT) -> list[str]:
    """Lower-case names of the models that have a FULL eval report (eval/report*.md, header «- Model: ...»)."""
    names: set[str] = set()
    for p in [root / "eval" / "report.md", *sorted((root / "eval").glob("report_*.md"))]:
        if not p.exists():
            continue
        m = re.search(r"- Model: ([^;\n]+)", p.read_text()[:800])
        if not m:
            continue
        model = m.group(1).strip().lower()
        names |= {model, model.split("/")[-1]}
        if "qwen3.8" in model:
            names |= OWN_ALIASES
        if model.startswith("gigachat"):
            names |= {"российские облач", "российских облач"}
    return sorted(n for n in names if len(n) >= 4)


def _sentences(line: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+|\s\|\s", line) if x.strip()]


def scan_text(rel: str, text: str, tested: list[str], on_eval: list[str] | None = None) -> list[str]:
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        for pat, why in STALE:
            if re.search(pat, line):
                hits.append(f"{rel}:{i}: {why}: {line.strip()[:120]}")
        for m in re.finditer(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", line):
            if m.group(1) not in ALLOWED_PLACEHOLDERS:
                hits.append(f"{rel}:{i}: unfilled placeholder {{{{{m.group(1)}}}}}")
        for sent in _sentences(line):
            low = sent.lower()
            if UNTESTED_RE.search(sent):
                names = [n for n in tested if n in low]
                if names:
                    hits.append(f"{rel}:{i}: «не тестировалось» next to a model that models.yaml marks tested "
                                f"({', '.join(names[:3])}): {sent.strip()[:120]}")
            if NOT_ON_EVAL_RE.search(sent):
                names = [n for n in on_eval or [] if n in low]
                if names:
                    hits.append(f"{rel}:{i}: «не прогонялась» next to a model with a full eval report "
                                f"({', '.join(names[:3])}): {sent.strip()[:120]}")
    return hits


def open_markers(rel: str, text: str) -> list[str]:
    return [f"{rel}:{i}: {m.group(0)}" for i, line in enumerate(text.splitlines(), 1)
            for m in re.finditer(r"<!-- CHECK:.*?-->", line)]


def scan(root: Path = ROOT, docs=DOCS) -> tuple[list[str], list[str]]:
    tested = tested_names(root / "app" / "agent" / "models.yaml")
    on_eval = eval_names(root)
    hits, markers = [], []
    for rel in docs:
        p = root / rel
        if not p.exists():
            continue
        t = p.read_text()
        hits += scan_text(rel, t, tested, on_eval)
        markers += open_markers(rel, t)
    return hits, markers


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--markers", action="store_true", help="also list the open <!-- CHECK --> markers")
    a = ap.parse_args(argv)
    hits, markers = scan()
    for h in hits:
        print(h)
    if a.markers:
        for m in markers:
            print("open marker  " + m)
    print(f"check_docs: {len(hits)} hit(s), {len(markers)} open CHECK marker(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
