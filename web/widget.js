/*
 * Podbor chat widget. One tag on any page:
 *   <script src="/widget.js" data-api="" data-title="Помощник по подбору"></script>
 * data-api = base URL of the API ("" = same origin).
 * Add ?mock=1 to the page URL to play canned data with no server (loads mock.js).
 * Public API: window.PodborWidget.open(), .close(), .send(text), .reset().
 */
(function () {
  "use strict";
  if (window.PodborWidget) return;

  var script = document.currentScript || (function () {
    var s = document.getElementsByTagName("script");
    return s[s.length - 1];
  })();
  var API = (script.getAttribute("data-api") || "").replace(/\/$/, "");
  var TITLE = script.getAttribute("data-title") || "Помощник по подбору";
  var BASE = script.src ? script.src.replace(/[^/]*$/, "") : "";
  var MOCK = /[?&]mock=1\b/.test(location.search);
  var KEY = MOCK ? "podbor.mock.dialog_id" : "podbor.dialog_id";
  var IDLE_TIMEOUT_MS = 60000;
  var POLL_MS = 5000; // hand-off: how often the widget asks for a manager reply
  var PENDING_KEY = KEY + ".pending";
  var OP_LABELS = ["Позвать оператора", "Call an operator"]; // app/agent/policy.py OPERATOR_BUTTON(_EN)

  // ---------- small helpers ----------
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function svg(path, vb) {
    var ns = "http://www.w3.org/2000/svg";
    var s = document.createElementNS(ns, "svg");
    s.setAttribute("viewBox", vb || "0 0 24 24");
    s.setAttribute("fill", "none");
    s.setAttribute("stroke", "currentColor");
    s.setAttribute("stroke-width", "2");
    s.setAttribute("stroke-linecap", "round");
    s.setAttribute("stroke-linejoin", "round");
    s.setAttribute("aria-hidden", "true");
    path.split("|").forEach(function (d) {
      var p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      s.appendChild(p);
    });
    return s;
  }
  var ICON = {
    chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
    close: "M6 6l12 12|M18 6L6 18",
    plus: "M12 5v14|M5 12h14",
    send: "M5 12h14|M13 6l6 6-6 6",
    link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1|M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
    person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z|M4 21a8 8 0 0 1 16 0",
    bot: "M5 9h14v10H5z|M12 5v4|M9 14h.01|M15 14h.01",
    note: "M5 4h10l4 4v12H5z|M9 12h6|M9 16h4",
    headset: "M4 14v-2a8 8 0 0 1 16 0v2|M4 14h3v5H5a1 1 0 0 1-1-1z|M20 14h-3v5h2a1 1 0 0 0 1-1z",
    bolt: "M13 3L5 14h6l-1 7 8-11h-6z"
  };
  function store(op, k, v) {
    try {
      if (op === "get") return window.sessionStorage.getItem(k);
      if (op === "set") window.sessionStorage.setItem(k, v);
      if (op === "del") window.sessionStorage.removeItem(k);
    } catch (e) { /* storage blocked: the widget still works for this page */ }
    return null;
  }
  var money = (function () {
    var f;
    try { f = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); } catch (e) { f = null; }
    return function (v) {
      var n = typeof v === "number" ? v : parseFloat(String(v).replace(",", "."));
      if (!isFinite(n)) return String(v);
      return (f ? f.format(n) : n.toFixed(2)) + " ₽";
    };
  })();
  function plural(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
    return many;
  }
  function short(v, max) {
    var s = v == null ? "" : String(v);
    max = max || 60;
    return s.length > max ? s.slice(0, max - 1) + "…" : s;
  }
  function cap(t) { t = String(t || ""); return t.charAt(0).toUpperCase() + t.slice(1); }
  function fmtMs(ms) {
    if (ms == null || !isFinite(ms)) return "";
    return ms < 1000 ? Math.round(ms) + " мс" : (ms / 1000).toFixed(1).replace(".", ",") + " с";
  }

  function dateRu(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    return m ? m[3] + "." + m[2] + "." + m[1] : String(iso || "");
  }

  // What the quantity buys, in a few words: «пакет на 50 ПК», «покрывает 30 пользователей».
  var SEAT_WORDS = [
    [/(^|[^А-Яа-яЁё])ПК([^А-Яа-яЁё]|$)/, ["ПК", "ПК", "ПК"]],
    [/пользовател/i, ["пользователя", "пользователей", "пользователей"], ["пользователь", "пользователя", "пользователей"]],
    [/почтов\S* (адрес|ящ)/i, null, ["почтовый адрес", "почтовых адреса", "почтовых адресов"]],
    [/узл|узел/i, null, ["узел", "узла", "узлов"]],
    [/устройств/i, null, ["устройство", "устройства", "устройств"]],
    [/сотрудник/i, null, ["сотрудник", "сотрудника", "сотрудников"]],
    [/ядр|ядер/i, null, ["ядро", "ядра", "ядер"]]
  ];
  function seatWord(name, n) {
    for (var i = 0; i < SEAT_WORDS.length; i++) {
      if (SEAT_WORDS[i][0].test(name)) {
        var f = SEAT_WORDS[i][2] || SEAT_WORDS[i][1];
        // «пакет на 30 пользователей»: genitive after «на N»; «покрывает 1 пользователя» is rare, keep plural forms
        return plural(n, f[0], f[1], f[2]);
      }
    }
    return plural(n, "место", "места", "мест");
  }
  function coversText(c) {
    var n = parseInt(c.covers, 10);
    if (!isFinite(n) || n <= 0) return "";
    var name = String(c.name || "");
    var pack = /^за (пакет|комплект)/.test(String(c.unit || "")) || c.price_unit === "per_pack";
    if (pack) {
      var w = seatWord(name, n);
      // genitive plural after «на N» for every N but 1: «на 21 пользователя» reads odd, keep the name's form
      return "пакет на " + n + " " + w;
    }
    if (n === 1) return "";
    return "покрывает " + n + " " + seatWord(name, n);
  }
  function buyerShort(note) {
    var t = String(note || "");
    if (!t) return "";
    if (/юридическ|юрлиц/i.test(t) && !/^Позиция для физических/i.test(t)) return "только для юрлиц";
    if (/физическ|физлиц|домашн/i.test(t)) return "для физлиц, домашнее использование";
    return short(t, 60);
  }

  // ---------- safe minimal formatting (no HTML parsing) ----------
  function inline(parent, text) {
    // **bold** only; everything else is plain text nodes.
    var parts = String(text).split(/(\*\*[^*]+\*\*)/g);
    parts.forEach(function (p) {
      if (!p) return;
      if (/^\*\*[^*]+\*\*$/.test(p)) parent.appendChild(el("strong", null, p.slice(2, -2)));
      else parent.appendChild(document.createTextNode(p));
    });
  }
  function renderText(text) {
    var root = el("div", "pw-text");
    // The model sometimes glues «•» bullets into one line: put each on its own line.
    var lines = String(text || "").replace(/\r\n/g, "\n").replace(/[ \t]*•[ \t]*/g, "\n- ").split("\n");
    var para = [], list = null, listType = null;
    function flushPara() {
      if (!para.length) return;
      var p = el("p");
      para.forEach(function (l, i) {
        if (i) p.appendChild(document.createElement("br"));
        inline(p, l);
      });
      root.appendChild(p);
      para = [];
    }
    function flushList() { list = null; listType = null; }
    lines.forEach(function (raw) {
      var line = raw.trim();
      var ul = /^[-*•]\s+(.*)$/.exec(line);
      var ol = /^(\d+)[.)]\s+(.*)$/.exec(line);
      if (!line) { flushPara(); flushList(); return; }
      if (ul || ol) {
        flushPara();
        var t = ul ? "ul" : "ol";
        if (!list || listType !== t) { list = el(t); listType = t; root.appendChild(list); }
        var li = el("li");
        inline(li, ul ? ul[1] : ol[2]);
        list.appendChild(li);
        return;
      }
      flushList();
      para.push(line);
    });
    flushPara();
    return root;
  }

  // ---------- step phrases ----------
  function argOf(a, keys) {
    if (!a || typeof a !== "object") return "";
    for (var i = 0; i < keys.length; i++) {
      var v = a[keys[i]];
      if (v != null && v !== "") return v;
    }
    return "";
  }
  function stepPhrase(s) {
    var a = s.args || {};
    if (typeof a === "string") { try { a = JSON.parse(a); } catch (e) { a = { query: a }; } }
    var title = argOf(a, ["line_title", "title", "name"]) || argOf(s, ["line_title", "title"]);
    var slots = a.slots || {};
    var qty = a.quantity || slots.quantity;
    switch (s.tool) {
      case "catalog_search":
        return "Ищу в каталоге: " + short(argOf(a, ["query", "q"]) || (a.russian_only ? "российские продукты" : "по категориям"), 48);
      case "lookup_list":
        var items = a.items || a.codes || [];
        if (!Array.isArray(items)) items = [items];
        return "Проверяю позиции: " + short(items.map(function (x) { return typeof x === "string" ? x : (x.code || x.name || x.query || ""); }).join(", "), 48);
      case "line_variants":
        return "Сверяю варианты: " + short(title || a.line_id || "линейка", 48);
      case "pick_offer":
        return qty ? "Считаю сумму на " + qty + " " + plural(+qty, "узел", "узла", "узлов") : "Выбираю точную позицию" + (title ? ": " + short(title, 40) : "");
      case "find_analogs":
        return (a.russian_only ? "Ищу российские аналоги" : "Ищу аналоги") + (title ? ": " + short(title, 40) : "");
      case "kb_search":
        return "Смотрю базу знаний: " + short(argOf(a, ["query", "q"]), 48);
      case "kp_draft":
        return "Готовлю черновик КП";
      case "handoff":
        return "Передаю диалог менеджеру";
      case "checker":
        return "Проверяю ответ по данным каталога";
      case "guard":
        return "Проверяю запрос";
      case "start":
        return "Читаю запрос";
      case "need_categories":
        return "Определяю задачу: " + short(argOf(a, ["text", "query"]), 48);
      default:
        return "Шаг агента: " + (s.tool || "обработка");
    }
  }
  function stepTech(s) {
    var a = s.args;
    var txt;
    try { txt = typeof a === "string" ? a : JSON.stringify(a || {}); } catch (e) { txt = ""; }
    var out = (s.tool || "") + "(" + short(txt, 110) + ")";
    if (s.result_summary) out += " → " + short(s.result_summary, 90);
    return out;
  }

  // ---------- DOM ----------
  var root = el("div", "pw-root");
  root.setAttribute("data-podbor", "");
  var launcher = el("button", "pw-launcher");
  launcher.type = "button";
  launcher.setAttribute("aria-label", "Открыть чат: " + TITLE);
  launcher.appendChild(svg(ICON.chat));
  launcher.appendChild(el("span", null, "Подобрать ПО"));

  var panel = el("section", "pw-panel");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", TITLE);
  var head = el("div", "pw-head");
  var av = el("div", "pw-avatar"); av.appendChild(svg(ICON.bot));
  var ht = el("div", "pw-head-text");
  ht.appendChild(el("div", "pw-title", TITLE));
  ht.appendChild(el("div", "pw-sub", "ИИ-ассистент · оператор на связи"));
  var newBtn = el("button", "pw-icon-btn");
  newBtn.type = "button"; newBtn.title = "Новый диалог"; newBtn.setAttribute("aria-label", "Новый диалог");
  newBtn.appendChild(svg(ICON.plus)); newBtn.appendChild(el("span", "pw-newtxt", "Новый диалог"));
  var closeBtn = el("button", "pw-icon-btn");
  closeBtn.type = "button"; closeBtn.setAttribute("aria-label", "Свернуть чат");
  closeBtn.appendChild(svg(ICON.close));
  head.appendChild(av); head.appendChild(ht); head.appendChild(newBtn); head.appendChild(closeBtn);

  var log = el("div", "pw-log");
  log.setAttribute("role", "log");
  log.setAttribute("aria-live", "polite");

  var composer = el("div", "pw-composer");
  var form = el("form", "pw-form");
  var input = el("textarea", "pw-input");
  input.rows = 1;
  input.placeholder = "Опишите задачу или назовите продукт";
  input.setAttribute("aria-label", "Сообщение");
  var sendBtn = el("button", "pw-send");
  sendBtn.type = "submit"; sendBtn.setAttribute("aria-label", "Отправить");
  sendBtn.appendChild(svg(ICON.send));
  form.appendChild(input); form.appendChild(sendBtn);
  // «Позвать оператора»: always visible above the input (the shop owner: the client switches to a person by a button)
  var opBar = el("div", "pw-opbar");
  var opBtn = el("button", "pw-op");
  opBtn.type = "button";
  opBtn.appendChild(svg(ICON.headset));
  var opTxt = el("span", null, "Позвать оператора");
  opBtn.appendChild(opTxt);
  var opState = el("span", "pw-op-state");
  opState.setAttribute("aria-live", "polite");
  opBar.appendChild(opBtn); opBar.appendChild(opState);
  composer.appendChild(opBar);
  composer.appendChild(form);
  composer.appendChild(el("div", "pw-foot", "Цены и наличие по фиду Store. КП проверяет менеджер."));

  panel.appendChild(head); panel.appendChild(log); panel.appendChild(composer);
  root.appendChild(launcher); root.appendChild(panel);

  function mount() {
    if (!document.querySelector('link[data-podbor-css]')) {
      var css = document.createElement("link");
      css.rel = "stylesheet"; css.href = BASE + "widget.css"; css.setAttribute("data-podbor-css", "");
      document.head.appendChild(css);
    }
    document.body.appendChild(root);
  }

  // ---------- state ----------
  var dialogId = store("get", KEY);
  var busy = false;
  var lastMessage = null;
  var restored = false;
  var mockReady = null;
  var serverCount = 0;      // messages of this dialog on the server that the log already shows
  var waitState = null;     // "handoff" | "pending" (assist mode) while a manager reply is due
  var pollTimer = null;

  function scrollDown() { log.scrollTop = log.scrollHeight; }
  function setBusy(b) {
    busy = b;
    input.disabled = b;
    sendBtn.disabled = b;
    Array.prototype.forEach.call(log.querySelectorAll(".pw-qr button"), function (x) { x.disabled = b; });
    updateOp();
    if (!b) input.focus();
  }
  function showEmpty() {
    var e = el("div", "pw-empty");
    e.appendChild(el("b", null, "Здравствуйте!"));
    e.appendChild(document.createTextNode("Подберу лицензии из каталога Store: уточню задачу, сверю редакции и посчитаю сумму. Можно назвать продукт или описать задачу своими словами."));
    log.appendChild(e);
  }
  function clearEmpty() {
    Array.prototype.forEach.call(log.querySelectorAll(".pw-empty"), function (e) { e.remove(); });
  }

  function addUser(text) {
    clearEmpty();
    var m = el("div", "pw-msg pw-msg-user");
    m.appendChild(el("div", "pw-bubble", text));
    log.appendChild(m);
    scrollDown();
  }
  function addManager(text) {
    clearEmpty();
    var m = el("div", "pw-msg pw-msg-manager");
    var role = el("div", "pw-role");
    role.appendChild(svg(ICON.person));
    role.appendChild(el("span", null, "Менеджер"));
    m.appendChild(role);
    m.appendChild(el("div", "pw-bubble", text));
    log.appendChild(m);
    return m;
  }

  function buildStepsToggle(steps, noTotal) {
    var wrap = el("div");
    if (!steps || !steps.length) return wrap;
    // the tool time only; next to the answer time chip it would read as a second, smaller answer time
    var total = noTotal ? 0 : steps.reduce(function (s, x) { return s + (+x.ms || 0); }, 0);
    var btn = el("button", "pw-steps-toggle");
    btn.type = "button";
    btn.setAttribute("aria-expanded", "false");
    btn.appendChild(el("span", "pw-chev", "›"));
    btn.appendChild(el("span", null, "Шаги агента (" + steps.length + ")" + (total ? " · " + fmtMs(total) : "")));
    var list = el("ol", "pw-steps-list");
    list.hidden = true;
    steps.forEach(function (s) {
      var li = el("li");
      li.appendChild(el("span", "pw-st-phrase", s.label || stepPhrase(s)));
      li.appendChild(el("span", "pw-st-ms", fmtMs(s.ms)));
      li.appendChild(el("span", "pw-st-tech", stepTech(s)));
      list.appendChild(li);
    });
    btn.addEventListener("click", function () {
      var open = btn.getAttribute("aria-expanded") === "true";
      btn.setAttribute("aria-expanded", open ? "false" : "true");
      list.hidden = open;
    });
    wrap.appendChild(btn); wrap.appendChild(list);
    return wrap;
  }

  function cardField(c, keys) { return argOf(c, keys); }
  function hasPrice(c) {
    var p = c.unit_price != null ? c.unit_price : c.price;
    return !(p == null || p === "" || +p === 0);
  }
  // The 5 % coupon of the dialog (app/agent/render.py): price and total after it, computed by the server.
  function couponBlock(c) {
    if (!c.coupon_code || (c.price_after_coupon == null && c.total_after_coupon == null)) return null;
    var b = el("div", "pw-coupon");
    var head = el("div", "pw-coupon-head");
    head.appendChild(el("span", "pw-coupon-code", c.coupon_code));
    head.appendChild(el("span", null, "купон −" + (c.coupon_percent || 5) + " %"));
    b.appendChild(head);
    var useTotal = c.total_after_coupon != null && c.total != null;
    var row = el("div", "pw-coupon-row");
    var before = el("s", "pw-coupon-before", money(useTotal ? c.total : (c.unit_price != null ? c.unit_price : c.price)));
    before.setAttribute("aria-label", "без купона " + before.textContent);
    row.appendChild(before);
    row.appendChild(el("span", "pw-coupon-arrow", "→"));
    row.appendChild(el("b", "pw-coupon-after", money(useTotal ? c.total_after_coupon : c.price_after_coupon)));
    if (!useTotal && c.unit) row.appendChild(el("span", "pw-card-unit", String(c.unit)));
    b.appendChild(row);
    return b;
  }
  function buildCard(c, idx, count) {
    var card = el("article", "pw-card");
    if (count === 2) card.appendChild(el("div", "pw-card-tag", "Вариант " + (idx + 1)));
    card.appendChild(el("div", "pw-card-name", cardField(c, ["name", "display_name", "title"]) || "Позиция каталога"));
    var art = cardField(c, ["article", "vendor_code", "vendorCode"]);
    if (!art && c.offer_id) art = "ID Store " + c.offer_id;
    if (art) card.appendChild(el("div", "pw-card-art", "Артикул " + art));
    var priceBox = el("div", "pw-card-price");
    var unitPrice = c.unit_price != null ? c.unit_price : c.price;
    var qty = c.quantity;
    // The API sends unit as "за единицу" / "за комплект" / "за пакет на 30".
    var unit = String(c.unit || c.unit_label || (c.price_unit === "per_pack" ? "за комплект" : "за единицу"));
    var hasZa = /^за\s/.test(unit);
    var priced = hasPrice(c);
    if (!priced) {
      priceBox.appendChild(el("div", "pw-card-onreq", "Цена по запросу"));
    } else if (qty && c.total != null) {
      priceBox.appendChild(el("div", "pw-card-total", money(c.total)));
      if (+qty > 1) {
        // «2 715,30 ₽ × 50 = 135 765,00 ₽»: the sum is computed by the server, the line only shows it
        priceBox.appendChild(el("div", "pw-card-calc", money(unitPrice) + " × " + qty + " = " + money(c.total)));
      } else if (!/^пакет/.test(covers(c))) {
        priceBox.appendChild(el("div", "pw-card-unit", hasZa ? money(unitPrice) + " " + unit : money(unitPrice) + " за " + unit));
      }
    } else {
      priceBox.appendChild(el("div", "pw-card-total", money(unitPrice)));
      priceBox.appendChild(el("div", "pw-card-unit", hasZa ? unit : "за " + unit));
    }
    card.appendChild(priceBox);
    var cb = couponBlock(c);
    if (cb) card.appendChild(cb);
    var cov = covers(c);
    if (cov) card.appendChild(el("div", "pw-card-covers", cov));
    var bn = buyerShort(c.buyer_note);
    if (bn) {
      var bnEl = el("div", "pw-card-buyer", bn);
      bnEl.title = String(c.buyer_note);
      card.appendChild(bnEl);
    }
    // Stock rule of the shop owner, applied by the server: priced = «в наличии», no price = only via a manager.
    var canBuy = c.can_buy != null ? !!c.can_buy : priced;
    var avail = c.availability || (canBuy ? "в наличии" : "цена по запросу · только через менеджера");
    card.appendChild(el("div", "pw-card-avail" + (canBuy ? "" : " pw-na"), cap(avail)));
    var url = canBuy ? (c.buy_url || cardField(c, ["url", "shop_url", "store_url"])) : cardField(c, ["url", "shop_url", "store_url"]);
    if (url && /^https?:\/\//i.test(url)) {
      var a = el("a", "pw-card-link" + (canBuy ? " pw-buy" : ""), canBuy ? "Купить на Store ↗" : "Открыть на Store ↗");
      a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
      card.appendChild(a);
    }
    return card;
  }
  function covers(c) { return c.covers_text ? String(c.covers_text) : coversText(c); }

  // Source chip label by the kind of the source id (app/agent/tools.py, app/agent/checker.py Seen.add_source).
  function sourceView(s) {
    if (typeof s === "string") s = { title: s, url: /^https?:/.test(s) ? s : "" };
    var id = String(s.id || "");
    var title = s.title || s.name || id || "Источник";
    if (/^kbm:/.test(id) || s.kind === "manager") {
      var d = /\d{4}-\d{2}-\d{2}/.exec(title);
      return { title: "Ответ менеджера" + (d ? " от " + dateRu(d[0]) : ""), url: s.url, kind: "mgr" };
    }
    if (/^card:/.test(id)) return { title: "Карточка товара на Store", url: s.url, kind: "card" };
    return { title: title, url: s.url, kind: /^kb:/.test(id) ? "kb" : "other" };
  }

  function isOpLabel(t) { return OP_LABELS.indexOf(String(t)) >= 0; }
  function renderAnswer(m, ans, steps, ms) {
    var meta = el("div", "pw-meta");
    if (steps && steps.length) meta.appendChild(buildStepsToggle(steps, ms != null));
    if (ms != null && isFinite(ms)) {
      // speed is the shop owner's main pain (a manager answers in about 2 minutes): the answer time from `done`
      var t = el("span", "pw-time");
      t.appendChild(svg(ICON.bolt));
      t.appendChild(el("span", null, "ответ за " + fmtMs(ms)));
      meta.appendChild(t);
    }
    if (meta.firstChild) m.appendChild(meta);
    if (ans.text) m.appendChild(renderText(ans.text));
    var cards = (ans.cards || []).filter(function (c) { return c && typeof c === "object"; });
    if (cards.length) {
      var box = el("div", "pw-cards" + (cards.length === 2 ? " pw-two" : ""));
      cards.forEach(function (c, i) { box.appendChild(buildCard(c, i, cards.length)); });
      m.appendChild(box);
      if (cards.length === 2 && window.innerWidth > 600) root.classList.add("pw-wide");
    }
    // coupon given in the answer with no priced card to show it on
    if (ans.coupon && ans.coupon.code && !ans.kp_url && !cards.some(function (c) { return c.coupon_code; })) {
      var cp = el("div", "pw-coupon pw-coupon-solo");
      var ch = el("div", "pw-coupon-head");
      ch.appendChild(el("span", "pw-coupon-code", ans.coupon.code));
      ch.appendChild(el("span", null, "купон −" + (ans.coupon.percent || 5) + " % · введите при оформлении заказа"));
      cp.appendChild(ch);
      m.appendChild(cp);
    }
    var sources = ans.sources || [];
    if (sources.length) {
      var sb = el("div", "pw-sources");
      sb.appendChild(el("span", "pw-sources-label", "Источник:"));
      var seen = {};
      sources.forEach(function (raw) {
        var s = sourceView(raw);
        var key = s.title + "|" + (s.url || "");
        if (seen[key]) return;
        seen[key] = 1;
        var chip;
        if (s.url && /^https?:\/\//i.test(s.url)) {
          chip = el("a", "pw-chip"); chip.href = s.url; chip.target = "_blank"; chip.rel = "noopener noreferrer";
          chip.title = s.url;
        } else {
          chip = el("span", "pw-chip");
        }
        if (s.kind === "mgr") chip.className += " pw-chip-mgr";
        if (s.kind === "card") chip.className += " pw-chip-card";
        chip.appendChild(svg(s.kind === "mgr" ? ICON.note : ICON.link));
        chip.appendChild(el("span", null, s.title));
        sb.appendChild(chip);
      });
      m.appendChild(sb);
    }
    if (ans.kp_url) {
      var f = el("a", "pw-file");
      var ku = String(ans.kp_url);
      f.href = /^https?:/i.test(ku) ? ku : ku.charAt(0) === "/" ? API + ku : API + "/" + ku;
      f.target = "_blank"; f.rel = "noopener";
      f.appendChild(el("div", "pw-file-ico", "PDF"));
      var ft = el("div");
      ft.appendChild(el("div", "pw-file-name", "Черновик КП (PDF)"));
      ft.appendChild(el("div", "pw-file-sub", "Менеджер проверит и пришлёт финальную версию"));
      if (ans.coupon && ans.coupon.code) {
        ft.appendChild(el("div", "pw-file-coupon", "Купон " + ans.coupon.code + " применён: −" + (ans.coupon.percent || 5) + " % в КП"));
      }
      f.appendChild(ft);
      m.appendChild(f);
    }
    if (ans.handoff) {
      var n = el("div", "pw-notice");
      n.appendChild(svg(ICON.headset));
      n.appendChild(el("div", null, "Диалог у оператора. Его ответ появится здесь."));
      m.appendChild(n);
    }
    var qr = (ans.quick_replies || []).slice();
    // low confidence: the operator is always one click away (the server adds the button; keep it if it did not)
    if (ans.confidence === "low" && !ans.handoff && !qr.some(isOpLabel)) qr.push(OP_LABELS[0]);
    if (ans.confidence === "low") m.classList.add("pw-low");
    if (qr.length) {
      var q = el("div", "pw-qr");
      qr.forEach(function (t) {
        var op = isOpLabel(t);
        var b = el("button", op ? "pw-qr-op" : null, t);
        b.type = "button";
        b.addEventListener("click", function () { if (busy) return; if (op) callOperator(); else send(t); });
        q.appendChild(b);
      });
      m.appendChild(q);
    }
  }

  function retireQuickReplies() {
    Array.prototype.forEach.call(log.querySelectorAll(".pw-qr"), function (q) { q.remove(); });
  }

  // ---------- transport ----------
  function parseSSE(block) {
    var ev = "message", data = [];
    block.split("\n").forEach(function (line) {
      if (line.indexOf("event:") === 0) ev = line.slice(6).trim();
      else if (line.indexOf("data:") === 0) data.push(line.slice(5).replace(/^ /, ""));
    });
    if (!data.length) return null;
    var payload;
    try { payload = JSON.parse(data.join("\n")); } catch (e) { payload = { text: data.join("\n") }; }
    if (ev === "message" && payload && payload.type) ev = payload.type;
    return { event: ev, data: payload };
  }

  function streamChat(body, onEvent, signal, onActivity) {
    return fetch(API + "/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
      body: JSON.stringify(body),
      signal: signal
    }).then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      if (!res.body || !res.body.getReader) throw new Error("no stream");
      var reader = res.body.getReader();
      var dec = new TextDecoder();
      var buf = "";
      function pump() {
        return reader.read().then(function (r) {
          onActivity();
          if (r.done) {
            if (buf.trim()) { var ev = parseSSE(buf.replace(/\r/g, "")); if (ev) onEvent(ev.event, ev.data); }
            return;
          }
          buf += dec.decode(r.value, { stream: true }).replace(/\r/g, "");
          var i;
          while ((i = buf.indexOf("\n\n")) >= 0) {
            var block = buf.slice(0, i); buf = buf.slice(i + 2);
            var e = parseSSE(block);
            if (e) onEvent(e.event, e.data);
          }
          return pump();
        });
      }
      return pump();
    });
  }

  function loadMock() {
    if (window.PodborMock) return Promise.resolve();
    if (mockReady) return mockReady;
    mockReady = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = BASE + "mock.js";
      s.onload = function () { resolve(); };
      s.onerror = function () { reject(new Error("mock.js not loaded")); };
      document.head.appendChild(s);
    });
    return mockReady;
  }

  // ---------- one turn ----------
  function send(text) {
    text = String(text || "").trim();
    if (!text || busy) return;
    lastMessage = text;
    serverCount++; // the server stores the client message at the start of the turn
    retireQuickReplies();
    var oldErr = log.querySelector(".pw-error");
    if (oldErr) oldErr.remove();
    addUser(text);
    runTurn(text);
  }

  function runTurn(text) {
    setBusy(true);
    var m = el("div", "pw-msg pw-msg-agent");
    var live = el("div", "pw-steps-live");
    var thinking = el("div", "pw-step-line pw-run");
    thinking.appendChild(el("span", "pw-dot"));
    thinking.appendChild(el("span", null, "Читаю запрос"));
    live.appendChild(thinking);
    m.appendChild(live);
    log.appendChild(m);
    scrollDown();

    var steps = [];
    var answer = null;
    var streamText = "";
    var streamNode = null;
    var finished = false;
    var doneMs = null;
    var t0 = Date.now();
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = null;
    function arm() {
      clearTimeout(timer);
      timer = setTimeout(function () { if (ctrl) ctrl.abort(); fail("timeout"); }, IDLE_TIMEOUT_MS);
    }

    function onEvent(ev, d) {
      if (finished) return;
      arm();
      if (ev === "step") {
        // The first step carries the dialog id: keep it now, so a reload during turn 1 restores the dialog.
        if (d && d.dialog_id && d.dialog_id !== dialogId) { dialogId = d.dialog_id; store("set", KEY, dialogId); }
        if (d && d.tool === "start") {
          // the first reaction comes from the server at once, before any model call: show its human line
          if (d.label && thinking.lastChild) thinking.lastChild.textContent = d.label;
          return;
        }
        if (!d) return;
        steps.push(d);
        // the first reaction line stays as done; a «next step» placeholder goes away when the step arrives
        Array.prototype.forEach.call(live.querySelectorAll(".pw-run"), function (x) {
          if (x === thinking) { x.classList.remove("pw-run"); x.classList.add("pw-done"); } else x.remove();
        });
        var line = el("div", "pw-step-line pw-done");
        line.appendChild(el("span", "pw-dot"));
        line.appendChild(el("span", null, d.label || stepPhrase(d)));
        live.appendChild(line);
        var next = el("div", "pw-step-line pw-run");
        next.appendChild(el("span", "pw-dot"));
        next.appendChild(el("span", null, "Думаю над следующим шагом"));
        live.appendChild(next);
        scrollDown();
      } else if (ev === "delta" || ev === "token") {
        streamText += d.text || d.delta || "";
        if (!streamNode) { streamNode = el("div", "pw-text"); m.appendChild(streamNode); }
        streamNode.textContent = streamText;
        scrollDown();
      } else if (ev === "answer") {
        answer = d || {};
      } else if (ev === "done") {
        if (d && d.dialog_id) { dialogId = d.dialog_id; store("set", KEY, dialogId); }
        doneMs = d && d.ms != null ? +d.ms : null;
        finish();
      } else if (ev === "error") {
        fail("server", d && (d.message || d.error || d.text));
      }
    }

    function finish() {
      if (finished) return;
      if (!answer) { fail("empty"); return; }
      finished = true;
      clearTimeout(timer);
      live.remove();
      if (streamNode) streamNode.remove();
      if (answer.dialog_id && !dialogId) { dialogId = answer.dialog_id; store("set", KEY, dialogId); }
      renderAnswer(m, answer, steps, doneMs != null ? doneMs : Date.now() - t0);
      if (!answer.pending) serverCount++;
      setBusy(false);
      if (answer.handoff) enterHandoff();
      else if (answer.pending) { waitState = "pending"; store("set", PENDING_KEY, "1"); startPoll(); }
      // Keep the start of the new answer in view when it is long.
      var top = m.offsetTop - log.offsetTop - 8;
      log.scrollTop = m.offsetHeight > log.clientHeight ? top : log.scrollHeight;
    }

    function fail(kind, msg) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      if (!steps.length && !streamNode) m.remove();
      else { live.remove(); if (steps.length) m.insertBefore(buildStepsToggle(steps), m.firstChild); }
      var box = el("div", "pw-error");
      var txt = kind === "timeout" ? "Агент не ответил за " + Math.round(IDLE_TIMEOUT_MS / 1000) + " с."
        : kind === "empty" ? "Ответ не пришёл целиком."
        : "Не удалось получить ответ" + (msg ? ": " + short(msg, 80) : ".");
      box.appendChild(el("span", null, txt));
      var r = el("button", null, "Повторить");
      r.type = "button";
      r.addEventListener("click", function () { box.remove(); runTurn(text); });
      box.appendChild(r);
      log.appendChild(box);
      scrollDown();
      setBusy(false);
      r.focus();
    }

    var body = { dialog_id: dialogId || null, message: text, page_url: location.href };
    arm();
    var p = MOCK
      ? loadMock().then(function () { return window.PodborMock.chat(body, onEvent); })
      : streamChat(body, onEvent, ctrl && ctrl.signal, arm);
    p.then(function () { if (!finished) finish(); }, function (err) {
      if (!finished) fail("network", err && err.name === "AbortError" ? null : (err && err.message));
    });
  }

  // ---------- «Позвать оператора» ----------
  // POST /api/dialogs/{id}/operator (app/api/main.py): the dialog goes to the manager queue at once, no model call.
  // With no dialog yet, the same words go through the chat: the server sees them and hands over with no model call.
  function updateOp() {
    var wait = waitState === "handoff";
    root.classList.toggle("pw-handoff", wait);
    opBtn.disabled = busy || wait;
    opTxt.textContent = wait ? "Оператор подключён" : "Позвать оператора";
    opState.textContent = wait ? "ответ придёт в этот чат" : "";
  }
  function enterHandoff() {
    waitState = "handoff";
    updateOp();
    startPoll();
  }
  function callOperator() {
    if (busy || waitState === "handoff") return;
    retireQuickReplies();
    var oldErr = log.querySelector(".pw-error");
    if (oldErr) oldErr.remove();
    if (!dialogId) { send(OP_LABELS[0]); return; }
    clearEmpty();
    setBusy(true);
    var m = el("div", "pw-msg pw-msg-agent");
    var line = el("div", "pw-step-line pw-run");
    line.appendChild(el("span", "pw-dot"));
    line.appendChild(el("span", null, "Передаю диалог оператору"));
    m.appendChild(line);
    log.appendChild(m);
    scrollDown();
    var t0 = Date.now();
    var id = dialogId;
    var p = MOCK
      ? loadMock().then(function () { return window.PodborMock.operator(id); })
      : fetch(API + "/api/dialogs/" + encodeURIComponent(id) + "/operator", { method: "POST" }).then(function (r) {
          if (r.status === 404) return null;
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        });
    p.then(function (out) {
      m.remove();
      setBusy(false);
      if (!out) { dialogId = null; store("del", KEY); send(OP_LABELS[0]); return; }
      var a = el("div", "pw-msg pw-msg-agent");
      renderAnswer(a, out, [], Date.now() - t0);
      log.appendChild(a);
      serverCount++; // the server stores the confirmation as an agent message
      enterHandoff();
      scrollDown();
    }, function (err) {
      m.remove();
      setBusy(false);
      var box = el("div", "pw-error");
      box.appendChild(el("span", null, "Не удалось позвать оператора" + (err && err.message ? ": " + short(err.message, 60) : ".")));
      var r = el("button", null, "Повторить");
      r.type = "button";
      r.addEventListener("click", function () { box.remove(); callOperator(); });
      box.appendChild(r);
      log.appendChild(box);
      scrollDown();
    });
  }

  // ---------- restore ----------
  function restore() {
    if (restored) return Promise.resolve();
    restored = true;
    if (!dialogId) { showEmpty(); return Promise.resolve(); }
    var get = MOCK
      ? loadMock().then(function () { return window.PodborMock.getDialog(dialogId); })
      : fetch(API + "/api/dialogs/" + encodeURIComponent(dialogId)).then(function (r) {
          if (r.status === 404) return null;
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        });
    return get.then(function (d) {
      if (!d) { dialogId = null; store("del", KEY); showEmpty(); return; }
      var msgs = d.messages || [];
      // Steps carry a turn number; the k-th agent answer gets the k-th group of steps.
      var groups = [], byTurn = {};
      (d.steps || []).forEach(function (s) {
        if (s.tool === "start") return;
        var t = s.turn != null ? s.turn : 0;
        if (!byTurn[t]) { byTurn[t] = []; groups.push(t); }
        byTurn[t].push(s);
      });
      groups.sort(function (a, b) { return a - b; });
      var turn = 0;
      msgs.forEach(function (msg) {
        var role = msg.role;
        var txt = msg.text || msg.content || "";
        if (role === "user" || role === "client") { addUser(txt); }
        else if (role === "manager") { addManager(txt); }
        else if (role === "assistant" || role === "agent") {
          var ans = msg.rendered || msg.answer || msg;
          if (!ans.text) ans = Object.assign({}, ans, { text: txt });
          var st = msg.steps || byTurn[groups[turn]] || [];
          var m = el("div", "pw-msg pw-msg-agent");
          renderAnswer(m, ans, st);
          log.appendChild(m);
          turn++;
        }
      });
      // Only the last answer keeps live quick replies.
      var qrs = log.querySelectorAll(".pw-qr");
      for (var i = 0; i < qrs.length - 1; i++) qrs[i].remove();
      if (!msgs.length) showEmpty();
      serverCount = msgs.length;
      var status = (d.dialog && d.dialog.status) || d.status;
      var last = msgs[msgs.length - 1];
      if (status === "handoff") { waitState = "handoff"; updateOp(); }
      else if (store("get", PENDING_KEY)) waitState = "pending";
      else if (last && (last.role === "user" || last.role === "client")) {
        // the page was reloaded during a turn: the answer is still on its way
        waitState = "turn";
        var w = el("div", "pw-step-line pw-run pw-waiting");
        w.appendChild(el("span", "pw-dot"));
        w.appendChild(el("span", null, "Ответ готовится"));
        log.appendChild(w);
      }
      scrollDown();
      startPoll();
    }).catch(function () {
      showEmpty();
    });
  }

  // ---------- manager reply after a hand-off ----------
  // Polls GET /api/dialogs/{id} every 5 s, only while the panel is open and a manager reply is due.
  function fetchDialog(id) {
    if (MOCK) return loadMock().then(function () { return window.PodborMock.getDialog(id); });
    return fetch(API + "/api/dialogs/" + encodeURIComponent(id)).then(function (r) {
      if (r.status === 404) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  function stopPoll() { clearTimeout(pollTimer); pollTimer = null; }
  function startPoll() {
    stopPoll();
    if (!waitState || !dialogId || !root.classList.contains("pw-open")) return;
    pollTimer = setTimeout(pollOnce, POLL_MS);
  }
  function pollOnce() {
    pollTimer = null;
    if (!waitState || !dialogId || !root.classList.contains("pw-open")) return;
    if (busy || document.hidden) { startPoll(); return; }
    var id = dialogId;
    fetchDialog(id).then(function (d) {
      if (!d || id !== dialogId || busy) return;
      var msgs = d.messages || [];
      var fresh = msgs.slice(serverCount);
      var got = false;
      fresh.forEach(function (msg) {
        var txt = msg.text || msg.content || "";
        if (msg.role === "manager") { addManager(txt); got = true; }
        else if (msg.role === "assistant" || msg.role === "agent") {
          // assist mode: the manager approved the agent draft and sent it; "turn": the answer of a reloaded turn
          var m = el("div", "pw-msg pw-msg-agent");
          if (waitState !== "turn") {
            var role = el("div", "pw-role");
            role.appendChild(svg(ICON.person));
            role.appendChild(el("span", null, "Менеджер"));
            m.appendChild(role);
          }
          var ans = msg.rendered || msg;
          if (!ans.text) ans = Object.assign({}, ans, { text: txt });
          renderAnswer(m, ans, []);
          log.appendChild(m);
          got = true;
        }
      });
      if (msgs.length > serverCount) serverCount = msgs.length;
      if (got) {
        scrollDown();
        if (waitState === "pending") { store("del", PENDING_KEY); }
      }
      var status = (d.dialog && d.dialog.status) || d.status;
      if (waitState === "handoff" && status && status !== "handoff") waitState = null;
      if ((waitState === "pending" || waitState === "turn") && got) waitState = null;
      if (!waitState) Array.prototype.forEach.call(log.querySelectorAll(".pw-waiting"), function (x) { x.remove(); });
      updateOp();
    }).catch(function () { /* network blip: try again on the next tick */ }).then(startPoll);
  }

  function reset() {
    if (busy) return;
    stopPoll();
    waitState = null;
    updateOp();
    serverCount = 0;
    store("del", PENDING_KEY);
    dialogId = null;
    restored = true;
    store("del", KEY);
    if (MOCK && window.PodborMock && window.PodborMock.reset) window.PodborMock.reset();
    log.textContent = "";
    root.classList.remove("pw-wide");
    showEmpty();
    input.value = "";
    input.focus();
  }

  function open() {
    root.classList.add("pw-open");
    var p = restore();
    if (restored) startPoll();
    setTimeout(function () { if (!busy) input.focus(); }, 0);
    return p;
  }
  function close() {
    root.classList.remove("pw-open");
    stopPoll();
    launcher.focus();
  }

  // ---------- events ----------
  launcher.addEventListener("click", open);
  closeBtn.addEventListener("click", close);
  opBtn.addEventListener("click", callOperator);
  newBtn.addEventListener("click", reset);
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var t = input.value;
    if (!t.trim() || busy) return;
    input.value = "";
    autosize();
    send(t);
  });
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit", { cancelable: true }));
    }
  });
  panel.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { close(); return; }
    // On a phone the panel covers the page: keep Tab inside it.
    if (e.key !== "Tab" || window.innerWidth > 600) return;
    var f = Array.prototype.filter.call(panel.querySelectorAll("button, a[href], textarea, input"), function (x) {
      return !x.disabled && x.offsetParent !== null;
    });
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  window.PodborWidget = {
    open: open,
    close: close,
    reset: reset,
    send: function (text) { return open().then(function () { send(text); }); }
  };

  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
  // A dialog in this tab survives a reload: reopen it.
  if (dialogId) {
    var reopen = function () { open(); };
    if (document.body) reopen(); else document.addEventListener("DOMContentLoaded", reopen);
  }
})();
