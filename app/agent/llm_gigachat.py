"""GigaChat (Sber, cloud in Russia) client with the same interface as `LLMClient` in llm.py.

The agent loop calls `chat(messages, tools=..., **kw)` and reads an `LLMResponse` (content, tool_calls, usage).
This adapter keeps that contract and translates to the GigaChat REST API:

- OAuth token (`POST /api/v2/oauth`, scope GIGACHAT_API_PERS or _CORP), cached, refreshed 60 s before expiry and
  on HTTP 401; one lock, so parallel dialogs share one token.
- OpenAI `tools` -> GigaChat `functions` with a schema clean-up (anyOf/oneOf, nullable and type lists, keywords
  outside the plain subset); OpenAI history (assistant `tool_calls` + `tool` results) -> GigaChat `function_call`
  + `role: function` messages; all system messages -> one first system message (GigaChat allows only one).
- GigaChat returns one function call per step; the loop handles one call as well as many.
- One request at a time by default (the personal scope allows 1 stream): a semaphore queues the dialogs.
- Retries with backoff on 429, 5xx and transport errors; usage with `precached_prompt_tokens`; cost in RUB from
  models.yaml (GigaChat bills prompt_tokens + completion_tokens; prompt_tokens excludes the precached part).
- A tolerant extractor turns a fenced or prose-wrapped JSON final answer into plain JSON for the checker.

Env: LLM_PROVIDER=gigachat, LLM_MODEL (GigaChat-2-Max | GigaChat-2-Pro | GigaChat-2), GIGACHAT_AUTH_KEY,
GIGACHAT_SCOPE (default GIGACHAT_API_PERS), GIGACHAT_VERIFY_SSL (default 1), GIGACHAT_CA_FILE,
GIGACHAT_CONCURRENCY (default 1), GIGACHAT_TIMEOUT (default 60 s per HTTP call).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from app.agent.llm import LLMClient, LLMError, LLMResponse, ToolCall, Usage, price_for

OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
API_URL = "https://gigachat.devices.sberbank.ru/api/v1"
CA_FILE = Path(__file__).with_name("certs") / "russian_trusted_root_ca.pem"
REFRESH_MARGIN_S = 60.0

# Appended to the system prompt for GigaChat only (prompts.py stays the same for every model).
PROMPT_SUFFIX = (
    "\n\nГЛАВНЫЕ ПРАВИЛА (повтор). "
    "1) Клиент назвал продукт, артикул или ссылку: сначала lookup_list или catalog_search, line_id не угадывай; "
    "потом line_variants или pick_offer. Перед словами «в каталоге нет» проверь хотя бы два поиска (полное название "
    "и короткое). "
    "2) Нет цены, продукта нет в каталоге, особые условия (скидка больше 5 %, отсрочка, тендер, ТЗ, документы): "
    "вызови handoff и скажи клиенту, что передал менеджеру. Не подменяй продукт клиента другим. "
    "3) Аналоги и российское ПО предлагай только когда клиент о них спросил. "
    "4) Клиент согласился на посчитанный вариант («подходит», «давайте», «оформляйте», «готовьте КП»): сразу вызови "
    "kp_draft с offer_id этого варианта, не переспрашивай. "
    "\nФОРМАТ ДЛЯ ЭТОЙ МОДЕЛИ. Названия, редакции и id бери только из результатов функций, не из своей памяти: "
    "если продукта нет в результатах, не называй его. "
    "Когда функции больше не нужны, ответь ОДНИМ JSON-объектом без markdown и без текста вокруг: "
    '{"text": "...", "cards": ["offer_id"], "quick_replies": ["..."], "sources": ["source_id"], "handoff": false}. '
    "Все строки в обычных двойных кавычках. id источников (ru:..., offer:...) пиши только в sources, в text — словами."
)

# Schema keywords that GigaChat function parameters take for sure (the doc examples use only these).
_KEEP = {"type", "description", "properties", "required", "items", "enum"}
_HINTS = {"minimum": "минимум", "maximum": "максимум", "maxItems": "не больше элементов",
          "minItems": "не меньше элементов", "default": "по умолчанию", "format": "формат"}


def clean_schema(s: Any) -> Any:
    """Reduce a JSON schema to the plain subset: one type, no anyOf/oneOf/nullable, constraints into description."""
    if not isinstance(s, dict):
        return s
    s = dict(s)
    for key in ("anyOf", "oneOf"):
        if key in s:
            branches = [b for b in s.pop(key) if isinstance(b, dict) and b.get("type") != "null"]
            pick = next((b for b in branches if b.get("type") == "object"), branches[0] if branches else {})
            merged = {**pick, **{k: v for k, v in s.items() if k == "description"}}
            s = merged
    t = s.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        s["type"] = non_null[0] if non_null else "string"
    s.pop("nullable", None)
    notes = [f"{_HINTS[k]} {s[k]}" for k in _HINTS if k in s]
    out: dict = {k: v for k, v in s.items() if k in _KEEP}
    if notes:
        out["description"] = (out.get("description", "") + " (" + ", ".join(notes) + ")").strip()
    if "enum" in out:
        out["enum"] = [v for v in out["enum"] if v is not None]
    if "properties" in out:
        out["properties"] = {k: clean_schema(v) for k, v in out["properties"].items()}
        req = [r for r in out.get("required", []) if r in out["properties"]]
        if req:
            out["required"] = req
        else:
            out.pop("required", None)
    if "items" in out:
        out["items"] = clean_schema(out["items"])
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    return out


def tools_to_functions(tools: list[dict] | None) -> list[dict]:
    out = []
    for t in tools or []:
        fn = t.get("function", t)
        params = clean_schema(fn.get("parameters") or {"type": "object", "properties": {}})
        params.setdefault("type", "object")
        params.setdefault("properties", {})
        out.append({"name": fn["name"], "description": fn.get("description") or fn["name"], "parameters": params})
    return out


def _state_of(call_id: str) -> str | None:
    """Synthetic call ids carry the GigaChat functions_state_id: `gc_<state>_<n>`."""
    m = re.match(r"gc_([0-9a-fA-F-]{8,})_\d+$", call_id or "")
    return m.group(1) if m else None


def _as_object_json(content: Any) -> str:
    """GigaChat wants a JSON object wrapped in a string as a function result."""
    if isinstance(content, str):
        try:
            v = json.loads(content)
        except json.JSONDecodeError:
            return json.dumps({"result": content}, ensure_ascii=False)
    else:
        v = content
    return json.dumps(v if isinstance(v, dict) else {"result": v}, ensure_ascii=False)


def _args_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def convert_messages(messages: list[dict], suffix: str = "") -> list[dict]:
    """OpenAI-style history -> GigaChat messages."""
    system = [m["content"] if isinstance(m["content"], str) else
              "".join(p.get("text", "") for p in m["content"]) for m in messages if m.get("role") == "system"]
    out: list[dict] = []
    if system or suffix:
        out.append({"role": "system", "content": "\n\n".join(system) + suffix})
    results = {m.get("tool_call_id"): m for m in messages if m.get("role") == "tool"}
    for m in messages:
        role = m.get("role")
        if role in ("system", "tool"):
            continue
        if role == "assistant" and m.get("tool_calls"):
            text = m.get("content") or ""
            for i, tc in enumerate(m["tool_calls"]):
                fn = tc.get("function") or {}
                am: dict = {"role": "assistant", "content": text if i == 0 else "",
                            "function_call": {"name": fn.get("name", ""), "arguments": _args_dict(fn.get("arguments"))}}
                state = _state_of(tc.get("id", ""))
                if state:
                    am["functions_state_id"] = state
                out.append(am)
                res = results.get(tc.get("id"))
                out.append({"role": "function", "name": fn.get("name", ""),
                            "content": _as_object_json(res["content"] if res else {"error": "нет результата"})})
            continue
        content = m.get("content")
        if not isinstance(content, str):
            content = "".join(p.get("text", "") for p in content or [])
        out.append({"role": role if role in ("user", "assistant") else "user", "content": content})
    return out


_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(\{.*?\})\s*```", re.DOTALL)


_SUPERQUOTE = "<|superquote|>"


def extract_json(text: str | None) -> str | None:
    """Return the final-answer JSON object as plain JSON text when the model wrapped it in a fence or prose.

    GigaChat (seen on GigaChat-2-Max, 2026-11-26) sometimes writes its special token `<|superquote|>` in place of
    a JSON quote: `"cards": [<|superquote|>3850<|superquote|>]`. It is read as `"` (or as `\\"` inside a string
    when the first reading does not parse). Plain text with no JSON object stays as it is (the loop takes it as a
    text-only answer)."""
    if not text:
        return text
    if _SUPERQUOTE in text:
        for q in ('"', '\\"', "«"):
            fixed = _extract(text.replace(_SUPERQUOTE, q))
            if fixed is not None:
                return fixed
        return text.replace(_SUPERQUOTE, '"')
    found = _extract(text)
    return text if found is None else found


def _extract(text: str) -> str | None:
    s = text.strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            if isinstance(json.loads(s), dict):
                return s
        except json.JSONDecodeError:
            pass
    cands = [m.group(1) for m in _FENCE_RE.finditer(s)]
    dec = json.JSONDecoder()
    for i, ch in enumerate(s):
        if ch == "{":
            try:
                obj, end = dec.raw_decode(s[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                cands.append(s[i:i + end])
    best = None
    for c in cands:
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "text" in obj:
            return json.dumps(obj, ensure_ascii=False)
        best = best or json.dumps(obj, ensure_ascii=False)
    return best


class GigaChatClient:
    """Async GigaChat client with the `LLMClient.chat` contract. One instance per process."""

    def __init__(self, auth_key: str | None = None, scope: str | None = None, model: str | None = None,
                 timeout: float = 60.0, retries: int = 4, backoff: float = 1.0, concurrency: int | None = None,
                 verify: bool | str | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 api_url: str = API_URL, oauth_url: str = OAUTH_URL, suffix: str | None = None):
        self.auth_key = auth_key if auth_key is not None else os.getenv("GIGACHAT_AUTH_KEY", "")
        self.scope = scope or os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS"
        self.model = model or os.getenv("LLM_MODEL") or "GigaChat-2-Max"
        self.timeout = float(os.getenv("GIGACHAT_TIMEOUT") or timeout)
        self.retries, self.backoff = retries, backoff
        self.concurrency = concurrency or int(os.getenv("GIGACHAT_CONCURRENCY") or "1")
        if verify is None:
            verify = os.getenv("GIGACHAT_VERIFY_SSL", "1").strip().lower() not in ("0", "false", "no", "off")
            if verify:
                verify = os.getenv("GIGACHAT_CA_FILE") or str(CA_FILE)
        self.verify = verify
        self.api_url, self.oauth_url = api_url.rstrip("/"), oauth_url
        self.suffix = PROMPT_SUFFIX if suffix is None else suffix
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._token: str | None = None
        self._expires_at = 0.0  # unix seconds
        self._token_lock: asyncio.Lock | None = None
        self._sem: asyncio.Semaphore | None = None
        self._last_functions: list[dict] = []
        self.token_fetches = 0

    # ------------------------------------------------------------------ plumbing
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            kw: dict[str, Any] = {"timeout": self.timeout}
            if self._transport is not None:
                kw["transport"] = self._transport
            else:
                kw["verify"] = self.verify
            self._client = httpx.AsyncClient(**kw)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _locks(self) -> tuple[asyncio.Lock, asyncio.Semaphore]:
        if self._token_lock is None:
            self._token_lock = asyncio.Lock()
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.concurrency)
        return self._token_lock, self._sem

    async def token(self, force: bool = False) -> str:
        lock, _ = self._locks()
        async with lock:
            if not force and self._token and time.time() < self._expires_at - REFRESH_MARGIN_S:
                return self._token
            if not self.auth_key:
                raise LLMError("GIGACHAT_AUTH_KEY is empty")
            headers = {"Authorization": f"Basic {self.auth_key}", "RqUID": str(uuid.uuid4()),
                       "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
            last = ""
            for attempt in range(self.retries + 1):
                try:
                    r = await self.client().post(self.oauth_url, data={"scope": self.scope}, headers=headers)
                    if r.status_code == 200:
                        d = r.json()
                        self._token = d["access_token"]
                        exp = float(d.get("expires_at") or 0)
                        self._expires_at = exp / 1000 if exp > 1e11 else (exp or time.time() + 1800)
                        self.token_fetches += 1
                        return self._token
                    last = f"oauth HTTP {r.status_code}: {r.text[:200]}"
                    if r.status_code < 500 and r.status_code != 429:
                        break
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last = f"oauth {type(e).__name__}: {e}"
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff * (2 ** attempt))
            raise LLMError(last)

    # ------------------------------------------------------------------ chat
    def build_body(self, messages: list[dict], tools: list[dict] | None, tool_choice: str | None,
                   temperature: float, max_tokens: int, model: str) -> dict:
        gm = convert_messages(messages, self.suffix)
        body: dict[str, Any] = {"model": model, "messages": gm, "max_tokens": max_tokens, "stream": False}
        # GigaChat wants temperature > 0; below 0.001 it runs in its strict (greedy) mode.
        body["temperature"] = temperature if temperature and temperature > 0 else 0.0005
        rp = os.getenv("GIGACHAT_REPETITION_PENALTY")
        if rp:
            body["repetition_penalty"] = float(rp)
        has_calls = any("function_call" in m for m in gm)
        if tools:
            self._last_functions = tools_to_functions(tools)
            body["functions"] = self._last_functions
            body["function_call"] = "none" if tool_choice == "none" else "auto"
        elif has_calls and self._last_functions:
            # the history holds function calls: keep the definitions, forbid a new call
            body["functions"] = self._last_functions
            body["function_call"] = "none"
        return body

    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   tool_choice: str | None = None, temperature: float = 0.2,
                   max_tokens: int = 1500, model: str | None = None, reasoning: str | None = None) -> LLMResponse:
        # `reasoning` is a hint for models with a thinking switch; GigaChat has none, the loop passes it to a chain
        model = model or self.model
        body = self.build_body(messages, tools, tool_choice, temperature, max_tokens, model)
        sys0 = body["messages"][0]["content"] if body["messages"] and body["messages"][0]["role"] == "system" else ""
        session = hashlib.sha1(sys0[:4000].encode()).hexdigest()[:32]  # same static prompt -> same cache shard
        _, sem = self._locks()
        last: Exception | None = None
        t0 = time.monotonic()
        refreshed = False
        async with sem:
            for attempt in range(self.retries + 1):
                try:
                    tok = await self.token()
                    resp = await self.client().post(
                        f"{self.api_url}/chat/completions", json=body,
                        headers={"Authorization": f"Bearer {tok}", "Accept": "application/json",
                                 "X-Session-ID": session})
                    if resp.status_code == 401 and not refreshed:
                        refreshed = True
                        self._token = None
                        await self.token(force=True)
                        continue
                    if resp.status_code == 429 or resp.status_code >= 500:
                        last = LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                    elif resp.status_code >= 400:
                        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                    else:
                        return self._parse(resp.json(), model, int((time.monotonic() - t0) * 1000))
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last = LLMError(f"{type(e).__name__}: {e}")
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff * (2 ** attempt))
        raise LLMError(str(last))

    @staticmethod
    def _parse(data: dict, model: str, ms: int) -> LLMResponse:
        if not data.get("choices"):
            raise LLMError(f"no choices: {str(data)[:200]}")
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        calls: list[ToolCall] = []
        fc = msg.get("function_call")
        if fc:
            state = msg.get("functions_state_id") or uuid.uuid4().hex
            raw = fc.get("arguments")
            err = None
            if isinstance(raw, dict):
                args = raw
            else:
                try:
                    args = json.loads((raw or "{}").replace(_SUPERQUOTE, '"'))
                    if not isinstance(args, dict):
                        args, err = {}, "arguments are not an object"
                except (TypeError, json.JSONDecodeError) as e:
                    args, err = {}, f"bad JSON arguments: {e}"
            calls.append(ToolCall(id=f"gc_{state}_0", name=fc.get("name", ""), arguments=args, parse_error=err))
        content = msg.get("content")
        if not calls:
            content = extract_json(content)
        u = data.get("usage") or {}
        # Measured 2026-11-26: GigaChat `prompt_tokens` holds only the NEW prompt tokens; the cached part comes in
        # `precached_prompt_tokens`, and total_tokens = prompt_tokens + completion_tokens is what is billed.
        # Usage.tokens_in = the full prompt (as on OpenRouter), Usage.cached = the cached part of it.
        new_in, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        cached = int(u.get("precached_prompt_tokens") or 0)
        tin = new_in + cached
        pin, pout, cur = price_for(model)
        cost = (new_in * pin + tout * pout) / 1_000_000  # one list price for in and out
        finish = choice.get("finish_reason")
        return LLMResponse(content=content, tool_calls=calls, usage=Usage(tin, tout, cost, cur or "RUB", cached),
                           ms=ms, model=model, finish_reason="tool_calls" if finish == "function_call" else finish)

    async def balance(self) -> dict:
        tok = await self.token()
        r = await self.client().get(f"{self.api_url}/balance", headers={"Authorization": f"Bearer {tok}"})
        r.raise_for_status()
        return {b["usage"]: b["value"] for b in r.json().get("balance", [])}


def make_llm() -> Any:
    """LLM client for the agent, chosen by LLM_PROVIDER.

    gigachat = GigaChat (cloud in RF); llamacpp = a self-hosted llama.cpp server
    (thinking off, prompt cache on); anything else = the OpenAI-compatible client.
    """
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if provider == "gigachat":
        primary: Any = GigaChatClient()
    elif provider == "llamacpp":
        from app.agent.llm_local import LocalLLMClient  # noqa: PLC0415

        primary = LocalLLMClient()
    else:
        primary = LLMClient()
    names = [n.strip().lower() for n in os.getenv("LLM_FALLBACKS", "").split(",") if n.strip()]
    from app.agent.gate import Gate, GatedLLM, max_parallel_for  # noqa: PLC0415
    pname = provider or ("openrouter" if "openrouter.ai" in (os.getenv("LLM_BASE_URL") or "openrouter.ai") else "openai")
    if not names:
        n = max_parallel_for(pname)
        # no chain: today's client, behind a concurrency gate when one is set (the self-hosted model: 1 slot)
        return GatedLLM(pname, primary, Gate(pname, n)) if n > 0 else primary
    from app.agent.failover import FailoverLLM  # noqa: PLC0415

    if hasattr(primary, "retries"):
        # in a chain the next provider is the retry: fail over fast (a dead host costs ~1 s, not 7 s of backoff)
        primary.retries = int(os.getenv("LLM_CHAIN_RETRIES", "1"))

    chain = [(pname, GatedLLM(pname, primary, Gate(pname, max_parallel_for(pname))))]
    for n in names:
        if n == pname or any(n == x for x, _ in chain):
            continue
        chain.append((n, GatedLLM(n, fallback_client(n), Gate(n, max_parallel_for(n)))))
    return FailoverLLM(chain)


def fallback_client(name: str) -> Any:
    """A fallback provider of the chain, from its OWN env (never the primary's LLM_MODEL or LLM_BASE_URL):
    gigachat: GIGACHAT_AUTH_KEY, GIGACHAT_MODEL (default GigaChat-2-Max) and the other GIGACHAT_* settings;
    llamacpp: LLAMACPP_BASE_URL (default http://127.0.0.1:18080/v1), LLAMACPP_API_KEY, LLAMACPP_MODEL;
    openrouter: OPENROUTER_BASE_URL (default https://openrouter.ai/api/v1), OPENROUTER_API_KEY, OPENROUTER_MODEL."""
    if name == "gigachat":
        # one client per process: the key allows one request at a time, also with the `ru` contour (llm_contour.py)
        from app.agent.llm_contour import shared_gigachat  # noqa: PLC0415

        return shared_gigachat(os.getenv("GIGACHAT_MODEL") or "GigaChat-2-Max")
    if name == "llamacpp":
        from app.agent.llm_local import LocalLLMClient  # noqa: PLC0415

        return LocalLLMClient(base_url=os.getenv("LLAMACPP_BASE_URL") or "http://127.0.0.1:18080/v1",
                              api_key=os.getenv("LLAMACPP_API_KEY", ""),
                              model=os.getenv("LLAMACPP_MODEL") or "/models/Qwen3.8-27B-UD-Q4_K_XL.gguf")
    if name == "openrouter":
        return LLMClient(base_url=os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1",
                         api_key=os.getenv("OPENROUTER_API_KEY", ""),
                         model=os.getenv("OPENROUTER_MODEL") or "qwen/qwen3.7-flash")
    raise ValueError(f"LLM_FALLBACKS: unknown provider «{name}» (gigachat | llamacpp | openrouter)")
