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

  // ---- real feed offers (2026-11-25), in the card shape of app/agent/render.py ----
  var LEGAL = "Позиция для юридических лиц: физическому лицу её не продают, нужен вариант для физлиц или менеджер.";
  var KES_STD = {
    offer_id: "4986", name: "Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов",
    article: "KL4863RAQFS", price: "2715.30", price_text: "2715.30 ₽", unit: "за единицу", availability: "доступно к заказу",
    url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/", quantity: 50, total: "135765", covers: 50, buyer_note: LEGAL
  };
  var KES_ADV = {
    offer_id: "4857", name: "Kaspersky Endpoint Security для бизнеса Расширенный лицензия Base на 1 год по количеству узлов",
    article: "KL4867RAQFS", price: "3940.20", price_text: "3940.20 ₽", unit: "за единицу", availability: "доступно к заказу",
    url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/", quantity: 50, total: "197010", covers: 50, buyer_note: LEGAL
  };
  var KS_MAIL = {
    offer_id: "3850", name: "Kaspersky Security для почтовых серверов базовая лицензия на 1 год по количеству почтовых адресов",
    article: "KL4313RAQFS", price: "1670.94", price_text: "1670.94 ₽", unit: "за единицу", availability: "доступно к заказу",
    url: "https://store.softline.ru/kaspersky/kl4313raqfs-3850/", quantity: 50, total: "83547", covers: 50, buyer_note: LEGAL
  };
  var DRWEB_50 = {
    offer_id: "229556", name: "Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
    article: "LBW-BC-12M-50-A3", price: "80818.40", price_text: "80818.40 ₽", unit: "за пакет на 50", availability: "доступно к заказу",
    url: "https://store.softline.ru/drweb/lbw-bc-12m-50-a3-229556/", quantity: 1, total: "80818.40", covers: 50, buyer_note: LEGAL
  };
  var MDAEMON_30 = {
    offer_id: "19577", name: "MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 30 пользователей",
    article: "ID Store 19577", price: "87396", price_text: "87396 ₽", unit: "за пакет на 30", availability: "доступно к заказу",
    url: "https://store.softline.ru/alt-n-technologies-ltd/-19577/", quantity: 1, total: "87396", covers: 30, buyer_note: LEGAL
  };
  var MYOFFICE = {
    offer_id: "502704", name: "МойОфис Стандартный, сертифицированный ФСТЭК, корпоративная лицензия на 1 устройство, бессрочная",
    article: "X5-STD-CF-3NDNL-A", price: "34810", price_text: "34810 ₽", unit: "за единицу", availability: "под заказ, срок уточнит менеджер",
    url: "https://store.softline.ru/ncloudtech/x5-std-cf-3ndnl-a-502704/", quantity: null, total: null, covers: null
  };
  var SRC_KASPERSKY = { id: "ru:kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", title: "Kaspersky Endpoint Security для бизнеса Стандартный: Лаборатория Касперского, российский разработчик", url: "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky" };
  var SRC_DRWEB = { id: "ru:drweb", title: "Доктор Веб: российский разработчик (проверка в реестре российского ПО)", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_MYOFFICE = { id: "ru:ncloudtech/стандартный-3", title: "МойОфис Стандартный 3: раздел витрины «Российское офисное ПО» (проверка в реестре российского ПО)", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_FEED_KES = { id: "offer:4986", title: KES_STD.name, url: KES_STD.url };
  var SRC_FEED_DRWEB = { id: "offer:229556", title: DRWEB_50.name, url: DRWEB_50.url };
  var SRC_KBM = { id: "kbm:3", title: "ответ менеджера от 2026-11-26", url: null };
  var SRC_DELIVERY = { id: "kb:payment_legal", title: "Store: оплата и доставка", url: "https://store.softline.ru/delivery_info/" };

  var DEMO_QR = [
    "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
    "нужен MDaemon Standard на 25 пользователей на год",
    "есть ли российский аналог Microsoft Office?",
    "посчитайте: KL4863RAQFS 50 шт., KL4313RAQFS 50 шт., LBW-BC-12M-50-A3 1 шт."
  ];

  // Each scene: steps (tool, args, result_summary, ms) + answer. Texts follow real answers of the server (2026-11-26).
  var SCENES = {
    need1: {
      steps: [
        { tool: "need_variants", args: { category_ids: [101, 102], quantity: 50, slots: {} }, result_summary: "сначала один уточняющий вопрос: инфраструктура", ms: 6 }
      ],
      answer: {
        text: "Понял: нужно защитить почту и файлы для 50 сотрудников. Подберу варианты точнее, если уточню одно: какой у вас почтовый сервер: Exchange, свой Linux-сервер или облачная почта?",
        cards: [], sources: [], handoff: false,
        quick_replies: ["Exchange", "Свой Linux-сервер", "Облачная почта", "Не знаю"]
      }
    },
    need2: {
      steps: [
        { tool: "catalog_search", args: { query: "защита почтового сервера Exchange и рабочих мест", priced_only: true }, result_summary: "6 линеек, потребность: Антивирус для компании (рабочие места и файлы)", ms: 41 }
      ],
      answer: {
        text: "**2. На какой срок нужна лицензия?**",
        cards: [], sources: [], handoff: false, quick_replies: ["1 год", "2 года"]
      }
    },
    need3: {
      steps: [
        { tool: "line_variants", args: { line_id: "kaspersky-kes-std", line_title: "Kaspersky Endpoint Security для бизнеса Стандартный", slots: { term_months: 12 } }, result_summary: "тип лицензии: новая, продление", ms: 23 }
      ],
      answer: {
        text: "**3. Это новая покупка или продление?**\nДля продления менеджеру нужен номер текущей лицензии.",
        cards: [], sources: [], handoff: false, quick_replies: ["Новая покупка", "Продление"]
      }
    },
    variants: {
      steps: [
        { tool: "need_variants", args: { category_ids: [101, 102], quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "2 варианта: Kaspersky, Доктор Веб", ms: 64 },
        { tool: "pick_offer", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "exact: 4986, диапазон 50-99, 2 715,30 x 50", ms: 18 },
        { tool: "pick_offer", args: { line_id: "drweb-complex", line_title: "Доктор Веб Комплексная защита", quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "exact: 229556, пакет на 50 ПК", ms: 21 }
      ],
      answer: {
        text: "Два варианта на **50 сотрудников**, новая лицензия на 1 год:\n- **Kaspersky Endpoint Security Стандартный**: защита рабочих мест и файловых серверов, цена за узел.\n- **Доктор Веб Комплексная защита**: рабочие места, файлы и почта в одном пакете на 50 ПК, с центром управления.",
        cards: [KES_STD, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], handoff: false,
        quick_replies: ["А есть российский аналог?", "Оформить КП на Kaspersky", "Оформить КП на Доктор Веб"]
      }
    },
    russian: {
      steps: [
        { tool: "find_analogs", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", russian_only: true }, result_summary: "Kaspersky и Доктор Веб: российские, источник: перечень поставщика", ms: 31 }
      ],
      answer: {
        text: "Оба варианта уже российские: разработчики «Лаборатория Касперского» и «Доктор Веб». Проверить запись можно в реестре российского ПО по ссылкам ниже.",
        cards: [], sources: [SRC_KASPERSKY, SRC_DRWEB], handoff: false,
        quick_replies: ["Оформить КП на Kaspersky", "Оформить КП на Доктор Веб"]
      }
    },
    kp: {
      steps: [
        { tool: "kp_draft", args: { items: [{ offer_id: "4986", quantity: 50 }] }, result_summary: "КП KP-20261126-0007, 1 поз.", ms: 142 }
      ],
      answer: {
        text: "Черновик КП готов: KES для бизнеса Стандартный, 50 узлов, 1 год, итого **135 765,00 ₽**.\nМенеджер проверит условия и пришлёт финальную версию.",
        cards: [], sources: [], handoff: false, kp_url: "mock-kp.pdf", quick_replies: []
      }
    },
    kpMd: {
      steps: [
        { tool: "kp_draft", args: { items: [{ offer_id: "19577", quantity: 1 }] }, result_summary: "КП KP-20261126-0008, 1 поз.", ms: 131 }
      ],
      answer: {
        text: "Черновик КП готов: MDaemon Messaging Server, пакет на 30 пользователей, 1 год, итого **87 396,00 ₽**.\nМенеджер проверит условия и пришлёт финальную версию.",
        cards: [], sources: [], handoff: false, kp_url: "mock-kp-mdaemon.pdf", quick_replies: []
      }
    },
    mdaemon: {
      steps: [
        { tool: "catalog_search", args: { query: "MDaemon Standard" }, result_summary: "8 линеек, потребность: Почтовый сервер", ms: 52 },
        { tool: "line_variants", args: { line_id: "mdaemon-ms", line_title: "MDaemon Messaging Server", slots: { term_months: 12 } }, result_summary: "135 предложений, открыто: нет", ms: 37 },
        { tool: "pick_offer", args: { line_id: "mdaemon-ms", line_title: "MDaemon Messaging Server", quantity: 25, slots: { term_months: 12, license_kind: "new" } }, result_summary: "exact: MDaemon Messaging Server, 30 пользователей", ms: 19 }
      ],
      answer: {
        text: "Редакции Standard у MDaemon в каталоге нет. Ближайший вариант: MDaemon Messaging Server, пакет до 30 пользователей, новая лицензия на 1 год. Пакета ровно на 25 пользователей нет, поэтому берётся пакет на 30.",
        cards: [MDAEMON_30], sources: [{ id: "offer:19577", title: MDAEMON_30.name, url: MDAEMON_30.url }], handoff: false,
        quick_replies: ["Оформить КП", "Нужен другой вариант", "Связаться с менеджером"]
      }
    },
    office: {
      steps: [
        { tool: "catalog_search", args: { query: "офисный пакет", russian_only: true }, result_summary: "8 линеек, потребность: Офисный пакет", ms: 48 },
        { tool: "find_analogs", args: { line_id: "ms-office", line_title: "Microsoft Office", russian_only: true }, result_summary: "4 аналогов (российские)", ms: 29 }
      ],
      answer: {
        text: "Да. Российский аналог в каталоге: **МойОфис Стандартный**, текст, таблицы и презентации, есть версия с сертификатом ФСТЭК.\n\nСейчас позиция под заказ, срок поставки уточнит менеджер.",
        cards: [MYOFFICE], sources: [SRC_MYOFFICE], handoff: false,
        quick_replies: ["Сколько нужно лицензий?", "Позвать менеджера"]
      }
    },
    list: {
      steps: [
        { tool: "lookup_list", args: { items: [{ code: "KL4863RAQFS", quantity: 50 }, { code: "KL4313RAQFS", quantity: 50 }, { code: "LBW-BC-12M-50-A3", quantity: 1 }] }, result_summary: "найдено 3 из 3, с ценой 3", ms: 44 }
      ],
      answer: {
        text: "Все три позиции найдены и посчитаны:\n\n1. Kaspersky Endpoint Security для бизнеса Стандартный, 1 год, 50 узлов.\n2. Kaspersky Security для почтовых серверов, 1 год, 50 почтовых адресов.\n3. Доктор Веб Комплексная защита + Центр управления, 1 год, пакет на 50 ПК.\n\nВсе три позиции продаются только юридическим лицам. Могу подготовить черновик КП для проверки менеджером.",
        cards: [KES_STD, KS_MAIL, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], handoff: false,
        quick_replies: ["Подготовить КП", "Нужен вариант для физлица"]
      }
    },
    payment: {
      steps: [
        { tool: "kb_search", args: { query: "оплата юрлицо постоплата" }, result_summary: "2 записей", ms: 3 }
      ],
      answer: {
        text: "Юрлицо оплачивает заказ по счёту. Счёт формирует Store после оформления заказа, реквизиты организации вводятся при оформлении.",
        cards: [], sources: [SRC_KBM, SRC_DELIVERY], handoff: false, quick_replies: ["Подобрать продукт"]
      }
    },
    handoff: {
      steps: [
        { tool: "handoff", args: { reason: "Запрос скидки 15% и отсрочки платежа 30 дней", summary: "Клиент просит скидку и постоплату" }, result_summary: "в очереди менеджера", ms: 5 }
      ],
      answer: {
        text: "Скидки и отсрочку платежа согласует менеджер, я не могу подтвердить их сам. Я передал ему запрос вместе с подбором. Менеджер ответит в этом диалоге.",
        cards: [], sources: [], handoff: true, quick_replies: []
      }
    },
    fallback: {
      steps: [
        { tool: "catalog_search", args: { query: "запрос клиента" }, result_summary: "демо-режим", ms: 15 }
      ],
      answer: {
        text: "Это демо-режим без сервера. Выберите один из сценариев:",
        cards: [], sources: [], handoff: false, quick_replies: DEMO_QR
      }
    }
  };
  var MOCK_MANAGER_REPLY = "Добрый день! Скидку 7 % на 50 узлов согласовали, постоплата 30 дней возможна по договору. Пришлю КП с новой ценой в течение часа.";
  var MOCK_REPLY_AFTER_MS = 6000;

  function pickScene(text, h) {
    var t = text.toLowerCase();
    if (/российск|отечествен|аналог/.test(t) && /office|офис/.test(t)) return "office";
    if (/российск|отечествен|аналог/.test(t)) return "russian";
    if (/(^|[^а-яё])кп([^а-яё]|$)|коммерческ/.test(t)) return h.last === "mdaemon" ? "kpMd" : "kp";
    if (/[a-z]{2}\d{3,}|lbw-|kl\d{4}/i.test(t) && /шт/.test(t)) return "list";
    if (/скидк|отсрочк|постоплат|менеджер/.test(t)) return "handoff";
    if (/оплат|юрлиц|счёт|счет/.test(t)) return "payment";
    if (/mdaemon/.test(t)) return "mdaemon";
    if (/почт|файл|защит|не знаю, что/.test(t) && !h.stage) return "need1";
    if (h.stage === "need1") return "need2";
    if (h.stage === "need2") return "need3";
    if (h.stage === "need3") return "variants";
    return "fallback";
  }

  function chat(body, emit) {
    var h = load();
    if (!body.dialog_id || body.dialog_id !== h.id) {
      h = { id: "demo-" + Date.now().toString(36), messages: [], stage: 0, status: "open" };
    }
    var name = pickScene(body.message, h);
    var scene = SCENES[name];
    var t0 = Date.now();
    // like the server: the first step (n = 0) carries the dialog id, and the client message is stored at once
    h.messages.push({ role: "user", text: body.message });
    save(h);
    emit("step", { n: 0, tool: "start", args: {}, result_summary: "запрос принят", ms: 0, dialog_id: h.id });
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
      if (/^(need1|need2|need3)$/.test(name)) h.stage = name;
      else if (name !== "fallback") h.stage = "done";
      if (name === "handoff") { h.status = "handoff"; h.handoffAt = Date.now(); }
      h.messages.push(Object.assign({ role: "assistant", steps: scene.steps }, scene.answer));
      save(h);
      var cached = 3800 + 700 * scene.steps.length;
      emit("done", {
        dialog_id: h.id,
        usage: { calls: scene.steps.length + 1, tokens_in: 4200 + 900 * scene.steps.length, tokens_out: 310, tokens_cached: cached, cost_rub: 0.07 },
        ms: Date.now() - t0
      });
    });
  }

  // Public dialog view. After a hand-off a canned manager reply appears in a few seconds (the widget polls).
  function getDialog(id) {
    var h = load();
    if (h.id !== id) return Promise.resolve(null);
    if (h.status === "handoff" && h.handoffAt && Date.now() - h.handoffAt > MOCK_REPLY_AFTER_MS) {
      h.messages.push({ role: "manager", text: MOCK_MANAGER_REPLY });
      h.status = "open";
      save(h);
    }
    return Promise.resolve({ dialog: { id: h.id, status: h.status || "open" }, messages: h.messages, slots: {}, steps: [], masked: true });
  }

  function reset() {
    try { window.sessionStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
  }

  // ---------------- manager mock ----------------
  function ago(min) { return new Date(Date.now() - min * 60000).toISOString(); }

  var D1 = {
    dialog_id: "d-7f3a21", status: "kp_draft", created_at: ago(14), updated_at: ago(3),
    page_url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/",
    summary: "Компания на 50 сотрудников хочет защитить почту и файлы. Exchange, новая лицензия на 1 год. Выбрала KES Стандартный, попросила КП.",
    slots: { need: "защита почты и файлов", quantity: 50, term: "1 год", license_kind: "новая", legal_form: "юрлицо", mail: "Exchange" },
    offers: [KES_STD, DRWEB_50],
    kp: { id: "kp-0007", url: "mock-kp.pdf", status: "draft", total: "135765.00" },
    messages: [
      { role: "user", text: "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников", created_at: ago(14) },
      { role: "assistant", text: SCENES.need1.answer.text, steps: SCENES.need1.steps, created_at: ago(14) },
      { role: "user", text: "Exchange", created_at: ago(13) },
      { role: "assistant", text: SCENES.need2.answer.text, steps: SCENES.need2.steps, created_at: ago(13) },
      { role: "user", text: "1 год", created_at: ago(12) },
      { role: "assistant", text: SCENES.need3.answer.text, steps: SCENES.need3.steps, created_at: ago(12) },
      { role: "user", text: "Новая покупка", created_at: ago(11) },
      { role: "assistant", text: SCENES.variants.answer.text, cards: [KES_STD, DRWEB_50], steps: SCENES.variants.steps, created_at: ago(11) },
      { role: "user", text: "А есть российский аналог?", created_at: ago(6) },
      { role: "assistant", text: SCENES.russian.answer.text, sources: [SRC_KASPERSKY, SRC_DRWEB], steps: SCENES.russian.steps, created_at: ago(6) },
      { role: "user", text: "Оформить КП на Kaspersky", created_at: ago(3) },
      { role: "assistant", text: SCENES.kp.answer.text, kp_url: "mock-kp.pdf", steps: SCENES.kp.steps, created_at: ago(3) }
    ]
  };
  // Hand-off summaries in the server format (app/agent/tools.py handoff_summary), from a real dialog of 2026-11-26.
  var D2 = {
    dialog_id: "d-fdbb87", status: "handoff", created_at: ago(9), updated_at: ago(7),
    page_url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/",
    handoff_reason: "Запрос скидки 15% и отсрочки платежа 30 дней (постоплата)",
    handoff_summary: "Причина: Запрос скидки 15% и отсрочки платежа 30 дней (постоплата), решение за менеджером\n" +
      "Потребность: Kaspersky Endpoint Security для бизнеса Стандартный, 50 узлов, новая лицензия на 1 год\n" +
      "Параметры: legal_form=юрлицо\n" +
      "Предложено: Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов (id 4986): 50 × 2715.30 = 135765 руб., покрывает 50\n" +
      "Открытый вопрос клиента: а можно скидку 15% и постоплату 30 дней?\n" +
      "Сводка агента: Юрлицо хочет KES Стандартный, 50 узлов, новая лицензия на 1 год. Подобрано и посчитано: итого 135 765 ₽. Клиент просит скидку 15% и постоплату 30 дней. КП пока не формировалось.",
    slots: { need: "Kaspersky Endpoint Security для бизнеса Стандартный, 50 узлов", legal_form: "юрлицо" },
    offers: [KES_STD],
    messages: [
      { role: "user", text: "нужен Kaspersky Endpoint Security для бизнеса Стандартный на 50 узлов, новая лицензия на 1 год", created_at: ago(9) },
      { role: "assistant", text: "Нашёл позицию: KES для бизнеса Стандартный, новая лицензия на 12 месяцев, 50 узлов (диапазон 50-99). Позиция для юридических лиц. Оформить коммерческое предложение?", cards: [KES_STD], steps: [{ tool: "lookup_list", args: { items: ["Kaspersky Endpoint Security Стандартный"] }, result_summary: "найдено 1 из 1, с ценой 1", ms: 40 }], created_at: ago(9) },
      { role: "user", text: "а можно скидку 15% и постоплату 30 дней?", created_at: ago(7) },
      { role: "assistant", text: SCENES.handoff.answer.text, handoff: true, steps: SCENES.handoff.steps, created_at: ago(7) }
    ]
  };
  var D3 = {
    dialog_id: "d-91bc04", status: "handoff", created_at: ago(41), updated_at: ago(38),
    page_url: "https://store.softline.ru/ncloudtech/",
    handoff_reason: "Нет цены в каталоге: МойОфис под заказ, госзаказчик",
    handoff_summary: "Причина: Нет цены в каталоге: МойОфис под заказ, госзаказчик\n" +
      "Потребность: российский офисный пакет на 120 рабочих мест\n" +
      "Параметры: quantity=120, org_type=государственная, russian_only=да\n" +
      "Кандидаты: 502704\n" +
      "Открытый вопрос клиента: Нужен российский офис на 120 мест для госучреждения, по 44-ФЗ",
    slots: { need: "офисный пакет", quantity: 120, org_type: "государственная", russian_only: "да" },
    offers: [MYOFFICE],
    messages: [
      { role: "user", text: "Нужен российский офис на 120 мест для госучреждения, по 44-ФЗ", created_at: ago(41) },
      { role: "assistant", text: "Подходит **МойОфис Стандартный**, он в реестре отечественного ПО. В каталоге позиция под заказ, поэтому цену и срок даст менеджер.", cards: [MYOFFICE], sources: [SRC_MYOFFICE], handoff: true, steps: SCENES.office.steps.concat([{ tool: "handoff", args: { reason: "no_price" }, result_summary: "в очереди", ms: 6 }]), created_at: ago(40) }
    ]
  };
  var D4 = {
    dialog_id: "d-c40a77", status: "closed", created_at: ago(180), updated_at: ago(176),
    summary: "Вопрос про оплату для юрлица. Ответ из базы знаний (ответ менеджера), без менеджера.",
    slots: { need: "вопрос об оплате" }, offers: [],
    messages: [
      { role: "user", text: "как оплатить заказ юрлицу?", created_at: ago(180) },
      { role: "assistant", text: SCENES.payment.answer.text, sources: [SRC_KBM, SRC_DELIVERY], steps: SCENES.payment.steps, created_at: ago(179) }
    ]
  };
  var D5 = {
    dialog_id: "d-8e108a", status: "open", created_at: ago(60), updated_at: ago(59),
    summary: "Список из 3 артикулов: все найдены и посчитаны, итого 299 312,40 ₽.",
    slots: { legal_form: "юрлицо" }, offers: [KES_STD, KS_MAIL, DRWEB_50],
    messages: [
      { role: "user", text: DEMO_QR[3], created_at: ago(60) },
      { role: "assistant", text: SCENES.list.answer.text, cards: [KES_STD, KS_MAIL, DRWEB_50], steps: SCENES.list.steps, created_at: ago(59) }
    ]
  };
  var DIALOGS = [D2, D1, D3, D5, D4];
  var KB = [
    { id: 3, question: "как оплатить заказ юрлицу, можно ли постоплату?", answer: "Юрлицо оплачивает заказ по счёту. Постоплату даём по договору после проверки, срок до 30 дней.", author: "Анна К.", date: new Date().toISOString().slice(0, 10), source: "manager", dialog_id: "d-c40a77" },
    { id: 2, question: "можно ли перенести лицензию Kaspersky на другое юрлицо?", answer: "Перенос лицензии на другое юрлицо делает вендор по письму от обеих организаций. Срок 5-10 рабочих дней.", author: "Анна К.", date: "2026-11-25", source: "manager", dialog_id: "d-5a1190" }
  ];

  function listItem(d) {
    var last = d.messages[d.messages.length - 1];
    return {
      dialog_id: d.dialog_id, status: d.status, created_at: d.created_at, updated_at: d.updated_at,
      summary: d.handoff_reason || d.summary, reason: d.handoff_reason || (d.kp ? "kp_draft" : null),
      kind: d.kp && d.kp.status === "draft" ? "kp" : (d.status === "handoff" ? "handoff" : null),
      kp_id: d.kp ? d.kp.id : null, kp_url: d.kp ? d.kp.url : null,
      last_message: last ? last.text : "", n_messages: d.messages.length
    };
  }

  function manager(method, path, body) {
    var p = path.replace(/^\/api\/manager/, "");
    var m;
    if (p === "/stats") {
      // same keys as GET /api/manager/stats (app/agent/memory.py stats)
      return { dialogs: 128, handoff: 23, handoff_share: 0.18, closed_without_manager: 74, closed_without_manager_share: 0.617,
               outcomes: { offer: 52, kb: 19, clarify: 31, handoff: 23, refuse: 3 }, turns: 301, avg_turn_ms: 6400,
               calls: 820, tokens_in: 13100000, tokens_out: 302000, tokens_cached: 11800000, cost_rub: 38.4,
               avg_cost_rub_per_dialog: 0.32, kb_added: KB.length };
    }
    if (p === "/queue") {
      return { items: DIALOGS.filter(function (d) { return d.status === "handoff" || (d.kp && d.kp.status === "draft"); }).map(listItem) };
    }
    if (p === "/dialogs") return { items: DIALOGS.map(listItem) };
    if (p === "/kb") return { items: KB.slice() };
    if (p === "/unanswered") {
      return { items: [
        { dialog_id: "d-0b33e2", question: "Есть ли у вас тендерный отдел для участия в закупке?", created_at: ago(130) },
        { dialog_id: "d-77aa10", question: "Работает ли Store с ИП на УСН без НДС?", created_at: ago(260) }
      ] };
    }
    if ((m = /^\/dialogs\/([^/]+)\/reply$/.exec(p)) && method === "POST") {
      var d = DIALOGS.filter(function (x) { return x.dialog_id === m[1]; })[0];
      var out = { ok: true };
      if (d) {
        d.messages.push({ role: "manager", text: body && body.text, created_at: new Date().toISOString() });
        d.status = "manager";
        if (body && body.save_to_kb) {
          var id = KB.reduce(function (a, k) { return Math.max(a, k.id); }, 0) + 1;
          KB.unshift({ id: id, question: body.question, answer: body.text, author: body.author || "менеджер",
                       date: new Date().toISOString().slice(0, 10), source: "manager", dialog_id: d.dialog_id });
          out.kb_id = id;
        }
      }
      return out;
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
