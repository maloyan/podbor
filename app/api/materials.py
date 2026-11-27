"""The page /materials («Материалы для жюри»): one screen with the check steps, the video, the cost sheet and the docs.

Endpoints (no token, nothing private):
- GET /materials (also /materials/ and /materials.html): web/materials.html with the {{...}} slots filled here.
  Model id = the same source as /healthz (the agent's llm.model). Numbers = the source eval run
  eval/summaries/<SOURCE_RUN>.json, SOURCE_RUN read from tools/Makefile.inc (the one place that names it).
  VIDEO_URL, PRESENTATION_URL, REPO_URL (env, http(s) only): a block shows only when its variable is set.
- GET /materials/cost.xlsx: the filled cost sheet from docs/cost/ (the one *.xlsx there), Latin file name.
- GET /materials/doc/<name>: a whitelisted document as text/plain. The name is a key of DOCS, never a path.
  docs/FORM.md is not served: it holds placeholders for private links.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from html import escape
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

router = APIRouter()
ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "web" / "materials.html"
MAKEFILE_INC = ROOT / "tools" / "Makefile.inc"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# name in the URL -> (file, label on the page). Exact names only.
DOCS: dict[str, Path] = {
    "JURY_GUIDE.md": ROOT / "docs" / "JURY_GUIDE.md",
    "GUARDS.md": ROOT / "docs" / "GUARDS.md",
    "ECONOMICS.md": ROOT / "docs" / "ECONOMICS.md",
    "MODEL_CHOICE.md": ROOT / "docs" / "MODEL_CHOICE.md",
    "PILOT.md": ROOT / "docs" / "PILOT.md",
    "DEPLOY.md": ROOT / "docs" / "DEPLOY.md",
    "README.md": ROOT / "README.md",
}
DOC_LABELS = {
    "JURY_GUIDE.md": "Что проверить на стенде, по шагам",
    "GUARDS.md": "Все защиты: что проверяет код",
    "ECONOMICS.md": "Экономика: стоимость при трёх нагрузках",
    "MODEL_CHOICE.md": "Выбор модели и замеры",
    "PILOT.md": "План пилота",
    "DEPLOY.md": "Запуск и поставка",
    "README.md": "README: архитектура, eval, что не сделано",
}


def _find_cost_file() -> Path | None:
    files = sorted((ROOT / "docs" / "cost").glob("*.xlsx"))
    return files[0] if files else None


COST_FILE: Path | None = _find_cost_file()  # found once at start-up (the name is Cyrillic)


def summary_path() -> Path | None:
    """eval/summaries/<SOURCE_RUN>.json; SOURCE_RUN from tools/Makefile.inc (env MATERIALS_SOURCE_RUN wins)."""
    run = os.getenv("MATERIALS_SOURCE_RUN", "").strip()
    if not run:
        try:
            m = re.search(r"^SOURCE_RUN\s*\?=\s*(\S+)", MAKEFILE_INC.read_text(encoding="utf-8"), re.M)
        except OSError:
            return None
        run = m.group(1) if m else ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run):
        return None
    return ROOT / "eval" / "summaries" / f"{run}.json"


def _url(env: str) -> str | None:
    v = os.getenv(env, "").strip()
    return v if re.match(r"https?://", v) else None


def _num(x: float, nd: int) -> str:
    return f"{x:.{nd}f}".replace(".", ",")


def _date(s: str) -> str:
    try:
        return datetime.fromisoformat(str(s)).strftime("%d.%m.%Y")
    except ValueError:
        return ""


def _numbers() -> str:
    p = summary_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p else None
        cost = float(d["per_dialog"]["cost_rub_mean"])
        p50, p90 = float(d["time_s"]["answer_p50"]), float(d["time_s"]["answer_p90"])
        passed, n = int(d["passed"]), int(d["n_dialogs"])
        wrong, stated = int(d["facts"]["wrong"]), int(d["facts"]["stated"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    when = _date(d.get("date", ""))
    model = escape(str(d.get("model") or ""))
    return (
        '<dl class="nums" id="numbers">'
        f'<div><dt>Стоимость диалога</dt><dd>{_num(cost, 2)} ₽</dd></div>'
        f'<div><dt>Время ответа, p50 / p90</dt><dd>{_num(p50, 1)} с / {_num(p90, 1)} с</dd></div>'
        f'<div><dt>Диалоги проверки</dt><dd>{passed} из {n}</dd></div>'
        f'<div><dt>Неверные цены и артикулы</dt><dd>{wrong} из {stated}</dd></div>'
        '</dl>'
        f'<p class="meta-line">{passed} из {n} диалогов проверки, {wrong} неверных цен и артикулов из {stated}. '
        f'Прогон от {when}, модель <code>{model}</code>, файл <code>eval/summaries/{escape(p.name)}</code>.</p>')


def _media() -> str:
    video, deck = _url("VIDEO_URL"), _url("PRESENTATION_URL")
    if not video and not deck:
        return ""
    parts = ['<section aria-labelledby="h-media" id="video"><h2 id="h-media">Видео и презентация</h2>'
             if video else '<section aria-labelledby="h-media"><h2 id="h-media">Презентация</h2>']
    if video:
        v = escape(video, quote=True)
        if re.search(r"\.(mp4|webm)(\?|$)", video, re.I):
            parts.append(f'<video class="player" controls preload="metadata" src="{v}"></video>')
        parts.append(f'<p><a class="btn ghost" href="{v}" target="_blank" rel="noopener">Открыть видео</a></p>')
    if deck:
        parts.append(f'<p><a class="btn ghost" href="{escape(deck, quote=True)}" target="_blank" '
                     'rel="noopener">Презентация</a></p>')
    parts.append("</section>")
    return "".join(parts)


def _docs() -> str:
    items = [f'<li><a href="/materials/doc/{n}" target="_blank" rel="noopener">{n}</a> {DOC_LABELS[n]}</li>'
             for n, p in DOCS.items() if p.exists()]
    repo = _url("REPO_URL")
    if repo:
        items.append(f'<li><a href="{escape(repo, quote=True)}" target="_blank" rel="noopener">Репозиторий</a> '
                     'код и история коммитов</li>')
    return "\n".join(items)


# licence of the open-weights families (organizer's rule of 27.11); any other model gets no licence claim
OPEN_LICENCES = (("qwen/", "Apache-2.0"), ("google/gemma", "Apache-2.0"), ("deepseek/", "MIT"))


def _model(request: Request) -> str:
    try:
        m = getattr(request.app.state.get_agent().llm, "model", None)
    except Exception:  # noqa: BLE001  the page never fails on the model line
        m = None
    if not m:
        return "Модель стенда: не задана"
    lic = next((lic for pre, lic in OPEN_LICENCES if str(m).lower().startswith(pre)), None)
    return f"Модель стенда: {m}, открытые веса, лицензия {lic}" if lic else f"Модель стенда: {m}"


@router.get("/materials", response_class=HTMLResponse)
@router.get("/materials/", response_class=HTMLResponse, include_in_schema=False)
@router.get("/materials.html", response_class=HTMLResponse, include_in_schema=False)
def materials_page(request: Request):
    try:
        page = TEMPLATE.read_text(encoding="utf-8")
    except OSError as e:
        raise HTTPException(404, "нет страницы web/materials.html") from e
    cost = COST_FILE is not None and COST_FILE.exists()
    slots = {
        "{{MODEL}}": escape(_model(request)),
        "{{NUMBERS}}": _numbers(),
        "{{COST_LINK}}": ('<a class="btn" href="/materials/cost.xlsx">Скачать расчёт стоимости (xlsx)</a>'
                          if cost else "<p>Файла расчёта нет на этом стенде.</p>"),
        "{{MEDIA}}": _media(),
        "{{DOCS}}": _docs(),
    }
    for k, v in slots.items():
        page = page.replace(k, v)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@router.get("/materials/cost.xlsx")
def cost_sheet():
    if COST_FILE is None or not COST_FILE.exists():
        raise HTTPException(404, "нет файла расчёта стоимости")
    return FileResponse(COST_FILE, media_type=XLSX_TYPE, filename="podbor_cost.xlsx",
                        headers={"Cache-Control": "no-cache"})


@router.get("/materials/doc/{name}")
def doc(name: str, request: Request):
    p = DOCS.get(name)
    if p is None or not p.exists():
        raise HTTPException(404, "нет такого документа")
    text = p.read_text(encoding="utf-8")
    text = text.replace("{{STAND_URL}}", str(request.base_url).rstrip("/"))
    text = text.replace("{{MANAGER_TOKEN_FOR_JURY}}", "<токен в тексте формы>")
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")
