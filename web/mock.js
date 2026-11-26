/*
 * Mock mode (?mock=1): canned SSE turns for the widget and canned data for the manager screen.
 * All offers below are real rows of the Store feed of 2026-11-25 (offer id, article, price, URL).
 * Loaded only when the page URL has ?mock=1.
 */
(function () {
  "use strict";
  var KEY = "podbor.mock.history";
  var STEP_DELAY = 650;

  function load() {
    try { return JSON.parse(window.sessionStorage.getItem(KEY) || "null") || { id: null, messages: [], stage: 0 }; }
    catch (e) { return { id: null, messages: [], stage: 0 }; }
  }
  function save(h) {
    try { window.sessionStorage.setItem(KEY, JSON.stringify(h)); } catch (e) { /* storage blocked */ }
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  // ---- real feed offers (2026-11-25) ----
  var KES_STD = {
    offer_id: "4986", name: "Kaspersky Endpoint Security для бизнеса Стандартный, базовая лицензия на 1 год, 50-99 узлов",
    article: "KL4863RAQFS", unit_price: "2715.30", quantity: 50, total: "135765.00", unit: "узлов", price_unit: "per_unit",
    available: true, url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/"
  };
  var KES_ADV = {
    offer_id: "4857", name: "Kaspersky Endpoint Security для бизнеса Расширенный, лицензия Base на 1 год, 50-99 узлов",
    article: "KL4867RAQFS", unit_price: "3940.20", quantity: 50, total: "197010.00", unit: "узлов", price_unit: "per_unit",
    available: true, url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/"
  };
  var MDAEMON_30 = {
    offer_id: "19577", name: "MDaemon Messaging Server, лицензия с подпиской на обновления на 1 год, 30 пользователей",
    article: "ID Store 19577", price: "87396.00", unit: "комплект на 30 польз.", price_unit: "per_pack",
    available: true, url: "https://store.softline.ru/alt-n-technologies-ltd/-19577/"
  };
  var MYOFFICE = {
    offer_id: "502704", name: "МойОфис Стандартный, сертифицированный ФСТЭК, корпоративная лицензия на 1 устройство, бессрочная",
    article: "X5-STD-CF-3NDNL-A", price: "34810.00", unit: "устройство", price_unit: "per_unit",
    available: false, url: "https://store.softline.ru/ncloudtech/x5-std-cf-3ndnl-a-502704/"
  };
  var SRC_KASPERSKY = { id: "ru:kaspersky", title: "Реестр отечественного ПО: «Лаборатория Касперского»", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_MYOFFICE = { id: "ru:myoffice", title: "Реестр отечественного ПО: МойОфис", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_FEED_KES = { id: "offer:4986", title: "Карточка на Store: KES Стандартный", url: KES_STD.url };

  var DEMO_QR = [
    "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
    "нужен MDaemon на 25 пользователей",
    "есть ли российский аналог Microsoft Office?"
  ];

  // Each scene: steps (tool, args, result_summary, ms) + answer.
  var SCENES = {
    need1: {
      steps: [
        { tool: "catalog_search", args: { query: "защита почты" }, result_summary: "3 категории: Антивирусы для бизнеса, Защита почтовых серверов, Защита файловых серверов", ms: 412 },
        { tool: "catalog_search", args: { query: "защита файлов", priced_only: true }, result_summary: "8 линеек, 6 с ценой", ms: 388 }
      ],
      answer: {
        text: "Подберу защиту почты и файлов на 50 сотрудников. Задам три коротких вопроса.\n\n**1. Где работает почта?**",
        cards: [], sources: [], handoff: false,
        quick_replies: ["Свой почтовый сервер", "Облачная почта", "Не знаю"]
      }
    },
    need2: {
      steps: [
        { tool: "line_variants", args: { line_id: "kaspersky-kes-std", line_title: "Kaspersky Endpoint Security для бизнеса Стандартный", slots: {} }, result_summary: "открытые слоты: срок, тип лицензии, диапазон узлов", ms: 274 }
      ],
      answer: {
        text: "Понял. Защиту рабочих мест и файлов закроет одна лицензия на узлы.\n\n**2. На какой срок нужна лицензия?**",
        cards: [], sources: [], handoff: false, quick_replies: ["1 год", "2 года"]
      }
    },
    need3: {
      steps: [
        { tool: "line_variants", args: { line_id: "kaspersky-kes-std", line_title: "Kaspersky Endpoint Security для бизнеса Стандартный", slots: { term_months: 12 } }, result_summary: "тип лицензии: новая, продление, Cross-grade", ms: 251 }
      ],
      answer: {
        text: "**3. Это новая покупка или продление?**\nДля продления менеджеру нужен номер текущей лицензии.",
        cards: [], sources: [], handoff: false, quick_replies: ["Новая покупка", "Продление"]
      }
    },
    variants: {
      steps: [
        { tool: "pick_offer", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "exact: 4986, диапазон 50-99, 2 715,30 x 50", ms: 198 },
        { tool: "line_variants", args: { line_id: "kaspersky-kes-adv", line_title: "Kaspersky Endpoint Security для бизнеса Расширенный", slots: { term_months: 12, license_kind: "new" } }, result_summary: "1 позиция на диапазон 50-99", ms: 236 },
        { tool: "pick_offer", args: { line_id: "kaspersky-kes-adv", line_title: "KES для бизнеса Расширенный", quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "exact: 4857, диапазон 50-99, 3 940,20 x 50", ms: 204 }
      ],
      answer: {
        text: "Два варианта на **50 узлов**, новая лицензия на 1 год:\n- **Стандартный**: защита рабочих мест и файловых серверов, управление из одной консоли.\n- **Расширенный**: всё из Стандартного, плюс шифрование данных и управление уязвимостями.\n\nЦена за узел ниже, потому что 50 попадает в диапазон 50-99.",
        cards: [KES_STD, KES_ADV], sources: [SRC_FEED_KES], handoff: false,
        quick_replies: ["А есть российский аналог?", "Оформить КП на Стандартный", "Оформить КП на Расширенный"]
      }
    },
    russian: {
      steps: [
        { tool: "find_analogs", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", russian_only: true }, result_summary: "Kaspersky: российский, источник russian_vendors.yaml", ms: 301 }
      ],
      answer: {
        text: "Оба варианта уже российские: разработчик АО «Лаборатория Касперского», продукты в реестре отечественного ПО.\n\nЕсли нужен другой российский вендор, могу подобрать Dr.Web.",
        cards: [], sources: [SRC_KASPERSKY], handoff: false,
        quick_replies: ["Оформить КП на Стандартный", "Подобрать Dr.Web"]
      }
    },
    kp: {
      steps: [
        { tool: "kp_draft", args: { items: [{ offer_id: "4986", quantity: 50 }] }, result_summary: "КП-20261126-0007.pdf, 1 позиция, 135 765,00", ms: 842 }
      ],
      answer: {
        text: "Черновик КП готов: KES для бизнеса Стандартный, 50 узлов, 1 год, итого **135 765,00 ₽**.\nМенеджер проверит условия и пришлёт финальную версию.",
        cards: [], sources: [], handoff: false, kp_url: "mock-kp.pdf", quick_replies: []
      }
    },
    kpMd: {
      steps: [
        { tool: "kp_draft", args: { items: [{ offer_id: "19577", quantity: 1 }] }, result_summary: "КП-20261126-0008.pdf, 1 позиция, 87 396,00", ms: 790 }
      ],
      answer: {
        text: "Черновик КП готов: MDaemon Messaging Server, пакет на 30 пользователей, 1 год, итого **87 396,00 ₽**.\nМенеджер проверит условия и пришлёт финальную версию.",
        cards: [], sources: [], handoff: false, kp_url: "mock-kp.pdf", quick_replies: []
      }
    },
    mdaemon: {
      steps: [
        { tool: "lookup_list", args: { items: ["MDaemon"] }, result_summary: "линейка MDaemon Messaging Server, 510 позиций", ms: 233 },
        { tool: "line_variants", args: { line_id: "mdaemon-ms", line_title: "MDaemon Messaging Server", slots: {} }, result_summary: "пакеты 5..100 пользователей, нет пакета на 25", ms: 287 }
      ],
      answer: {
        text: "Пакета ровно на 25 пользователей в каталоге нет. Ближайший больший пакет: **30 пользователей**.\n\nЭто новая лицензия или продление подписки?",
        cards: [], sources: [], handoff: false, quick_replies: ["Новая лицензия на 1 год", "Продление на 1 год"]
      }
    },
    mdaemon2: {
      steps: [
        { tool: "pick_offer", args: { line_id: "mdaemon-ms", line_title: "MDaemon Messaging Server", quantity: 1, slots: { band: 30, license_kind: "new", term_months: 12 } }, result_summary: "exact: 19577, цена за пакет", ms: 191 }
      ],
      answer: {
        text: "Подходит пакет на 30 пользователей, цена за весь пакет. 5 мест останутся в запасе.",
        cards: [MDAEMON_30], sources: [], handoff: false, quick_replies: ["Оформить КП", "Позвать менеджера"]
      }
    },
    office: {
      steps: [
        { tool: "catalog_search", args: { query: "офисный пакет", russian_only: true }, result_summary: "МойОфис: 1 линейка", ms: 356 },
        { tool: "find_analogs", args: { line_id: "ms-office", line_title: "Microsoft Office", russian_only: true }, result_summary: "МойОфис Стандартный: реестр, запись есть", ms: 298 }
      ],
      answer: {
        text: "Да. Российский аналог в каталоге: **МойОфис Стандартный**, текст, таблицы и презентации, есть версия с сертификатом ФСТЭК.\n\nСейчас позиция под заказ, срок поставки уточнит менеджер.",
        cards: [MYOFFICE], sources: [SRC_MYOFFICE], handoff: false,
        quick_replies: ["Сколько нужно лицензий?", "Позвать менеджера"]
      }
    },
    handoff: {
      steps: [
        { tool: "handoff", args: { reason: "special_terms", summary: "Клиент просит особые условия оплаты" }, result_summary: "в очереди менеджера", ms: 120 }
      ],
      answer: {
        text: "Особые условия оплаты и цены согласует менеджер.",
        cards: [], sources: [], handoff: true, quick_replies: []
      }
    },
    fallback: {
      steps: [
        { tool: "catalog_search", args: { query: "запрос клиента" }, result_summary: "демо-режим", ms: 150 }
      ],
      answer: {
        text: "Это демо-режим без сервера. Выберите один из сценариев:",
        cards: [], sources: [], handoff: false, quick_replies: DEMO_QR
      }
    }
  };

  function pickScene(text, h) {
    var t = text.toLowerCase();
    if (/российск|отечествен|аналог/.test(t) && /office|офис/.test(t)) return "office";
    if (/российск|отечествен|аналог/.test(t)) return "russian";
    if (/(^|[^а-яё])кп([^а-яё]|$)|коммерческ/.test(t)) return h.last === "mdaemon2" ? "kpMd" : "kp";
    if (/менеджер|скидк|отсрочк|постоплат/.test(t)) return "handoff";
    if (/mdaemon/.test(t)) return "mdaemon";
    if (h.stage === "mdaemon") return "mdaemon2";
    if (/почт|файл|защит|не знаю, что/.test(t) && !h.stage) return "need1";
    if (h.stage === "need1") return "need2";
    if (h.stage === "need2") return "need3";
    if (h.stage === "need3") return "variants";
    return "fallback";
  }

  function chat(body, emit) {
    var h = load();
    if (!body.dialog_id || body.dialog_id !== h.id) {
      h = { id: "demo-" + Date.now().toString(36), messages: [], stage: 0 };
    }
    var name = pickScene(body.message, h);
    var scene = SCENES[name];
    var t0 = Date.now();
    var chain = wait(500);
    scene.steps.forEach(function (s, i) {
      chain = chain.then(function () {
        emit("step", Object.assign({ n: i + 1 }, s));
        return wait(STEP_DELAY);
      });
    });
    return chain.then(function () {
      emit("answer", scene.answer);
      h.last = name;
      if (/^(need1|need2|need3|mdaemon)$/.test(name)) h.stage = name;
      else if (name !== "fallback") h.stage = "done";
      h.messages.push({ role: "user", text: body.message });
      h.messages.push(Object.assign({ role: "assistant", steps: scene.steps }, scene.answer));
      save(h);
      emit("done", {
        dialog_id: h.id,
        usage: { calls: scene.steps.length + 1, tokens_in: 4200 + 900 * scene.steps.length, tokens_out: 310, cost_rub: 0.84 },
        ms: Date.now() - t0
      });
    });
  }

  function getDialog(id) {
    var h = load();
    if (h.id !== id) return Promise.resolve(null);
    return Promise.resolve({ dialog_id: h.id, messages: h.messages, slots: {}, steps: [] });
  }

  function reset() {
    try { window.sessionStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
  }

  // ---------------- manager mock ----------------
  function ago(min) { return new Date(Date.now() - min * 60000).toISOString(); }

  var D1 = {
    dialog_id: "d-7f3a21", status: "kp_draft", created_at: ago(14), updated_at: ago(3),
    page_url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/",
    summary: "Компания на 50 сотрудников хочет защитить почту и файлы. Свой почтовый сервер, новая лицензия на 1 год. Выбрал KES Стандартный, попросил КП.",
    slots: { need: "защита почты и файлов", quantity: 50, term: "1 год", license_kind: "новая", org_type: "коммерческая", platform: "Windows", mail: "свой сервер" },
    offers: [KES_STD, KES_ADV],
    kp: { id: "kp-0007", url: "mock-kp.pdf", status: "draft", total: "135765.00" },
    messages: [
      { role: "user", text: "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", created_at: ago(14) },
      { role: "assistant", text: SCENES.need1.answer.text, steps: SCENES.need1.steps, created_at: ago(14) },
      { role: "user", text: "Свой почтовый сервер", created_at: ago(13) },
      { role: "assistant", text: SCENES.need2.answer.text, steps: SCENES.need2.steps, created_at: ago(13) },
      { role: "user", text: "1 год", created_at: ago(12) },
      { role: "assistant", text: SCENES.need3.answer.text, steps: SCENES.need3.steps, created_at: ago(12) },
      { role: "user", text: "Новая покупка", created_at: ago(11) },
      { role: "assistant", text: SCENES.variants.answer.text, cards: [KES_STD, KES_ADV], steps: SCENES.variants.steps, created_at: ago(11) },
      { role: "user", text: "А есть российский аналог?", created_at: ago(6) },
      { role: "assistant", text: SCENES.russian.answer.text, sources: [SRC_KASPERSKY], steps: SCENES.russian.steps, created_at: ago(6) },
      { role: "user", text: "Оформить КП на Стандартный", created_at: ago(3) },
      { role: "assistant", text: SCENES.kp.answer.text, kp_url: "mock-kp.pdf", steps: SCENES.kp.steps, created_at: ago(3) }
    ]
  };
  var D2 = {
    dialog_id: "d-91bc04", status: "handoff", created_at: ago(41), updated_at: ago(38),
    page_url: "https://store.softline.ru/ncloudtech/",
    handoff_reason: "no_price",
    summary: "Госзаказчик, 120 рабочих мест, ищет российский офисный пакет. В фиде позиция МойОфис без цены и под заказ. Нужна цена и срок поставки.",
    slots: { need: "офисный пакет", quantity: 120, org_type: "государственная", russian_only: "да", term: "бессрочная" },
    offers: [MYOFFICE],
    messages: [
      { role: "user", text: "Нужен российский офис на 120 мест для госучреждения, по 44-ФЗ", created_at: ago(41) },
      { role: "assistant", text: "Подходит **МойОфис Стандартный**, он в реестре отечественного ПО. В каталоге позиция под заказ, поэтому цену и срок даст менеджер.", cards: [MYOFFICE], sources: [SRC_MYOFFICE], handoff: true, steps: SCENES.office.steps.concat([{ tool: "handoff", args: { reason: "no_price" }, result_summary: "в очереди", ms: 96 }]), created_at: ago(40) }
    ]
  };
  var D3 = {
    dialog_id: "d-2e88d0", status: "handoff", created_at: ago(95), updated_at: ago(90),
    page_url: "https://store.softline.ru/alt-n-technologies-ltd/",
    handoff_reason: "special_terms",
    summary: "Нужен MDaemon на 25 пользователей, выбран пакет на 30. Клиент просит постоплату 30 дней.",
    slots: { need: "почтовый сервер", product: "MDaemon Messaging Server", quantity: 25, term: "1 год", license_kind: "новая" },
    offers: [MDAEMON_30],
    messages: [
      { role: "user", text: "нужен MDaemon Standard на 25 пользователей", created_at: ago(95) },
      { role: "assistant", text: "Редакции «Standard» у MDaemon в каталоге нет. Пакета на 25 пользователей тоже нет, ближайший: **30 пользователей**.", cards: [MDAEMON_30], steps: SCENES.mdaemon.steps.concat(SCENES.mdaemon2.steps), created_at: ago(94) },
      { role: "user", text: "Ок, а можно постоплату 30 дней?", created_at: ago(91) },
      { role: "assistant", text: SCENES.handoff.answer.text, handoff: true, steps: SCENES.handoff.steps, created_at: ago(90) }
    ]
  };
  var D4 = {
    dialog_id: "d-c40a77", status: "closed", created_at: ago(180), updated_at: ago(176),
    summary: "Вопрос про оплату для юрлица. Ответ из базы знаний, без менеджера.",
    slots: { need: "вопрос об оплате" }, offers: [],
    messages: [
      { role: "user", text: "как оплатить заказ юрлицу?", created_at: ago(180) },
      { role: "assistant", text: "Способы оплаты для юрлиц описаны на странице «Оплата и доставка» Store. Ссылка ниже.", sources: [{ id: "kb:vat", title: "Store: оплата и доставка", url: "https://store.softline.ru/delivery_info/" }], steps: [{ tool: "kb_search", args: { query: "оплата юрлицо" }, result_summary: "1 статья", ms: 140 }], created_at: ago(179) }
    ]
  };
  var DIALOGS = [D1, D2, D3, D4];

  function listItem(d) {
    var last = d.messages[d.messages.length - 1];
    return {
      dialog_id: d.dialog_id, status: d.status, created_at: d.created_at, updated_at: d.updated_at,
      summary: d.summary, reason: d.handoff_reason || (d.kp ? "kp_draft" : null),
      kind: d.kp && d.kp.status === "draft" ? "kp" : (d.status === "handoff" ? "handoff" : null),
      kp_id: d.kp ? d.kp.id : null, kp_url: d.kp ? d.kp.url : null,
      last_message: last ? last.text : "", n_messages: d.messages.length
    };
  }

  function manager(method, path, body) {
    var p = path.replace(/^\/api\/manager/, "");
    var m;
    if (p === "/stats") {
      return { dialogs: 128, closed_no_manager_pct: 71.9, handoff_pct: 18.0, avg_answer_ms: 6400, cost_per_dialog_rub: 2.85 };
    }
    if (p === "/queue") {
      return { items: DIALOGS.filter(function (d) { return d.status === "handoff" || (d.kp && d.kp.status === "draft"); }).map(listItem) };
    }
    if (p === "/dialogs") return { items: DIALOGS.map(listItem) };
    if (p === "/unanswered") {
      return { items: [
        { dialog_id: "d-5a1190", question: "Можно ли перенести лицензию Kaspersky на другое юрлицо?", created_at: ago(55) },
        { dialog_id: "d-0b33e2", question: "Есть ли у вас тендерный отдел для участия в закупке?", created_at: ago(130) },
        { dialog_id: "d-77aa10", question: "Работает ли Store с ИП на УСН без НДС?", created_at: ago(260) }
      ] };
    }
    if ((m = /^\/dialogs\/([^/]+)\/reply$/.exec(p)) && method === "POST") {
      var d = DIALOGS.filter(function (x) { return x.dialog_id === m[1]; })[0];
      if (d) { d.messages.push({ role: "manager", text: body && body.text, created_at: new Date().toISOString() }); d.status = "manager"; }
      return { ok: true };
    }
    if ((m = /^\/kp\/([^/]+)\/approve$/.exec(p)) && method === "POST") {
      DIALOGS.forEach(function (x) { if (x.kp && x.kp.id === m[1]) { x.kp.status = "approved"; x.status = "kp_approved"; } });
      return { ok: true };
    }
    if ((m = /^\/dialogs\/([^/]+)$/.exec(p))) {
      return DIALOGS.filter(function (x) { return x.dialog_id === m[1]; })[0] || null;
    }
    return null;
  }

  function managerDialog(id) {
    var p = "/api/manager/dialogs/" + id;
    return manager("GET", p);
  }

  window.PodborMock = {
    chat: chat, getDialog: getDialog, reset: reset,
    manager: function (method, path, body) {
      return wait(180).then(function () {
        if (/^\/api\/dialogs\//.test(path)) return managerDialog(path.split("/").pop());
        return manager(method, path, body);
      });
    }
  };
})();
