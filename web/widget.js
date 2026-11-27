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
  var TITLE = script.getAttribute("data-title") || "Помощник Store";
  var BASE = script.src ? script.src.replace(/[?#].*$/, "").replace(/[^/]*$/, "") : "";
  // cache busting: the page loads widget.js?v=<WEB_VERSION>; the CSS and mock.js get the same version
  var VER = ((script.src || "").match(/[?&]v=([^&#]+)/) || [])[1] || "";
  function withV(u) { return VER ? u + (u.indexOf("?") < 0 ? "?" : "&") + "v=" + VER : u; }
  var MOCK = /[?&]mock=1\b/.test(location.search);
  // ?mock=1&scene=<n>: jump to scene n of the video storyboard (rehearsal with no model)
  var SCENE = MOCK ? +((/[?&]scene=(\d+)/.exec(location.search) || [])[1] || 0) : 0;
  var KEY = MOCK ? "podbor.mock.dialog_id" : "podbor.dialog_id";
  var IDLE_TIMEOUT_MS = 60000;
  var POLL_MS = 5000; // hand-off: how often the widget asks for a manager reply
  var PENDING_KEY = KEY + ".pending";
  var DKEY = KEY + ".key";    // per-dialog secret of the public dialog view (dialog_key)
  var CODE_KEY = KEY + ".code"; // hand-off reason code, for the status strip after a reload
  var OP_LABELS = ["Позвать оператора", "Call an operator"]; // app/agent/policy.py OPERATOR_BUTTON(_EN)
  // hand-off reason codes (app/agent/policy.py HANDOFF_CODES), worded for the client
  var REASON_RU = {
    no_price: "цены нет на сайте", not_in_catalog: "продукта нет в каталоге", special_terms: "особые условия",
    tender: "закупка по тендеру", documents: "нужны документы", client_request: "вы позвали оператора",
    low_confidence: "нужна проверка человеком", checker_fallback: "нужна проверка человеком",
    model_unavailable: "ответит человек", not_in_feed: "нет в прайс-фиде"
  };
  // hand-off strip: a code with its own sentence for the client (app/agent/policy.py HANDOFF_CODES)
  var HANDOFF_STRIP = { not_in_feed: "Этого товара нет в прайс-фиде, цену уточнит менеджер" };
  var PATH_RU = {
    fast_exact: "быстрый путь, без модели", fast_kb: "быстрый путь, без модели", fast_operator: "быстрый путь, без модели",
    fast_refuse: "быстрый путь, без модели", spec: "сверка списка кодом, без модели", spec_kp: "КП по списку, без модели",
    spec_edit: "правка списка кодом, без модели", spec_answer: "уточнение списка кодом, без модели", spec_clarify: "уточнение списка кодом, без модели",
    one_call: "один вызов модели", multi: "несколько шагов модели", no_model: "без модели"
  };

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
    bolt: "M13 3L5 14h6l-1 7 8-11h-6z",
    clock: "M12 7v5l3 2|M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"
  };
  // «История диалогов»: the list lives in localStorage of this browser only (id, key, first message, time, marks)
  function lstore(op, k, v) {
    try {
      if (op === "get") return window.localStorage.getItem(k);
      if (op === "set") window.localStorage.setItem(k, v);
      if (op === "del") window.localStorage.removeItem(k);
    } catch (e) { /* storage blocked: no history, the widget still works */ }
    return null;
  }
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
  // who made the step: «код» (prefetch, fast path, check) or «модель» (a tool call the model chose)
  function stepBy(s) {
    if (s.by === "code" || s.by === "model") return s.by;
    var a = s.args;
    if (a && typeof a === "object" && a._by) return a._by === "code" ? "code" : "model";
    var t = String(s.tool || "");
    return /^(start|checker|guard|operator|aborted)$/.test(t) || /^fast_/.test(t) ? "code" : "model";
  }
  function byTag(s) {
    var b = stepBy(s);
    var t = el("span", "pw-by pw-by-" + b, b === "code" ? "код" : "модель");
    t.title = b === "code" ? "шаг сделал код, без модели" : "шаг выбрала модель";
    return t;
  }
  function stepTech(s) {
    var a = s.args;
    var txt;
    if (a && typeof a === "object" && a._by) { a = Object.assign({}, a); delete a._by; }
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
  // one name for both uses: choice before the purchase and questions after it (keys, documents, order status)
  launcher.appendChild(el("span", null, "Помощник Store"));

  var panel = el("section", "pw-panel");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", TITLE);
  var head = el("div", "pw-head");
  var av = el("div", "pw-avatar"); av.appendChild(svg(ICON.bot));
  var ht = el("div", "pw-head-text");
  ht.appendChild(el("div", "pw-title", TITLE));
  // short enough for the 360 px panel; the bot avatar and the first answer say it is an AI assistant
  var sub = el("div", "pw-sub", "Подбор, цены, ключи и документы");
  sub.title = "ИИ-ассистент магазина: подбор и цены до покупки, ключи и документы после неё";
  ht.appendChild(sub);
  // the model contour of the dialog (app/agent/llm_contour.py): shown only when the server offers more than one
  var cBtn = el("button", "pw-contour");
  cBtn.type = "button"; cBtn.hidden = true;
  cBtn.setAttribute("aria-haspopup", "true"); cBtn.setAttribute("aria-expanded", "false");
  ht.appendChild(cBtn);
  var cMenu = el("div", "pw-cmenu");
  cMenu.hidden = true;
  var newBtn = el("button", "pw-icon-btn");
  newBtn.type = "button"; newBtn.title = "Новый диалог"; newBtn.setAttribute("aria-label", "Новый диалог");
  newBtn.appendChild(svg(ICON.plus)); newBtn.appendChild(el("span", "pw-newtxt", "Новый диалог"));
  var closeBtn = el("button", "pw-icon-btn");
  closeBtn.type = "button"; closeBtn.setAttribute("aria-label", "Свернуть чат");
  closeBtn.appendChild(svg(ICON.close));
  var histBtn = el("button", "pw-icon-btn pw-hist-btn");
  histBtn.type = "button"; histBtn.title = "История диалогов"; histBtn.setAttribute("aria-label", "История диалогов");
  histBtn.setAttribute("aria-expanded", "false");
  histBtn.appendChild(svg(ICON.clock));
  head.appendChild(av); head.appendChild(ht); head.appendChild(histBtn); head.appendChild(newBtn); head.appendChild(closeBtn);
  head.appendChild(cMenu);

  // the history panel: in place of the log and the input while it is open
  var hist = el("div", "pw-hist");
  hist.setAttribute("role", "region"); hist.setAttribute("aria-label", "История диалогов");
  var histTop = el("div", "pw-hist-top");
  var histBack = el("button", "pw-hist-back", "← Назад");
  histBack.type = "button";
  histTop.appendChild(histBack);
  histTop.appendChild(el("span", "pw-hist-title", "История диалогов"));
  var histList = el("ul", "pw-hist-list");
  var histEmpty = el("div", "pw-hist-empty", "Пока один диалог");
  var histFoot = el("div", "pw-hist-foot");
  var histClear = el("button", "pw-hist-clear", "Очистить историю");
  histClear.type = "button";
  histFoot.appendChild(el("span", "pw-hist-note", "Список хранится только в этом браузере."));
  histFoot.appendChild(histClear);
  hist.appendChild(histTop); hist.appendChild(histList); hist.appendChild(histEmpty); hist.appendChild(histFoot);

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
  // after a hand-off: a compact status strip in place of the button; the client can keep writing
  var hoBar = el("div", "pw-ho");
  hoBar.hidden = true;
  hoBar.setAttribute("role", "status");
  hoBar.appendChild(svg(ICON.headset));
  var hoText = el("div", "pw-ho-text");
  var hoMain = el("div", "pw-ho-main");
  hoText.appendChild(hoMain);
  hoText.appendChild(el("div", "pw-ho-sub", "Можно писать дальше: оператор видит весь диалог."));
  hoBar.appendChild(hoText);
  hoBar.appendChild(el("span", "pw-ho-pulse"));
  composer.appendChild(opBar);
  composer.appendChild(hoBar);
  composer.appendChild(form);
  composer.appendChild(el("div", "pw-foot", "Цены и наличие по фиду Store. КП проверяет менеджер."));

  panel.appendChild(head); panel.appendChild(hist); panel.appendChild(log); panel.appendChild(composer);
  root.appendChild(launcher); root.appendChild(panel);

  function mount() {
    if (!document.querySelector('link[data-podbor-css]')) {
      var css = document.createElement("link");
      css.rel = "stylesheet"; css.href = withV(BASE + "widget.css"); css.setAttribute("data-podbor-css", "");
      document.head.appendChild(css);
    }
    document.body.appendChild(root);
    if (MOCK && !document.querySelector(".pw-mock-badge")) {
      // canned answers, no server: the jury and the demo video must never take this for the product
      var mb = el("div", "pw-mock-badge", "ДЕМО-РЕЖИМ БЕЗ СЕРВЕРА");
      mb.setAttribute("role", "status");
      document.body.appendChild(mb);
    }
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
  var dialogKey = store("get", DKEY);
  var handoffCode = store("get", CODE_KEY);
  var retried = {};         // client texts already resent by «Повторить вопрос» (once per message)
  var managerSeen = false;  // a manager message is in the log

  // The server returns `dialog_key` in the first step and in `done`; the public dialog view and the operator
  // call send it back as the header X-Dialog-Key. With no key (older server) the calls go without it.
  function keepKey(d) {
    if (d && d.dialog_key && d.dialog_key !== dialogKey) { dialogKey = String(d.dialog_key); store("set", DKEY, dialogKey); histAdd(); }
  }

  // ---------- «История диалогов» (localStorage of this browser; nothing new goes to the server) ----------
  var HIST_KEY = KEY + ".history";
  var HIST_MAX = 20;
  var firstText = null;   // the first client message of the dialog that has no id yet
  function histRead() {
    try {
      var a = JSON.parse(lstore("get", HIST_KEY) || "[]");
      return Array.isArray(a) ? a.filter(function (x) { return x && typeof x.id === "string"; }) : [];
    } catch (e) { return []; }
  }
  function histWrite(a) {
    a.sort(function (x, y) { return (y.ts || 0) - (x.ts || 0); });
    lstore("set", HIST_KEY, JSON.stringify(a.slice(0, HIST_MAX)));
  }
  // adds the current dialog (or updates its key); the first message comes from the send or from the log
  function histAdd() {
    if (!dialogId) return;
    var a = histRead();
    var e = a.filter(function (x) { return x.id === dialogId; })[0];
    if (!e) {
      var b = log.querySelector(".pw-msg-user .pw-bubble");
      var t = firstText || (b ? b.textContent : "");
      if (!t) return;
      e = { id: dialogId, first: short(String(t).replace(/\s+/g, " ").trim(), 60), ts: Date.now() };
      a.push(e);
    }
    if (dialogKey) e.key = dialogKey;
    histWrite(a);
  }
  // marks the widget already knows: «КП» (a КП link was shown), «менеджер» (hand-off)
  function histMark(k) {
    if (!dialogId) return;
    var a = histRead();
    var e = a.filter(function (x) { return x.id === dialogId; })[0];
    if (!e || e[k]) return;
    e[k] = true;
    histWrite(a);
  }
  function histWhen(ts) {
    var d = new Date(ts || 0);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return p(d.getDate()) + "." + p(d.getMonth() + 1) + "." + d.getFullYear() + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function histRender() {
    var a = histRead();
    histList.textContent = "";
    a.forEach(function (e) {
      var li = el("li");
      var b = el("button", "pw-hist-row");
      b.type = "button";
      if (e.id === dialogId) b.classList.add("pw-hist-cur");
      b.appendChild(el("span", "pw-hist-first", e.first || "Диалог"));
      var meta = el("span", "pw-hist-meta");
      meta.appendChild(el("span", "pw-hist-time", histWhen(e.ts)));
      if (e.id === dialogId) meta.appendChild(el("span", "pw-hist-tag pw-hist-tag-cur", "открыт"));
      if (e.kp) meta.appendChild(el("span", "pw-hist-tag", "КП"));
      if (e.mgr) meta.appendChild(el("span", "pw-hist-tag", "менеджер"));
      b.appendChild(meta);
      b.addEventListener("click", function () { histOpen(e); });
      li.appendChild(b);
      histList.appendChild(li);
    });
    var others = a.filter(function (e) { return e.id !== dialogId; }).length;
    histEmpty.hidden = others > 0;
    histClear.hidden = !a.length;
  }
  function histShow() {
    if (busy) return;
    closeContourMenu();
    histAdd();
    histRender();
    root.classList.add("pw-histopen");
    histBtn.setAttribute("aria-expanded", "true");
    histBack.focus();
  }
  function histHide() {
    if (!root.classList.contains("pw-histopen")) return;
    root.classList.remove("pw-histopen");
    histBtn.setAttribute("aria-expanded", "false");
    histBtn.focus();
  }
  // opens a dialog of the list exactly as a page reload of that dialog would: the same restore()
  function histOpen(e) {
    if (busy) return;
    if (e.id === dialogId) { histHide(); return; }
    histAdd();
    clearDialog();
    dialogId = e.id; store("set", KEY, dialogId);
    dialogKey = e.key || null;
    if (dialogKey) store("set", DKEY, dialogKey);
    restored = false;
    log.textContent = "";
    root.classList.remove("pw-histopen");
    histBtn.setAttribute("aria-expanded", "false");
    restore().then(function () {
      // the server refused the dialog (no key or no dialog): it leaves the list of this browser
      if (!dialogId) histWrite(histRead().filter(function (x) { return x.id !== e.id; }));
      input.focus();
    });
  }
  function histClearAll() {
    lstore("del", HIST_KEY);
    histRender();
    histBack.focus();
  }
  function keyHeaders(h) {
    h = h || {};
    if (dialogKey) h["X-Dialog-Key"] = dialogKey;
    return h;
  }

  // ---------- model contour: «Контур: облако (демо) ▾» ----------
  // The choice is made before the first message (or by «Новый диалог») and is fixed for the dialog on the server.
  var CKEY = KEY + ".contour";
  var CONTOUR_MENU = { cloud: "Облако (демо): точнее на сложном подборе", ru: "Данные в России: GigaChat" };
  var contours = MOCK ? [
    { name: "cloud", label: "Облако (демо)", model: "", "default": true },
    { name: "ru", label: "Россия", model: "GigaChat-2-Max", "default": false }
  ] : [];
  var contour = store("get", CKEY);      // the choice for the next new dialog
  var dialogContour = null;              // the contour of the current dialog, as the server fixed it
  var mgrHold = false;                   // a manager holds the dialog
  function contourLabel(name) {
    for (var i = 0; i < contours.length; i++) if (contours[i].name === name) return contours[i].label;
    return name === "ru" ? "Россия" : name === "cloud" ? "Облако (демо)" : String(name || "");
  }
  function lowLabel(l) { return String(l || "").replace(/^Облако/, "облако"); }
  function effectiveContour() {
    if (dialogContour) return dialogContour;
    var ok = contours.some(function (c) { return c.name === contour; });
    if (ok) return contour;
    var d = contours.filter(function (c) { return c["default"]; })[0] || contours[0];
    return d ? d.name : null;
  }
  function closeContourMenu() { cMenu.hidden = true; cBtn.setAttribute("aria-expanded", "false"); }
  function renderContour() {
    cBtn.hidden = contours.length < 2;
    if (cBtn.hidden) return;
    var cur = effectiveContour();
    cBtn.textContent = "Контур: " + lowLabel(contourLabel(cur)) + " ▾";
    cBtn.title = "Модель отвечает в выбранном контуре. Контур диалога не меняется после первого сообщения.";
  }
  function contourMenu(confirmFor) {
    cMenu.textContent = "";
    if (confirmFor) {
      cMenu.appendChild(el("div", "pw-cmenu-note", "Смена контура начнёт новый диалог. Текущий диалог сохранится у менеджера."));
      var row = el("div", "pw-cmenu-row");
      var yes = el("button", "pw-cmenu-yes", "Начать новый");
      yes.type = "button";
      yes.addEventListener("click", function () {
        closeContourMenu();
        if (busy) return;
        reset();
        contour = confirmFor; store("set", CKEY, contour); renderContour();
      });
      var no = el("button", "pw-cmenu-no", "Отмена");
      no.type = "button";
      no.addEventListener("click", closeContourMenu);
      row.appendChild(yes); row.appendChild(no);
      cMenu.appendChild(row);
      return;
    }
    var cur = effectiveContour();
    contours.forEach(function (c) {
      var b = el("button", "pw-cmenu-item" + (c.name === cur ? " pw-cmenu-on" : ""), CONTOUR_MENU[c.name] || c.label);
      b.type = "button";
      b.setAttribute("role", "menuitemradio"); b.setAttribute("aria-checked", c.name === cur ? "true" : "false");
      if (c.model) b.title = "Модель: " + c.model;
      b.addEventListener("click", function () {
        if (c.name === cur) { closeContourMenu(); return; }
        if (dialogId && !MOCK) { contourMenu(c.name); return; }  // a started dialog keeps its contour
        contour = c.name; store("set", CKEY, contour); renderContour(); closeContourMenu();
      });
      cMenu.appendChild(b);
    });
  }
  cBtn.addEventListener("click", function () {
    if (!cMenu.hidden) { closeContourMenu(); return; }
    contourMenu(null);
    cMenu.hidden = false; cBtn.setAttribute("aria-expanded", "true");
  });
  function loadContours() {
    if (MOCK) { renderContour(); return; }
    fetch(API + "/healthz").then(function (r) { return r.ok ? r.json() : null; }).then(function (h) {
      if (!h || !h.contours) return;
      contours = h.contours;
      if (!contours.some(function (c) { return c.name === contour; })) contour = h.default_contour || null;
      renderContour();
    }).catch(function () { /* no contour control: the server decides */ });
  }
  function clientEvent(path, body) {
    if (MOCK || !dialogId) return Promise.resolve();
    return fetch(API + "/api/dialogs/" + encodeURIComponent(dialogId) + path, {
      method: "POST", headers: keyHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body), keepalive: true
    }).catch(function () { /* a quiet signal: never an error for the client */ });
  }

  function scrollDown() { log.scrollTop = log.scrollHeight; }
  function setBusy(b) {
    busy = b;
    input.disabled = b;
    sendBtn.disabled = b;
    Array.prototype.forEach.call(log.querySelectorAll(".pw-qr button"), function (x) { x.disabled = b; });
    updateOp();
    if (!b) input.focus();
  }
  // First screen: the scope in one line + the customer's two check requests (task slide) + two everyday ones.
  // The operator button is always visible under the log, so it is not repeated here.
  var STARTERS = [
    ["Подбор по задаче", "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"],
    ["Точная версия", "нужен MDaemon Standard"],
    ["Цена по артикулу", "сколько стоит KL4863RAQFS на 50 узлов?"],
    ["После покупки", "оплатили счёт вчера, когда придёт ключ?"]
  ];
  function showEmpty() {
    var e = el("div", "pw-empty");
    e.appendChild(el("b", null, "Здравствуйте!"));
    e.appendChild(el("p", null, "Подберу продукт из каталога Store, посчитаю сумму и подготовлю черновик КП. Отвечу и после покупки: ключ, документы, статус заказа. Нужен человек: кнопка «Позвать оператора» внизу."));
    e.appendChild(el("div", "pw-starters-label", "Например:"));
    var q = el("div", "pw-starters");
    STARTERS.forEach(function (s) {
      var b = el("button");
      b.type = "button";
      b.appendChild(el("span", "pw-starter-text", s[1]));
      b.appendChild(el("span", "pw-starter-tag", s[0]));
      b.addEventListener("click", function () { if (!busy) send(s[1]); });
      q.appendChild(b);
    });
    e.appendChild(q);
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
  function addManager(text, fresh) {
    clearEmpty();
    managerSeen = true; // a person has the dialog now: no «Повторить вопрос» after this
    var m = el("div", "pw-msg pw-msg-manager" + (fresh ? " pw-fresh" : ""));
    var role = el("div", "pw-role");
    role.appendChild(svg(ICON.person));
    role.appendChild(el("span", null, "Менеджер"));
    m.appendChild(role);
    m.appendChild(el("div", "pw-bubble", text));
    log.appendChild(m);
    return m;
  }

  // the cost line of one answer (inside «Шаги агента», not a loud line): time, model calls, tokens in / out,
  // cost in RUB, provider and model. From the `done` event, or `turn_usage` of a stored answer (app/api/turn_hooks.py)
  function nfmt(n) { try { return new Intl.NumberFormat("ru-RU").format(n); } catch (e) { return String(n); } }
  function costLine(u) {
    if (!u || u.calls == null) return "";
    var c = +u.calls || 0;
    var parts = [];
    if (u.ms != null && isFinite(+u.ms)) parts.push("время " + fmtMs(+u.ms));
    parts.push(c ? "вызовов модели: " + c : "без вызова модели");
    if (c) parts.push("токены " + nfmt(+u.tokens_in || 0) + " → " + nfmt(+u.tokens_out || 0));
    if (u.cost_rub != null) parts.push((+u.cost_rub).toFixed(2).replace(".", ",") + " ₽");
    if (u.contour_label) {
      // «модель: GigaChat-2-Max, контур: Россия»
      parts.push((c && u.model ? "модель: " + u.model + ", " : "") + "контур: " + lowLabel(u.contour_label));
    } else {
      var who = [u.provider, u.model].filter(function (x) { return x; }).join(" · ");
      if (c && who) parts.push(who);
    }
    return parts.join(" · ");
  }
  function usageOf(ans, dn) {
    if (dn && dn.usage) return Object.assign({ ms: dn.ms, model: dn.model, contour_label: dn.contour_label }, dn.usage);
    return (ans && ans.turn_usage) || null;
  }
  function buildStepsToggle(steps, noTotal, usage) {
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
      li.appendChild(byTag(s));
      li.appendChild(el("span", "pw-st-ms", s.ms != null ? fmtMs(+s.ms) : ""));
      li.appendChild(el("span", "pw-st-tech", stepTech(s)));
      list.appendChild(li);
    });
    var cl = costLine(usage);
    if (cl) list.appendChild(el("li", "pw-st-cost", cl));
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
  // Fit of the card to the client's need, sent by the server (platform, needs it covers / misses, offer kind).
  // Field names are read tolerantly: the server may send a string or a list.
  var KIND_RU = { renewal: "Продление", support: "Поддержка", upgrade: "Обновление", crossgrade: "Переход" };
  function listText(v) {
    if (Array.isArray(v)) return v.filter(function (x) { return x != null && x !== ""; }).join(", ");
    return v == null ? "" : String(v).trim();
  }
  function fitParts(c) {
    var out = [];
    var kind = c.offer_kind || c.kind || c.license_kind;
    var kindTxt = c.kind_text || KIND_RU[kind];
    if (kindTxt) out.push(["pw-card-kind", kindTxt]);
    var plat = listText(c.platform_text || c.platform || c.platforms);
    if (plat) out.push([null, plat]);
    var fit = c.fit_text || c.covers_needs || c.needs_covered || c.fit;
    if (fit) {
      var ft = listText(fit);
      out.push([null, Array.isArray(fit) ? "закрывает: " + ft : ft]);
    }
    var miss = c.missing_text || c.missing_needs || c.needs_missing;
    if (miss) {
      var mt = listText(miss);
      out.push(["pw-card-miss", Array.isArray(miss) ? "не закрывает: " + mt : mt]);
    }
    var bn = buyerShort(c.buyer_note);
    if (bn) out.push(["pw-card-buyer", bn, String(c.buyer_note)]);
    return out;
  }
  function buildCard(c, idx, count) {
    var card = el("article", "pw-card");
    var nm = cardField(c, ["name", "display_name", "title"]) || "Позиция каталога";
    var nameEl = el("div", "pw-card-name", nm);
    nameEl.title = nm;
    card.appendChild(nameEl);
    // one quiet line: «Продление · Windows · закрывает почту и файлы · для 50 узлов · только для юрлиц»
    var parts = fitParts(c);
    if (parts.length) {
      var fit = el("div", "pw-card-fit");
      parts.forEach(function (p, i) {
        if (i) fit.appendChild(document.createTextNode(" · "));
        var s = el("span", p[0], p[1]);
        fit.appendChild(s);
      });
      fit.title = parts.map(function (p) { return p[2] || p[1]; }).join(" · ");
      card.appendChild(fit);
    }
    var metaRow = el("div", "pw-card-meta");
    if (count === 2) metaRow.appendChild(el("span", "pw-card-tag", "Вариант " + (idx + 1)));
    var art = cardField(c, ["article", "vendor_code", "vendorCode"]);
    if (!art && c.offer_id) art = "ID Store " + c.offer_id;
    if (art) metaRow.appendChild(el("span", "pw-card-art", art));
    // «российское ПО»: the catalog flag (vendor in the registry list), sent by the server as is_russian
    if (c.is_russian === true || c.is_russian === 1 || c.russian === true) {
      var ru = el("span", "pw-card-ru", "российское ПО");
      ru.title = "Продукт российского разработчика (по данным каталога)";
      metaRow.appendChild(ru);
    }
    card.appendChild(metaRow);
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
      // what the sum buys: «пакет на 50 ПК», «для 50 узлов» (was in the fit line, where it was cut off)
      var cv = covers(c);
      if (cv && (/^пакет/.test(cv) || +qty <= 1)) priceBox.appendChild(el("div", "pw-card-covers", cv));
    } else {
      priceBox.appendChild(el("div", "pw-card-total", money(unitPrice)));
      priceBox.appendChild(el("div", "pw-card-unit", hasZa ? unit : "за " + unit));
    }
    // Stock rule of the shop owner, applied by the server: priced = «в наличии», no price = only via a manager.
    var canBuy = c.can_buy != null ? !!c.can_buy : priced;
    var avail = c.availability || (canBuy ? "в наличии" : "цена по запросу · только через менеджера");
    if (!priced && /^цена по запросу/i.test(avail)) avail = avail.replace(/^цена по запросу\s*·\s*/i, "");
    metaRow.appendChild(el("span", "pw-card-avail" + (canBuy ? "" : " pw-na"), cap(avail)));
    var row = el("div", "pw-card-row");
    row.appendChild(priceBox);
    var url = canBuy ? (c.buy_url || cardField(c, ["url", "shop_url", "store_url"])) : cardField(c, ["url", "shop_url", "store_url"]);
    if (url && /^https?:\/\//i.test(url)) {
      var a = el("a", "pw-card-link" + (canBuy ? " pw-buy" : ""), canBuy ? "Купить на Store ↗" : "Открыть на Store ↗");
      a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
      if (canBuy) a.addEventListener("click", function () { clientEvent("/buy-click", { offer_id: String(c.offer_id || "") }); });
      row.appendChild(a);
    }
    card.appendChild(row);
    // why this variant fits the client's task: one line from the server (card.why; reason as an older name)
    var why = String(c.why || c.reason || "").replace(/\s+/g, " ").trim();
    if (why) {
      var wl = el("div", "pw-card-why");
      wl.appendChild(el("b", null, "Почему подходит: "));
      wl.appendChild(document.createTextNode(short(why.replace(/^почему подходит:\s*/i, ""), 220)));
      card.insertBefore(wl, metaRow);
    }
    var cb = couponBlock(c);
    if (cb) card.appendChild(cb);
    return card;
  }
  function covers(c) { return c.covers_text ? String(c.covers_text) : coversText(c); }

  // Source chip label by the kind of the source id (app/agent/tools.py, app/agent/checker.py Seen.add_source).
  function sourceView(s) {
    if (typeof s === "string") s = { title: s, url: /^https?:/.test(s) ? s : "" };
    var id = String(s.id || "");
    var title = s.title || s.name || id || "Источник";
    if (/^kbm:/.test(id) || s.kind === "manager") {
      var d = /\d{4}-\d{2}-\d{2}/.exec(title), d2 = /\d{2}\.\d{2}\.\d{4}/.exec(title);
      return { title: "Ответ менеджера магазина" + (d2 ? " от " + d2[0] : d ? " от " + dateRu(d[0]) : ""),
               url: s.url, kind: "mgr" };
    }
    if (/^card:/.test(id)) return { title: "Карточка товара на Store", url: s.url, kind: "card" };
    return { title: title, url: s.url, kind: /^kb:/.test(id) ? "kb" : "other" };
  }

  function isOpLabel(t) { return OP_LABELS.indexOf(String(t)) >= 0; }
  // true when the last sentence of the text is a question («Сколько пользователей?», «…: до 19 или до 48?»)
  function asksQuestion(text) {
    var t = String(text || "").replace(/[\s*_»"')\]]+$/, "");
    return /\?$/.test(t);
  }
  // a button that is a next step or a question of its own, not an answer to the agent's question
  var NEXT_STEP_RE = /^(сделать кп|уточнить позиц|подготов|оформ|бер[её]м|беру|возьм|подобра|продолж|нужен друг|нужна друг|нужен вариант|показать|сравни|а есть|есть ли|ключа нет|купить|рассчита|посчита|выставить|позвать|call)/i;
  function isNextStep(t) { t = String(t || "").trim(); return /\?$/.test(t) || NEXT_STEP_RE.test(t); }
  function textKey(t) { return String(t || "").replace(/\s+/g, " ").trim(); }
  function cardsKey(cards) { try { return JSON.stringify(cards || []); } catch (e) { return ""; } }
  function cardsBox(cards) {
    var box = el("div", "pw-cards" + (cards.length === 2 ? " pw-two" : ""));
    cards.forEach(function (c, i) { box.appendChild(buildCard(c, i, cards.length)); });
    if (cards.length === 2 && window.innerWidth > 600) root.classList.add("pw-wide");
    return box;
  }
  // ---------- specification table (app/agent/spec.py): one card, every number by the server ----------
  var SPEC_ST = { exact: "точно", check: "проверьте", needs_unit: "уточните единицу", no_price: "цена по запросу", not_found: "нет в каталоге", unparsed: "не разобрано" };
  function csvCell(v) {
    var s = v == null ? "" : String(v);
    return /[;"\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function specCsv(t) {
    // «;» and a BOM: Excel in a Russian locale opens it with the columns and the Cyrillic text right
    var head = ["№", "Что написали", "Что найдено", "Артикул", "Количество", "Цена за единицу, руб.", "Сумма, руб.", "Статус", "Ссылка"];
    var lines = [head.join(";")];
    (t.rows || []).forEach(function (r) {
      lines.push([r.n, r.client, r.name || "", r.article || "", r.qty_text || r.quantity || "",
        r.unit_price || "", r.total || "", r.status_label || SPEC_ST[r.status] || r.status, r.url || ""].map(csvCell).join(";"));
    });
    if (t.exact_total) lines.push(["", "Итого по точным позициям", "", "", "", "", t.exact_total, "", ""].map(csvCell).join(";"));
    return "﻿" + lines.join("\r\n");
  }
  function specTable(t) {
    var box = el("section", "pw-spec");
    box.setAttribute("aria-label", "Сверка списка позиций");
    var head = el("div", "pw-spec-head");
    head.appendChild(el("span", "pw-spec-title", "Сверка списка: " + t.n + " " + plural(t.n, "позиция", "позиции", "позиций")));
    var c = t.counts || {};
    var sum = el("span", "pw-spec-sum");
    ["exact", "check", "needs_unit", "no_price", "not_found", "unparsed"].forEach(function (k) {
      if (c[k]) sum.appendChild(el("span", "pw-sst pw-sst-" + k, SPEC_ST[k] + " " + c[k]));
    });
    head.appendChild(sum);
    box.appendChild(head);
    var cols = el("div", "pw-spec-cols");
    ["№", "Позиция", "Кол-во", "Цена", "Сумма", "Статус"].forEach(function (h) { cols.appendChild(el("span", null, h)); });
    cols.setAttribute("aria-hidden", "true");
    box.appendChild(cols);
    var list = el("ol", "pw-spec-rows");
    (t.rows || []).forEach(function (r) {
      var li = el("li", "pw-spec-row pw-row-" + r.status);
      li.appendChild(el("span", "pw-spec-n", String(r.n)));
      var main = el("div", "pw-spec-main");
      var cl = el("div", "pw-spec-client");
      cl.appendChild(el("span", "pw-spec-lbl", "Вы написали: "));
      cl.appendChild(document.createTextNode("«" + (r.client || "") + "»"));
      main.appendChild(cl);
      var found = el("div", "pw-spec-found");
      if (r.name) {
        if (r.url && /^https?:\/\//i.test(r.url)) {
          var a = el("a", null, r.name); a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer";
          a.title = "Открыть на Store";
          found.appendChild(a);
        } else found.appendChild(el("span", null, r.name));
        if (r.article) found.appendChild(el("span", "pw-spec-art", r.article));
      } else {
        found.appendChild(el("span", "pw-spec-none", "В каталоге не найдено"));
      }
      main.appendChild(found);
      if (r.note) main.appendChild(el("div", "pw-spec-note", r.note));
      if (r.ask) main.appendChild(el("div", "pw-spec-ask", cap(r.ask)));
      if (r.suggestions && r.suggestions.length) main.appendChild(el("div", "pw-spec-note", "Похожие артикулы: " + r.suggestions.join(", ")));
      if (r.hint) main.appendChild(el("div", "pw-spec-note", r.hint));
      li.appendChild(main);
      function num(cls, label, val) {
        var s = el("span", "pw-spec-num " + cls);
        s.appendChild(el("span", "pw-spec-lbl", label));
        s.appendChild(el("span", "pw-spec-val", val));
        return s;
      }
      li.appendChild(num("pw-spec-q", "Кол-во", r.qty_text || (r.quantity ? r.quantity + " шт." : "—")));
      li.appendChild(num("pw-spec-p", "Цена", r.unit_price ? money(r.unit_price) : (r.status === "no_price" ? "по запросу" : "—")));
      li.appendChild(num("pw-spec-t", "Сумма", r.total ? money(r.total) : "—"));
      li.appendChild(el("span", "pw-sst pw-sst-" + r.status + " pw-spec-chip", r.status_label || SPEC_ST[r.status] || r.status));
      list.appendChild(li);
    });
    box.appendChild(list);
    if (t.overflow && t.overflow.length) {
      box.appendChild(el("div", "pw-spec-over", "Не разобрано, передано менеджеру: " + t.overflow.length + " " +
        plural(t.overflow.length, "позиция", "позиции", "позиций")));
    }
    var foot = el("div", "pw-spec-foot");
    var tot = el("div", "pw-spec-totline");
    tot.appendChild(el("span", null, "Итого по точным позициям"));
    tot.appendChild(el("b", null, t.exact_total ? money(t.exact_total) : "—"));
    foot.appendChild(tot);
    var dl = el("a", "pw-spec-csv", "Скачать как CSV");
    dl.href = "#";
    dl.addEventListener("click", function (e) {
      e.preventDefault();
      try {
        var blob = new Blob([specCsv(t)], { type: "text/csv;charset=utf-8" });
        var u = URL.createObjectURL(blob);
        var x = document.createElement("a");
        x.href = u; x.download = "spetsifikatsiya.csv";
        document.body.appendChild(x); x.click(); x.remove();
        setTimeout(function () { URL.revokeObjectURL(u); }, 2000);
      } catch (err) { /* an old browser: the table stays on the screen */ }
    });
    foot.appendChild(dl);
    box.appendChild(foot);
    return box;
  }

  // ---------- comparison of 2-3 variants (app/agent/render.py render_compare): catalog facts only ----------
  function compareBlock(cmp) {
    var wrap = el("div", "pw-cmp");
    var btn = el("button", "pw-cmp-toggle", "Сравнить варианты");
    btn.type = "button";
    btn.setAttribute("aria-expanded", "false");
    var body = el("div", "pw-cmp-body");
    body.hidden = true;
    var vs = cmp.variants || [];
    var marks = {};
    (cmp.marks || []).forEach(function (mk) { (marks[mk.variant] = marks[mk.variant] || []).push(mk.text); });
    var tbl = el("table", "pw-cmp-table");
    var thead = el("thead");
    var hr = el("tr");
    hr.appendChild(el("th", "pw-cmp-corner", ""));
    vs.forEach(function (v, i) {
      var th = el("th", null);
      th.setAttribute("scope", "col");
      th.appendChild(el("div", "pw-cmp-vlabel", v.label));
      th.appendChild(el("div", "pw-cmp-vname", short(v.name, 90)));
      (marks[i] || []).forEach(function (t) { th.appendChild(el("span", "pw-cmp-mark", t)); });
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    tbl.appendChild(thead);
    var tb = el("tbody");
    (cmp.rows || []).forEach(function (r) {
      var tr = el("tr", r.key === "total" ? "pw-cmp-total" : null);
      var th = el("th", null, r.label);
      th.setAttribute("scope", "row");
      tr.appendChild(th);
      (r.cells || []).forEach(function (cell, i) {
        var td = el("td", /^нет данных/.test(String(cell)) ? "pw-cmp-na" : null);
        td.setAttribute("data-v", (vs[i] && vs[i].label) || "");
        td.appendChild(el("span", null, String(cell)));
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    tbl.appendChild(tb);
    // the stacked phone layout hides the header row: the variant names and marks go in a legend above
    var legend = el("ol", "pw-cmp-legend");
    vs.forEach(function (v, i) {
      var li = el("li");
      li.appendChild(el("span", "pw-cmp-vlabel", v.label));
      li.appendChild(el("span", "pw-cmp-vname", short(v.name, 90)));
      (marks[i] || []).forEach(function (t) { li.appendChild(el("span", "pw-cmp-mark", t)); });
      legend.appendChild(li);
    });
    body.appendChild(legend);
    body.appendChild(tbl);
    body.appendChild(el("div", "pw-cmp-src", "Данные из карточек каталога Store; «нет данных в карточке» = в фиде этого нет."));
    btn.addEventListener("click", function () {
      var open = body.hidden;
      body.hidden = !open;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.textContent = open ? "Скрыть сравнение" : "Сравнить варианты";
      if (open) setTimeout(function () { wrap.scrollIntoView({ block: "nearest" }); }, 30);
    });
    wrap.appendChild(btn);
    wrap.appendChild(body);
    return wrap;
  }

  // opts: { firstMs, done (the `done` event), reuse: { text, textNode, cards, cardsNode } }.
  // reuse = what the stream already shows: equal text or cards stay the same DOM nodes (moved, not rebuilt),
  // so the final answer replaces the stream with no flicker; different ones are replaced.
  function renderAnswer(m, ans, steps, ms, opts) {
    opts = opts || {};
    var reuse = opts.reuse || {};
    var meta = el("div", "pw-meta");
    if (steps && steps.length) meta.appendChild(buildStepsToggle(steps, ms != null, usageOf(ans, opts.done)));
    if (ms != null && isFinite(ms)) {
      // speed is the shop owner's main pain (a manager answers in about 2 minutes): the answer time from `done`,
      // and the time to the first streamed words when the text came in sentences
      var t = el("span", "pw-time");
      t.appendChild(svg(ICON.bolt));
      var first = opts.firstMs != null && opts.firstMs < ms - 200 ? "первые слова через " + fmtMs(opts.firstMs) + " · " : "";
      t.appendChild(el("span", null, first + "ответ за " + fmtMs(ms)));
      var dn = opts.done || {};
      var tip = [];
      if (dn.path) tip.push("путь: " + (PATH_RU[dn.path] || dn.path));
      if (dn.usage && dn.usage.calls != null) tip.push("вызовов модели: " + dn.usage.calls);
      if (dn.prefetch && dn.prefetch.length) tip.push("код заранее: " + dn.prefetch.join(", "));
      if (tip.length) t.title = tip.join(" · ");
      meta.appendChild(t);
    }
    if (meta.firstChild) m.appendChild(meta);
    if (opts.done && opts.done.contour_note) {  // the asked contour is not offered: the server used the default
      var cn = el("div", "pw-ai-note");
      cn.appendChild(svg(ICON.bot));
      cn.appendChild(el("span", null, String(opts.done.contour_note)));
      m.appendChild(cn);
    }
    // review mode (app/api/review.py): the answer a manager checked, or the one sent by the timeout rule
    if (ans.reviewed) {
      var rv = el("div", "pw-reviewed" + (ans.reviewed.outcome === "auto" ? " pw-reviewed-auto" : ""));
      rv.appendChild(svg(ICON.person));
      rv.appendChild(el("span", null, ans.reviewed.outcome === "auto" ? "отправлено без проверки по таймауту" : "проверено менеджером"));
      m.appendChild(rv);
    }
    if (ans.pending) m.classList.add("pw-pending-slot");
    if (ans.notice) {
      var ai = el("div", "pw-ai-note");
      ai.appendChild(svg(ICON.bot));
      ai.appendChild(el("span", null, String(ans.notice)));
      m.appendChild(ai);
    }
    if (ans.text) {
      if (reuse.textNode && reuse.text === textKey(ans.text)) { m.appendChild(reuse.textNode); reuse.usedText = true; }
      else m.appendChild(renderText(ans.text));
    }
    var cards = (ans.cards || []).filter(function (c) { return c && typeof c === "object"; });
    if (cards.length) {
      if (reuse.cardsNode && reuse.cards === cardsKey(cards)) { m.appendChild(reuse.cardsNode); reuse.usedCards = true; }
      else m.appendChild(cardsBox(cards));
    }
    // 2-3 variants of a selection: the comparison opens under the cards (the КП choice buttons stay below)
    if (ans.compare && ans.compare.rows && ans.compare.rows.length) m.appendChild(compareBlock(ans.compare));
    // a pasted list of positions: ONE table card
    if (ans.spec_table && ans.spec_table.rows) {
      m.appendChild(specTable(ans.spec_table));
      if (window.innerWidth > 600) root.classList.add("pw-wide");
    }
    // the time of the catalog prices: one line per answer with a priced card (app/api/catalog_ops.py price_time)
    if (ans.price_time && (cards.some(hasPrice) || (ans.spec_table && ans.spec_table.rows))) {
      m.appendChild(el("div", "pw-price-time", "Цены каталога на " + ans.price_time));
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
      var kpm = /\/kp\/([0-9a-f]{32})\.pdf/.exec(ku);
      if (kpm) f.setAttribute("data-kp", kpm[1]);
      ft.appendChild(el("div", "pw-file-name", ans.kp_approved ? "КП, проверено менеджером (PDF)" : "Черновик КП (PDF)"));
      ft.appendChild(el("div", "pw-file-sub", ans.kp_approved ? "Подпись и печать ставит менеджер" : "Менеджер проверит и пришлёт финальную версию"));
      if (ans.coupon && ans.coupon.code) {
        ft.appendChild(el("div", "pw-file-coupon", "Купон " + ans.coupon.code + " применён: −" + (ans.coupon.percent || 5) + " % в КП"));
      }
      f.appendChild(ft);
      m.appendChild(f);
      m.appendChild(kpReqBlock(f));
      histMark("kp");
    }
    if (ans.handoff) {
      var n = el("div", "pw-notice");
      n.appendChild(svg(ICON.headset));
      n.appendChild(el("div", null, "Диалог у оператора. Его ответ появится здесь."));
      m.appendChild(n);
    }
    var qr = (ans.quick_replies || []).slice();
    // answer buttons («до 19», «Exchange», «10») need a question: with no «?» in the last sentence they do not
    // match the text (the server sent them; a guard on the client only). Next-step buttons («Подготовить КП»,
    // «А есть российский аналог?») and the operator button stay.
    if (!asksQuestion(ans.text)) qr = qr.filter(function (t) { return isOpLabel(t) || isNextStep(t); });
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
    if (ans.text && !ans.pending && !ans.handoff && (opts.ts || MOCK)) m.appendChild(feedbackRow(opts.ts, opts.helpful));
  }

  // two quiet buttons under an agent answer: one click, kept per answer on the server (POST .../feedback)
  function feedbackRow(ts, current) {
    var row = el("div", "pw-fb");
    var yes = el("button", "pw-fb-btn", "Ответ помог");
    var no = el("button", "pw-fb-btn", "Не помог");
    yes.type = no.type = "button";
    function mark(v) {
      yes.setAttribute("aria-pressed", v === true ? "true" : "false");
      no.setAttribute("aria-pressed", v === false ? "true" : "false");
      row.classList.toggle("pw-fb-done", v === true || v === false);
    }
    mark(current);
    [[yes, true], [no, false]].forEach(function (p) {
      p[0].addEventListener("click", function () {
        mark(p[1]);
        if (ts) clientEvent("/feedback", { ts: ts, helpful: p[1] });
      });
    });
    row.appendChild(yes); row.appendChild(no);
    return row;
  }

  // ---------- «Реквизиты для КП» (company, ИНН, КПП for the «Заказчик» row of the КП) ----------
  // The organizer: the КП needs the same fields as an order. Optional: a КП with no requisites is a valid draft,
  // the manager adds them. Posted to POST /api/dialogs/{id}/kp/customer, never to the chat (the model never sees
  // them). Same checks as app/kp/requisites.py; the server checks again.
  var FORM_KEY = KEY + ".kpform";
  var kpCustomer = null;   // {company, inn, kpp, line} saved on the server
  var kpEditing = false;
  function reqCheck(company, inn, kpp) {
    var errs = {};
    var name = String(company || "").replace(/[\x00-\x1f\x7f]/g, " ").replace(/\s+/g, " ").trim();
    if (name.length < 2) errs.company = "Укажите название компании";
    else if (name.length > 200) errs.company = "Название: не больше 200 знаков";
    var v = String(inn || "").replace(/[\s -]/g, "");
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
  function custLine(c) {
    if (!c) return "";
    return c.line || ("Заказчик: " + c.company + ", ИНН " + c.inn + (c.kpp ? ", КПП " + c.kpp : ""));
  }
  function formDraft() { try { return JSON.parse(store("get", FORM_KEY) || "null") || {}; } catch (e) { return {}; } }
  function postCustomer(body) {
    if (MOCK) return loadMock().then(function () { return window.PodborMock.kpCustomer(dialogId, body); });
    return fetch(API + "/api/dialogs/" + encodeURIComponent(dialogId) + "/kp/customer", {
      method: "POST", headers: keyHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.ok) return j;
        var err = new Error(typeof j.detail === "string" ? j.detail : (j.detail && j.detail.message) || ("HTTP " + r.status));
        err.fields = j.detail && j.detail.errors;
        throw err;
      });
    });
  }
  function kpReqBlock(fileEl) {
    // only the newest КП card keeps the form
    Array.prototype.forEach.call(log.querySelectorAll(".pw-kpreq"), function (x) { x.remove(); });
    var box = el("div", "pw-kpreq");
    function setFile(url) {
      if (url) fileEl.href = /^https?:/i.test(url) ? url : API + url;
      var sub = fileEl.querySelector(".pw-file-cust");
      if (kpCustomer) {
        if (!sub) { sub = el("div", "pw-file-cust"); fileEl.querySelector(".pw-file-name").parentNode.appendChild(sub); }
        sub.textContent = custLine(kpCustomer);
      } else if (sub) sub.remove();
    }
    function draw() {
      box.textContent = "";
      setFile(null);
      if (kpCustomer && !kpEditing) {
        var row = el("div", "pw-kpreq-done");
        row.appendChild(el("span", null, "Реквизиты добавлены в КП"));
        var ed = el("button", "pw-linkbtn", "Изменить");
        ed.type = "button";
        ed.addEventListener("click", function () { kpEditing = true; draw(); });
        row.appendChild(ed);
        box.appendChild(row);
        return;
      }
      var dr = formDraft();
      var src = kpEditing && kpCustomer ? { company: kpCustomer.company, inn: kpCustomer.inn, kpp: kpCustomer.kpp || "" } : dr;
      var form = el("form", "pw-kpform");
      form.noValidate = true;
      var head = el("div", "pw-kpform-head");
      head.appendChild(el("b", null, "Реквизиты для КП"));
      head.appendChild(el("span", null, "необязательно: иначе их добавит менеджер"));
      form.appendChild(head);
      var fields = {};
      function field(name, label, attrs) {
        var w = el("label", "pw-fld pw-fld-" + name);
        w.appendChild(el("span", "pw-fld-label", label));
        var i = el("input");
        i.name = name;
        Object.keys(attrs).forEach(function (k) { i.setAttribute(k, attrs[k]); });
        i.value = src[name] || "";
        w.appendChild(i);
        var er = el("span", "pw-fld-err");
        er.id = "pw-err-" + name;
        i.setAttribute("aria-describedby", er.id);
        w.appendChild(er);
        fields[name] = { wrap: w, input: i, err: er };
        return w;
      }
      form.appendChild(field("company", "Компания", { autocomplete: "organization", maxlength: "200", placeholder: "ООО «Ромашка»" }));
      var row2 = el("div", "pw-kpform-row");
      row2.appendChild(field("inn", "ИНН", { inputmode: "numeric", autocomplete: "off", maxlength: "14", placeholder: "10 или 12 цифр" }));
      row2.appendChild(field("kpp", "КПП", { autocomplete: "off", maxlength: "9", placeholder: "9 знаков" }));
      form.appendChild(row2);
      var act = el("div", "pw-kpform-act");
      var btn = el("button", "pw-kpform-btn", "Добавить в КП");
      btn.type = "submit";
      act.appendChild(btn);
      if (kpEditing) {
        var cancel = el("button", "pw-linkbtn", "Отмена");
        cancel.type = "button";
        cancel.addEventListener("click", function () { kpEditing = false; draw(); });
        act.appendChild(cancel);
      }
      var formErr = el("span", "pw-fld-err pw-form-err");
      formErr.setAttribute("role", "alert");
      act.appendChild(formErr);
      form.appendChild(act);
      // КПП is only for a 10-digit ИНН (an organization); an ИП (12 digits) has none
      function syncKpp() {
        var v = fields.inn.input.value.replace(/[\s -]/g, "");
        fields.kpp.wrap.hidden = v.length === 12;
      }
      function showErr(errs) {
        Object.keys(fields).forEach(function (k) {
          fields[k].err.textContent = (errs && errs[k]) || "";
          fields[k].input.setAttribute("aria-invalid", errs && errs[k] ? "true" : "false");
        });
      }
      Object.keys(fields).forEach(function (k) {
        fields[k].input.addEventListener("input", function () {
          if (!kpEditing) {
            var d = formDraft(); d[k] = fields[k].input.value; store("set", FORM_KEY, JSON.stringify(d));
          }
          if (fields[k].err.textContent) { fields[k].err.textContent = ""; fields[k].input.setAttribute("aria-invalid", "false"); }
          if (k === "inn") syncKpp();
        });
      });
      syncKpp();
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        formErr.textContent = "";
        var chk = reqCheck(fields.company.input.value, fields.inn.input.value, fields.kpp.input.value);
        showErr(chk.errors);
        if (!chk.ok) {
          var first = ["company", "inn", "kpp"].filter(function (k) { return chk.errors[k]; })[0];
          if (first) fields[first].input.focus();
          return;
        }
        if (!dialogId) { formErr.textContent = "Диалог не найден: начните заново"; return; }
        btn.disabled = true;
        btn.textContent = "Добавляю…";
        postCustomer(chk.req).then(function (out) {
          kpCustomer = Object.assign({}, out.customer, { line: out.customer_line });
          kpEditing = false;
          store("del", FORM_KEY);
          draw();
          setFile(out.kp_url);
        }, function (err) {
          btn.disabled = false;
          btn.textContent = "Добавить в КП";
          if (err && err.fields) showErr(err.fields);
          else formErr.textContent = "Не удалось сохранить" + (err && err.message ? ": " + short(err.message, 80) : "");
        });
      });
      box.appendChild(form);
    }
    draw();
    return box;
  }

  function retireQuickReplies() {
    Array.prototype.forEach.call(log.querySelectorAll(".pw-qr, .pw-retry"), function (q) { q.remove(); });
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
      headers: keyHeaders({ "Content-Type": "application/json", "Accept": "text/event-stream" }),
      body: JSON.stringify(body),
      signal: signal
    }).then(function (res) {
      if (!res.ok) {
        // the server explains in Russian (429 «слишком много сообщений…», 413, 403): show its words
        return res.json().catch(function () { return {}; }).then(function (j) {
          throw new Error(typeof j.detail === "string" ? j.detail : "сервер ответил ошибкой " + res.status);
        });
      }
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
      s.src = withV(BASE + "mock.js");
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
    if (!dialogId && !firstText) firstText = text; // history: the entry is written when the server gives the id
    serverCount++; // the server stores the client message at the start of the turn
    retireQuickReplies();
    var oldErr = log.querySelector(".pw-error");
    if (oldErr) oldErr.remove();
    // review mode: a new question replaces the answer that waits for the manager (the server drops that draft)
    Array.prototype.forEach.call(log.querySelectorAll(".pw-pending-slot"), function (x) { x.remove(); });
    if (waitState === "pending") { waitState = null; store("del", PENDING_KEY); }
    addUser(text);
    return runTurn(text);
  }

  // Returns a promise that settles when the turn ends (answer, error or timeout).
  function runTurn(text) {
    var settle;
    var settled = new Promise(function (r) { settle = r; });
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
    var earlyCards = null;  // cards found by code before the text (event `cards`, final: false)
    var earlyNode = null;
    var firstMs = null;     // time to the first streamed sentence, measured here
    var doneEv = null;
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
        if (d && d.dialog_id && d.dialog_id !== dialogId) { dialogId = d.dialog_id; store("set", KEY, dialogId); histAdd(); }
        keepKey(d);
        if (d && d.tool === "start") {
          // the first reaction comes from the server at once, before any model call: show its human line
          if (d.label && thinking.lastChild) thinking.lastChild.textContent = d.label;
          return;
        }
        if (!d) return;
        if (d.tool === "queue") {
          // «В очереди к модели: перед вами N»: ONE line that changes in place, never a new step line per update
          var ql = live.querySelector(".pw-queue-line");
          if (!ql) {
            ql = el("div", "pw-step-line pw-run pw-queue-line");
            ql.appendChild(el("span", "pw-dot"));
            ql.appendChild(el("span", "pw-step-txt"));
            live.appendChild(ql);
          }
          ql.querySelector(".pw-step-txt").textContent = d.label || "В очереди к модели";
          scrollDown();
          return;
        }
        var oldq = live.querySelector(".pw-queue-line");
        if (oldq) oldq.remove();
        steps.push(d);
        // the first reaction line stays as done; a «next step» placeholder goes away when the step arrives
        Array.prototype.forEach.call(live.querySelectorAll(".pw-run"), function (x) {
          if (x === thinking) { x.classList.remove("pw-run"); x.classList.add("pw-done"); } else x.remove();
        });
        var line = el("div", "pw-step-line pw-done");
        line.appendChild(el("span", "pw-dot"));
        line.appendChild(el("span", "pw-step-txt", d.label || stepPhrase(d)));
        line.appendChild(byTag(d));
        if (d.ms != null && +d.ms > 0) line.appendChild(el("span", "pw-step-ms", fmtMs(+d.ms)));
        live.appendChild(line);
        if (!streamNode) {
          var next = el("div", "pw-step-line pw-run");
          next.appendChild(el("span", "pw-dot"));
          next.appendChild(el("span", null, "Думаю над следующим шагом"));
          live.appendChild(next);
        }
        scrollDown();
      } else if (ev === "delta" || ev === "token") {
        // checked sentences of the answer text, in order: shown as they come, as text nodes only
        var piece = (d && (d.text != null ? d.text : d.delta)) || "";
        if (!piece) return;
        streamText += piece;
        if (firstMs == null) firstMs = Date.now() - t0;
        Array.prototype.forEach.call(live.querySelectorAll(".pw-run"), function (x) {
          if (x === thinking) { x.classList.remove("pw-run"); x.classList.add("pw-done"); } else x.remove();
        });
        var nodeNew = renderText(streamText);
        nodeNew.classList.add("pw-streaming");
        if (streamNode) m.replaceChild(nodeNew, streamNode);
        else if (earlyNode) m.insertBefore(nodeNew, earlyNode);
        else m.appendChild(nodeNew);
        streamNode = nodeNew;
        scrollDown();
      } else if (ev === "cards") {
        // cards that code found before the text: shown at once under the forming text
        var cs = ((d && d.cards) || []).filter(function (c) { return c && typeof c === "object"; });
        if (!cs.length) return;
        earlyCards = cs;
        var box = cardsBox(cs);
        box.classList.add("pw-early");
        if (earlyNode) m.replaceChild(box, earlyNode); else m.appendChild(box);
        earlyNode = box;
        scrollDown();
      } else if (ev === "answer") {
        answer = d || {};
      } else if (ev === "done") {
        if (d && d.dialog_id) { dialogId = d.dialog_id; store("set", KEY, dialogId); }
        keepKey(d);
        histAdd();
        doneEv = d || {};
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
      if (answer.dialog_id && !dialogId) { dialogId = answer.dialog_id; store("set", KEY, dialogId); }
      // The final `answer` ALWAYS wins over the stream: equal text and cards keep their nodes, others are rebuilt.
      var reuse = { text: textKey(streamText), textNode: streamNode, cards: cardsKey(earlyCards), cardsNode: earlyNode };
      if (streamNode) streamNode.classList.remove("pw-streaming");
      if (earlyNode) earlyNode.classList.remove("pw-early");
      renderAnswer(m, answer, steps, doneMs != null ? doneMs : Date.now() - t0,
                   { firstMs: firstMs, done: doneEv, reuse: reuse, ts: doneEv && doneEv.answer_ts });
      if (doneEv && doneEv.contour) { dialogContour = doneEv.contour; renderContour(); }
      if (streamNode && !reuse.usedText && streamNode.parentNode) streamNode.remove();
      if (earlyNode && !reuse.usedCards && earlyNode.parentNode) earlyNode.remove();
      if (!answer.pending) serverCount++;
      // the model was down (an answer by code or a hand-off for model_unavailable): one resend of the same text
      var degraded = !!(doneEv && doneEv.degraded) || (!!answer.handoff && answer.handoff_code === "model_unavailable");
      if (degraded && !answer.pending) addRetry(m, text); // a reviewed answer is not resent
      setBusy(false);
      if (answer.handoff) enterHandoff(answer.handoff_code);
      else if (answer.pending) { waitState = "pending"; store("set", PENDING_KEY, "1"); startPoll(); }
      // Keep the start of the new answer in view when it is long.
      var top = m.offsetTop - log.offsetTop - 8;
      log.scrollTop = m.offsetHeight > log.clientHeight ? top : log.scrollHeight;
      settle(answer);
    }

    function fail(kind, msg) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      settle(null);
      if (!steps.length && !streamNode && !earlyNode) m.remove();
      else {
        live.remove();
        // a stream that never got its final check is not shown as an answer
        if (streamNode) streamNode.remove();
        if (earlyNode) earlyNode.remove();
        if (steps.length) m.insertBefore(buildStepsToggle(steps), m.firstChild);
      }
      var box = el("div", "pw-error");
      // a browser network error («Failed to fetch», «Load failed», «NetworkError…») is not for the client
      var offline = kind === "network" && (!msg || /fetch|network|load failed|no stream/i.test(msg));
      var txt = kind === "timeout" ? "Агент не ответил за " + Math.round(IDLE_TIMEOUT_MS / 1000) + " с."
        : kind === "empty" ? "Ответ не пришёл целиком."
        : offline ? "Нет связи с сервером. Проверьте интернет и повторите."
        : "Не удалось получить ответ: " + short(msg, 80);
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
    if (dialogId && dialogKey) body.dialog_key = dialogKey;
    if (!dialogId && !MOCK && contours.length > 1 && effectiveContour()) body.contour = effectiveContour();
    arm();
    var p = MOCK
      ? loadMock().then(function () { return window.PodborMock.chat(body, onEvent); })
      : streamChat(body, onEvent, ctrl && ctrl.signal, arm);
    p.then(function () { if (!finished) finish(); }, function (err) {
      if (!finished) fail("network", err && err.name === "AbortError" ? null : (err && err.message));
    });
    return settled;
  }

  // «Повторить вопрос»: once per client message, never after a manager has written in the dialog
  function addRetry(m, text) {
    if (retried[text] || managerSeen) return;
    var r = el("button", "pw-retry", "Повторить вопрос");
    r.type = "button";
    r.title = "Отправить тот же вопрос ещё раз";
    r.addEventListener("click", function () {
      if (busy || managerSeen) return;
      retried[text] = true;
      r.remove();
      send(text);
    });
    m.appendChild(r);
  }

  // ---------- «Позвать оператора» ----------
  // POST /api/dialogs/{id}/operator (app/api/main.py): the dialog goes to the manager queue at once, no model call.
  // With no dialog yet, the same words go through the chat: the server sees them and hands over with no model call.
  // While the dialog is with the operator, the API still runs the agent on each client message (the dialog stays
  // in the manager queue, app/agent/loop.py was_handoff): the strip says so, the input stays open.
  function updateOp() {
    var wait = waitState === "handoff";
    root.classList.toggle("pw-handoff", wait);
    opBar.hidden = wait;
    hoBar.hidden = !wait;
    hoMain.textContent = "";
    if (wait) {
      hoMain.appendChild(el("b", null, mgrHold ? "Диалог ведёт менеджер" : "Диалог у оператора"));
      var why = REASON_RU[handoffCode];
      if (mgrHold) { /* the manager has the dialog: no reason line */ }
      else if (HANDOFF_STRIP[handoffCode]) hoMain.appendChild(document.createTextNode(" · " + HANDOFF_STRIP[handoffCode]));
      else if (why) hoMain.appendChild(document.createTextNode(" · причина: " + why));
    }
    opBtn.disabled = busy || wait;
    opTxt.textContent = "Позвать оператора";
    opState.textContent = "";
    input.placeholder = wait ? "Допишите вопрос" : "Опишите задачу или назовите продукт";
  }
  function enterHandoff(code) {
    waitState = "handoff";
    if (code) { handoffCode = code; store("set", CODE_KEY, code); }
    histMark("mgr");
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
      : fetch(API + "/api/dialogs/" + encodeURIComponent(id) + "/operator", { method: "POST", headers: keyHeaders() }).then(function (r) {
          if (r.status === 404) return null;
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        });
    p.then(function (out) {
      m.remove();
      setBusy(false);
      if (!out) { dialogId = null; store("del", KEY); send(OP_LABELS[0]); return; }
      keepKey(out);
      var a = el("div", "pw-msg pw-msg-agent");
      renderAnswer(a, out, [], Date.now() - t0);
      log.appendChild(a);
      serverCount++; // the server stores the confirmation as an agent message
      enterHandoff(out.handoff_code || "client_request");
      scrollDown();
    }, function (err) {
      m.remove();
      setBusy(false);
      var box = el("div", "pw-error");
      var em = err && err.message;
      box.appendChild(el("span", null, !em || /fetch|network|load failed/i.test(em) ? "Нет связи с сервером: оператора позвать не удалось."
        : "Не удалось позвать оператора: " + short(em, 60)));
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
    return fetchDialog(dialogId).then(function (d) {
      if (!d) { dialogId = null; dialogKey = null; store("del", KEY); store("del", DKEY); showEmpty(); return; }
      var msgs = d.messages || [];
      // history: a dialog reopened after a reload is in the list too (its first client message)
      var fu = msgs.filter(function (x) { return x.role === "user" || x.role === "client"; })[0];
      if (fu && !firstText) firstText = fu.text || fu.content || "";
      histAdd();
      kpCustomer = d.kp_customer || null;
      if (d.contour && d.contour.contour) { dialogContour = d.contour.contour; renderContour(); }
      mgrHold = !!(d.slots && d.slots.mgr_hold);
      var fbMap = {};
      (d.feedback || []).forEach(function (f) { fbMap[Number(f.ts).toFixed(3)] = f.helpful; });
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
          var fbv = msg.ts != null ? fbMap[Number(msg.ts).toFixed(3)] : undefined;
          renderAnswer(m, ans, st, null, { ts: msg.ts, helpful: fbv });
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
      if (d.review && d.review.pending) {
        // review mode: the answer of the last question waits for the manager; the same calm slot as after the turn
        var ps = el("div", "pw-msg pw-msg-agent");
        renderAnswer(ps, { text: d.review.text, pending: true }, byTurn[groups[groups.length - 1]] || []);
        log.appendChild(ps);
        store("set", PENDING_KEY, "1");
      }
      if (status === "handoff") enterHandoff(d.dialog && d.dialog.handoff_code);
      else if (store("get", PENDING_KEY) || (d.review && d.review.pending)) waitState = "pending";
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
    if (MOCK) return loadMock().then(function () { return window.PodborMock.getDialog(id, dialogKey); });
    return fetch(API + "/api/dialogs/" + encodeURIComponent(id), { headers: keyHeaders() }).then(function (r) {
      // 404: no dialog; 401/403: the per-dialog key is missing or wrong (an old tab): start a new dialog
      if (r.status === 404 || r.status === 401 || r.status === 403) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }
  // a КП the manager approved (GET /api/dialogs/{id}: rendered.kp_approved): the card opens the rebuilt PDF (?v=)
  function markApprovedKp(msgs) {
    (msgs || []).forEach(function (msg) {
      var r = msg.rendered;
      var m = r && r.kp_approved && /\/kp\/([0-9a-f]{32})\.pdf/.exec(String(r.kp_url || ""));
      if (!m) return;
      Array.prototype.forEach.call(log.querySelectorAll('.pw-file[data-kp="' + m[1] + '"]'), function (f) {
        var ku = String(r.kp_url);
        f.href = ku.charAt(0) === "/" ? API + ku : ku;
        var nm = f.querySelector(".pw-file-name"), sb = f.querySelector(".pw-file-sub");
        if (nm) nm.textContent = "КП, проверено менеджером (PDF)";
        if (sb) sb.textContent = "Подпись и печать ставит менеджер";
      });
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
        if (msg.role === "manager") { addManager(txt, true); got = true; }
        else if (msg.role === "assistant" || msg.role === "agent") {
          var ans0 = msg.rendered || msg;
          var slots = log.querySelectorAll(".pw-pending-slot");
          var slot = slots.length ? slots[slots.length - 1] : null;
          if (slot && (ans0.reviewed || waitState === "pending")) {
            // review mode: the approved answer goes into the same message slot, its step log stays on top
            var keepMeta = slot.querySelector(".pw-meta");
            slot.textContent = "";
            slot.classList.remove("pw-pending-slot");
            slot.classList.add("pw-fresh");
            renderAnswer(slot, ans0.text ? ans0 : Object.assign({}, ans0, { text: txt }), []);
            if (keepMeta) slot.insertBefore(keepMeta, slot.firstChild);
            Array.prototype.forEach.call(log.querySelectorAll(".pw-pending-slot"), function (x) { x.remove(); });
            got = true;
            return;
          }
          // assist mode: the manager approved the agent draft and sent it; "turn": the answer of a reloaded turn
          var m = el("div", "pw-msg pw-msg-agent");
          if (waitState !== "turn" && !ans0.reviewed) {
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
      markApprovedKp(msgs);
      if (msgs.length > serverCount) serverCount = msgs.length;
      if (got) {
        scrollDown();
        if (waitState === "pending") { store("del", PENDING_KEY); }
      }
      var status = (d.dialog && d.dialog.status) || d.status;
      mgrHold = !!(d.slots && d.slots.mgr_hold);
      if (waitState === "pending" && !got && status === "handoff") {
        // review mode, «Не отправлять»: the manager writes the answer himself
        Array.prototype.forEach.call(log.querySelectorAll(".pw-pending-slot"), function (x) {
          x.classList.remove("pw-pending-slot");
          var t = x.querySelector(".pw-text");
          if (t) t.textContent = "Ответ подготовит менеджер, он напишет здесь.";
        });
        store("del", PENDING_KEY);
        enterHandoff(d.dialog && d.dialog.handoff_code);
      }
      if (waitState === "handoff" && status && status !== "handoff") { waitState = null; handoffCode = null; store("del", CODE_KEY); }
      if (waitState === "handoff" && d.dialog && d.dialog.handoff_code && d.dialog.handoff_code !== handoffCode) {
        handoffCode = d.dialog.handoff_code; store("set", CODE_KEY, handoffCode);
      }
      if ((waitState === "pending" || waitState === "turn") && got) waitState = null;
      if (!waitState) Array.prototype.forEach.call(log.querySelectorAll(".pw-waiting"), function (x) { x.remove(); });
      updateOp();
    }).catch(function () { /* network blip: try again on the next tick */ }).then(startPoll);
  }

  function reset() {
    if (busy) return;
    histAdd();
    clearDialog();
    restored = true;
    showEmpty();
    input.value = "";
    input.focus();
  }
  // the state of the current dialog goes away (reset and a switch from the history list share it)
  function clearDialog() {
    root.classList.remove("pw-histopen");
    histBtn.setAttribute("aria-expanded", "false");
    firstText = null;
    stopPoll();
    waitState = null;
    handoffCode = null;
    dialogKey = null;
    dialogContour = null;
    mgrHold = false;
    closeContourMenu();
    renderContour();
    store("del", CODE_KEY);
    store("del", DKEY);
    store("del", FORM_KEY);
    kpCustomer = null;
    kpEditing = false;
    updateOp();
    serverCount = 0;
    store("del", PENDING_KEY);
    dialogId = null;
    store("del", KEY);
    if (MOCK && window.PodborMock && window.PodborMock.reset) window.PodborMock.reset();
    log.textContent = "";
    root.classList.remove("pw-wide");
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
  histBtn.addEventListener("click", function () {
    if (root.classList.contains("pw-histopen")) histHide(); else histShow();
  });
  histBack.addEventListener("click", histHide);
  histClear.addEventListener("click", histClearAll);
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
    if (e.key === "Escape") { if (root.classList.contains("pw-histopen")) histHide(); else close(); return; }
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
    send: function (text) { return open().then(function () { return send(text); }); }
  };

  // ---------- storyboard scenes (?mock=1&scene=<n>) ----------
  // Each scene replays its earlier turns at full speed, then puts the scene's own message into the input,
  // so the presenter presses Enter on camera. Scene 9 is the manager screen.
  var SCENES = {
    1: { before: [], next: "" },
    2: { before: [], next: "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников" },
    3: { before: ["не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", "Exchange"],
         next: "рабочие места Windows, бюджет средний" },
    4: { before: ["не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", "Exchange",
                  "рабочие места Windows, бюджет средний"], next: "а есть ли российский аналог?" },
    5: { before: ["не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", "Exchange",
                  "рабочие места Windows, бюджет средний", "а есть ли российский аналог?"], next: "берём оба, подготовьте КП" },
    6: { before: [], next: "нужен MDaemon Standard" },
    7: { before: ["нужен MDaemon Standard"], next: "оплатили счёт вчера, когда придёт ключ?" },
    8: { before: ["не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", "Exchange",
                  "рабочие места Windows, бюджет средний"], next: "дадите скидку 15 %?" }
  };
  function playScene(n) {
    if (n === 9) { location.href = "manager.html?mock=1&open=7f3a21c90b44" + (VER ? "&v=" + VER : ""); return; }
    var sc = SCENES[n];
    if (!sc) return;
    store("del", KEY);
    dialogId = null;
    restored = false;
    loadMock().then(function () {
      window.PodborMock.reset();
      window.PodborMock.speed = 0;
      return open();
    }).then(function () {
      reset();
      var chain = Promise.resolve();
      sc.before.forEach(function (t) { chain = chain.then(function () { return send(t); }); });
      return chain;
    }).then(function () {
      window.PodborMock.speed = 1;
      input.value = sc.next;
      autosize();
      input.focus();
      log.scrollTop = log.scrollHeight;
    });
  }

  loadContours();
  document.addEventListener("click", function (e) {
    // composedPath: a menu item that rebuilds the menu is already detached when this runs
    var path = e.composedPath ? e.composedPath() : [];
    if (!cMenu.hidden && path.indexOf(cMenu) < 0 && path.indexOf(cBtn) < 0 && e.target !== cBtn) closeContourMenu();
  });
  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
  if (SCENE) {
    var go = function () { playScene(SCENE); };
    if (document.body) go(); else document.addEventListener("DOMContentLoaded", go);
  } else if (dialogId) {
    // A dialog in this tab survives a reload: reopen it.
    var reopen = function () { open(); };
    if (document.body) reopen(); else document.addEventListener("DOMContentLoaded", reopen);
  }
})();
