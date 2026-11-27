# «Подбор» stand: FastAPI app on port 8080. Data (var/, data/) comes from volumes, secrets from .env.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

ARG UID=1000
ARG GID=1000
RUN groupadd -g ${GID} app && useradd -u ${UID} -g ${GID} -m -s /usr/sbin/nologin app

WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY web ./web
COPY tests/__init__.py tests/fakes.py ./tests/
# /proof: the guard list (app/api/proof.py serves it at /proof/guards.md)
COPY docs/GUARDS.md ./docs/
COPY Makefile ./
# aggregated numbers only (no dialog text): the manager tab and the /proof page read them
COPY eval/replay_summary.jso[n] eval/attacks_summary.jso[n] ./eval/
# /materials (app/api/materials.py): the source run (SOURCE_RUN in tools/Makefile.inc) and its aggregated summary,
# the filled cost sheet, the whitelisted documents. docs/FORM.md is not shipped.
COPY tools/Makefile.inc ./tools/
COPY eval/summaries ./eval/summaries/
COPY docs/cost ./docs/cost/
COPY docs/JURY_GUIDE.md docs/ECONOMICS.md docs/MODEL_CHOICE.md docs/PILOT.md docs/DEPLOY.md ./docs/
COPY README.md ./

RUN mkdir -p var/logs var/kp data && chown -R app:app /app/var /app/data
USER app

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=8).status == 200 else 1)"

CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
