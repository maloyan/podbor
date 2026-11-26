/*
 * Manager screen. Token in sessionStorage, sent as X-Manager-Token. Polls every 5 s.
 * ?mock=1 uses canned data from mock.js (no server).
 */
(function () {
  "use strict";
  var MOCK = /[?&]mock=1\b/.test(location.search);
  var API = "";
  var TOKEN_KEY = "podbor.manager_token";
  var POLL_MS = 5000;
  var AUTHOR_KEY = "podbor.manager_name";

  // hand-off reason codes (app/agent/policy.py HANDOFF_CODES) as short labels for the manager
  var REASONS = [
    ["no_price", "нет цены"], ["not_in_catalog", "нет в каталоге"], ["special_terms", "особые условия"],
    ["tender", "тендер"], ["documents", "документы"], ["client_request", "клиент позвал оператора"],
    ["low_confidence", "низкая уверенность"], ["checker_fallback", "сбой проверки ответа"]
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
      s.src = "mock.js"; s.onload = res; s.onerror = function () { rej(new Error("mock.js")); };
      document.head.appendChild(s);
    });
    return mockReady;
  }
  function api(method, path, body) {
    if (MOCK) return loadMock().then(function () { return window.PodborMock.manager(method, path, body); });
    var h = { "X-Manager-Token": store("get", TOKEN_KEY) || "" };
    if (body) h["Content-Type"] = "application/json";
    return fetch(API + path, { method: method, headers: h, body: body ? JSON.stringify(body) : undefined }).then(function (r) {
      if (r.status === 401 || r.status === 403) { var e = new Error("auth"); e.auth = true; throw e; }
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.status === 204 ? null : r.json();
    });
  }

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
    return { dialog_id: k.dialog_id, kp_id: k.id, kp_url: kpUrl(k.id), kind: "kp", status: "kp_draft",
             created_at: iso(k.ts), updated_at: iso(k.ts), summary: "Черновик КП " + k.id + " ждёт проверки" };
  }
  function kpIdFromUrl(u) { var m = /(?:^|\/)([^/?#]+?)(?:\.pdf)?(?:[?#].*)?$/.exec(u || ""); return m ? m[1] : null; }

  // ---------- stats ----------
  function share(v) { return v == null || !isFinite(+v) ? "-" : (100 * +v).toFixed(0) + " %"; }
  function renderStats(s) {
    if (!s) return;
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
    $("s-time").textContent = ms == null || !n ? "-" : (ms / 1000).toFixed(1).replace(".", ",") + " с";
    var c = s.cost_per_dialog_rub != null ? s.cost_per_dialog_rub : s.avg_cost_rub_per_dialog;
    $("s-cost").textContent = c == null || !n ? "-" : money(c);
    $("s-time").title = "в среднем на один ответ агента";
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
    return el("span", "badge", "Закрыт агентом");
  }
  function confChip(level) {
    if (!CONF_RU[level]) return null;
    var c = el("span", "conf conf-" + level, "уверенность: " + CONF_RU[level]);
    c.title = "уверенность агента в последнем ответе";
    return c;
  }

  function byReason(arr) {
    return state.reason ? arr.filter(function (x) { return x.handoff_code === state.reason; }) : arr;
  }
  function tabItems(noFilter) {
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
    renderCounts();
    renderFilter();
    var list = $("list");
    list.textContent = "";
    var arr = tabItems();
    if (!arr.length) {
      list.appendChild(el("div", "empty", state.reason && (state.tab === "queue" || state.tab === "all") ? "С этой причиной диалогов нет"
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
        k.appendChild(kt);
        k.appendChild(el("div", "q", it.question || ""));
        k.appendChild(el("div", "a", it.answer || ""));
        if (it.dialog_id) {
          var ob = el("button", "btn ghost", "Открыть диалог");
          ob.type = "button"; ob.style.marginTop = "6px"; ob.style.padding = "3px 10px"; ob.style.fontSize = "12px";
          ob.addEventListener("click", function () { select(it.dialog_id); });
          k.appendChild(ob);
        }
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
      top2.appendChild(el("span", "item-id", it.dialog_id));
      top2.appendChild(el("span", "item-time", when(it.updated_at || it.created_at)));
      b.appendChild(top2);
      b.appendChild(el("div", "item-sum", it.summary || it.last_message || ""));
      var cc = confChip(it.confidence);
      if (cc) { var bot = el("div", "item-bot"); bot.appendChild(cc); b.appendChild(bot); }
      if (it.kp_id || it.kp_url) state.kpFor[it.dialog_id] = { id: it.kp_id, url: it.kp_url };
      b.addEventListener("click", function () { select(it.dialog_id); });
      list.appendChild(b);
    });
  }

  // ---------- detail ----------
  var STEP_RU = {
    catalog_search: "поиск в каталоге", lookup_list: "проверка позиций", line_variants: "варианты линейки",
    pick_offer: "выбор позиции и сумма", find_analogs: "аналоги", kb_search: "база знаний", kp_draft: "черновик КП", handoff: "передача менеджеру"
  };
  var SLOT_RU = {
    need: "Задача", product: "Продукт", quantity: "Количество", term: "Срок", term_months: "Срок, мес.", license_kind: "Тип лицензии",
    org_type: "Тип организации", platform: "Платформа", budget: "Бюджет", legal_form: "Форма", mail: "Почта", russian_only: "Только российское",
    chosen_offers: "Выбрано", page_url: "Страница", coupon: "Купон 5 %", lang: "Язык"
  };
  var VAL_RU = { new: "новая", renewal: "продление", upgrade: "переход", commercial: "коммерческая",
                 government: "государственная", education: "образование", nonprofit: "некоммерческая", home: "для дома" };

  function renderDetail(d) {
    var box = $("detail");
    box.textContent = "";
    $("layout").classList.add("has-detail");
    var back = el("button", "btn ghost back", "К списку");
    back.type = "button";
    back.addEventListener("click", function () { state.current = null; state.currentJson = ""; $("layout").classList.remove("has-detail"); renderList(); });
    box.appendChild(back);

    var h = el("h2");
    h.appendChild(document.createTextNode("Диалог " + d.dialog_id));
    h.appendChild(badgeFor(d));
    box.appendChild(h);
    var meta = el("div", "meta");
    meta.appendChild(document.createTextNode([when(d.created_at), d.page_url ? "страница: " + d.page_url : ""].filter(Boolean).join(" · ")));
    var dc = confChip(d.confidence);
    if (dc) { meta.appendChild(document.createTextNode(" ")); meta.appendChild(dc); }
    box.appendChild(meta);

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
      box.appendChild(k);
    }

    if (d.draft && d.draft.text) {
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
    var keys = Object.keys(slots).filter(function (k2) { var v = slots[k2]; return !HIDE[k2] && v != null && v !== "" && !(Array.isArray(v) && !v.length); });
    if (keys.length) {
      var dl = el("dl", "slots");
      dl.style.marginTop = "10px";
      keys.forEach(function (k2) {
        var v = slots[k2];
        dl.appendChild(el("dt", null, SLOT_RU[k2] || k2));
        dl.appendChild(el("dd", null, Array.isArray(v) ? v.join(", ") : (typeof v === "object" ? JSON.stringify(v) : (VAL_RU[v] || String(v)))));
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
    var groups = [], byTurn = {};
    (d.steps || []).forEach(function (s) {
      if (s.tool === "start") return;
      var t = s.turn != null ? s.turn : 0;
      if (!byTurn[t]) { byTurn[t] = []; groups.push(t); }
      byTurn[t].push(s);
    });
    groups.sort(function (a, b) { return a - b; });
    var turn = 0;
    (d.messages || []).forEach(function (m) {
      var role = m.role === "client" ? "user" : m.role;
      var w = el("div", "msg " + (role === "user" ? "user" : role === "manager" ? "manager" : "agent"));
      w.appendChild(el("div", "who", role === "user" ? "Клиент" : role === "manager" ? "Менеджер" : "Агент"));
      w.appendChild(richText(m.text || m.content || ""));
      if (role !== "user" && role !== "manager") {
        var extra = [];
        if (m.cards && m.cards.length) extra.push("карточек: " + m.cards.length);
        if (m.sources && m.sources.length) extra.push("источник: " + m.sources.map(function (s) { return s.title || s; }).join(", "));
        if (m.kp_url) extra.push("приложен черновик КП");
        if (m.handoff) extra.push("передан менеджеру");
        if (extra.length) w.appendChild(el("div", "extra", extra.join(" · ")));
        var st = m.steps || byTurn[groups[turn]] || [];
        turn++;
        if (st.length) {
          var det = el("details", "steps");
          var total = st.reduce(function (a2, s) { return a2 + (+s.ms || 0); }, 0);
          det.appendChild(el("summary", null, "Шаги агента (" + st.length + ")" + (total ? ", " + (total / 1000).toFixed(1).replace(".", ",") + " с" : "")));
          var o2 = el("ol");
          st.forEach(function (s) {
            var li = el("li");
            li.appendChild(el("b", null, (STEP_RU[s.tool] || s.tool) + " "));
            var args;
            try { args = typeof s.args === "string" ? s.args : JSON.stringify(s.args || {}); } catch (e) { args = ""; }
            li.appendChild(el("code", null, s.tool + " " + (args.length > 140 ? args.slice(0, 139) + "…" : args)));
            if (s.result_summary) li.appendChild(document.createTextNode(" → " + s.result_summary));
            if (s.ms != null) li.appendChild(el("span", "status", " (" + s.ms + " мс)"));
            o2.appendChild(li);
          });
          det.appendChild(o2);
          w.appendChild(det);
        }
      }
      msgs.appendChild(w);
    });
    mb.appendChild(msgs);

    var form = el("form", "reply");
    var keep = state.draft && state.draft.id === d.dialog_id ? state.draft : null;
    var row = el("div", "reply-row");
    var ta = el("textarea");
    ta.id = "reply-text";
    ta.placeholder = "Ответ клиенту от менеджера";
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
    var qL = el("label", null, "Вопрос клиента (как его задают)"); qL.setAttribute("for", "kb-q");
    var q = el("input"); q.type = "text"; q.id = "kb-q";
    q.value = keep && keep.question != null ? keep.question : lastClientQuestion(d.messages || []);
    var aL = el("label", null, "Автор"); aL.setAttribute("for", "kb-author");
    var au = el("input"); au.type = "text"; au.id = "kb-author"; au.placeholder = "Имя менеджера";
    au.value = store("get", AUTHOR_KEY) || "";
    fields.appendChild(qL); fields.appendChild(q); fields.appendChild(aL); fields.appendChild(au);
    kbBox.appendChild(fields);
    function remember() { state.draft = { id: d.dialog_id, text: ta.value, save: chk.checked, question: q.value }; }
    ta.addEventListener("input", remember);
    q.addEventListener("input", remember);
    chk.addEventListener("change", function () { fields.hidden = !chk.checked; remember(); if (chk.checked) q.focus(); });
    au.addEventListener("change", function () { store("set", AUTHOR_KEY, au.value.trim()); });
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
        if (!q.value.trim()) { q.focus(); alertMsg("Для базы знаний нужен вопрос клиента."); return; }
        body.save_to_kb = true;
        body.question = q.value.trim();
        body.author = au.value.trim() || "менеджер";
        store("set", AUTHOR_KEY, au.value.trim());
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
    mb.appendChild(form);
    box.appendChild(mb);
  }

  function lastClientQuestion(msgs) {
    for (var i = msgs.length - 1; i >= 0; i--) {
      var m = msgs[i];
      if (m.role === "user" || m.role === "client") return m.masked || m.text || m.content || "";
    }
    return "";
  }

  // The server writes the hand-off summary as «Ключ: значение» lines (app/agent/tools.py handoff_summary).
  var HS_KEYS = { "Причина": "Причина", "Потребность": "Потребность", "Параметры": "Параметры", "Предложено": "Предложено",
                  "Кандидаты": "Кандидаты", "Открытый вопрос клиента": "Открытый вопрос", "Сводка агента": "Сводка агента" };
  var HS_ORDER = ["Открытый вопрос клиента", "Потребность", "Предложено", "Кандидаты", "Параметры", "Причина", "Сводка агента"];
  function parseHandoff(text) {
    var out = {}, last = null;
    String(text || "").split("\n").forEach(function (line) {
      var m = /^([^:]{3,40}):\s*(.*)$/.exec(line);
      if (m && HS_KEYS[m[1]]) { last = m[1]; out[last] = m[2]; }
      else if (last && line.trim()) out[last] += "\n" + line;
    });
    return out;
  }
  function handoffBlock(text) {
    var parts = parseHandoff(text);
    var b = el("section", "hs");
    b.setAttribute("aria-label", "Сводка для менеджера");
    b.appendChild(el("h3", null, "Сводка для менеджера"));
    var keys = HS_ORDER.filter(function (k) { return parts[k] && parts[k] !== "нет"; });
    if (!keys.length) { b.appendChild(el("p", "summary", text)); return b; }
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
          return m ? (SLOT_RU[m[1]] || m[1]) + ": " + (VAL_RU[m[2]] || m[2]) : kv;
        }).join(", ");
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
            approved_by_manager: meta.approved_by_manager });
        });
        var kpMsg = d.messages.filter(function (m) { return m.kp_url; }).pop();
        if (kpMsg) {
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
    loadDialog(id).then(function () { $("detail").scrollTop = 0; }, function (e) { alertMsg("Диалог не загружен: " + e.message); });
  }

  // ---------- poll ----------
  var pollTimer = null;
  function refresh() {
    return Promise.all([
      api("GET", "/api/manager/stats"),
      api("GET", "/api/manager/queue"),
      api("GET", "/api/manager/dialogs"),
      api("GET", "/api/manager/unanswered"),
      api("GET", "/api/manager/kb").catch(function () { return { items: [] }; })
    ]).then(function (r) {
      alertMsg("");
      renderStats(r[0]);
      var q = r[1] || {};
      state.kps = (q.kps || []).map(normKp);
      state.queue = items(q).map(normRow);
      state.dialogs = items(r[2]).map(normRow);
      state.unanswered = items(r[3]).map(function (u) { return Object.assign({}, u, { created_at: iso(u.created_at || u.ts) }); });
      state.kb = items(r[4]);
      renderList();
      $("status").textContent = (MOCK ? "мок-режим · " : "") + "обновлено " + new Date().toLocaleTimeString("ru-RU");
      if (state.current && state.current.dialog_id) return loadDialog(state.current.dialog_id);
    }).catch(function (e) {
      if (e.auth) alertMsg("Неверный токен. Введите X-Manager-Token и нажмите «Войти».");
      else alertMsg("Сервер не отвечает (" + e.message + "). Повтор через 5 с.");
    });
  }
  function startPoll() {
    clearInterval(pollTimer);
    refresh();
    pollTimer = setInterval(function () { if (!document.hidden) refresh(); }, POLL_MS);
  }

  // ---------- wire ----------
  Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (t) {
    t.addEventListener("click", function () {
      state.tab = t.getAttribute("data-tab");
      Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (x) { x.setAttribute("aria-selected", x === t ? "true" : "false"); });
      renderList();
    });
  });
  $("reason-filter").addEventListener("change", function (e) { state.reason = e.target.value; renderList(); });
  $("tok").value = store("get", TOKEN_KEY) || "";
  $("tok-form").addEventListener("submit", function (e) {
    e.preventDefault();
    store("set", TOKEN_KEY, $("tok").value.trim());
    startPoll();
  });
  if (MOCK) { $("tok").value = "demo"; $("tok").disabled = true; }
  if (MOCK || store("get", TOKEN_KEY)) startPoll();
  else alertMsg("Введите токен менеджера, чтобы открыть очередь.");
})();
