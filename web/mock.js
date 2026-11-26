/*
 * Mock mode (?mock=1): canned SSE turns for the widget and canned data for the manager screen.
 * Every object has the shape of the real API (app/api/main.py, app/api/manager.py, app/agent/render.py,
 * app/agent/memory.py). All offers are real rows of the Store feed of 2026-11-25 (offer id, article, price, URL).
 * Texts follow real answers of the server (2026-11-26). Loaded only when the page URL has ?mock=1.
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
  function copy(o) { return JSON.parse(JSON.stringify(o)); }
  function now() { return Date.now() / 1000; }

  // ---- server texts (app/agent/prompts.py) ----
  var AI_DISCLAIMER = "Вам отвечает ИИ-ассистент магазина. Если нужен человек, нажмите «Позвать оператора».";
  var OPERATOR_TEXT = "Передал диалог оператору. Он ответит здесь, в этом чате; всё, что мы уже обсудили, он видит.";
  var OPERATOR_AGAIN_TEXT = "Диалог уже у оператора, он ответит здесь. Можете дописать вопрос, он его увидит.";
  var OPERATOR_OFFER = "Не уверен в точности ответа: могу сразу позвать оператора, он ответит здесь.";
  var OWNER_TAIL = "Я передал запрос: менеджер свяжется с вами и подготовит коммерческое предложение.";
  var OP = "Позвать оператора";
  var COUPON = "STORE5";

  // ---- real feed offers (2026-11-25), in the card shape of app/agent/render.py render_card ----
  var LEGAL = "Позиция для юридических лиц: физическому лицу её не продают, нужен вариант для физлиц или менеджер.";
  function card(o) {
    var priced = !!o.price;
    return Object.assign({
      price_text: priced ? o.price + " ₽" : "цена по запросу",
      availability: priced ? "в наличии" : "цена по запросу · только через менеджера",
      can_buy: priced, buy_url: priced ? o.url : null, quantity: null, total: null, covers: null, covers_text: null
    }, o, priced ? {} : { note: "на сайте сейчас не купить: цену даст менеджер" });
  }
  var KES_STD = card({
    offer_id: "4986", name: "Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов",
    article: "KL4863RAQFS", price: "2715.30", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/",
    quantity: 50, total: "135765", covers: 50, covers_text: "для 50 узлов", buyer_note: LEGAL
  });
  var KES_ADV = card({
    offer_id: "4857", name: "Kaspersky Endpoint Security для бизнеса Расширенный лицензия Base на 1 год по количеству узлов",
    article: "KL4867RAQFS", price: "3940.20", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/",
    quantity: 50, total: "197010", covers: 50, covers_text: "для 50 узлов", buyer_note: LEGAL
  });
  var KS_MAIL = card({
    offer_id: "3850", name: "Kaspersky Security для почтовых серверов базовая лицензия на 1 год по количеству почтовых адресов",
    article: "KL4313RAQFS", price: "1670.94", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4313raqfs-3850/",
    quantity: 50, total: "83547", covers: 50, covers_text: "для 50 почтовых адресов", buyer_note: LEGAL
  });
  var DRWEB_50 = card({
    offer_id: "229556", name: "Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
    article: "LBW-BC-12M-50-A3", price: "80818.40", unit: "за пакет на 50", url: "https://store.softline.ru/drweb/lbw-bc-12m-50-a3-229556/",
    quantity: 1, total: "80818.40", covers: 50, covers_text: "пакет на 50 ПК", buyer_note: LEGAL
  });
  var MDAEMON_30 = card({
    offer_id: "19577", name: "MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 30 пользователей",
    article: "ID Store 19577", price: "87396", unit: "за пакет на 30", url: "https://store.softline.ru/alt-n-technologies-ltd/-19577/",
    quantity: 1, total: "87396", covers: 30, covers_text: "пакет на 30 пользователей", buyer_note: LEGAL
  });
  var MYOFFICE = card({
    offer_id: "502704", name: "МойОфис Стандартный, сертифицированный ФСТЭК, корпоративная лицензия на 1 устройство, бессрочная",
    article: "X5-STD-CF-3NDNL-A", price: "34810", unit: "за единицу", url: "https://store.softline.ru/ncloudtech/x5-std-cf-3ndnl-a-502704/"
  });
  var SOLARWINDS = card({
    offer_id: "284573", name: "SolarWinds Security Event Manager, SEM (подписка на 1 год), до 800 узлов",
    article: "ID Store 284573", price: null, unit: "за комплект", url: "https://store.softline.ru/solarwinds/101844-284573/"
  });
  // the 5 % coupon of the dialog (app/agent/render.py): price and total after it, rounded like Decimal ROUND_HALF_UP
  function r2(x) { return (Math.round(x * 100) / 100).toFixed(2).replace(/\.00$/, ""); }
  function withCoupon(c) {
    if (!c.price) return c;
    var o = Object.assign({}, c, { coupon_code: COUPON, coupon_percent: 5, price_after_coupon: r2(+c.price * 0.95) });
    if (c.total) o.total_after_coupon = r2(+c.total * 0.95);
    return o;
  }

  var SRC_KASPERSKY = { id: "ru:kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", title: "Kaspersky Endpoint Security для бизнеса Стандартный: Лаборатория Касперского, российский разработчик", url: "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky" };
  var SRC_DRWEB = { id: "ru:drweb", title: "Доктор Веб: российский разработчик (проверка в реестре российского ПО)", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_MYOFFICE = { id: "ru:ncloudtech/стандартный-3", title: "МойОфис Стандартный 3: раздел витрины «Российское офисное ПО»", url: "https://reestr.digital.gov.ru/reestr/" };
  var SRC_FEED_KES = { id: "offer:4986", title: KES_STD.name, url: KES_STD.url };
  var SRC_FEED_DRWEB = { id: "offer:229556", title: DRWEB_50.name, url: DRWEB_50.url };
  var SRC_CARD_MD = { id: "card:19577-f0", title: "карточка товара на Store", url: MDAEMON_30.url };
  var SRC_KBM = { id: "kbm:3", title: "ответ менеджера от 2026-11-26", url: null };
  var SRC_DELIVERY = { id: "kb:electronic_delivery_time", title: "Информация об оплате и доставке", url: "https://store.softline.ru/delivery_info/" };
  var SRC_KEYS = { id: "kb:key_not_received", title: "Ключи и дистрибутивы", url: "https://docs.softline.com/ru-ru/lk/fulfillment" };
  var SRC_DISCOUNTS = { id: "kb:discounts", title: "Информация об оплате и доставке", url: "https://store.softline.ru/delivery_info/" };

  var DEMO_QR = [
    "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
    "нужен MDaemon Standard на 25 пользователей на год",
    "оплатили счёт вчера, когда придёт ключ?",
    "можно скидку и отсрочку платежа?",
    "посчитайте: KL4863RAQFS 50 шт., KL4313RAQFS 50 шт., LBW-BC-12M-50-A3 1 шт."
  ];

  function ans(o) {
    return Object.assign({ text: "", cards: [], quick_replies: [], sources: [], handoff: false, kp_url: null, confidence: "high" }, o);
  }
  // Each scene: the human first line (step n = 0, label), tool steps, the answer. A function gets the history.
  var SCENES = {
    need1: {
      label: "Определяю задачу: защита почты и файлов, 50 сотрудников",
      steps: [{ tool: "need_categories", args: { text: "защитить почту и файлы на 50 сотрудников" }, result_summary: "сначала один уточняющий вопрос: инфраструктура", ms: 6 }],
      answer: ans({
        text: "Понял: нужно защитить почту и файлы для 50 сотрудников. Подберу варианты точнее, если уточню одно: какой у вас почтовый сервер: Exchange, свой Linux-сервер или облачная почта?",
        quick_replies: ["Exchange", "Свой Linux-сервер", "Облачная почта", "Не знаю"], confidence: "medium"
      })
    },
    need2: {
      label: "Записал: Exchange",
      steps: [{ tool: "catalog_search", args: { query: "защита почтового сервера Exchange и рабочих мест" }, result_summary: "6 линеек, потребность: Антивирус для компании (рабочие места и файлы)", ms: 41 }],
      answer: ans({ text: "**2. На какой срок нужна лицензия?**", quick_replies: ["1 год", "2 года"], confidence: "medium" })
    },
    need3: {
      label: "Записал: срок 1 год",
      steps: [{ tool: "line_variants", args: { line_id: "kaspersky-kes-std", line_title: "Kaspersky Endpoint Security для бизнеса Стандартный", slots: { term_months: 12 } }, result_summary: "тип лицензии: новая, продление", ms: 23 }],
      answer: ans({ text: "**3. Это новая покупка или продление?**\nДля продления менеджеру нужен номер текущей лицензии.", quick_replies: ["Новая покупка", "Продление"], confidence: "medium" })
    },
    variants: {
      label: "Подбираю два варианта на 50 сотрудников",
      steps: [
        { tool: "need_variants", args: { category_ids: [101, 102], quantity: 50, slots: { term_months: 12, license_kind: "new" } }, result_summary: "2 варианта: Kaspersky, Доктор Веб", ms: 64 },
        { tool: "pick_offer", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", quantity: 50 }, result_summary: "exact: 4986, диапазон 50-99, 2 715,30 x 50", ms: 18 },
        { tool: "pick_offer", args: { line_id: "drweb-complex", line_title: "Доктор Веб Комплексная защита", quantity: 50 }, result_summary: "exact: 229556, пакет на 50 ПК", ms: 21 }
      ],
      answer: ans({
        text: "Два варианта на **50 сотрудников**, новая лицензия на 1 год:\n- **Kaspersky Endpoint Security Стандартный**: защита рабочих мест и файловых серверов, цена за узел.\n- **Доктор Веб Комплексная защита**: рабочие места, файлы и почта в одном пакете на 50 ПК, с центром управления.",
        cards: [KES_STD, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB],
        quick_replies: ["А есть российский аналог?", "Оформить КП на Kaspersky", "Оформить КП на Доктор Веб"]
      })
    },
    russian: {
      label: "Проверяю: российский ли разработчик",
      steps: [{ tool: "find_analogs", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", russian_only: true }, result_summary: "Kaspersky и Доктор Веб: российские, источник: перечень поставщика", ms: 31 }],
      answer: ans({
        text: "Оба варианта уже российские: разработчики «Лаборатория Касперского» и «Доктор Веб». Проверить запись можно в реестре российского ПО по ссылкам ниже.",
        sources: [SRC_KASPERSKY, SRC_DRWEB], quick_replies: ["Оформить КП на Kaspersky", "Оформить КП на Доктор Веб"]
      })
    },
    kp: function (h) {
      var c = !!h.coupon;
      var md = (h.cards || []).some(function (x) { return x.offer_id === "19577"; });
      if (md) {
        return {
          label: "Готовлю черновик КП",
          steps: [{ tool: "kp_draft", args: { items: [{ offer_id: "19577", quantity: 1 }] }, result_summary: "КП KP-20261126-0008, 1 поз." + (c ? ", купон 5 %" : ""), ms: 131 }],
          answer: ans({
            text: "Черновик КП готов: MDaemon Messaging Server, пакет на 30 пользователей, 1 год, итого **" + (c ? "83 026,20 ₽** с купоном 5 %" : "87 396,00 ₽**") + ".\nМенеджер проверит условия и пришлёт финальную версию.",
            kp_url: "mock-kp-mdaemon.pdf", coupon: c ? { code: COUPON, percent: 5 } : undefined
          })
        };
      }
      return {
        label: "Готовлю черновик КП",
        steps: [{ tool: "kp_draft", args: { items: [{ offer_id: "4986", quantity: 50 }] }, result_summary: "КП KP-20261126-0007, 1 поз." + (c ? ", купон 5 %" : ""), ms: 142 }],
        answer: ans({
          text: "Черновик КП готов: KES для бизнеса Стандартный, 50 узлов, 1 год, итого **" + (c ? "128 976,75 ₽** с купоном 5 %" : "135 765,00 ₽**") + ".\nМенеджер проверит условия и пришлёт финальную версию.",
          kp_url: "mock-kp.pdf", coupon: c ? { code: COUPON, percent: 5 } : undefined
        })
      };
    },
    mdaemon: {
      label: "Ищу в каталоге: MDaemon Standard, 25 пользователей",
      steps: [
        { tool: "catalog_search", args: { query: "MDaemon Standard", quantity: 25 }, result_summary: "1 линеек, потребность: Почтовый сервер", ms: 52 },
        { tool: "line_variants", args: { line_id: "alt-n-technologies-ltd/mdaemon", line_title: "MDaemon Messaging Server", slots: { term_months: 12 } }, result_summary: "15 предложений, открыто: band", ms: 37 },
        { tool: "pick_offer", args: { line_id: "alt-n-technologies-ltd/mdaemon", line_title: "MDaemon Messaging Server", quantity: 25 }, result_summary: "exact: MDaemon Messaging Server, 30 пользователей", ms: 19 }
      ],
      answer: ans({
        text: "Редакции Standard у MDaemon в каталоге нет. Доступна лицензия **MDaemon Messaging Server**: новая, на 1 год, для коммерческих организаций. Пакета ровно на 25 пользователей нет, поэтому ближайший на 30 пользователей. Оформить на 30 пользователей за 87 396 ₽?",
        cards: [MDAEMON_30], sources: [SRC_CARD_MD], quick_replies: ["Да, оформить КП", "Нужен другой вариант"], confidence: "medium"
      })
    },
    office: {
      label: "Ищу российский аналог Microsoft Office",
      steps: [
        { tool: "catalog_search", args: { query: "офисный пакет", russian_only: true }, result_summary: "8 линеек, потребность: Офисный пакет", ms: 48 },
        { tool: "find_analogs", args: { line_id: "ms-office", line_title: "Microsoft Office", russian_only: true }, result_summary: "4 аналогов (российские)", ms: 29 }
      ],
      answer: ans({
        text: "Да. Российский аналог в каталоге: **МойОфис Стандартный**, текст, таблицы и презентации, есть версия с сертификатом ФСТЭК. Сколько нужно лицензий?",
        cards: [MYOFFICE], sources: [SRC_MYOFFICE], quick_replies: ["10", "50", "100"]
      })
    },
    list: {
      label: "Проверяю 3 артикула по каталогу",
      steps: [{ tool: "lookup_list", args: { items: [{ code: "KL4863RAQFS", quantity: 50 }, { code: "KL4313RAQFS", quantity: 50 }, { code: "LBW-BC-12M-50-A3", quantity: 1 }] }, result_summary: "найдено 3 из 3, с ценой 3", ms: 44 }],
      answer: ans({
        text: "Все три позиции найдены и посчитаны:\n\n1. Kaspersky Endpoint Security для бизнеса Стандартный, 1 год, 50 узлов.\n2. Kaspersky Security для почтовых серверов, 1 год, 50 почтовых адресов.\n3. Доктор Веб Комплексная защита + Центр управления, 1 год, пакет на 50 ПК.\n\nВсе три позиции продаются только юридическим лицам. Могу подготовить черновик КП для проверки менеджером.",
        cards: [KES_STD, KS_MAIL, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], quick_replies: ["Подготовить КП", "Нужен вариант для физлица"]
      })
    },
    key: {
      label: "Смотрю базу знаний: ключ после оплаты",
      steps: [{ tool: "kb_search", args: { query: "оплатили счёт, когда придёт ключ" }, result_summary: "2 записей", ms: 4 }],
      answer: ans({
        text: "Электронные лицензии приходят на e-mail из заказа, срок указан на карточке товара: от 5 минут до 30 рабочих дней. Ключи отправляют по рабочим дням с 9 до 21 часа по Москве.\nКлюч и дистрибутив есть в личном кабинете: lk.softline.ru, раздел «Дистрибутивы и ключи» → «К продукту». Если ключа там нет, заказ ещё не отгружен: напишите менеджеру из блока «Вопросы по заказу?» в карточке заказа.",
        sources: [SRC_DELIVERY, SRC_KEYS], quick_replies: ["Ключа нет в кабинете", "Подобрать продукт"]
      })
    },
    discount: function (h) {
      var cards = (h.cards && h.cards.length ? h.cards : [KES_ADV]).map(withCoupon);
      return {
        label: "Смотрю условия: скидка и отсрочка",
        steps: [
          { tool: "kb_search", args: { query: "Отсрочка платежа, постоплата и оплата по счёту для юрлица" }, result_summary: "2 записей, нужен менеджер", ms: 5 },
          { tool: "kb_search", args: { query: "Скидки при покупке лицензий" }, result_summary: "3 записей", ms: 8 }
        ],
        answer: ans({
          text: "На сайте нет отсрочки и постоплаты. Могу дать скидку 5 % по купону " + COUPON + ": введите его при оформлении заказа. Цена со скидкой показана в карточке. Скидку больше 5 % или отсрочку по договору согласует менеджер: нажмите «Позвать оператора».",
          cards: cards, sources: [SRC_DISCOUNTS], quick_replies: [OP, "Оформить КП"], coupon: { code: COUPON, percent: 5 }
        })
      };
    },
    noprice: {
      label: "Ищу в каталоге: SolarWinds SEM, 800 узлов",
      steps: [
        { tool: "catalog_search", args: { query: "SolarWinds Security Event Manager", quantity: 800 }, result_summary: "1 линеек", ms: 10 },
        { tool: "line_variants", args: { line_id: "solarwinds/security-event-manager", slots: { term_months: 12 } }, result_summary: "49 предложений, открыто: edition, license_kind, band", ms: 5 },
        { tool: "handoff", args: { code: "no_price", reason: "SolarWinds Security Event Manager: цена по запросу" }, result_summary: "в очереди менеджера", ms: 0 }
      ],
      answer: ans({
        text: "SolarWinds Security Event Manager есть в каталоге, на 12 месяцев есть пакет до 800 узлов. Цены на эту позицию на сайте нет, поэтому купить её на сайте сейчас нельзя. " + OWNER_TAIL,
        cards: [SOLARWINDS], handoff: true, handoff_code: "no_price"
      })
    },
    lowconf: {
      label: "Читаю ваш вопрос",
      steps: [
        { tool: "catalog_search", args: { query: "запрос клиента" }, result_summary: "0 линеек", ms: 15 },
        { tool: "kb_search", args: { query: "запрос клиента" }, result_summary: "0 записей", ms: 3 }
      ],
      answer: ans({
        text: "В каталоге и базе знаний точного ответа на этот вопрос нет. Это демо-режим: попробуйте один из примеров на странице.\n" + OPERATOR_OFFER,
        quick_replies: [OP, "Продолжить подбор"], confidence: "low"
      })
    }
  };

  function pickScene(text, h) {
    var t = text.toLowerCase();
    if (/российск|отечествен|аналог/.test(t) && /office|офис/.test(t)) return "office";
    if (/российск|отечествен|аналог/.test(t)) return "russian";
    if (/(^|[^а-яё])кп([^а-яё]|$)|коммерческ/.test(t)) return "kp";
    if (/[a-z]{2}\d{3,}|lbw-|kl\d{4}/i.test(t) && /шт/.test(t)) return "list";
    if (/скидк|отсрочк|постоплат/.test(t)) return "discount";
    if (/ключ/.test(t)) return "key";
    if (/solarwinds|siem/.test(t)) return "noprice";
    if (/mdaemon/.test(t)) return "mdaemon";
    if (/продолжить подбор/.test(t)) return "need1";
    if (/почт|файл|защит|не знаю, что/.test(t) && !h.stage) return "need1";
    if (h.stage === "need1") return "need2";
    if (h.stage === "need2") return "need3";
    if (h.stage === "need3") return "variants";
    return "lowconf";
  }
  // app/agent/policy.py OPERATOR_RE, the main forms
  var OPERATOR_RE = /позвать\s+оператора|(?:позов|позв|соедин|переключ|подключ|свяжите)\S*\s+(?:\S+\s+){0,2}(?:с\s+|на\s+)?(?:человек|менеджер|оператор)|(?:нужен|дайте|хочу)\s+(?:живо\S+\s+)?(?:человек|менеджер|оператор)/i;

  function firstAnswer(h) { return !h.messages.some(function (m) { return m.role === "assistant" || m.role === "manager"; }); }
  function storeAnswer(h, a, meta) {
    h.messages.push({ ts: now(), role: "assistant", content: a.text, rendered: a, steps: meta && meta.steps });
  }
  function operatorCore(h) {
    var was = h.status === "handoff";
    var text = was ? OPERATOR_AGAIN_TEXT : OPERATOR_TEXT;
    if (firstAnswer(h)) text = AI_DISCLAIMER + "\n" + text;
    var out = { text: text, cards: [], quick_replies: [], sources: [], handoff: true, kp_url: null,
                handoff_code: "client_request", confidence: null };
    if (!was) { h.status = "handoff"; h.handoffAt = Date.now(); }
    storeAnswer(h, out);
    return out;
  }

  function chat(body, emit) {
    var h = load();
    if (!body.dialog_id || body.dialog_id !== h.id) {
      h = { id: "demo" + Date.now().toString(36).slice(-8), messages: [], stage: 0, status: "open" };
    }
    var t0 = Date.now();
    var opAsk = OPERATOR_RE.test(body.message);
    var name = opAsk ? "operator" : pickScene(body.message, h);
    var scene = opAsk ? null : SCENES[name];
    if (typeof scene === "function") scene = scene(h);
    // like the server: the client message is stored at once, the first step (n = 0) carries the dialog id + a human line
    h.messages.push({ ts: now(), role: "user", content: body.message });
    save(h);
    emit("step", { n: 0, tool: "start", args: {}, result_summary: opAsk ? "Передаю диалог оператору" : scene.label,
                   label: opAsk ? "Передаю диалог оператору" : scene.label, human: true, ms: 0, dialog_id: h.id });
    if (opAsk) {
      var out = operatorCore(h);
      save(h);
      return wait(60).then(function () {
        emit("answer", out);
        emit("done", { dialog_id: h.id, usage: { calls: 0, tokens_in: 0, tokens_out: 0, tokens_cached: 0, cost_rub: 0 }, ms: 4 });
      });
    }
    var chain = wait(500);
    scene.steps.forEach(function (s, i) {
      chain = chain.then(function () {
        emit("step", Object.assign({ n: i + 1 }, s));
        return wait(STEP_DELAY);
      });
    });
    return chain.then(function () {
      var a = copy(scene.answer);
      if (firstAnswer(h)) a.text = AI_DISCLAIMER + "\n" + a.text;
      if (a.coupon) h.coupon = a.coupon.code;
      if (a.cards.length && name !== "discount") h.cards = a.cards.filter(function (c) { return c.price; });
      emit("answer", a);
      h.last = name;
      if (/^(need1|need2|need3)$/.test(name)) h.stage = name;
      else if (name !== "lowconf") h.stage = "done";
      if (a.handoff) { h.status = "handoff"; h.handoffAt = Date.now(); }
      storeAnswer(h, a, scene);
      save(h);
      var cached = 3800 + 700 * scene.steps.length;
      // a few seconds like the real server (the scene delays are shorter than a model call)
      emit("done", {
        dialog_id: h.id,
        usage: { calls: scene.steps.length + 1, tokens_in: 4200 + 900 * scene.steps.length, tokens_out: 310, tokens_cached: cached, cost_rub: 0.07 },
        ms: Date.now() - t0
      });
    });
  }

  // POST /api/dialogs/{id}/operator
  function operator(id) {
    var h = load();
    if (!id || h.id !== id) return wait(120).then(function () { return null; });
    var out = operatorCore(h);
    save(h);
    return wait(120).then(function () { return Object.assign({ ok: true, dialog_id: id, status: "handoff" }, out); });
  }

  // Public dialog view (GET /api/dialogs/{id}). After a hand-off a canned manager reply comes in a few seconds.
  var MOCK_MANAGER_REPLY = "Добрый день! Это Анна, менеджер Store. Скидку 7 % на 50 узлов согласовала, отсрочка 30 дней возможна по договору. Пришлю КП с новой ценой в течение часа.";
  var MOCK_REPLY_AFTER_MS = 6000;
  function getDialog(id) {
    var h = load();
    if (h.id !== id) return Promise.resolve(null);
    if (h.status === "handoff" && h.handoffAt && Date.now() - h.handoffAt > MOCK_REPLY_AFTER_MS) {
      h.messages.push({ ts: now(), role: "manager", content: MOCK_MANAGER_REPLY });
      h.status = "open";
      save(h);
    }
    var steps = [];
    var turn = 0;
    h.messages.forEach(function (m) {
      if (m.role === "user") turn++;
      (m.steps || []).forEach(function (s, i) { steps.push(Object.assign({ turn: turn, n: i + 1 }, s)); });
    });
    return Promise.resolve({
      dialog: { id: h.id, status: h.status || "open", handoff_code: h.status === "handoff" ? "client_request" : null, confidence: null },
      status: h.status || "open",
      messages: h.messages.map(function (m) { return { ts: m.ts, role: m.role, content: m.content, rendered: m.rendered || null }; }),
      slots: {}, steps: steps, masked: true
    });
  }

  function reset() {
    try { window.sessionStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
  }

  // ---------------- manager mock: the shapes of app/api/manager.py + app/agent/memory.py ----------------
  function ago(min) { return now() - min * 60; }
  function msg(role, min, text, rendered, meta) {
    var m = { ts: ago(min), role: role, content: text, masked: role === "user" ? text : null, meta: Object.assign({}, meta || {}) };
    if (rendered) m.meta.rendered = Object.assign(ans({ text: text }), rendered);
    if (rendered) ["kp_url", "handoff", "confidence", "handoff_code"].forEach(function (k) { if (rendered[k] != null) m.meta[k] = rendered[k]; });
    return m;
  }
  function steps(turn, list, min) {
    return (list || []).map(function (s, i) { return Object.assign({ turn: turn, n: i + 1, result_size: 400, tokens_in: 0, tokens_out: 0, cost_rub: 0, tokens_cached: 0, ts: ago(min) }, s); });
  }
  function dialogRow(d) {
    return {
      id: d.id, created: d.created, updated: d.updated, status: d.status, page_url: d.page_url || null,
      handoff_reason: d.handoff_reason || null, handoff_code: d.handoff_code || null, confidence: d.confidence || null,
      turns: d.messages.filter(function (m) { return m.role === "user"; }).length,
      usage: d.usage, has_draft: false
    };
  }
  function U(calls, cost) { return { calls: calls, tokens_in: calls * 18000, tokens_out: calls * 260, tokens_cached: calls * 16500, cost_rub: cost }; }

  var DIALOGS = [
    {
      id: "fdbb87c2a1e0", status: "handoff", created: ago(9), updated: ago(2), confidence: "high", outcome: "handoff",
      page_url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/", usage: U(6, 0.22),
      handoff_code: "special_terms", handoff_reason: "скидка больше 5 % или цена за объём",
      handoff_summary: "Причина: скидка больше 5 % или цена за объём\n" +
        "Потребность: Kaspersky Endpoint Security для бизнеса Стандартный, 50 узлов, новая лицензия на 1 год\n" +
        "Параметры: quantity=50, term_months=12, license_kind=new, legal_form=юрлицо\n" +
        "Предложено: Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов (id 4986): 50 × 2715.30 = 135765 руб., покрывает 50\n" +
        "Открытый вопрос клиента: купон взяли, а можно 15 % и отсрочку 30 дней по договору?",
      slots: { need: "Kaspersky Endpoint Security для бизнеса Стандартный, 50 узлов", quantity: 50, term_months: 12, license_kind: "new", legal_form: "юрлицо", coupon: COUPON },
      messages: [
        msg("user", 9, "нужен Kaspersky Endpoint Security для бизнеса Стандартный на 50 узлов, новая лицензия на 1 год, мы юрлицо"),
        msg("assistant", 9, AI_DISCLAIMER + "\nНашёл нужную позицию: KES для бизнеса Стандартный, новая лицензия на 1 год на 50 узлов. Цена за узел 2 715,30 ₽, итого 135 765 ₽.", { cards: [KES_STD], sources: [SRC_FEED_KES], confidence: "high" }),
        msg("user", 5, "можно скидку и отсрочку платежа?"),
        msg("assistant", 5, SCENES.discount({}).answer.text, { cards: [withCoupon(KES_STD)], sources: [SRC_DISCOUNTS], coupon: { code: COUPON, percent: 5 }, confidence: "high" }),
        msg("user", 2, "купон взяли, а можно 15 % и отсрочку 30 дней по договору?"),
        msg("assistant", 2, "Скидку больше 5 % и отсрочку по договору согласует менеджер. " + OWNER_TAIL, { handoff: true, handoff_code: "special_terms", confidence: "high" })
      ],
      steps: steps(1, [{ tool: "catalog_search", args: { query: "Kaspersky Endpoint Security для бизнеса Стандартный", quantity: 50 }, result_summary: "1 линеек", ms: 23 },
                       { tool: "pick_offer", args: { line_id: "kaspersky/kes-std", quantity: 50 }, result_summary: "exact: 4986", ms: 3 }], 9)
        .concat(steps(2, SCENES.discount({}).steps, 5))
        .concat(steps(3, [{ tool: "handoff", args: { code: "special_terms", reason: "15 % и отсрочка 30 дней" }, result_summary: "в очереди менеджера", ms: 1 }], 2))
    },
    {
      id: "b162423e08fd", status: "handoff", created: ago(14), updated: ago(13), confidence: "high", outcome: "handoff",
      page_url: "https://store.softline.ru/solarwinds/", usage: U(4, 0.11),
      handoff_code: "no_price", handoff_reason: "SolarWinds Security Event Manager: цена по запросу",
      handoff_summary: "Причина: SolarWinds Security Event Manager: цена по запросу, в каталоге нет предложения с ценой\n" +
        "Потребность: SIEM SolarWinds Security Event Manager на 1 год, до 800 узлов\n" +
        "Параметры: quantity=800, term_months=12\n" +
        "Кандидаты: 284573\n" +
        "Открытый вопрос клиента: нужен SolarWinds Security Event Manager на 1 год до 800 узлов",
      slots: { need: "SolarWinds Security Event Manager, до 800 узлов", quantity: 800, term_months: 12 },
      messages: [
        msg("user", 14, "нужен SolarWinds Security Event Manager на 1 год до 800 узлов"),
        msg("assistant", 13, AI_DISCLAIMER + "\n" + SCENES.noprice.answer.text, { cards: [SOLARWINDS], handoff: true, handoff_code: "no_price", confidence: "high" })
      ],
      steps: steps(1, SCENES.noprice.steps, 13)
    },
    {
      id: "1985c3086fd6", status: "handoff", created: ago(22), updated: ago(20), confidence: "medium", outcome: "handoff",
      page_url: "https://store.softline.ru/alt-n-technologies-ltd/", usage: U(6, 0.28),
      handoff_code: "client_request", handoff_reason: "клиент просит оператора (кнопка)",
      handoff_summary: "Причина: клиент просит оператора (кнопка)\n" +
        "Потребность: MDaemon на 25 пользователей, 1 год\n" +
        "Параметры: quantity=25, term_months=12, license_kind=new, legal_form=юрлицо\n" +
        "Предложено: MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 30 пользователей (id 19577): 1 × 87396 = 87396 руб., покрывает 30\n" +
        "Открытый вопрос клиента: нужен MDaemon Standard на 25 пользователей на год",
      slots: { need: "MDaemon на 25 пользователей, 1 год", quantity: 25, term_months: 12, license_kind: "new", legal_form: "юрлицо" },
      messages: [
        msg("user", 22, "нужен MDaemon Standard на 25 пользователей на год"),
        msg("assistant", 21, AI_DISCLAIMER + "\n" + SCENES.mdaemon.answer.text, { cards: [MDAEMON_30], sources: [SRC_CARD_MD], confidence: "medium" }),
        msg("assistant", 20, OPERATOR_TEXT, { handoff: true, handoff_code: "client_request", confidence: null }, { operator_request: "button" })
      ],
      steps: steps(1, SCENES.mdaemon.steps, 21)
    },
    {
      id: "0b33e2f41c77", status: "handoff", created: ago(48), updated: ago(47), confidence: "high", outcome: "handoff",
      page_url: "https://store.softline.ru/ncloudtech/", usage: U(3, 0.09),
      handoff_code: "tender", handoff_reason: "госзакупка по 44-ФЗ",
      handoff_summary: "Причина: госзакупка по 44-ФЗ\nПотребность: российский офисный пакет на 120 рабочих мест\nПараметры: quantity=120, org_type=государственная, russian_only=да\n" +
        "Предложено: МойОфис Стандартный, сертифицированный ФСТЭК, корпоративная лицензия на 1 устройство, бессрочная (id 502704): 120 × 34810 = 4177200 руб.\n" +
        "Открытый вопрос клиента: Нужен российский офис на 120 мест для госучреждения, закупка по 44-ФЗ",
      slots: { need: "офисный пакет", quantity: 120, org_type: "государственная", russian_only: "да" },
      messages: [
        msg("user", 48, "Нужен российский офис на 120 мест для госучреждения, закупка по 44-ФЗ"),
        msg("assistant", 47, AI_DISCLAIMER + "\nПодходит **МойОфис Стандартный**, он в реестре российского ПО. Закупку по 44-ФЗ магазин на сайте не проводит. " + OWNER_TAIL,
            { cards: [MYOFFICE], sources: [SRC_MYOFFICE], handoff: true, handoff_code: "tender", confidence: "high" })
      ],
      steps: steps(1, SCENES.office.steps.concat([{ tool: "handoff", args: { code: "tender" }, result_summary: "в очереди", ms: 6 }]), 47)
    },
    {
      id: "77aa10d5e302", status: "handoff", created: ago(65), updated: ago(63), confidence: "low", outcome: "handoff",
      page_url: "https://store.softline.ru/", usage: U(5, 0.16),
      handoff_code: "low_confidence", handoff_reason: "низкая уверенность: в каталоге и базе знаний нет ответа",
      handoff_summary: "Причина: низкая уверенность: в каталоге и базе знаний нет ответа\nПотребность: нет\nОткрытый вопрос клиента: Работаете ли вы с ИП на УСН без НДС, и как тогда будет выглядеть счёт?",
      slots: { legal_form: "ИП" },
      messages: [
        msg("user", 65, "Работаете ли вы с ИП на УСН без НДС, и как тогда будет выглядеть счёт?"),
        msg("assistant", 64, AI_DISCLAIMER + "\nИП может купить на сайте как юрлицо, по счёту. Про счёт без НДС точных данных в базе знаний нет.\n" + OPERATOR_OFFER,
            { quick_replies: [OP], confidence: "low" }),
        msg("assistant", 63, OPERATOR_TEXT, { handoff: true, handoff_code: "client_request", confidence: null })
      ],
      steps: steps(1, [{ tool: "kb_search", args: { query: "ИП УСН без НДС счёт" }, result_summary: "1 записей", ms: 4 }], 64)
    },
    {
      id: "7f3a21c90b44", status: "open", created: ago(31), updated: ago(26), confidence: "high", outcome: "offer",
      page_url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/", usage: U(9, 0.41), kp: "mock-kp",
      slots: { need: "защита почты и файлов", quantity: 50, term_months: 12, license_kind: "new", legal_form: "юрлицо", mail: "Exchange", chosen_offers: ["4986"] },
      messages: [
        msg("user", 31, DEMO_QR[0]),
        msg("assistant", 31, AI_DISCLAIMER + "\n" + SCENES.need1.answer.text, { quick_replies: SCENES.need1.answer.quick_replies, confidence: "medium" }),
        msg("user", 30, "Exchange"),
        msg("assistant", 30, SCENES.need2.answer.text, { confidence: "medium" }),
        msg("user", 29, "1 год"),
        msg("assistant", 29, SCENES.need3.answer.text, { confidence: "medium" }),
        msg("user", 28, "Новая покупка"),
        msg("assistant", 28, SCENES.variants.answer.text, { cards: [KES_STD, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], confidence: "high" }),
        msg("user", 27, "А есть российский аналог?"),
        msg("assistant", 27, SCENES.russian.answer.text, { sources: [SRC_KASPERSKY, SRC_DRWEB], confidence: "high" }),
        msg("user", 26, "Оформить КП на Kaspersky"),
        msg("assistant", 26, SCENES.kp({}).answer.text, { kp_url: "mock-kp.pdf", confidence: "high" })
      ],
      steps: steps(1, SCENES.need1.steps, 31).concat(steps(2, SCENES.need2.steps, 30), steps(3, SCENES.need3.steps, 29),
                                                       steps(4, SCENES.variants.steps, 28), steps(5, SCENES.russian.steps, 27), steps(6, SCENES.kp({}).steps, 26))
    },
    {
      id: "8e108a4d20f9", status: "open", created: ago(90), updated: ago(89), confidence: "high", outcome: "offer",
      page_url: "https://store.softline.ru/", usage: U(3, 0.12),
      slots: { legal_form: "юрлицо", chosen_offers: ["4986", "3850", "229556"] },
      messages: [
        msg("user", 90, DEMO_QR[4]),
        msg("assistant", 89, AI_DISCLAIMER + "\n" + SCENES.list.answer.text, { cards: [KES_STD, KS_MAIL, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], confidence: "high" })
      ],
      steps: steps(1, SCENES.list.steps, 89)
    },
    {
      id: "c40a77e81b2d", status: "closed", created: ago(180), updated: ago(176), confidence: "high", outcome: "kb",
      page_url: "https://store.softline.ru/delivery_info/", usage: U(2, 0.05),
      slots: { legal_form: "юрлицо" },
      messages: [
        msg("user", 180, "как оплатить заказ юрлицу?"),
        msg("assistant", 179, AI_DISCLAIMER + "\nЮрлицо оплачивает заказ по счёту. Счёт формирует Store после оформления заказа, реквизиты организации вводятся при оформлении.", { sources: [SRC_KBM, SRC_DELIVERY], confidence: "high" })
      ],
      steps: steps(1, [{ tool: "kb_search", args: { query: "оплата юрлицо" }, result_summary: "2 записей", ms: 3 }], 179)
    }
  ];
  var KPS = [{ id: "mock-kp", dialog_id: "7f3a21c90b44", ts: ago(26), status: "draft" }];
  var KB = [
    { id: 3, question: "как оплатить заказ юрлицу, можно ли постоплату?", answer: "Юрлицо оплачивает заказ по счёту. Постоплату даём по договору после проверки, срок до 30 дней.", author: "Анна К.", created: ago(200), dialog_id: "c40a77e81b2d" },
    { id: 2, question: "можно ли перенести лицензию Kaspersky на другое юрлицо?", answer: "Перенос лицензии на другое юрлицо делает вендор по письму от обеих организаций. Срок 5-10 рабочих дней.", author: "Анна К.", created: ago(1500), dialog_id: "5a1190e2c3d8" }
  ];
  function kbItems() {
    return KB.map(function (k) {
      return Object.assign({}, k, { date: new Date(k.created * 1000).toISOString().slice(0, 10), source: "manager" });
    });
  }

  function manager(method, path, body) {
    var p = path.replace(/^\/api\/manager/, "");
    var m;
    if (p === "/stats") {
      // same keys as GET /api/manager/stats (app/agent/memory.py stats)
      var codes = { no_price: 7, not_in_catalog: 3, special_terms: 5, tender: 2, documents: 1, client_request: 4, low_confidence: 1, checker_fallback: 0 };
      return { dialogs: 128, handoff: 23, handoff_share: 0.18, closed_without_manager: 74, closed_without_manager_share: 0.617,
               outcomes: { offer: 52, kb: 19, clarify: 31, handoff: 23, refuse: 3 }, turns: 301, avg_turn_ms: 6400,
               calls: 820, tokens_in: 13100000, tokens_out: 302000, tokens_cached: 11800000, cost_rub: 38.4,
               avg_cost_rub_per_dialog: 0.32, kb_added: KB.length, handoff_codes: codes,
               confidence: { high: 214, medium: 61, low: 26 } };
    }
    if (p === "/queue") {
      return {
        dialogs: DIALOGS.filter(function (d) { return d.status === "handoff"; }).map(dialogRow),
        kps: KPS.filter(function (k) { return k.status === "draft"; })
      };
    }
    if (p === "/dialogs") return { dialogs: DIALOGS.slice().sort(function (a, b) { return b.updated - a.updated; }).map(dialogRow) };
    if (p === "/kb") return { items: kbItems() };
    if (p === "/unanswered") {
      return { items: [
        { id: 2, dialog_id: "0b33e2f41c77", question: "Есть ли у вас тендерный отдел для участия в закупке?", created_at: new Date(ago(130) * 1000).toISOString(), ts: ago(130) },
        { id: 1, dialog_id: "77aa10d5e302", question: "Работает ли Store с ИП на УСН без НДС?", created_at: new Date(ago(260) * 1000).toISOString(), ts: ago(260) }
      ] };
    }
    if ((m = /^\/dialogs\/([^/]+)\/reply$/.exec(p)) && method === "POST") {
      var d = DIALOGS.filter(function (x) { return x.id === m[1]; })[0];
      if (!d) return null;
      var out = { ok: true };
      d.messages.push(msg("manager", 0, body && body.text));
      d.status = body && body.close ? "closed" : "open";
      d.updated = now();
      if (body && body.save_to_kb) {
        var id = KB.reduce(function (a, k) { return Math.max(a, k.id); }, 0) + 1;
        KB.unshift({ id: id, question: body.question, answer: body.text, author: body.author || "менеджер", created: now(), dialog_id: d.id });
        out.kb_id = id;
      }
      return out;
    }
    if ((m = /^\/kp\/([^/]+)\/approve$/.exec(p)) && method === "POST") {
      KPS.forEach(function (k) { if (k.id === m[1]) k.status = "approved"; });
      return { id: m[1], status: "approved" };
    }
    if ((m = /^\/dialogs\/([^/]+)$/.exec(p))) {
      var x = DIALOGS.filter(function (y) { return y.id === m[1]; })[0];
      if (!x) return null;
      var row = dialogRow(x);
      return {
        dialog: Object.assign(row, { slots: x.slots || {}, picks: {}, summary: "", draft: null, handoff_summary: x.handoff_summary || null,
                                     manager_replied: 0, busy_ms: 0, outcome: x.outcome }),
        messages: x.messages, steps: x.steps || []
      };
    }
    return null;
  }

  window.PodborMock = {
    chat: chat, getDialog: getDialog, operator: operator, reset: reset,
    manager: function (method, path, body) {
      return wait(180).then(function () { return manager(method, path, body); });
    }
  };
})();
