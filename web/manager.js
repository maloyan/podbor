/*
 * Manager screen. Token in sessionStorage, sent as X-Manager-Token. Polls every 5 s.
 * ?mock=1 uses canned data from mock.js (no server).
 */
(function () {
  "use strict";
  var MOCK = /[?&]mock=1\b/.test(location.search);
  // ?demo=1: the read-only demo view (GET /api/manager/demo/*, seeded demonstration dialogs only, no token)
  var DEMO = !MOCK && /[?&]demo=1\b/.test(location.search);
  var API = "";
  var TOKEN_KEY = "podbor.manager_token";
  var POLL_MS = 5000;
  var AUTHOR_KEY = "podbor.manager_name";
  // waiting time since the hand-off: the shop owner says managers answer after about 2 minutes (?target=<min>)
  var WAIT_TARGET_MIN = 2;
  var WAIT_LATE_MIN = 10;
  var tq = +((/[?&]target=(\d+)/.exec(location.search) || [])[1] || 0);
  if (tq > 0) WAIT_TARGET_MIN = tq;
  // a hand-off with no checked model answer behind it: the confidence label is «низкая» (server does the same)
  var LOW_CODES = { model_unavailable: 1, checker_fallback: 1 };
  var KB_Q_MIN = 10;
  // a consent or a choice is not a question for the knowledge base («да, подготовьте КП», «первый вариант»)
  var CONSENT_RE = /^(да|ок|окей|хорошо|давайте|подготовьте|подготовь|подготовить|оформите|оформить|сделайте|согласен|согласна|нет|спасибо|первый|второй|третий|первую|вторую|вариант|варианты|этот|эту|это|подходит|кп|пожалуйста|беру|возьму|берем|берём|его|ее|её|на|с|и|мне|нам|а|тогда|лучше|отлично|годится|нужно|нужен|счёт|счет|можно|\d+|[\s,.!?;:()«»"'-])*$/i;
  // the manager's name: kept in this browser (localStorage), sent in the body of claim / release / KB save
  function lstore(op, k, v) {
    try {
      if (op === "get") return window.localStorage.getItem(k) || window.sessionStorage.getItem(k);
      if (op === "set") window.localStorage.setItem(k, v);
    } catch (e) { /* storage blocked */ }
    return null;
  }
  function myName() { return (lstore("get", AUTHOR_KEY) || "").trim(); }
  function setName(n) {
    lstore("set", AUTHOR_KEY, n);
    var f = document.getElementById("mgr-name");
    if (f && f.value !== n) f.value = n;
  }
  var clockSkew = 0; // server time minus browser time, seconds (from `now` of the list endpoints)
  function waitMin(it) {
    var since = it && (it.wait_since || it.handoff_at);
    if (!since || !waitsForManager(it)) return null;
    return Math.max(0, Math.floor((Date.now() / 1000 + clockSkew - since) / 60));
  }
  function waitClass(min) { return min >= WAIT_LATE_MIN ? "wait-late" : min >= WAIT_TARGET_MIN ? "wait-warn" : "wait-ok"; }
  function waitChip(it) {
    var m = waitMin(it);
    if (m == null) return null;
    var c = el("span", "wait " + waitClass(m), "ждёт " + (m < 1 ? "< 1 мин" : m < 60 ? m + " мин" : Math.floor(m / 60) + " ч " + (m % 60) + " мин"));
    c.title = (it.mgr_state === "client_replied" ? "с нового сообщения клиента после ответа менеджера" : "с момента передачи менеджеру") +
      "; цель: ответ за " + WAIT_TARGET_MIN + " мин";
    return c;
  }
  function claimChip(it) {
    if (!it || !it.claimed_by) return null;
    if (it.claim_expired) {
      var x = el("span", "who-claim expired", "бронь истекла");
      x.title = "брал в работу: " + it.claimed_by + "; 30 минут без ответа, диалог может взять другой менеджер";
      return x;
    }
    var mine = it.claimed_by === myName();
    var c = el("span", "who-claim" + (mine ? " mine" : ""), "в работе: " + (mine ? "вы" : it.claimed_by));
    c.title = "взял в работу: " + it.claimed_by;
    return c;
  }

  // hand-off reason codes (app/agent/policy.py HANDOFF_CODES) as short labels for the manager
  var REASONS = [
    ["no_price", "нет цены"], ["not_in_catalog", "нет в каталоге"], ["special_terms", "особые условия"],
    ["tender", "тендер"], ["documents", "документы"], ["client_request", "клиент позвал оператора"],
    ["low_confidence", "низкая уверенность"], ["checker_fallback", "сбой проверки ответа"],
    ["model_unavailable", "модель недоступна"], ["not_in_feed", "нет в фиде"]
  ];
  var REASON_RU = {};
  REASONS.forEach(function (r) { REASON_RU[r[0]] = r[1]; });
  var CONF_RU = { high: "высокая", medium: "средняя", low: "низкая" };

  var state = { tab: "queue", reason: "", queue: [], dialogs: [], unanswered: [], kb: [], current: null, currentJson: "", kpFor: {} };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function store(op, k, v) {
    try {
      if (op === "get") return window.sessionStorage.getItem(k);
      if (op === "set") window.sessionStorage.setItem(k, v);
    } catch (e) { /* storage blocked */ }
    return null;
  }
  function items(x) { return Array.isArray(x) ? x : (x && (x.items || x.dialogs || x.questions)) || []; }
  var nf2;
  try { nf2 = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); } catch (e) { nf2 = null; }
  function money(v) {
    var n = parseFloat(v);
    if (!isFinite(n)) return String(v);
    return (nf2 ? nf2.format(n) : n.toFixed(2)) + " ₽";
  }
  function when(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d)) return "";
    var min = Math.round((Date.now() - d.getTime()) / 60000);
    if (min < 1) return "сейчас";
    if (min < 60) return min + " мин назад";
    if (min < 1440) return Math.round(min / 60) + " ч назад";
    return d.toLocaleDateString("ru-RU");
  }
  function timesRu(n) {
    var m10 = n % 10, m100 = n % 100;
    return m10 === 1 && m100 !== 11 ? "раз" : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? "раза" : "раз";
  }
  function dateRu(isoDate) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(isoDate || ""));
    return m ? m[3] + "." + m[2] + "." + m[1] : String(isoDate || "");
  }
  function pct(v) {
    if (v == null) return "-";
    var n = +v;
    if (n > 0 && n < 1) n = n * 100; // the API may send a share (0..1) or a percent
    return n.toFixed(0) + " %";
  }

  // ---------- transport ----------
  var mockReady = null;
  function loadMock() {
    if (window.PodborMock) return Promise.resolve();
    if (!mockReady) mockReady = new Promise(function (res, rej) {
      var s = document.createElement("script");
      s.src = "mock.js" + (window.WEB_VERSION ? "?v=" + encodeURIComponent(window.WEB_VERSION) : ""); s.onload = res; s.onerror = function () { rej(new Error("mock.js")); };
      document.head.appendChild(s);
    });
    return mockReady;
  }
  function api(method, path, body) {
    if (MOCK) return loadMock().then(function () { return window.PodborMock.manager(method, path, body); });
    if (DEMO) {
      if (method !== "GET") return Promise.reject(new Error("демо-режим: действия отключены"));
      path = path.replace(/^\/api\/manager\//, "/api/manager/demo/");
    }
    var h = { "X-Manager-Token": store("get", TOKEN_KEY) || "" };
    if (body) h["Content-Type"] = "application/json";
    return fetch(API + path, { method: method, headers: h, body: body ? JSON.stringify(body) : undefined }).then(function (r) {
      if (r.status === 401 || r.status === 403) { var e = new Error("auth"); e.auth = true; throw e; }
      if (!r.ok) {
        // the server's own words (409 «диалог уже взял в работу менеджер Анна», 422 …) when it gives them
        return r.json().catch(function () { return {}; }).then(function (j) {
          var er = new Error(j && typeof j.detail === "string" ? j.detail : "HTTP " + r.status);
          er.status = r.status;
          throw er;
        });
      }
      return r.status === 204 ? null : r.json();
    });
  }

  // Requisites of the КП (company, ИНН, КПП): same checks as app/kp/requisites.py and widget.js reqCheck
  function reqCheck(company, inn, kpp) {
    var errs = {};
    var name = String(company || "").replace(/[\x00-\x1f\x7f]/g, " ").replace(/\s+/g, " ").trim();
    if (name.length < 2) errs.company = "Укажите название компании";
    else if (name.length > 200) errs.company = "Название: не больше 200 знаков";
    var v = String(inn || "").replace(/[\s\u00a0-]/g, "");
    var ctl = function (w, n) {
      var t = 0;
      for (var i = 0; i < w.length; i++) t += +v.charAt(i) * w[i];
      return t % 11 % 10 === +v.charAt(n);
    };
    var e = null;
    if (!v) e = "Укажите ИНН";
    else if (!/^\d+$/.test(v) || (v.length !== 10 && v.length !== 12)) e = "ИНН: 10 или 12 цифр";
    else if (v.length === 10 ? !ctl([2, 4, 10, 3, 5, 9, 4, 6, 8], 9)
             : !(ctl([7, 2, 4, 10, 3, 5, 9, 4, 6, 8], 10) && ctl([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8], 11))) {
      e = "ИНН с ошибкой: не сходится контрольное число";
    }
    if (e) errs.inn = e;
    var k = String(kpp || "").trim().toUpperCase() || null;
    if (v.length === 12 && !e) k = null;
    else if (v.length !== 12) {
      if (!k) errs.kpp = "Укажите КПП";
      else if (!/^\d{4}[0-9A-Z]{2}\d{3}$/.test(k)) errs.kpp = "КПП: 9 знаков, например 773601001";
    }
    return { ok: !Object.keys(errs).length, req: { company: name, inn: v, kpp: k }, errors: errs };
  }
  window.PodborReqCheck = window.PodborReqCheck || reqCheck;

  function alertMsg(t) {
    var a = $("alert");
    a.hidden = !t;
    a.textContent = t || "";
  }

  // ---------- normalise the API shapes (app/api/manager.py) to one view model ----------
  function iso(t) {
    if (t == null || t === "") return null;
    if (typeof t === "number") return new Date(t < 1e12 ? t * 1000 : t).toISOString();
    return t;
  }
  function kpUrl(id) { return MOCK ? encodeURIComponent(id) + ".pdf" : API + "/kp/" + encodeURIComponent(id) + ".pdf"; }
  function normRow(r) {
    if (!r) return r;
    return Object.assign({}, r, {
      dialog_id: r.dialog_id || r.id,
      created_at: iso(r.created_at || r.created),
      updated_at: iso(r.updated_at || r.updated),
      reason: r.reason || r.handoff_reason,
      summary: r.summary || r.handoff_summary || r.handoff_reason || r.last_message || (r.page_url ? "Страница: " + r.page_url : ""),
      kind: r.kind || (r.has_draft ? "draft" : r.status === "handoff" ? "handoff" : null)
    });
  }
  function normKp(k) {
    // the server gives a signed link (?t=…): a bare /kp/<id>.pdf answers 403 without a key
    var signed = k.url ? (/^https?:/i.test(k.url) || MOCK ? k.url : API + k.url) : kpUrl(k.id);
    return { dialog_id: k.dialog_id, kp_id: k.id, kp_url: signed, kind: "kp", status: "kp_draft",
             created_at: iso(k.ts), updated_at: iso(k.ts), summary: "Черновик КП " + k.id + " ждёт проверки" };
  }
  function kpIdFromUrl(u) { var m = /(?:^|\/)([^/?#]+?)(?:\.pdf)?(?:[?#].*)?$/.exec(u || ""); return m ? m[1] : null; }

  // ---------- stats ----------
  function share(v) { return v == null || !isFinite(+v) ? "-" : (100 * +v).toFixed(0) + " %"; }
  function secs(ms) { return ms == null || !isFinite(+ms) ? "-" : (+ms < 1000 ? Math.round(+ms) + " мс" : (+ms / 1000).toFixed(1).replace(".", ",") + " с"); }
  // answer paths (app/agent/loop.py): fast_* = by a rule, no model call; one_call; multi = model with steps
  var PATH_GROUPS = [["fast", "быстрый путь, без модели"], ["one_call", "один вызов модели"], ["multi", "несколько шагов"]];
  function pathGroup(p) { return /^fast_|^no_model$/.test(p || "") ? "fast" : p; }
  function pathLabel(p) {
    var g = pathGroup(p);
    for (var i = 0; i < PATH_GROUPS.length; i++) if (PATH_GROUPS[i][0] === g) return PATH_GROUPS[i][1];
    return p || "";
  }
  function renderPaths(paths) {
    var box = $("paths");
    box.textContent = "";
    var sum = {}, total = 0;
    Object.keys(paths || {}).forEach(function (k) { var g = pathGroup(k); sum[g] = (sum[g] || 0) + (+paths[k] || 0); total += +paths[k] || 0; });
    box.hidden = !total;
    if (!total) return;
    box.appendChild(el("span", null, "Пути ответа:"));
    PATH_GROUPS.forEach(function (g) {
      if (!sum[g[0]]) return;
      var c = el("span", "oc path-" + g[0]);
      c.appendChild(el("b", null, share(sum[g[0]] / total)));
      c.appendChild(document.createTextNode(g[1]));
      c.title = sum[g[0]] + " из " + total + " ответов";
      box.appendChild(c);
    });
  }
  var statContours = [];
  function renderStats(s) {
    if (!s) return;
    statContours = s.contours || [];
    // two small numbers in the header of the section «Диалоги»: the client's marks and the clicks on «Купить на Store»
    var fb = $("fb-slot");
    if (fb) {
      fb.textContent = "";
      fb.appendChild(el("span", "fb-n", "помог " + (s.helpful || 0) + " · не помог " + (s.not_helpful || 0)));
      fb.appendChild(el("span", "fb-n", "«Купить на Store»: " + (s.buy_clicks || 0)));
    }
    var n = s.dialogs != null ? s.dialogs : s.n_dialogs;
    $("s-dialogs").textContent = n != null ? n : "-";
    // closed with no manager = ended with an offer, a knowledge base answer or a refusal, no hand-off
    $("s-auto").textContent = s.closed_without_manager_share != null ? share(s.closed_without_manager_share)
      : s.closed_without_manager != null && n ? share(s.closed_without_manager / n) : "-";
    $("s-cache").textContent = s.tokens_in ? share((s.tokens_cached || 0) / s.tokens_in) : "-";
    var oc = s.outcomes || {};
    ["offer", "kb", "clarify", "handoff", "refuse"].forEach(function (k) { $("o-" + k).textContent = oc[k] != null ? oc[k] : "-"; });
    $("o-kbadded").textContent = s.kb_added != null ? s.kb_added : "-";
    $("s-handoff").textContent = (s.handoff_pct != null ? (+s.handoff_pct).toFixed(0) + " %" : s.handoff_share != null ? (100 * s.handoff_share).toFixed(0) + " %" : "-");
    var ms = s.avg_answer_ms != null ? s.avg_answer_ms : s.avg_turn_ms;
    $("s-avg").textContent = ms == null || !n ? "-" : secs(ms);
    // the header tile: the median full answer time against «около 2 минут» of the managers today
    var med = s.answer_ms_p50 != null ? s.answer_ms_p50 : null;
    $("s-time").textContent = med != null ? secs(med) : (ms == null || !n ? "-" : secs(ms));
    $("s-time-t").title = med != null
      ? "Медиана времени полного ответа агента по " + s.answer_ms_n + " " + plural(s.answer_ms_n || 0, "реплике", "репликам", "репликам") + " стенда. У менеджеров сейчас около 2 минут (со слов заказчика)."
      : "Среднее время полного ответа агента на реплику (медианы ещё нет). У менеджеров сейчас около 2 минут (со слов заказчика).";
    var c = s.cost_per_dialog_rub != null ? s.cost_per_dialog_rub : s.avg_cost_rub_per_dialog;
    $("s-cost").textContent = c == null || !n ? "-" : money(c);
    // what the number measures: live dialogs of several replies, so it is not the per-request eval cost of the form
    var tpd = s.turns_per_dialog;
    $("s-cost-l").textContent = "стоимость диалога" +
      (tpd != null ? " (" + String(tpd).replace(".", ",") + " " + (Math.floor(tpd) !== tpd ? "реплики" : plural(tpd, "реплика", "реплики", "реплик")) + ")" : "");
    $("s-cost-turn").textContent = s.cost_rub_per_turn != null ? "на реплику: " + money(s.cost_rub_per_turn) : "";
    $("s-mgr").textContent = s.answered_by_manager != null ? String(s.answered_by_manager) : "-";
    var stb = $("states");
    stb.textContent = "";
    stb.appendChild(el("span", null, "Состояния:"));
    var ms0 = s.mgr_states || {};
    [["waiting", "ждёт менеджера"], ["in_work", "в работе"], ["client_replied", "клиент ответил"], ["answered_by_manager", "отвечено менеджером"],
     ["closed_by_manager", "закрыт менеджером"], ["handoff_unanswered", "передан, без ответа"], ["closed_by_agent", "закрыт агентом"]].forEach(function (x) {
      if (ms0[x[0]] == null) return;
      var c0 = el("span", "oc" + (x[0] === "waiting" || x[0] === "client_replied" ? " handoff" : ""));
      c0.appendChild(el("b", null, String(ms0[x[0]])));
      c0.appendChild(document.createTextNode(x[1]));
      stb.appendChild(c0);
    });
    renderBudget(s.budget);
    // average time to the first streamed words: shown only when the stats endpoint gives it
    var ft = s.avg_first_text_ms != null ? s.avg_first_text_ms : (s.avg_first_ms != null ? s.avg_first_ms : s.first_text_ms_avg);
    $("s-first").hidden = ft == null;
    if (ft != null) $("s-first-v").textContent = secs(ft);
    renderPaths(s.paths);
    // hand-offs by reason code (stats.handoff_codes)
    var box = $("reasons");
    box.textContent = "";
    box.appendChild(el("span", null, "Передачи по причинам:"));
    var hc = s.handoff_codes || {};
    var any = false;
    REASONS.forEach(function (r) {
      var v = hc[r[0]];
      if (!v) return;
      any = true;
      var c = el("span", "oc rs-" + r[0]);
      c.appendChild(el("b", null, String(v)));
      c.appendChild(document.createTextNode(r[1]));
      box.appendChild(c);
    });
    if (!any) box.appendChild(el("span", "oc", "пока нет"));
    var cf = s.confidence || {};
    if (cf.low != null) {
      var lo = el("span", "oc conf-low");
      lo.appendChild(el("b", null, String(cf.low)));
      lo.appendChild(document.createTextNode("ответов с низкой уверенностью"));
      lo.title = "высокая " + (cf.high || 0) + " · средняя " + (cf.medium || 0) + " · низкая " + cf.low;
      box.appendChild(lo);
    }
  }

  // ---------- list ----------
  function isKp(it) { return it.kind === "kp" || it.status === "kp_draft" || (!!it.kp_url && it.status !== "kp_approved"); }
  function isHandoff(it) { return it.kind === "handoff" || it.status === "handoff" || it.handoff === true; }
  // the model contour of a dialog (app/agent/llm_contour.py): cloud | ru
  var CONTOUR_RU = { cloud: "облако (демо)", ru: "Россия" };
  function contourChip(c) {
    if (!c) return null;
    var s = el("span", "badge contour-chip", "контур: " + (CONTOUR_RU[c] || c));
    s.title = c === "ru" ? "Диалог идёт на модели в России (GigaChat), облачная модель не вызывается" : "Диалог идёт на облачной модели стенда";
    return s;
  }
  function badgeFor(it) {
    if (isKp(it)) return el("span", "badge kp", "Черновик КП");
    if (it.kind === "draft" || it.has_draft) return el("span", "badge kp", "Черновик ответа");
    if (isHandoff(it)) {
      var b = el("span", "badge handoff", REASON_RU[it.handoff_code] || "ждёт менеджера");
      if (it.handoff_reason) b.title = it.handoff_reason;
      return b;
    }
    if (it.status === "kp_approved") return el("span", "badge ok", "КП утверждено");
    if (it.status === "manager") return el("span", "badge ok", "Ответил менеджер");
    // the server state (app/api/manager.py dialog_state): «закрыт агентом» only with no hand-off
    if (it.mgr_state) {
      var sb = el("span", "badge st-" + it.mgr_state, it.mgr_state_ru || it.mgr_state);
      if (it.mgr_state === "closed_by_manager" && it.closed_by) sb.title = "закрыл: " + it.closed_by;
      return sb;
    }
    return el("span", "badge", "Закрыт агентом");
  }
  // the dialog waits for a manager answer: a hand-off, a client reply after the manager, or a claimed dialog
  function waitsForManager(it) {
    return !!it && (it.mgr_state === "waiting" || it.mgr_state === "in_work" || it.mgr_state === "client_replied" || (!it.mgr_state && isHandoff(it)));
  }
  function confChip(level, code) {
    if (code && LOW_CODES[code]) level = "low";
    if (!CONF_RU[level]) return null;
    var c = el("span", "conf conf-" + level, "уверенность: " + CONF_RU[level]);
    c.title = "уверенность агента в последнем ответе";
    return c;
  }

  function byReason(arr) {
    return state.reason ? arr.filter(function (x) { return x.handoff_code === state.reason; }) : arr;
  }
  // search: the server answers GET /api/manager/dialogs?q= with the matching dialogs (masked text only)
  function bySearch(arr) {
    if (!state.q || !state.found) return arr;
    return arr.filter(function (x) { return state.found[x.dialog_id]; });
  }
  function tabItems(noFilter) {
    if (!noFilter && (state.tab === "queue" || state.tab === "all")) return bySearch(tabItemsRaw(false));
    return tabItemsRaw(noFilter);
  }
  function tabItemsRaw(noFilter) {
    if (state.tab === "queue") { var q = state.queue.filter(function (x) { return !isKp(x); }); return noFilter ? q : byReason(q); }
    if (state.tab === "kp") {
      var seen = {};
      return (state.kps || []).concat(state.queue, state.dialogs).filter(function (x) {
        if (!isKp(x) || seen[x.dialog_id]) return false;
        seen[x.dialog_id] = true; return true;
      });
    }
    if (state.tab === "all") return noFilter ? state.dialogs : byReason(state.dialogs);
    if (state.tab === "kb") return state.kb;
    return state.unanswered;
  }

  function renderCounts() {
    var save = state.tab;
    ["queue", "kp", "all", "unanswered", "kb"].forEach(function (t) { state.tab = t; $("n-" + t).textContent = tabItems(true).length; });
    state.tab = save;
    // one counter on «Очередь»: waiting dialogs + drafts on review + КП drafts
    var sum = 0;
    ["n-queue", "n-review", "n-kp"].forEach(function (id) { sum += +($(id).textContent || 0) || 0; });
    var nq = $("n-sec-queue");
    nq.textContent = String(sum);
    nq.classList.toggle("hot", sum > 0);
    $("n-sec-dialogs").textContent = $("n-all").textContent;
  }

  // filter by hand-off reason: options with counts of the current tab
  function renderFilter() {
    var sel = $("reason-filter");
    var wrap = $("filter");
    var on = state.tab === "queue" || state.tab === "all";
    wrap.hidden = !on;
    if (!on) return;
    var arr = tabItems(true);
    var counts = {};
    arr.forEach(function (x) { if (x.handoff_code) counts[x.handoff_code] = (counts[x.handoff_code] || 0) + 1; });
    sel.textContent = "";
    var all = el("option", null, "Все причины (" + arr.length + ")");
    all.value = "";
    sel.appendChild(all);
    REASONS.forEach(function (r) {
      if (!counts[r[0]] && state.reason !== r[0]) return;
      var o = el("option", null, r[1] + " (" + (counts[r[0]] || 0) + ")");
      o.value = r[0];
      sel.appendChild(o);
    });
    sel.value = state.reason;
  }

  function renderList() {
    if (state.tab === "replay") { renderCounts(); return; } // the replay view lives in #detail (renderReplay)
    if (state.tab === "system") { renderCounts(); renderSystem(false); return; } // the static section #system
    // tabs «На проверке», «Проблемные диалоги», «Каталог» (web/manager_pilot.js)
    if (window.PodborPilot && window.PodborPilot.owns(state.tab)) { renderCounts(); window.PodborPilot.renderList(state.tab, $("list")); return; }
    renderCounts();
    renderFilter();
    var list = $("list");
    list.textContent = "";
    var arr = tabItems();
    if (!arr.length && state.tab === "queue" && !state.q && !state.reason) {
      // an empty queue looks alive: nobody waits right now, new requests come here; the demo view shows examples
      var lv = el("div", "empty-live");
      lv.setAttribute("role", "status");
      lv.appendChild(el("span", "dot"));
      lv.appendChild(el("b", null, "Сейчас никто не ждёт. Новые обращения появятся здесь"));
      lv.appendChild(el("span", null, "Экран обновляется каждые 5 секунд."));
      if (!DEMO) {
        var dl0 = el("a", "btn ghost sm", "Посмотреть показательные диалоги");
        dl0.href = "manager.html?demo=1";
        lv.appendChild(dl0);
      }
      list.appendChild(lv);
      if (!state.current) {
        $("detail").textContent = "";
        $("detail").appendChild(el("div", "placeholder", "Когда клиент позовёт менеджера, диалог откроется здесь со сводкой и черновиком ответа."));
      }
      return;
    }
    if (!arr.length) {
      list.appendChild(el("div", "empty", state.q && (state.tab === "queue" || state.tab === "all") ? "По запросу «" + state.q + "» ничего не найдено"
        : state.reason && (state.tab === "queue" || state.tab === "all") ? "С этой причиной диалогов нет"
        : state.tab === "unanswered" ? "Вопросов без ответа нет"
        : state.tab === "kb" ? "Пока пусто. Отметьте «Сохранить ответ в базу знаний» при ответе клиенту." : "Пусто"));
      return;
    }
    arr.forEach(function (it) {
      if (state.tab === "kb") {
        var k = el("div", "kbe");
        var kt = el("div", "item-top");
        kt.appendChild(el("span", "badge ok", "ответ менеджера"));
        kt.appendChild(el("span", "item-id", "kbm:" + it.id));
        kt.appendChild(el("span", "item-time", [it.author, dateRu(it.date)].filter(Boolean).join(" · ")));
        if (it.flag) {
          // wave 17: the API flags an entry that contradicts the official knowledge base (the agent does not replay it)
          var fl = el("span", "badge handoff kb-flag", "⚠ " + it.flag);
          fl.title = "Агент не отдаёт этот ответ клиентам, пока он расходится с базой знаний";
          kt.appendChild(fl);
        }
        k.appendChild(kt);
        var ed = state.kbEdit && state.kbEdit.id === it.id ? state.kbEdit : null;
        if (ed) {
          // wave 15: «Изменить» edits the question and the answer in place; the list does not redraw while it is open
          var qi = el("textarea", "kb-edit-q"); qi.rows = 2; qi.value = ed.question; qi.setAttribute("aria-label", "Вопрос");
          var ai = el("textarea", "kb-edit-a"); ai.rows = 4; ai.value = ed.answer; ai.setAttribute("aria-label", "Ответ");
          qi.style.width = ai.style.width = "100%";
          qi.addEventListener("input", function () { ed.question = qi.value; });
          ai.addEventListener("input", function () { ed.answer = ai.value; });
          k.appendChild(el("div", "kb-label", "Вопрос")); k.appendChild(qi);
          k.appendChild(el("div", "kb-label", "Ответ")); k.appendChild(ai);
          if (ed.error) k.appendChild(el("div", "kb-err", ed.error));
        } else {
          k.appendChild(el("div", "q", it.question || ""));
          k.appendChild(el("div", "a", it.answer || ""));
          k.appendChild(el("div", "kb-uses", "Агент использовал: " + (+it.uses || 0) + " " + timesRu(+it.uses || 0)));
        }
        var acts = el("div", "kb-acts");
        acts.style.display = "flex"; acts.style.gap = "6px"; acts.style.flexWrap = "wrap"; acts.style.marginTop = "6px";
        var small = function (b) { b.type = "button"; b.style.padding = "3px 10px"; b.style.fontSize = "12px"; return b; };
        if (ed) {
          var sv = small(el("button", "btn", "Сохранить"));
          sv.addEventListener("click", function () {
            api("PUT", "/api/manager/kb/" + it.id, { question: ed.question, answer: ed.answer }).then(function () {
              state.kbEdit = null; return refresh();
            }).catch(function (e) { ed.error = (e && e.message) || "не сохранено"; renderList(); });
          });
          var cn = small(el("button", "btn ghost", "Отмена"));
          cn.addEventListener("click", function () { state.kbEdit = null; renderList(); });
          acts.appendChild(sv); acts.appendChild(cn);
        } else if (state.kbDel === it.id) {
          acts.appendChild(el("span", "kb-confirm", "Удалить запись? Агент перестанет давать этот ответ."));
          var yes = small(el("button", "btn danger", "Да, удалить"));
          yes.addEventListener("click", function () {
            api("DELETE", "/api/manager/kb/" + it.id).then(function () { state.kbDel = null; return refresh(); })
              .catch(function (e) { state.kbDel = null; alertMsg((e && e.message) || "не удалено"); renderList(); });
          });
          var no = small(el("button", "btn ghost", "Нет"));
          no.addEventListener("click", function () { state.kbDel = null; renderList(); });
          acts.appendChild(yes); acts.appendChild(no);
        } else {
          var eb = small(el("button", "btn ghost", "Изменить"));
          eb.addEventListener("click", function () {
            state.kbDel = null; state.kbEdit = { id: it.id, question: it.question || "", answer: it.answer || "" }; renderList();
          });
          var db = small(el("button", "btn ghost", "Удалить"));
          db.addEventListener("click", function () { state.kbEdit = null; state.kbDel = it.id; renderList(); });
          acts.appendChild(eb); acts.appendChild(db);
          if (it.dialog_id) {
            var ob = small(el("button", "btn ghost", "Открыть диалог"));
            ob.addEventListener("click", function () { select(it.dialog_id); });
            acts.appendChild(ob);
          }
        }
        k.appendChild(acts);
        list.appendChild(k);
        return;
      }
      if (state.tab === "unanswered") {
        var u = el("div", "unans");
        var top = el("div", "item-top");
        top.appendChild(el("span", "item-id", it.dialog_id || ""));
        top.appendChild(el("span", "item-time", when(it.created_at)));
        u.appendChild(top);
        u.appendChild(el("q", null, it.question || it.text || ""));
        if (it.dialog_id) {
          var open = el("button", "btn ghost", "Открыть диалог");
          open.type = "button"; open.style.marginTop = "6px"; open.style.padding = "3px 10px"; open.style.fontSize = "12px";
          open.addEventListener("click", function () { select(it.dialog_id); });
          u.appendChild(open);
        }
        list.appendChild(u);
        return;
      }
      var b = el("button", "item");
      b.type = "button";
      if (state.current && state.current.dialog_id === it.dialog_id) b.setAttribute("aria-current", "true");
      var top2 = el("div", "item-top");
      top2.appendChild(badgeFor(it));
      var idEl = el("span", "item-id", "#" + String(it.dialog_id || "").slice(0, 6));
      idEl.title = it.dialog_id;
      top2.appendChild(idEl);
      if (it.contour === "ru") top2.appendChild(contourChip(it.contour));  // the default contour stays quiet
      var wc = waitChip(it);
      if (wc) {
        // waiting since the hand-off: amber after the target (2 min), red after 10 min
        top2.appendChild(el("span", "item-time")).appendChild(wc);
        var wm = waitMin(it);
        var free = !it.claimed_by || it.claim_expired;
        if (free && wm >= WAIT_LATE_MIN) b.classList.add("late");
        else if (free && wm >= WAIT_TARGET_MIN) b.classList.add("warn");
      } else top2.appendChild(el("span", "item-time", when(it.updated_at || it.created_at)));
      var ccl = claimChip(it);
      if (ccl) top2.appendChild(ccl);
      b.appendChild(top2);
      // what the client asked (last client message, masked by the server); the reason line under it
      if (it.question) b.appendChild(el("div", "item-q", "«" + it.question + "»"));
      b.appendChild(el("div", "item-sum", it.summary || it.last_message || ""));
      var cc = confChip(it.confidence, it.handoff_code);
      if (cc) { var bot = el("div", "item-bot"); bot.appendChild(cc); b.appendChild(bot); }
      if (it.kp_id || it.kp_url) state.kpFor[it.dialog_id] = { id: it.kp_id, url: it.kp_url };
      b.addEventListener("click", function () { select(it.dialog_id); });
      list.appendChild(b);
    });
  }

  // ---------- detail ----------
  var STEP_RU = {
    catalog_search: "поиск в каталоге", lookup_list: "проверка позиций", line_variants: "варианты линейки",
    pick_offer: "выбор позиции и сумма", find_analogs: "аналоги", kb_search: "база знаний", kp_draft: "черновик КП", handoff: "передача менеджеру",
    price_offer: "цена позиции", need_variants: "варианты под задачу", need_categories: "разделы каталога под задачу",
    product_page: "страница товара на Store", guard: "проверка запроса", checker: "проверка ответа по каталогу",
    operator: "клиент позвал оператора", fast_exact: "точное совпадение по артикулу", fast_kb: "ответ из базы знаний",
    fast_kbm: "ответ менеджера из базы знаний", fast_aftersale: "инструкция после покупки",
    fast_aftersale_handoff: "инструкция не помогла: менеджеру",
    fast_no_price: "нет цены: передача менеджеру", fast_not_in_catalog: "нет в каталоге", fast_terms: "особые условия",
    fast_tender: "тендер: передача менеджеру", fast_operator: "клиент позвал оператора", fast_refuse: "вне темы магазина",
    json_placeholder: "ответ модели не по формату", degraded: "модель недоступна: ответ по коду", noop: "без действия", none: "без действия", aborted: "прервано"
  };
  function stepRu(t) { return STEP_RU[t] || "шаг агента"; }
  var SLOT_RU = {
    need: "Задача", product: "Продукт", quantity: "Количество", term: "Срок", term_months: "Срок, мес.", license_kind: "Тип лицензии",
    org_type: "Тип организации", platform: "Платформа", budget: "Бюджет", legal_form: "Форма", mail: "Почта", russian_only: "Только российское",
    chosen_offers: "Выбрано", page_url: "Страница", coupon: "Купон 5 %", lang: "Язык",
    edition: "Редакция", need_hint: "Задача со слов клиента"
  };
  // slot values the summary can show (app/agent/checker.py, loop.py KIND_LABELS and ORG_LABELS, app/catalog/units.py);
  // a value that is not here shows as it is
  var VAL_RU = { new: "новая", renewal: "продление", upgrade: "переход", crossgrade: "кросс-грейд", support: "техподдержка",
                 subscription: "подписка", perpetual: "бессрочная", other: "другое",
                 commercial: "коммерческая", academic: "образовательная", government: "государственная", education: "образование",
                 nonprofit: "некоммерческая", home: "для дома",
                 workstation: "рабочее место", node: "узел", user: "пользователь", mailbox: "почтовый ящик", server: "сервер",
                 core: "ядро", device: "устройство", admin: "администратор", session: "сессия", organization: "организация",
                 piece: "штука", unknown: "не указано",
                 windows: "Windows", linux: "Linux", macos: "macOS", android: "Android", ios: "iOS",
                 true: "да", false: "нет" };
  function valRu(v) { var k = String(v); return Object.prototype.hasOwnProperty.call(VAL_RU, k) ? VAL_RU[k] : k; }

  function renderDetail(d) {
    var box = $("detail");
    box.textContent = "";
    $("layout").classList.add("has-detail"); document.body.classList.add("has-detail");
    var back = el("button", "btn ghost back", "К списку");
    back.type = "button";
    back.addEventListener("click", function () { state.current = null; state.currentJson = ""; $("layout").classList.remove("has-detail"); document.body.classList.remove("has-detail"); renderList(); window.scrollTo(0, 0); });
    box.appendChild(back);

    var h = el("h2");
    h.appendChild(document.createTextNode("Диалог #" + String(d.dialog_id || "").slice(0, 6)));
    h.title = d.dialog_id;
    h.appendChild(badgeFor(d));
    box.appendChild(h);
    var meta = el("div", "meta");
    meta.appendChild(document.createTextNode([when(d.created_at), d.page_url ? "страница: " + d.page_url : ""].filter(Boolean).join(" · ")));
    var dc = confChip(d.confidence, d.handoff_code);
    if (dc) { meta.appendChild(document.createTextNode(" ")); meta.appendChild(dc); }
    var cc = contourChip(d.contour);
    if (cc) { meta.appendChild(document.createTextNode(" ")); meta.appendChild(cc); }
    box.appendChild(meta);
    if (waitsForManager(d) || d.mgr_state === "answered_by_manager" || d.mgr_state === "handoff_unanswered") box.appendChild(claimBar(d));
    var kpTop = kpTopLine(d, d.kp || (d.kp_url ? { url: d.kp_url } : null) || state.kpFor[d.dialog_id]);
    if (kpTop) box.appendChild(kpTop);

    if (d.handoff_summary) box.appendChild(handoffBlock(d.handoff_summary));

    var kp = d.kp || (d.kp_url ? { url: d.kp_url } : null) || state.kpFor[d.dialog_id];
    if (kp && kp.url) {
      var k = el("div", "kp");
      k.appendChild(el("div", "kp-ico", "PDF"));
      var kt = el("div", "kp-text");
      kt.appendChild(el("b", null, "Черновик КП" + (kp.total ? ": " + money(kp.total) : "")));
      kt.appendChild(el("span", null, kp.status === "approved" ? "Утверждено менеджером" : "Проверьте позиции и суммы, затем утвердите"));
      k.appendChild(kt);
      var a = el("a", "btn ghost", "Открыть PDF");
      a.href = kp.url; a.target = "_blank"; a.rel = "noopener";
      k.appendChild(a);
      var ap = el("button", "btn", kp.status === "approved" ? "Утверждено" : "Утвердить");
      ap.type = "button";
      ap.disabled = kp.status === "approved";
      ap.addEventListener("click", function () {
        ap.disabled = true;
        api("POST", "/api/manager/kp/" + encodeURIComponent(kp.id || d.dialog_id) + "/approve").then(function () {
          ap.textContent = "Утверждено";
          refresh();
        }, function (e) { ap.disabled = false; alertMsg("Не удалось утвердить КП: " + e.message); });
      });
      k.appendChild(ap);
      k.appendChild(reqBlock(d));
      box.appendChild(k);
    }

    if (d.draft && d.draft.text && !d.draft.review) { // a review-mode draft: the panel of web/manager_pilot.js
      // AGENT_MODE=assist: the agent answer waits here; the manager sends it.
      var dr = el("div", "kp");
      var dt = el("div", "kp-text");
      dt.appendChild(el("b", null, "Черновик ответа агента"));
      dt.appendChild(richText(d.draft.text));
      dr.appendChild(dt);
      var sd = el("button", "btn", "Отправить клиенту");
      sd.type = "button";
      sd.addEventListener("click", function () {
        sd.disabled = true;
        api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/reply", { send_draft: true }).then(function () {
          state.currentJson = ""; refresh();
        }, function (e) { sd.disabled = false; alertMsg("Черновик не отправлен: " + e.message); });
      });
      dr.appendChild(sd);
      box.appendChild(dr);
    }

    var g = el("div", "grid2");
    var sb = el("div", "box");
    sb.appendChild(el("h3", null, d.handoff_summary ? "Параметры диалога" : "Сводка агента"));
    if (!d.handoff_summary) sb.appendChild(el("p", "summary", d.summary || "Сводки пока нет"));
    var slots = d.slots || {};
    var HIDE = { questions_asked: 1, proposed: 1, need_categories: 1, outcome: 1, lang: 1, page_checked: 1, need_id: 1, line_id: 1 };
    var keys = Object.keys(slots).filter(function (k2) {
      var v = slots[k2];
      if (!SLOT_RU[k2]) return false; // an internal key (page_info, line_id …) is not for the manager
      if (HIDE[k2] || v == null || v === "") return false;
      return Array.isArray(v) ? v.length > 0 : typeof v !== "object";
    });
    if (keys.length) {
      var dl = el("dl", "slots");
      dl.style.marginTop = "10px";
      keys.forEach(function (k2) {
        var v = slots[k2];
        dl.appendChild(el("dt", null, SLOT_RU[k2] || k2));
        dl.appendChild(el("dd", null, Array.isArray(v) ? v.join(", ") : (typeof v === "object" ? JSON.stringify(v) : valRu(v))));
      });
      sb.appendChild(dl);
    }
    g.appendChild(sb);

    var ob = el("div", "box");
    ob.appendChild(el("h3", null, "Предложенные позиции"));
    var offers = d.offers || d.chosen_offers || collectCards(d.messages || []);
    if (!offers.length) ob.appendChild(el("div", "status", "Позиций нет"));
    var ol = el("div", "offers");
    offers.forEach(function (o) {
      var r = el("div", "offer");
      r.appendChild(el("div", "nm", o.name || o.display_name || o.offer_id));
      var price = o.total != null ? o.total : (o.unit_price != null ? o.unit_price : o.price);
      r.appendChild(el("div", "pr", price == null || +price === 0 ? "цена по запросу" : money(price)));
      r.appendChild(el("div", "ar", (o.article || ("ID Store " + o.offer_id)) + (o.available === false ? " · под заказ" : "")));
      var unitP = o.unit_price != null ? o.unit_price : o.price;
      r.appendChild(el("div", "pu", o.quantity > 1 && unitP != null && +unitP ? money(unitP) + " × " + o.quantity : (o.covers ? "покрывает " + o.covers : "")));
      ol.appendChild(r);
    });
    ob.appendChild(ol);
    g.appendChild(ob);
    box.appendChild(g);

    var mb = el("div", "box");
    mb.appendChild(el("h3", null, "Переписка"));
    var msgs = el("div", "msgs");
    // steps carry the dialog turn number = the count of client messages so far; the first agent message after a
    // client message gets that turn's steps (an operator confirmation by the button has none)
    var byTurn = {};
    (d.steps || []).forEach(function (s) {
      if (s.tool === "start") return;
      var t = s.turn != null ? s.turn : 0;
      (byTurn[t] = byTurn[t] || []).push(s);
    });
    var turn = 0, taken = {};
    (d.messages || []).forEach(function (m) {
      var role = m.role === "client" ? "user" : m.role;
      if (role === "user") turn++;
      var w = el("div", "msg " + (role === "user" ? "user" : role === "manager" ? "manager" : "agent"));
      w.appendChild(el("div", "who", role === "user" ? "Клиент" : role === "manager" ? "Менеджер" : "Агент"));
      w.appendChild(richText(m.text || m.content || ""));
      if (role !== "user" && role !== "manager") {
        var extra = [];
        if (m.cards && m.cards.length) extra.push("карточек: " + m.cards.length);
        if (m.sources && m.sources.length) extra.push("источник: " + m.sources.map(function (s) { return s.title || s; }).join(", "));
        if (m.kp_url) extra.push("приложен черновик КП");
        if (m.handoff) extra.push("передан менеджеру");
        if (m.reviewed) extra.push(m.reviewed.outcome === "auto" ? "отправлено без проверки по таймауту" : "проверено менеджером" + (m.reviewed.outcome === "edited" ? " (с правкой)" : "") + (m.reviewed.by ? ": " + m.reviewed.by : ""));
        if (extra.length) w.appendChild(el("div", "extra", extra.join(" · ")));
        var st = m.steps || (!taken[turn] ? byTurn[turn] : null) || [];
        taken[turn] = true;
        if (st.length || m.path) w.appendChild(stepsBlock(st, m));
      }
      msgs.appendChild(w);
    });
    mb.appendChild(msgs);

    var form = el("form", "reply");
    var keep = state.draft && state.draft.id === d.dialog_id ? state.draft : null;
    var row = el("div", "reply-row");
    var ta = el("textarea");
    ta.id = "reply-text";
    ta.placeholder = "Ответ появится у клиента в чате с подписью «Менеджер»";
    ta.setAttribute("aria-label", "Ответ клиенту");
    ta.value = keep ? keep.text : "";
    var send = el("button", "btn", "Отправить");
    send.type = "submit";
    row.appendChild(ta); row.appendChild(send);

    // learning loop: the answer can become a knowledge base entry (source kbm:<id>)
    var kbBox = el("div", "kbsave");
    var chkL = el("label", "chk");
    var chk = el("input"); chk.type = "checkbox"; chk.id = "kb-save";
    chk.checked = !!(keep && keep.save);
    chkL.appendChild(chk);
    chkL.appendChild(document.createTextNode("Сохранить ответ в базу знаний"));
    kbBox.appendChild(chkL);
    var fields = el("div", "fields");
    fields.hidden = !chk.checked;
    var qL = el("label", null, "Вопрос для базы знаний"); qL.setAttribute("for", "kb-q");
    var q = el("input"); q.type = "text"; q.id = "kb-q";
    // prefill: the open question of the summary (server field kb_question), else the last real client question
    q.value = keep && keep.question != null ? keep.question : (d.kb_question || lastClientQuestion(d.messages || []));
    var aL = el("label", null, "Автор"); aL.setAttribute("for", "kb-author");
    var au = el("input"); au.type = "text"; au.id = "kb-author"; au.placeholder = "Имя менеджера";
    au.value = myName();
    var hint = el("p", "hint", "Агент найдёт ответ под этим вопросом. Напишите его так, как спрашивают клиенты, не короче " + KB_Q_MIN + " знаков.");
    fields.appendChild(qL); fields.appendChild(q); fields.appendChild(aL); fields.appendChild(au); fields.appendChild(hint);
    kbBox.appendChild(fields);
    function remember() { state.draft = { id: d.dialog_id, text: ta.value, save: chk.checked, question: q.value }; }
    ta.addEventListener("input", remember);
    q.addEventListener("input", remember);
    chk.addEventListener("change", function () { fields.hidden = !chk.checked; remember(); if (chk.checked) q.focus(); });
    au.addEventListener("change", function () { if (au.value.trim()) setName(au.value.trim()); });
    form.appendChild(row);
    form.appendChild(kbBox);
    var done = el("div", "note-ok");
    done.setAttribute("aria-live", "polite");
    if (state.kbNote && state.kbNote.id === d.dialog_id) done.textContent = state.kbNote.text;
    form.appendChild(done);
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var t = ta.value.trim();
      if (!t) return;
      var body = { text: t };
      if (chk.checked) {
        var qv = q.value.replace(/\s+/g, " ").trim();
        if (qv.length < KB_Q_MIN || CONSENT_RE.test(qv)) {
          q.focus();
          hint.className = "hint bad";
          hint.textContent = "Нужен сам вопрос клиента, не короче " + KB_Q_MIN + " знаков (не «да» и не «подготовьте КП»).";
          return;
        }
        body.save_to_kb = true;
        body.question = qv;
        body.author = au.value.trim() || myName() || "менеджер";
        if (au.value.trim()) setName(au.value.trim());
      }
      send.disabled = true;
      api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/reply", body).then(function (res) {
        state.draft = null;
        state.currentJson = "";
        state.kbNote = res && res.kb_id != null
          ? { id: d.dialog_id, text: "Ответ отправлен и сохранён в базу знаний (kbm:" + res.kb_id + ")." }
          : { id: d.dialog_id, text: "Ответ отправлен клиенту." };
        return loadDialog(d.dialog_id);
      }).then(function () { refresh(); }, function (er) {
        send.disabled = false;
        alertMsg("Ответ не отправлен: " + er.message);
      });
    });
    box.appendChild(mb);
    // a clear answer area: the manager writes here, the client sees it in the widget with the label «Менеджер»
    var rb = el("section", "box reply-box");
    rb.setAttribute("aria-label", "Ответить клиенту");
    rb.appendChild(el("h3", null, "Ответить клиенту"));
    rb.appendChild(form);
    var hsNode = box.querySelector(".hs");
    if (hsNode && isHandoff(d)) box.insertBefore(rb, hsNode.nextSibling);
    else box.appendChild(rb);
    if (state.expandLast) {
      // scene 9: the steps of the last agent turn are open
      state.expandLast = false;
      var all = box.querySelectorAll("details.steps");
      for (var i = all.length - 1; i >= 0; i--) { if (all[i].querySelector("li")) { all[i].open = true; break; } }
    }
    // review panel of a waiting draft, the copilot draft reply, the demo lock (web/manager_pilot.js)
    if (window.PodborPilot) window.PodborPilot.afterDetail(d, box);
  }

  // «Взять в работу» / «Вернуть в очередь»: 6-8 managers share one queue; the name comes from the header field
  // «Вернуть агенту»: the agent answers the next client message again (POST .../return); the status follows
  function canReturn(d) {
    if (d.status === "closed" || d.mgr_state === "closed_by_manager" || d.mgr_state === "closed_by_agent") return false;
    return !!((d.slots || {}).mgr_hold) || (d.claimed_by && !d.claim_expired) ||
      d.mgr_state === "answered_by_manager" || d.mgr_state === "client_replied";
  }
  function returnBtn(d) {
    var b = el("button", "btn ghost sm return-agent", "Вернуть агенту");
    b.type = "button";
    b.title = "Агент снова отвечает клиенту на его следующее сообщение. Менеджер больше не держит диалог.";
    b.addEventListener("click", function () {
      if (!myName()) { alertMsg("Введите своё имя в поле «Имя» вверху."); $("mgr-name").focus(); return; }
      b.disabled = true;
      api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/return", { name: myName() }).then(function () {
        alertMsg(""); state.currentJson = ""; $("status").textContent = "диалог возвращён агенту"; return refresh();
      }, function (e) {
        b.disabled = false;
        alertMsg(e.status === 409 ? e.message : "Не удалось вернуть диалог агенту: " + e.message);
      });
    });
    return b;
  }
  function claimBar(d) {
    var bar = claimBar0(d);
    if (canReturn(d) && !DEMO) bar.appendChild(returnBtn(d));
    return bar;
  }
  function claimBar0(d) {
    var bar = el("div", "claim-bar");
    var w = waitChip(d);
    var me = myName();
    if (d.claimed_by && !d.claim_expired) {
      var mine = d.claimed_by === me;
      var t = el("span");
      t.appendChild(document.createTextNode("В работе у "));
      t.appendChild(el("b", null, mine ? "вас" : d.claimed_by));
      bar.appendChild(t);
      if (w) bar.appendChild(w);
      if (mine) bar.appendChild(claimBtn(d, "release", "Вернуть в очередь", "btn ghost sm"));
      if (mine) bar.appendChild(closeCtl(d));
      return bar;
    }
    if (d.claimed_by && d.claim_expired) {
      var ex = el("span");
      ex.appendChild(document.createTextNode("Бронь "));
      ex.appendChild(el("b", null, d.claimed_by));
      ex.appendChild(document.createTextNode(" истекла: 30 минут без ответа"));
      bar.appendChild(ex);
    } else {
      bar.appendChild(el("span", null, d.mgr_state === "client_replied" ? "Клиент ответил после менеджера"
        : d.mgr_state === "answered_by_manager" ? "Менеджер ответил, ждём клиента" : "Диалог ждёт менеджера"));
    }
    if (w) bar.appendChild(w);
    bar.appendChild(claimBtn(d, "claim", "Взять в работу", "btn sm"));
    bar.appendChild(closeCtl(d));
    return bar;
  }
  // «Закрыть диалог» with an optional outcome (POST .../close): state «закрыт менеджером»
  function closeCtl(d) {
    var w = el("span", "close-ctl");
    var sel = el("select");
    sel.setAttribute("aria-label", "Итог диалога");
    [["", "итог не указан"], ["sale", "продажа"], ["refusal", "отказ"], ["forwarded", "передано дальше"]].forEach(function (o) {
      var op = el("option", null, o[1]); op.value = o[0]; sel.appendChild(op);
    });
    var b = el("button", "btn ghost sm", "Закрыть диалог");
    b.type = "button";
    b.addEventListener("click", function () {
      if (!myName()) { alertMsg("Введите своё имя в поле «Имя» вверху: в журнале будет видно, кто закрыл диалог."); $("mgr-name").focus(); return; }
      b.disabled = true;
      api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/close", { name: myName(), outcome: sel.value || null }).then(function () {
        alertMsg(""); state.currentJson = ""; $("status").textContent = "диалог закрыт"; return refresh();
      }, function (e) { b.disabled = false; alertMsg("Не удалось закрыть диалог: " + e.message); });
    });
    w.appendChild(sel); w.appendChild(b);
    return w;
  }
  function claimBtn(d, action, label, cls) {
    var b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", function () {
      if (!myName()) { alertMsg("Введите своё имя в поле «Имя» вверху: коллеги увидят, кто взял диалог."); $("mgr-name").focus(); return; }
      b.disabled = true;
      api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/" + action, { name: myName() }).then(function () {
        alertMsg("");
        state.currentJson = "";
        return refresh();
      }, function (e) {
        b.disabled = false;
        if (e.status === 409) { alertMsg(e.message); state.currentJson = ""; refresh(); }
        else alertMsg((action === "claim" ? "Не удалось взять диалог: " : "Не удалось вернуть диалог: ") + e.message);
      });
    });
    return b;
  }
  // the КП draft and the requisites at the top of the card (the full КП block with «Утвердить» stays below)
  function kpTopLine(d, kp) {
    if (!kp || !kp.url) return null;
    var line = el("div", "kp-top");
    line.appendChild(el("span", "kp-ico", "PDF"));
    var a = el("a", null, "Черновик КП" + (kp.status === "approved" ? " (утверждено)" : ""));
    a.href = kp.url; a.target = "_blank"; a.rel = "noopener";
    line.appendChild(a);
    var kc = d.kp_customer;
    line.appendChild(el("span", kc ? null : "none", kc ? (kc.line || ("Заказчик: " + kc.company + ", ИНН " + kc.inn + (kc.kpp ? ", КПП " + kc.kpp : "")))
      : "Реквизиты заказчика не указаны"));
    return line;
  }

  // who made a stored step: args._by = "code" (prefetch, fast path); checker and guard are code too; the rest
  // are tool calls the model chose
  function stepBy(s) {
    if (s.by) return s.by;
    if (s.args && typeof s.args === "object" && s.args._by) return s.args._by === "code" ? "code" : "model";
    return /^(start|checker|guard|operator|aborted)$/.test(s.tool || "") || /^fast_/.test(s.tool || "") ? "code" : "model";
  }
  // One turn: path (fast path / one call / multi-step), model calls, tokens, cost in rubles, then the steps.
  // The stored steps carry the tokens of the model calls that chose a tool; the final answer call is counted
  // from meta.usage when the server stores it there.
  function stepsBlock(st, m) {
    var det = el("details", "steps");
    var u = m.usage || null;
    var calls = 0, tin = 0, tout = 0, cost = 0;
    st.forEach(function (s) {
      if (+s.tokens_in > 0) { calls++; tin += +s.tokens_in; tout += +s.tokens_out || 0; cost += +s.cost_rub || 0; }
    });
    var fast = /^fast_|^no_model$/.test(m.path || "");
    if (u) { calls = u.calls != null ? +u.calls : calls; tin = u.tokens_in != null ? +u.tokens_in : tin; tout = u.tokens_out != null ? +u.tokens_out : tout; cost = u.cost_rub != null ? +u.cost_rub : cost; }
    else if (!fast && m.path) calls += 1; // the final call of the answer has no step row
    var sum = el("summary");
    sum.appendChild(document.createTextNode("Шаги агента (" + st.length + ")"));
    var facts = el("span", "turn-facts");
    if (m.path) facts.appendChild(el("span", "path-chip path-" + (fast ? "fast" : m.path), pathLabel(m.path)));
    var parts = [];
    parts.push(calls ? "модель: " + calls + " " + plural(calls, "вызов", "вызова", "вызовов") : "без вызова модели");
    if (tin) parts.push((u ? "" : "≥ ") + fmtInt(tin + tout) + " токенов");
    if (cost) parts.push((u ? "" : "≥ ") + money(cost));
    facts.appendChild(document.createTextNode(parts.join(" · ")));
    if (!u && tin) facts.title = "токены и стоимость по шагам с вызовом модели; финальный вызов ответа сервер в шагах не хранит";
    sum.appendChild(facts);
    det.appendChild(sum);
    var o2 = el("ol");
    st.forEach(function (s) {
      var li = el("li");
      var by = stepBy(s);
      li.appendChild(el("span", "by by-" + by, by === "code" ? "код" : "модель"));
      li.appendChild(el("b", null, stepRu(s.tool) + " "));
      var a = s.args;
      if (a && typeof a === "object" && a._by) { a = Object.assign({}, a); delete a._by; }
      var args;
      try { args = typeof a === "string" ? a : JSON.stringify(a || {}); } catch (e) { args = ""; }
      li.appendChild(el("code", null, s.tool + " " + (args.length > 140 ? args.slice(0, 139) + "…" : args)));
      if (s.result_summary) li.appendChild(document.createTextNode(" → " + s.result_summary));
      var tail = [];
      if (s.ms != null) tail.push(s.ms + " мс");
      if (+s.tokens_in > 0) tail.push(fmtInt(+s.tokens_in + (+s.tokens_out || 0)) + " ток., " + money(+s.cost_rub || 0));
      if (tail.length) li.appendChild(el("span", "status", " (" + tail.join(", ") + ")"));
      o2.appendChild(li);
    });
    det.appendChild(o2);
    return det;
  }
  function plural(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
    return many;
  }
  function fmtInt(n) { try { return new Intl.NumberFormat("ru-RU").format(n); } catch (e) { return String(n); } }

  // the last real client question: not a consent or a choice («да, подготовьте КП», «первый вариант»)
  function lastClientQuestion(msgs) {
    var first = "";
    for (var i = msgs.length - 1; i >= 0; i--) {
      var m = msgs[i];
      if (m.role !== "user" && m.role !== "client") continue;
      var t = String(m.masked || m.text || m.content || "").trim();
      first = t;
      if (t.length >= KB_Q_MIN && !CONSENT_RE.test(t)) return t;
    }
    return first;
  }

  // The server writes the hand-off summary as «Ключ: значение» lines (app/agent/tools.py handoff_summary).
  var HS_KEYS = { "Причина": "Причина", "Клиенту нужно сейчас": "Нужно сейчас", "Потребность": "Потребность", "Параметры": "Параметры", "Предложено": "Предложено",
                  "Кандидаты": "Кандидаты", "Открытый вопрос клиента": "Открытый вопрос", "Сводка агента": "Сводка агента",
                  "Рассмотрено, клиенту не показано": "Не показано клиенту", "Клиент отказался от": "Отказался от",
                  "Черновик КП для менеджера": "Черновик КП" };
  var HS_ORDER = ["Открытый вопрос клиента", "Клиенту нужно сейчас", "Потребность", "Предложено", "Рассмотрено, клиенту не показано", "Клиент отказался от", "Черновик КП для менеджера", "Кандидаты", "Параметры", "Причина", "Сводка агента"];
  function parseHandoff(text) {
    var out = {}, last = null;
    String(text || "").split("\n").forEach(function (line) {
      var m = /^([^:]{3,40}):\s*(.*)$/.exec(line);
      if (m && HS_KEYS[m[1]]) { last = m[1]; out[last] = m[2]; }
      else if (last && line.trim()) out[last] += "\n" + line;
    });
    return out;
  }
  // The server summary in plain sentences (wave 6): one short paragraph per line, a blank line = a section gap.
  // Text nodes only.
  function summaryParas(text) {
    var d = el("div", "paras");
    var gap = false;
    String(text || "").replace(/\r\n/g, "\n").split("\n").forEach(function (line) {
      var s = line.trim();
      if (!s) { gap = true; return; }
      var p = el("p", gap ? "gap" : null);
      var m = /^([А-ЯЁA-Z][^:]{2,40}):\s+(.+)$/.exec(s);
      if (m && !/[.!?]/.test(m[1])) { p.appendChild(el("b", null, m[1] + ": ")); p.appendChild(document.createTextNode(m[2])); }
      else p.textContent = s;
      d.appendChild(p);
      gap = false;
    });
    return d;
  }
  function handoffBlock(text) {
    var parts = parseHandoff(text);
    var b = el("section", "hs");
    b.setAttribute("aria-label", "Сводка для менеджера");
    b.appendChild(el("h3", null, "Сводка для менеджера"));
    var keys = HS_ORDER.filter(function (k) { return parts[k] && parts[k] !== "нет"; });
    if (!keys.length) { b.appendChild(summaryParas(text)); return b; }
    var dl = el("dl");
    keys.forEach(function (k) {
      dl.appendChild(el("dt", null, HS_KEYS[k]));
      var dd = el("dd", k === "Открытый вопрос клиента" ? "ask" : null);
      if (k === "Предложено") {
        var ul = el("ul");
        parts[k].split(/;\s+/).forEach(function (pos) {
          var li = el("li");
          // «Название (id 4986): 50 × 2715.30 = 135765 руб., покрывает 50»
          var m = /^(.*?)\s*\(id ([^)]+)\):\s*(\S+)\s*×\s*([\d.]+)\s*=\s*([\d.]+)\s*руб\.?(.*)$/.exec(pos);
          if (m) {
            li.appendChild(document.createTextNode(m[1] + " · "));
            li.appendChild(el("span", "sum", m[3] + " × " + money(m[4]) + " = " + money(m[5])));
            var tail = m[6].replace(/^,\s*/, "");
            if (tail) li.appendChild(document.createTextNode(" · " + tail));
          } else li.textContent = pos;
          ul.appendChild(li);
        });
        dd.appendChild(ul);
      } else if (k === "Параметры") {
        dd.textContent = parts[k].split(/,\s*/).map(function (kv) {
          var m = /^([a-z_]+)=(.*)$/.exec(kv);
          return m ? (SLOT_RU[m[1]] || m[1]) + ": " + valRu(m[2]) : kv;
        }).join(", ");
      } else if (k === "Черновик КП для менеджера") {
        // the link itself is at the top of the card; a signed URL as text helps nobody
        dd.textContent = parts[k].replace(/\S*\/kp\/\S+/, "PDF по ссылке вверху карточки");
      } else dd.textContent = parts[k];
      dl.appendChild(dd);
    });
    b.appendChild(dl);
    return b;
  }

  // **bold** only, built from text nodes (no HTML parsing of model text).
  function richText(t) {
    var d = el("div", "txt");
    String(t).split(/(\*\*[^*]+\*\*)/g).forEach(function (p) {
      if (!p) return;
      if (/^\*\*[^*]+\*\*$/.test(p)) d.appendChild(el("strong", null, p.slice(2, -2)));
      else d.appendChild(document.createTextNode(p));
    });
    return d;
  }

  // «Заказчик» of the КП: what the client entered, or the manager adds and fixes it (POST .../kp/customer)
  function reqBlock(d) {
    var wrap = el("div", "kp-req");
    var kc = d.kp_customer;
    var editing = state.reqEdit === d.dialog_id;
    if (!editing) {
      wrap.appendChild(el("span", "kp-req-line" + (kc ? "" : " none"), kc ? (kc.line || ("Заказчик: " + kc.company + ", ИНН " + kc.inn + (kc.kpp ? ", КПП " + kc.kpp : ""))) : "Реквизиты заказчика не указаны"));
      if (kc && kc.author) wrap.appendChild(el("span", "kp-req-by", "внёс: " + kc.author));
      var eb = el("button", "btn ghost sm", kc ? "Изменить" : "Добавить реквизиты");
      eb.type = "button";
      eb.addEventListener("click", function () { state.reqEdit = d.dialog_id; state.reqDraft = null; renderDetail(d); });
      wrap.appendChild(eb);
      return wrap;
    }
    var src = state.reqDraft || (kc ? { company: kc.company, inn: kc.inn, kpp: kc.kpp || "" } : {});
    var f = el("form", "req-form");
    f.noValidate = true;
    var inputs = {};
    [["company", "Компания", "ООО «Ромашка»"], ["inn", "ИНН", "10 или 12 цифр"], ["kpp", "КПП", "9 знаков"]].forEach(function (x) {
      var l = el("label", "req-f req-" + x[0]);
      l.appendChild(el("span", null, x[1]));
      var i = el("input"); i.type = "text"; i.name = x[0]; i.placeholder = x[2]; i.value = src[x[0]] || "";
      l.appendChild(i);
      var er = el("em", "req-err");
      l.appendChild(er);
      inputs[x[0]] = { input: i, err: er, wrap: l };
      i.addEventListener("input", function () {
        state.reqDraft = { company: inputs.company.input.value, inn: inputs.inn.input.value, kpp: inputs.kpp.input.value };
        er.textContent = "";
        if (x[0] === "inn") inputs.kpp.wrap.hidden = inputs.inn.input.value.replace(/[\s\u00a0-]/g, "").length === 12;
      });
      f.appendChild(l);
    });
    inputs.kpp.wrap.hidden = String(src.inn || "").replace(/[\s\u00a0-]/g, "").length === 12;
    var save = el("button", "btn sm", "Сохранить в КП");
    save.type = "submit";
    var cancel = el("button", "btn ghost sm", "Отмена");
    cancel.type = "button";
    cancel.addEventListener("click", function () { state.reqEdit = null; state.reqDraft = null; renderDetail(d); });
    var act = el("div", "req-act");
    act.appendChild(save); act.appendChild(cancel);
    f.appendChild(act);
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var chk = reqCheck(inputs.company.input.value, inputs.inn.input.value, inputs.kpp.input.value);
      Object.keys(inputs).forEach(function (k2) { inputs[k2].err.textContent = chk.errors[k2] || ""; });
      if (!chk.ok) return;
      save.disabled = true;
      api("POST", "/api/manager/dialogs/" + encodeURIComponent(d.dialog_id) + "/kp/customer", chk.req).then(function () {
        state.reqEdit = null; state.reqDraft = null; state.currentJson = "";
        return loadDialog(d.dialog_id);
      }, function (er2) {
        save.disabled = false;
        if (er2 && er2.fields) Object.keys(er2.fields).forEach(function (k2) { if (inputs[k2]) inputs[k2].err.textContent = er2.fields[k2]; });
        else alertMsg("Реквизиты не сохранены: " + (er2 && er2.message));
      });
    });
    wrap.appendChild(f);
    return wrap;
  }

  function collectCards(msgs) {
    var out = [], seen = {};
    msgs.forEach(function (m) {
      (m.cards || []).forEach(function (c) {
        if (c && typeof c === "object" && !seen[c.offer_id]) { seen[c.offer_id] = 1; out.push(c); }
      });
    });
    return out;
  }

  function loadDialog(id) {
    return api("GET", "/api/manager/dialogs/" + encodeURIComponent(id)).then(function (raw) {
      if (!raw) { alertMsg("Диалог " + id + " не найден"); return; }
      var d = raw;
      if (raw.dialog) {
        // Real API: {dialog, messages[{ts, role, content, meta{rendered,...}}], steps}
        d = normRow(raw.dialog);
        d.slots = raw.dialog.slots || {};
        d.draft = raw.dialog.draft || null;
        d.handoff_summary = raw.dialog.handoff_summary || null;
        d.steps = raw.steps || [];
        d.messages = (raw.messages || []).map(function (m) {
          var meta = m.meta || {};
          var rd = meta.rendered || {};
          return Object.assign({}, rd, { role: m.role, text: m.content, masked: m.masked, created_at: iso(m.ts),
            kp_url: rd.kp_url || meta.kp_url, handoff: rd.handoff != null ? rd.handoff : meta.handoff,
            approved_by_manager: meta.approved_by_manager, path: meta.path || null, usage: meta.usage || null });
        });
        d.kp_customer = raw.kp_customer || null;
        d.kb_question = raw.kb_question || "";
        var kpMsg = d.messages.filter(function (m) { return m.kp_url; }).pop();
        if (raw.kp && raw.kp.url) {
          d.kp = { id: raw.kp.id, url: /^https?:/.test(raw.kp.url) || MOCK ? raw.kp.url : API + raw.kp.url,
                   status: raw.kp.status === "approved" ? "approved" : "draft" };
        } else if (kpMsg) {
          var kid = kpIdFromUrl(kpMsg.kp_url);
          var pending = (state.kps || []).some(function (k) { return k.kp_id === kid; });
          d.kp = { id: kid, url: /^https?:/.test(kpMsg.kp_url) ? kpMsg.kp_url : API + kpMsg.kp_url, status: pending ? "draft" : "approved" };
        }
      }
      if (!d.dialog_id) d.dialog_id = id;
      var listed = state.dialogs.concat(state.queue).filter(function (x) { return x.dialog_id === id; })[0] || {};
      ["status", "summary", "kind", "reason", "handoff_reason", "created_at", "updated_at", "kp_id", "kp_url"].forEach(function (k) {
        if (d[k] == null && listed[k] != null) d[k] = listed[k];
      });
      if (!d.kp && listed.kp_url) d.kp = { id: listed.kp_id, url: listed.kp_url, status: listed.status === "kp_approved" ? "approved" : "draft" };
      var j = JSON.stringify(d);
      if (j === state.currentJson) return;
      if (state.reqEdit === d.dialog_id && state.current && state.current.dialog_id === d.dialog_id && state.currentJson) return;
      var scroll = $("detail").scrollTop;
      var sameDialog = state.current && state.current.dialog_id === d.dialog_id;
      state.current = d;
      state.currentJson = j;
      renderDetail(d);
      if (sameDialog) $("detail").scrollTop = scroll;
    });
  }

  function select(id) {
    state.currentJson = "";
    state.current = { dialog_id: id };
    renderList();
    loadDialog(id).then(function () { $("detail").scrollTop = 0; if (window.innerWidth <= 900) window.scrollTo(0, 0); }, function (e) { alertMsg("Диалог не загружен: " + e.message); });
  }

  // ---------- tab «Спрос и разбор 495 обращений»: GET /api/manager/replay (eval/replay_summary.json) ----------
  // Numbers, record ids, codes and catalog names only: the text of the requests never reaches this screen.
  var RP_OUT = [["offer", "подбор с ценой"], ["kb", "ответ из базы знаний"], ["question", "уточняющий вопрос"],
    ["refusal", "не по теме"], ["handoff", "менеджеру"], ["other", "прочее"]];
  // timeout_fallback: the generic answer of the turn cap (eval/replay.py), shown with «прочее», never as a question
  function rpGroup(k) { return k === "unpriced_card" || k === "degraded" || k === "error" || k === "timeout_fallback" ? "other" : k; }
  function rpPct(n, d) { return d ? Math.round(100 * n / d) + " %" : "-"; }
  function rpSec(v) { return v == null ? "-" : String((+v).toFixed(1)).replace(".", ",") + " с"; }
  function rpNum(v) { try { return new Intl.NumberFormat("ru-RU").format(v); } catch (e) { return String(v); } }
  function rpLink(text, url) {
    if (!url || !/^https:\/\/[a-z0-9.-]*softline\.ru\//.test(url)) return el("span", null, text);
    var a = el("a", null, text);
    a.href = url; a.target = "_blank"; a.rel = "noopener";
    return a;
  }
  function rpBar(parts, total) {
    var bar = el("div", "rp-bar");
    parts.forEach(function (p) {
      if (!p[1]) return;
      var i = el("i", "oc-" + p[0]);
      i.style.width = (100 * p[1] / total) + "%";
      i.title = p[2] + ": " + p[1];
      bar.appendChild(i);
    });
    return bar;
  }
  function rpTable(head, rows) {
    var t = el("table", "rp-t");
    var tr = el("tr");
    head.forEach(function (h, i) { var th = el("th", i === head.length - 1 ? "n" : null, h); tr.appendChild(th); });
    var th0 = el("thead"); th0.appendChild(tr); t.appendChild(th0);
    var tb = el("tbody");
    rows.forEach(function (r) {
      var row = el("tr");
      r.forEach(function (c, i) {
        var td = el("td", i === r.length - 1 ? "n" : null);
        if (c && c.nodeType) td.appendChild(c); else td.textContent = c == null ? "" : String(c);
        row.appendChild(td);
      });
      tb.appendChild(row);
    });
    t.appendChild(tb);
    return t;
  }
  function rpName(main, sub, url) {
    var w = el("span");
    w.appendChild(rpLink(main, url));
    if (sub) w.appendChild(el("span", "v", sub));
    return w;
  }
  function renderReplay(s) {
    var box = $("detail");
    box.textContent = "";
    var rp = el("div", "rp");
    box.appendChild(rp);
    if (!s || !s.n) {
      rp.appendChild(el("h2", null, "Спрос и разбор 495 обращений"));
      rp.appendChild(el("p", "what", s && s.detail ? s.detail : MOCK ? "В демо-режиме без сервера разбора нет." : "Разбора обращений на этом стенде нет."));
      return;
    }
    var n = s.n, run = s.run || {}, oc = s.outcomes || {}, tm = s.time_s || {}, f = s.facts || {}, d = s.demand || {};
    var h = el("h2", null, "Спрос и разбор " + (s.total_records || 495) + " обращений");
    if (s.sample) h.appendChild(el("span", "sample", "выборка " + n + " из " + (s.total_records || 495)));
    rp.appendChild(h);
    rp.appendChild(el("p", "what", "Исторические обращения из данных задачи, первый вопрос клиента, прогон " + dateRu(run.date) +
      ", модель " + (run.model || "-") + ", код " + (run.commit || "-") + "; текст обращений на стенде не хранится."));

    var tiles = el("div", "rp-tiles");
    function tile(big, label, small, cls) {
      var t = el("div", "rp-tile" + (cls ? " " + cls : ""));
      t.appendChild(el("b", null, big)); t.appendChild(el("span", null, label));
      if (small) t.appendChild(el("small", null, small));
      tiles.appendChild(t);
    }
    tile(rpNum(n), "обращений проиграно", s.sample ? "выборка по всем файлам данных" : "все обращения из данных задачи");
    tile(rpPct(s.answered_without_manager, n), "ответ сразу, без менеджера",
      "закрыто в первом ответе " + rpPct(s.closed_first_turn, n) + (s.followup ? ", за два хода " + rpPct(s.followup.closed_in_two_turns, n) : ""), "good");
    tile(rpSec(tm.answer_p50), "медиана полного ответа", "сейчас около 2 минут · первый шаг " + rpSec(tm.first_step_p50) + " · p90 " + rpSec(tm.answer_p90));
    var ts = s.true_success;
    if (ts && ts.judged) {
      tile(rpPct(ts.right, ts.judged), "верный итог первого ответа",
        "оценка по правилам: " + ts.right + " из " + ts.judged + " обращений, где правило знает верный итог; ещё " + ts.unclear + " не оценены");
    }
    if (oc.timeout_fallback) {
      tile(String(oc.timeout_fallback), "ответов по лимиту времени", "общий ответ с кнопкой оператора; не считаем ни вопросом, ни ответом");
    }
    var bad = (f.wrong || 0) + (f.invented || 0);
    tile(bad + " из " + rpNum(f.stated || 0), "неверных фактов в карточках", f.checked ? "цена, артикул, ссылка, сумма сверены с фидом кодом" : "проверка по фиду не запускалась", bad ? null : "good");
    rp.appendChild(tiles);

    var grid = el("div", "rp-grid");
    var c1 = el("div", "rp-card");
    c1.appendChild(el("h3", null, "Чем закончился первый ответ, по категориям заказчика"));
    c1.appendChild(el("p", "sub", "Категории из разметки данных задачи; доля ответов каждого вида"));
    var lg = el("div", "rp-legend");
    RP_OUT.forEach(function (o) { var sp = el("span"); sp.appendChild(el("i", "oc-" + o[0])); sp.appendChild(document.createTextNode(o[1])); lg.appendChild(sp); });
    c1.appendChild(lg);
    Object.keys(s.by_category || {}).forEach(function (cat) {
      var v = s.by_category[cat], g = {};
      Object.keys(v).forEach(function (k) { if (k !== "n") g[rpGroup(k)] = (g[rpGroup(k)] || 0) + v[k]; });
      var row = el("div", "rp-row");
      var lb = el("span", "lbl", cat); lb.title = cat;
      row.appendChild(lb);
      row.appendChild(rpBar(RP_OUT.map(function (o) { return [o[0], g[o[0]] || 0, o[1]]; }), v.n));
      row.appendChild(el("span", "num", String(v.n)));
      c1.appendChild(row);
    });
    grid.appendChild(c1);
    var c2 = el("div", "rp-card");
    c2.appendChild(el("h3", null, "Почему передано менеджеру"));
    var hr = s.handoff_reasons || {}, hmax = 0;
    Object.keys(hr).forEach(function (k) { hmax = Math.max(hmax, hr[k]); });
    c2.appendChild(el("p", "sub", (oc.handoff || 0) + " из " + n + " обращений, по коду причины"));
    Object.keys(hr).forEach(function (k) {
      var row = el("div", "rp-reason");
      row.appendChild(el("span", null, REASON_RU[k] || k));
      var bar = el("div", "rp-bar"), i = el("i");
      i.style.width = (100 * hr[k] / (hmax || 1)) + "%";
      bar.appendChild(i); row.appendChild(bar);
      row.appendChild(el("span", "num", String(hr[k])));
      c2.appendChild(row);
    });
    if (!Object.keys(hr).length) c2.appendChild(el("p", "sub", "Передач нет"));
    if (s.followup) {
      c2.appendChild(el("p", "foot", "Второй ход клиента по правилу (10 лицензий, новая, 1 год, юрлицо): после уточнения закрыто " +
        s.followup.closed + " из " + s.followup.n + "."));
    }
    grid.appendChild(c2);
    rp.appendChild(grid);

    var tabs = el("div", "rp-tables");
    var t1 = el("div", "rp-card");
    t1.appendChild(el("h3", null, "Спрашивают, а цены нет"));
    t1.appendChild(el("p", "sub", "Потерянная выручка: добавьте цену в фид, и агент продаст сам · " + (d.no_price_requests || 0) + " обращ."));
    var np = (d.no_price || []).slice(0, 30);
    if (np.length) t1.appendChild(rpTable(["Линейка", "Раз"], np.map(function (r) {
      return [rpName(r.name || r.vendor || "-", r.name ? r.vendor : "вендор, линейка не названа", r.url), r.count];
    })));
    else t1.appendChild(el("p", "sub", "Таких обращений нет"));
    var gaps = d.feed_gaps || [];
    if (gaps.length) {
      var gp = el("p", "foot", "Страницы магазина, которых нет в фиде: " + (d.feed_gap_requests || gaps.length) + " обращ. ");
      gaps.slice(0, 5).forEach(function (g, i) {
        if (i) gp.appendChild(document.createTextNode(", "));
        gp.appendChild(rpLink(g.url.replace(/^https:\/\/store\.softline\.ru/, ""), g.url));
      });
      t1.appendChild(gp);
    }
    tabs.appendChild(t1);
    var t2 = el("div", "rp-card");
    t2.appendChild(el("h3", null, "Спрашивают, а в каталоге нет"));
    t2.appendChild(el("p", "sub", "Продукты вне фида и их класс; агент предлагает продукты того же класса из каталога"));
    var out = d.outside || [];
    if (out.length) t2.appendChild(rpTable(["Продукт", "Раз"], out.map(function (r) {
      return r.kind === "outside" ? [rpName(r.product, [r.vendor, r.class_title].filter(Boolean).join(" · ")), r.count]
        : [rpName(r.vendor, "вендор есть, такого продукта нет"), r.count];
    })));
    else t2.appendChild(el("p", "sub", "Таких обращений нет"));
    if (d.not_in_catalog_unnamed) t2.appendChild(el("p", "foot", "Ещё " + d.not_in_catalog_unnamed + " обращ. «нет в каталоге» без названия из справочников каталога."));
    tabs.appendChild(t2);
    var t3 = el("div", "rp-card");
    t3.appendChild(el("h3", null, "Частые вопросы без ответа в базе знаний"));
    t3.appendChild(el("p", "sub", (d.kb_no_answer || 0) + " обращ. без ответа в базе: дополните базу ответами менеджеров"));
    var miss = d.kb_no_answer_by_category || {};
    var mk = Object.keys(miss).sort(function (a, b) { return miss[b] - miss[a]; });
    if (mk.length) t3.appendChild(rpTable(["Категория", "Раз"], mk.map(function (k) { return [k, miss[k]]; })));
    var kt = (d.kb_topics || []).slice(0, 8);
    if (kt.length) {
      t3.appendChild(el("p", "sub", "Темы, на которые база ответила:"));
      t3.appendChild(rpTable(["Тема", "Раз"], kt.map(function (r) { return [rpName(r.title || r.id, r.id), r.count]; })));
    }
    tabs.appendChild(t3);
    rp.appendChild(tabs);

    var mt = s.manager_time || {}, inp = mt.inputs || {};
    var fm = el("p", "rp-formula");
    fm.appendChild(document.createTextNode("Время менеджеров, формула, не обещание: закрыто без менеджера "));
    fm.appendChild(el("b", null, String(mt.closed_without_manager || 0)));
    fm.appendChild(document.createTextNode(" × " + (inp.minutes_per_request || 30) + " мин на обращение (оценка заказчика) = "));
    fm.appendChild(el("b", null, rpNum(Math.round((mt.manager_minutes_saved || 0) / 60)) + " ч"));
    fm.appendChild(document.createTextNode("; ответ сразу "));
    fm.appendChild(el("b", null, String(mt.answered_at_once || 0)));
    fm.appendChild(document.createTextNode(" × " + (inp.first_answer_wait_min || 2) + " мин ожидания = "));
    fm.appendChild(el("b", null, rpNum(mt.wait_minutes_removed || 0) + " мин"));
    var cost = s.cost_rub || {};
    fm.appendChild(document.createTextNode(" клиентского ожидания. Модель: " + String(cost.per_request != null ? (+cost.per_request).toFixed(2).replace(".", ",") : "-") +
      " ₽ на обращение, без вызова модели " + rpPct(Math.round((s.no_model_share || 0) * 1000), 1000) + "."));
    rp.appendChild(fm);
  }
  function openReplay() {
    state.current = null; state.currentJson = "";
    $("layout").classList.add("replay"); $("layout").classList.remove("has-detail"); document.body.classList.remove("has-detail");
    renderList();
    $("detail").textContent = "";
    $("detail").appendChild(el("div", "placeholder", "Загружаю разбор обращений…"));
    api("GET", "/api/manager/replay").then(function (s) { if (state.tab === "replay") renderReplay(s); }, function (e) {
      if (state.tab !== "replay") return;
      renderReplay({ detail: e.auth ? "Неверный токен." : e.status === 404 ? e.message : "Разбор не загрузился: " + e.message });
    });
  }
  function closeReplay() {
    $("layout").classList.remove("replay");
    $("detail").textContent = "";
    $("detail").appendChild(el("div", "placeholder", "Выберите диалог слева"));
  }

  // ---------- poll ----------
  var pollTimer = null;
  // after a successful login the token and name fields fold into one line «Анна · выйти»
  function setLogged(on) {
    var f = $("tok-form");
    if (!f || MOCK || DEMO) return;
    f.classList.toggle("logged", !!on);
    $("login-line").hidden = !on;
    if (on) $("login-name").textContent = myName() || "менеджер";
  }
  function refresh() {
    return Promise.all([
      api("GET", "/api/manager/stats"),
      api("GET", "/api/manager/queue"),
      api("GET", "/api/manager/dialogs"),
      api("GET", "/api/manager/unanswered"),
      api("GET", "/api/manager/kb").catch(function () { return { items: [] }; }),
      state.q ? api("GET", "/api/manager/dialogs?q=" + encodeURIComponent(state.q)) : Promise.resolve(null)
    ]).then(function (r) {
      alertMsg("");
      setLogged(true);
      renderStats(r[0]);
      var q = r[1] || {};
      if (q.now) clockSkew = +q.now - Date.now() / 1000;
      if (r[5]) {
        state.found = {};
        items(r[5]).forEach(function (x) { state.found[x.dialog_id || x.id] = true; });
      } else state.found = null;
      state.kps = (q.kps || []).map(normKp);
      state.queue = items(q).map(normRow);
      state.dialogs = items(r[2]).map(normRow);
      state.unanswered = items(r[3]).map(function (u) { return Object.assign({}, u, { created_at: iso(u.created_at || u.ts) }); });
      state.kb = items(r[4]);
      if (window.PodborPilot) window.PodborPilot.onRefresh(r[0]);
      if (!(state.tab === "kb" && state.kbEdit)) renderList();  // an open «Изменить» form keeps its text
      $("status").textContent = (MOCK ? "мок-режим · " : DEMO ? "демо-режим · " : "") + "обновлено " + new Date().toLocaleTimeString("ru-RU");
      if (openId) {
        var id = decodeURIComponent(openId);
        openId = null;
        state.expandLast = true;
        select(id);
        return;
      }
      if (state.current && state.current.dialog_id) return loadDialog(state.current.dialog_id);
    }).catch(function (e) {
      if (e.auth) { setLogged(false); alertMsg("Неверный токен. Введите X-Manager-Token и нажмите «Войти»."); }
      else alertMsg("Сервер не отвечает (" + e.message + "). Повтор через 5 с.");
    });
  }
  function startPoll() {
    clearInterval(pollTimer);
    refresh();
    pollTimer = setInterval(function () { if (!document.hidden) refresh(); }, POLL_MS);
  }

  // ---------- wire ----------
  // four sections, each with its sub-tabs: the manager's work first, the analytics second
  var SECTION_OF = { queue: "queue", review: "queue", kp: "queue", all: "dialogs", problems: "dialogs",
                     unanswered: "know", kb: "know", replay: "know", system: "system" };
  var lastSub = { queue: "queue", dialogs: "all", know: "unanswered", system: "system" };
  // deep links: #queue, #review, #drafts, #kp, #dialogs, #problems, #unanswered, #kb, #demand, #catalog, #system;
  // the old tab names keep working; #dialog=<id> (Telegram notice) opens that dialog
  var HASH_ALIAS = { queue: "queue", waiting: "queue", review: "review", drafts: "review", "review-drafts": "review",
                     kp: "kp", "kp-drafts": "kp", all: "all", dialogs: "all", problems: "problems",
                     unanswered: "unanswered", questions: "unanswered", kb: "kb", knowledge: "kb",
                     replay: "replay", demand: "replay", catalog: "system", system: "system" };
  function selectTab(tab, noHash) {
    if (!SECTION_OF[tab]) tab = "queue";
    var was = state.tab, sec = SECTION_OF[tab];
    state.tab = tab; state.section = sec; lastSub[sec] = tab;
    Array.prototype.forEach.call(document.querySelectorAll(".sec"), function (x) {
      x.setAttribute("aria-selected", x.getAttribute("data-section") === sec ? "true" : "false");
    });
    Array.prototype.forEach.call(document.querySelectorAll(".subtabs"), function (x) { x.hidden = x.getAttribute("data-for") !== sec; });
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (x) {
      x.setAttribute("aria-selected", x.getAttribute("data-tab") === tab ? "true" : "false");
    });
    $("layout").classList.toggle("pl-tab", tab === "review" || tab === "problems");
    $("layout").hidden = tab === "system";
    $("system").hidden = tab !== "system";
    if (!noHash && !openId) {
      try { history.replaceState(null, "", location.pathname + location.search + "#" + (tab === "replay" ? "demand" : tab === "all" ? "dialogs" : tab)); } catch (e) { /* file: */ }
    }
    if (tab === "replay") { openReplay(); return; }
    if (was === "replay") closeReplay();
    if (tab === "system") { renderSystem(true); return; }
    renderList();
  }
  Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (t) {
    t.addEventListener("click", function () { selectTab(t.getAttribute("data-tab")); });
  });
  Array.prototype.forEach.call(document.querySelectorAll(".sec"), function (t) {
    t.addEventListener("click", function () { selectTab(lastSub[t.getAttribute("data-section")]); });
  });
  function fromHash() {
    var h = decodeURIComponent((location.hash || "").replace(/^#/, ""));
    var m = /^dialog=(.+)$/.exec(h);
    if (m) { openId = m[1]; selectTab("all", true); return; }
    if (HASH_ALIAS[h]) selectTab(HASH_ALIAS[h], true);
  }
  window.addEventListener("hashchange", fromHash);

  // ---------- section «Система»: catalog (web/manager_pilot.js), model chain from /healthz, budget, numbers ----------
  var health = null;
  function renderSystem(load) {
    if (window.PodborPilot && window.PodborPilot.renderCatalog) window.PodborPilot.renderCatalog($("sys-catalog"), load);
    if (load) fetch(API + "/healthz").then(function (r) { return r.ok ? r.json() : null; }).then(function (h) { health = h; renderModel(); }, function () { health = null; renderModel(); });
    else renderModel();
  }
  function renderModel() {
    var box = $("sys-model");
    box.textContent = "";
    box.className = "";
    if (!health) { box.className = "status"; box.textContent = MOCK ? "В мок-режиме сервера нет." : "Состояние модели не загрузилось."; return; }
    var dl = el("dl");
    function row(k, v, cls) { dl.appendChild(el("dt", null, k)); dl.appendChild(el("dd", cls || null, v == null || v === "" ? "-" : String(v))); }
    row("Модель", health.model);
    row("Режим агента", health.mode === "assist" ? "черновик для менеджера" : health.mode === "auto" ? "отвечает сам" : health.mode);
    (health.contours || []).forEach(function (c) {
      var n = (statContours.filter(function (x) { return x.name === c.name; })[0] || {}).dialogs;
      row("Контур: " + (CONTOUR_RU[c.name] || c.name), (c.model || "модель не названа") + (c.default ? " · по умолчанию" : "") +
        (n != null ? " · диалогов: " + n : ""));
    });
    var ch = health.llm_chain;
    if (ch && ch.providers) {
      ch.providers.forEach(function (p, i) {
        row(i ? "Запасной " + i : "Основной", p.name + (p.model ? " · " + p.model : "") + (p.down ? " · недоступен ещё " + Math.round(p.down_for_s || 0) + " с" : " · работает"), p.down ? "down" : "up");
      });
    } else row("Цепочка моделей", "один провайдер, без запасного");
    box.appendChild(dl);
  }
  function renderBudget(b) {
    var box = $("sys-budget");
    box.textContent = "";
    if (!b || b.limit_rub == null) { box.className = "status"; box.textContent = "Лимит не задан."; return; }
    box.className = "";
    var dl = el("dl");
    dl.appendChild(el("dt", null, "Потрачено сегодня")); dl.appendChild(el("dd", null, money(b.spent_today_rub || 0)));
    dl.appendChild(el("dt", null, "Лимит в сутки")); dl.appendChild(el("dd", null, b.on ? money(b.limit_rub) : "не задан"));
    dl.appendChild(el("dt", null, "Состояние")); dl.appendChild(el("dd", b.over ? "down" : "up", b.over ? "лимит исчерпан: ответы без модели до конца суток (МСК)" : "в пределах лимита"));
    box.appendChild(dl);
  }
  $("reason-filter").addEventListener("change", function (e) { state.reason = e.target.value; renderList(); });
  // search over the dialog list (server side, ?q=): 300 ms after the last key
  var searchTimer = null;
  $("search").addEventListener("input", function (e) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () {
      state.q = e.target.value.replace(/\s+/g, " ").trim();
      if (!state.q) { state.found = null; renderList(); return; }
      refresh();
    }, 300);
  });
  // the manager's name: in this browser for the next visits; claims and KB entries carry it
  $("mgr-name").value = myName();
  $("mgr-name").addEventListener("change", function () {
    var n = $("mgr-name").value.replace(/\s+/g, " ").trim();
    if (n) setName(n);
    if ($("tok-form").classList.contains("logged")) $("login-name").textContent = n || "менеджер";
    if (state.current) { state.currentJson = ""; refresh(); }
  });
  $("logout").addEventListener("click", function () {
    store("set", TOKEN_KEY, "");
    clearInterval(pollTimer);
    $("tok").value = "";
    setLogged(false);
    alertMsg("Вы вышли. Введите токен менеджера, чтобы открыть очередь.");
  });
  $("tok").value = store("get", TOKEN_KEY) || "";
  $("tok-form").addEventListener("submit", function (e) {
    e.preventDefault();
    store("set", TOKEN_KEY, $("tok").value.trim());
    if ($("mgr-name").value.trim()) setName($("mgr-name").value.replace(/\s+/g, " ").trim());
    startPoll();
  });
  if (MOCK) {
    $("tok").value = "demo"; $("tok").disabled = true;
    // the jury and the demo video must never take canned data for the product
    var mb = el("div", "mock-badge", "ДЕМО-РЕЖИМ БЕЗ СЕРВЕРА");
    mb.setAttribute("role", "status");
    document.body.appendChild(mb);
  }

  // «Тест уведомления»: POST /api/manager/notify-test, only when the server has that endpoint
  // (checked in /openapi.json; a 404 on the click hides the button too)
  var nt = $("notify-test");
  function probeNotify() {
    if (MOCK) { nt.hidden = false; $("notify-off").hidden = true; return; }
    fetch(API + "/openapi.json").then(function (r) { return r.ok ? r.json() : null; }).then(function (o) {
      nt.hidden = !(o && o.paths && o.paths["/api/manager/notify-test"]);
      $("notify-off").hidden = !nt.hidden;
    }, function () { nt.hidden = true; $("notify-off").hidden = false; });
  }
  nt.addEventListener("click", function () {
    nt.disabled = true;
    api("POST", "/api/manager/notify-test").then(function (res) {
      if (res === null && MOCK) { nt.hidden = true; return; }
      var ok = !res || (res.ok !== false && res.sent !== false);
      $("status").textContent = ok ? "тестовое уведомление отправлено" + (res && res.channel ? " (" + res.channel + ")" : "")
        : "уведомление не отправлено" + (res && (res.reason || res.error || res.detail) ? ": " + (res.reason || res.error || res.detail) : "");
    }, function (e) {
      if (e.status === 404 || e.status === 405) nt.hidden = true;
      else alertMsg(e.auth ? "Неверный токен." : "Уведомление не отправлено: " + e.message);
    }).then(function () { nt.disabled = false; });
  });
  probeNotify();

  // ?open=<dialog id>: open that dialog at once (storyboard scene 9: the steps of one turn)
  var openId = (/[?&]open=([^&#]+)/.exec(location.search) || [])[1];
  if (openId) selectTab("all", true);
  else fromHash();
  // the shared helpers of the pilot features (web/manager_pilot.js loads after this file)
  window.PodborMgr = { api: api, el: el, $: $, state: state, select: select, refresh: refresh, renderList: renderList,
    money: money, alertMsg: alertMsg, myName: myName, richText: richText, isHandoff: isHandoff, mock: MOCK, demo: DEMO,
    loadDialog: loadDialog, reasonRu: REASON_RU, confChip: confChip, when: when, renderCounts: renderCounts,
    renderSystem: renderSystem };
  if (DEMO) {
    document.body.classList.add("demo");
    $("demo-banner").hidden = false;
    $("tok-form").hidden = true;
    $("demo-link").hidden = true;
  }
  if (MOCK || DEMO || store("get", TOKEN_KEY)) startPoll();
  else alertMsg("Введите токен менеджера, чтобы открыть очередь.");
})();
