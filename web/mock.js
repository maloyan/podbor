/*
 * Mock mode (?mock=1): canned SSE turns for the widget and canned data for the manager screen.
 * Every object has the shape of the real API (app/api/main.py, app/api/manager.py, app/agent/render.py,
 * app/agent/loop.py events, app/agent/memory.py). All offers are real rows of the Store feed of 2026-11-25
 * (offer id, article, price, URL). Texts follow real answers of the server (2026-11-26).
 * Events replayed like the server of wave 6: `step` (with `by`: code | model), `cards` (final: false, found by
 * code before the text), `delta` {text, i} (checked sentences), `answer`, `done` (path, prefetch, retries,
 * repaired, dialog_key). PodborMock.speed = 0 replays a turn at once (storyboard scenes), 1 = real timing.
 * Loaded only when the page URL has ?mock=1.
 */
(function () {
  "use strict";
  var KEY = "podbor.mock.history";

  function load() {
    try { return JSON.parse(window.sessionStorage.getItem(KEY) || "null") || { id: null, messages: [], stage: 0 }; }
    catch (e) { return { id: null, messages: [], stage: 0 }; }
  }
  function save(h) {
    try { window.sessionStorage.setItem(KEY, JSON.stringify(h)); } catch (e) { /* storage blocked */ }
  }
  function wait(ms) {
    var s = window.PodborMock && window.PodborMock.speed != null ? +window.PodborMock.speed : 1;
    return new Promise(function (r) { setTimeout(r, Math.max(0, ms * s)); });
  }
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
  // platform / fit_text: the fit line of wave 6 (platform from the feed field «Платформа», needs it closes)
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
    article: "KL4863RAQFS", is_russian: true, price: "2715.30", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/",
    quantity: 50, total: "135765", covers: 50, covers_text: "для 50 узлов", buyer_note: LEGAL,
    // card.why: the reason line under the card (the agent side adds it to the card data)
    why: "защищает рабочие места и файловые серверы Windows, отдельная защита почты Exchange не входит",
    platform: "Windows", fit_text: "закрывает рабочие места и файлы"
  });
  var KES_ADV = card({
    offer_id: "4857", name: "Kaspersky Endpoint Security для бизнеса Расширенный лицензия Base на 1 год по количеству узлов",
    article: "KL4867RAQFS", is_russian: true, price: "3940.20", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/",
    quantity: 50, total: "197010", covers: 50, covers_text: "для 50 узлов", buyer_note: LEGAL
  });
  var KS_MAIL = card({
    offer_id: "3850", name: "Kaspersky Security для почтовых серверов базовая лицензия на 1 год по количеству почтовых адресов",
    article: "KL4313RAQFS", is_russian: true, price: "1670.94", unit: "за единицу", url: "https://store.softline.ru/kaspersky/kl4313raqfs-3850/",
    quantity: 50, total: "83547", covers: 50, covers_text: "для 50 почтовых адресов", buyer_note: LEGAL
  });
  var DRWEB_50 = card({
    offer_id: "229556", name: "Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
    article: "LBW-BC-12M-50-A3", is_russian: true, price: "80818.40", unit: "за пакет на 50", url: "https://store.softline.ru/drweb/lbw-bc-12m-50-a3-229556/",
    quantity: 1, total: "80818.40", covers: 50, covers_text: "пакет на 50 ПК", buyer_note: LEGAL,
    why: "закрывает и файлы, и почту: в комплект входит защита почтового сервера, российский вендор",
    platform: "Windows", fit_text: "закрывает почту, файлы и рабочие места"
  });
  var MDAEMON_30 = card({
    offer_id: "19577", name: "MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 30 пользователей",
    article: "ID Store 19577", price: "87396", unit: "за пакет на 30", url: "https://store.softline.ru/alt-n-technologies-ltd/-19577/",
    quantity: 1, total: "87396", covers: 30, covers_text: "пакет на 30 пользователей", buyer_note: LEGAL
  });
  var MYOFFICE = card({
    offer_id: "502704", name: "МойОфис Стандартный, сертифицированный ФСТЭК, корпоративная лицензия на 1 устройство, бессрочная",
    article: "X5-STD-CF-3NDNL-A", is_russian: true, price: "34810", unit: "за единицу", url: "https://store.softline.ru/ncloudtech/x5-std-cf-3ndnl-a-502704/"
  });
  var SOLARWINDS = card({
    offer_id: "284573", name: "SolarWinds Security Event Manager, SEM (подписка на 1 год), до 800 узлов",
    article: "ID Store 284573", price: null, unit: "за комплект", url: "https://store.softline.ru/solarwinds/101844-284573/"
  });
  // real catalog output (app/agent/render.py render_compare, app/agent/spec.py table), generated 2026-11-27
  var COMPARE_KES_DRWEB = {"kind": "compare", "variants": [{"label": "Вариант 1", "offer_ids": ["4986"], "name": "Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов", "url": "https://store.softline.ru/kaspersky/kl4863laqfs-4986/"}, {"label": "Вариант 2", "offer_ids": ["229556"], "name": "Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК", "url": "https://store.softline.ru/drweb/lbw-bc-12m-50-a3-229556/"}], "rows": [{"key": "covers", "label": "Что закрывает", "cells": ["файлы", "почта, файлы"]}, {"key": "unit", "label": "Единица лицензии", "cells": ["узел (защищаемое устройство)", "рабочее место (ПК)"]}, {"key": "term", "label": "Срок", "cells": ["1 год", "1 год"]}, {"key": "kind", "label": "Тип лицензии", "cells": ["новая, коммерческая", "новая"]}, {"key": "qty", "label": "Количество", "cells": ["50 шт., цена в диапазоне 50–99", "пакет ровно на 50"]}, {"key": "unit_price", "label": "Цена за единицу", "cells": ["2 715,30 ₽ за единицу", "80 818,40 ₽ за пакет на 50"]}, {"key": "total", "label": "Итого на 50", "cells": ["135 765 ₽", "80 818,40 ₽"]}, {"key": "platform", "label": "Платформа", "cells": ["Windows", "Windows"]}, {"key": "russian", "label": "Российский вендор", "cells": ["да", "да"]}, {"key": "delivery", "label": "Поставка", "cells": ["электронная", "электронная"]}, {"key": "missing", "label": "Чего нет в комплекте", "cells": ["почта", "—"]}, {"key": "why", "label": "Почему подходит", "cells": ["защищает рабочие места и файловые серверы Windows, отдельная защита почты Exchange не входит", "закрывает и файлы, и почту: в комплект входит защита почтового сервера, российский вендор"]}], "marks": [{"variant": 1, "text": "дешевле"}, {"variant": 1, "text": "закрывает больше"}]};
  var SPEC_ANSWER = {"text": "Сверил 6 позиций: точно 3, уточните единицу 1, цена по запросу 1, нет в каталоге 1. Итого по точным позициям: 270 043,78 ₽.", "quick_replies": ["Сделать КП на точные позиции", "Уточнить позиции «проверьте»"], "spec_table": {"kind": "spec_table", "rows": [{"n": 1, "client": "1. KL4863RAQFS - 50 шт", "status": "exact", "status_label": "точно", "name": "Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов", "article": "KL4863RAQFS", "url": "https://store.softline.ru/kaspersky/kl4863laqfs-4986/", "offer_id": "4986", "quantity": 50, "qty_text": "50 шт.", "unit_label": "узел (защищаемое устройство)", "unit_price": "2715.30", "total": "135765", "note": "цена за 1 шт. в диапазоне 50–99", "ask": null, "suggestions": [], "hint": null}, {"n": 2, "client": "2. LBW-BC-12M-25-A3 на 20 ПК", "status": "exact", "status_label": "точно", "name": "Доктор Веб Комплексная защита + Центр управления на 1 год на 25 ПК", "article": "LBW-BC-12M-25-A3", "url": "https://store.softline.ru/drweb/lbw-bc-12m-25-a3-496198/", "offer_id": "496198", "quantity": 1, "qty_text": "1 шт. (пакет на 25)", "unit_label": "рабочее место (ПК)", "unit_price": "42934.78", "total": "42934.78", "note": "пакет на 25, с запасом", "ask": null, "suggestions": [], "hint": null}, {"n": 3, "client": "3. FQC-10572 x3", "status": "exact", "status_label": "точно", "name": "Microsoft Windows 11 Pro FQC-10572, электронный ключ", "article": "FQC-10572", "url": "https://store.softline.ru/microsoft/fqc-10572-380385/", "offer_id": "380385", "quantity": 3, "qty_text": "3 шт.", "unit_label": "рабочее место (ПК)", "unit_price": "30448", "total": "91344", "note": null, "ask": null, "suggestions": [], "hint": null}, {"n": 4, "client": "4. AnyDesk Standard на 1 год — 5 рабочих мест", "status": "needs_unit", "status_label": "уточните единицу", "name": "AnyDesk (лицензия на 1 год), Standard", "article": "ID Store 402266", "url": "https://store.softline.ru/anydesk/-402266/", "offer_id": "402266", "quantity": 5, "qty_text": "5 рабочих мест (не та единица)", "unit_label": "рабочее место администратора (оператора)", "unit_price": "58008", "total": null, "note": null, "ask": "Сколько администраторов (рабочих мест оператора) нужно?", "suggestions": [], "hint": null}, {"n": 5, "client": "5. XYZ-99999-ZZ 2 шт", "status": "not_found", "status_label": "нет в каталоге", "name": null, "article": null, "url": null, "offer_id": null, "quantity": 2, "qty_text": "2 шт.", "unit_label": null, "unit_price": null, "total": null, "note": null, "ask": null, "suggestions": [], "hint": null}, {"n": 6, "client": "6. AAA-10624 10 шт", "status": "no_price", "status_label": "цена по запросу", "name": "Microsoft 365 Бизнес базовый (подписка на 1 рабочее место), на 2 месяца", "article": "AAA-10624", "url": "https://store.softline.ru/microsoft/aaa-10624-98690/", "offer_id": "98690", "quantity": 10, "qty_text": "10 шт.", "unit_label": "рабочее место (ПК)", "unit_price": null, "total": null, "note": null, "ask": null, "suggestions": [], "hint": null}], "counts": {"exact": 3, "check": 0, "needs_unit": 1, "no_price": 1, "not_found": 1}, "n": 6, "exact_total": "270043.78", "exact_total_text": "270 043,78 ₽", "overflow": []}};
  // the 5 % coupon of the dialog (app/agent/render.py): price and total after it, rounded like Decimal ROUND_HALF_UP
  function r2(x) { return (Math.round(x * 100) / 100).toFixed(2).replace(/\.00$/, ""); }
  function withCoupon(c) {
    if (!c.price) return c;
    var o = Object.assign({}, c, { coupon_code: COUPON, coupon_percent: 5, price_after_coupon: r2(+c.price * 0.95) });
    if (c.total) o.total_after_coupon = r2(+c.total * 0.95);
    return o;
  }

  var SRC_KASPERSKY = { id: "ru:kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", title: "Kaspersky Endpoint Security для бизнеса Стандартный: Лаборатория Касперского, российский вендор", url: "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky" };
  var SRC_DRWEB = { id: "ru:drweb", title: "Доктор Веб: российский вендор (по данным каталога)", url: "https://reestr.digital.gov.ru/reestr/" };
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
  // Each scene: the human first line (step n = 0, label), steps (by code or by the model), optional early cards
  // (code found them before the text), the path of the turn (app/agent/loop.py) and the answer.
  // A function gets the history and the client text.
  var SCENES = {
    need1: {
      label: "Определяю задачу: защита почты и файлов, 50 сотрудников", path: "one_call", prefetch: ["need_categories"],
      steps: [{ tool: "need_categories", by: "code", args: { text: "защитить почту и файлы на 50 сотрудников" }, result_summary: "сначала один уточняющий вопрос: инфраструктура", ms: 6 }],
      answer: ans({
        text: "Понял: нужно защитить почту и файлы для 50 сотрудников. Подберу варианты точнее, если уточню одно: какой у вас почтовый сервер: Exchange, свой Linux-сервер или облачная почта?",
        quick_replies: ["Exchange", "Свой Linux-сервер", "Облачная почта", "Не знаю"], confidence: "medium"
      })
    },
    need2: {
      label: "Записал: Exchange", path: "one_call", prefetch: ["catalog_search"],
      steps: [{ tool: "catalog_search", by: "code", args: { query: "защита почтового сервера Exchange и рабочих мест" }, result_summary: "6 линеек, потребность: Антивирус для компании (рабочие места и файлы)", ms: 41 }],
      answer: ans({
        text: "Почта на Exchange, записал. Какие рабочие места защищаем: Windows, macOS или Linux? И какой бюджет: базовый или средний?",
        quick_replies: ["Windows, бюджет средний", "Windows, бюджет базовый", "Есть и macOS"], confidence: "medium"
      })
    },
    need3: {
      label: "Записал: срок 1 год", path: "one_call",
      steps: [{ tool: "line_variants", by: "model", args: { line_id: "kaspersky-kes-std", line_title: "Kaspersky Endpoint Security для бизнеса Стандартный", slots: { term_months: 12 } }, result_summary: "тип лицензии: новая, продление", ms: 23 }],
      answer: ans({ text: "Для продления менеджеру нужен номер текущей лицензии.\n**3. Это новая покупка или продление?**", quick_replies: ["Новая покупка", "Продление"], confidence: "medium" })
    },
    variants: {
      label: "Подбираю два варианта под Exchange и Windows", path: "multi", prefetch: ["need_variants"],
      steps: [
        { tool: "need_variants", by: "code", args: { category_ids: [101, 102], quantity: 50, slots: { platform: "Windows", mail: "Exchange", term_months: 12 } }, result_summary: "2 варианта под Windows: Kaspersky, Доктор Веб", ms: 64 },
        { tool: "pick_offer", by: "model", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", quantity: 50 }, result_summary: "exact: 4986, диапазон 50-99, 2 715,30 x 50", ms: 18 },
        { tool: "pick_offer", by: "model", args: { line_id: "drweb-complex", line_title: "Доктор Веб Комплексная защита", quantity: 50 }, result_summary: "exact: 229556, пакет на 50 ПК", ms: 21 }
      ],
      early: [KES_STD, DRWEB_50],
      answer: ans({
        text: "Два варианта на **50 сотрудников**, Windows и почта на Exchange, лицензия на 1 год.\n- **Kaspersky Endpoint Security Стандартный**: рабочие места и файловые серверы, цена за узел.\n- **Доктор Веб Комплексная защита**: рабочие места, файлы и почта в одном пакете на 50 ПК, с центром управления.",
        cards: [KES_STD, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], compare: COMPARE_KES_DRWEB,
        quick_replies: ["А есть российский аналог?", "Берём оба, подготовьте КП"]
      })
    },
    russian: {
      label: "Проверяю: российский ли вендор", path: "one_call",
      steps: [{ tool: "find_analogs", by: "model", args: { line_id: "kaspersky-kes-std", line_title: "KES для бизнеса Стандартный", russian_only: true }, result_summary: "Kaspersky и Доктор Веб: российские, источник: перечень поставщика", ms: 31 }],
      answer: ans({
        text: "Оба варианта уже российские: вендоры «Лаборатория Касперского» и «Доктор Веб», это признак каталога. Источники по ссылкам ниже.",
        sources: [SRC_KASPERSKY, SRC_DRWEB], quick_replies: ["Берём оба, подготовьте КП"]
      })
    },
    kp: function (h, text) {
      var c = !!h.coupon;
      var md = (h.cards || []).some(function (x) { return x.offer_id === "19577"; });
      if (md) {
        return {
          label: "Готовлю черновик КП", path: "one_call",
          steps: [{ tool: "kp_draft", by: "model", args: { items: [{ offer_id: "19577", quantity: 1 }] }, result_summary: "КП KP-20261126-0008, 1 поз." + (c ? ", купон 5 %" : ""), ms: 131 }],
          answer: ans({
            text: "Черновик КП готов: MDaemon Messaging Server, пакет на 30 пользователей, 1 год, итого **" + (c ? "83 026,20 ₽** с купоном 5 %" : "87 396,00 ₽**") + ".\nМенеджер проверит условия и пришлёт финальную версию.",
            kp_url: "mock-kp-mdaemon.pdf", coupon: c ? { code: COUPON, percent: 5 } : undefined
          })
        };
      }
      if (/оба|обе|оба варианта/i.test(text || "") && !c) {
        return {
          label: "Готовлю черновик КП на 2 позиции", path: "one_call",
          steps: [{ tool: "kp_draft", by: "model", args: { items: [{ offer_id: "4986", quantity: 50 }, { offer_id: "229556", quantity: 1 }] }, result_summary: "КП KP-20261126-3bd0a3, 2 поз.", ms: 156 }],
          answer: ans({
            text: "Черновик КП готов: Kaspersky Endpoint Security Стандартный на 50 узлов и Доктор Веб Комплексная защита, пакет на 50 ПК, итого **216 583,40 ₽**.\nМенеджер проверит условия и пришлёт финальную версию.",
            kp_url: "mock-kp-two.pdf"
          })
        };
      }
      return {
        label: "Готовлю черновик КП", path: "one_call",
        steps: [{ tool: "kp_draft", by: "model", args: { items: [{ offer_id: "4986", quantity: 50 }] }, result_summary: "КП KP-20261126-0007, 1 поз." + (c ? ", купон 5 %" : ""), ms: 142 }],
        answer: ans({
          text: "Черновик КП готов: KES для бизнеса Стандартный, 50 узлов, 1 год, итого **" + (c ? "128 976,75 ₽** с купоном 5 %" : "135 765,00 ₽**") + ".\nМенеджер проверит условия и пришлёт финальную версию.",
          kp_url: "mock-kp.pdf", coupon: c ? { code: COUPON, percent: 5 } : undefined
        })
      };
    },
    mdaemon: {
      label: "Ищу в каталоге: MDaemon Standard", path: "multi", prefetch: ["catalog_search"],
      steps: [
        { tool: "catalog_search", by: "code", args: { query: "MDaemon Standard" }, result_summary: "1 линеек, потребность: Почтовый сервер", ms: 52 },
        { tool: "line_variants", by: "model", args: { line_id: "alt-n-technologies-ltd/mdaemon", line_title: "MDaemon Messaging Server", slots: { term_months: 12 } }, result_summary: "15 предложений, открыто: band", ms: 37 }
      ],
      answer: ans({
        text: "Редакции Standard у MDaemon в каталоге нет. Есть **MDaemon Messaging Server**: это та же линейка почтового сервера, лицензия с подпиской на обновления. Цена зависит от числа пользователей и срока. Сколько у вас пользователей и на какой срок нужна лицензия?",
        sources: [SRC_CARD_MD], quick_replies: ["25 пользователей, 1 год", "50 пользователей, 1 год"], confidence: "medium"
      })
    },
    mdaemon25: {
      label: "Ищу в каталоге: MDaemon Standard, 25 пользователей", path: "multi", prefetch: ["catalog_search"],
      steps: [
        { tool: "catalog_search", by: "code", args: { query: "MDaemon Standard", quantity: 25 }, result_summary: "1 линеек, потребность: Почтовый сервер", ms: 52 },
        { tool: "line_variants", by: "model", args: { line_id: "alt-n-technologies-ltd/mdaemon", line_title: "MDaemon Messaging Server", slots: { term_months: 12 } }, result_summary: "15 предложений, открыто: band", ms: 37 },
        { tool: "pick_offer", by: "model", args: { line_id: "alt-n-technologies-ltd/mdaemon", line_title: "MDaemon Messaging Server", quantity: 25 }, result_summary: "exact: MDaemon Messaging Server, 30 пользователей", ms: 19 }
      ],
      answer: ans({
        text: "Редакции Standard у MDaemon в каталоге нет. Доступна лицензия **MDaemon Messaging Server**: новая, на 1 год, для коммерческих организаций. Пакета ровно на 25 пользователей нет, поэтому ближайший на 30 пользователей. Оформить на 30 пользователей за 87 396 ₽?",
        cards: [MDAEMON_30], sources: [SRC_CARD_MD], quick_replies: ["Да, оформить КП", "Нужен другой вариант"], confidence: "medium"
      })
    },
    price: {
      label: "Проверяю артикул KL4863RAQFS", path: "fast_exact", prefetch: ["lookup_list"],
      steps: [
        { tool: "lookup_list", by: "code", args: { items: [{ code: "KL4863RAQFS", quantity: 50 }] }, result_summary: "найдено 1 из 1, с ценой 1", ms: 21 },
        { tool: "fast_exact", by: "code", args: {}, result_summary: "ответ по правилу, без модели", ms: 0, label: "Готовлю ответ" }
      ],
      answer: ans({
        text: "KL4863RAQFS: Kaspersky Endpoint Security для бизнеса Стандартный на 1 год, 50 узлов, итого 135 765 ₽. Позиция в наличии, купить можно по кнопке в карточке.",
        cards: [KES_STD], sources: [SRC_FEED_KES], quick_replies: ["А есть российский аналог?", "Подготовить КП"]
      })
    },
    office: {
      label: "Ищу российский аналог Microsoft Office", path: "multi", prefetch: ["catalog_search"],
      steps: [
        { tool: "catalog_search", by: "code", args: { query: "офисный пакет", russian_only: true }, result_summary: "8 линеек, потребность: Офисный пакет", ms: 48 },
        { tool: "find_analogs", by: "model", args: { line_id: "ms-office", line_title: "Microsoft Office", russian_only: true }, result_summary: "4 аналогов (российские)", ms: 29 }
      ],
      answer: ans({
        text: "Да. Российский аналог в каталоге: **МойОфис Стандартный**, текст, таблицы и презентации, есть версия с сертификатом ФСТЭК. Сколько нужно лицензий?",
        cards: [MYOFFICE], sources: [SRC_MYOFFICE], quick_replies: ["10", "50", "100"]
      })
    },
    list: {
      label: "Проверяю 3 артикула по каталогу", path: "one_call", prefetch: ["lookup_list"],
      steps: [{ tool: "lookup_list", by: "code", args: { items: [{ code: "KL4863RAQFS", quantity: 50 }, { code: "KL4313RAQFS", quantity: 50 }, { code: "LBW-BC-12M-50-A3", quantity: 1 }] }, result_summary: "найдено 3 из 3, с ценой 3", ms: 44 }],
      early: [KES_STD, KS_MAIL, DRWEB_50],
      answer: ans({
        text: "Все три позиции найдены и посчитаны:\n\n1. Kaspersky Endpoint Security для бизнеса Стандартный, 1 год, 50 узлов.\n2. Kaspersky Security для почтовых серверов, 1 год, 50 почтовых адресов.\n3. Доктор Веб Комплексная защита + Центр управления, 1 год, пакет на 50 ПК.\n\nВсе три позиции продаются только юридическим лицам. Могу подготовить черновик КП для проверки менеджером.",
        cards: [KES_STD, KS_MAIL, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], quick_replies: ["Подготовить КП", "Нужен вариант для физлица"]
      })
    },
    key: {
      label: "Смотрю базу знаний: ключ после оплаты", path: "fast_kb", prefetch: ["kb_search"],
      steps: [
        { tool: "kb_search", by: "code", args: { query: "оплатили счёт, когда придёт ключ" }, result_summary: "2 записей", ms: 4 },
        { tool: "fast_kb", by: "code", args: {}, result_summary: "ответ по правилу, без модели", ms: 0, label: "Готовлю ответ" }
      ],
      answer: ans({
        text: "Электронные лицензии приходят на e-mail из заказа, срок указан на карточке товара: от 5 минут до 30 рабочих дней. Ключи отправляют по рабочим дням с 9 до 21 часа по Москве.\nКлюч и дистрибутив есть в личном кабинете: lk.softline.ru, раздел «Дистрибутивы и ключи» → «К продукту». Если ключа там нет, заказ ещё не отгружен: напишите менеджеру из блока «Вопросы по заказу?» в карточке заказа.",
        sources: [SRC_DELIVERY, SRC_KEYS], quick_replies: ["Ключа нет в кабинете", "Подобрать продукт"]
      })
    },
    discount: function (h) {
      var cards = (h.cards && h.cards.length ? h.cards : [KES_ADV]).map(withCoupon);
      return {
        label: "Смотрю условия: скидка и отсрочка", path: "one_call", prefetch: ["kb_search"],
        steps: [
          { tool: "kb_search", by: "code", args: { query: "Отсрочка платежа, постоплата и оплата по счёту для юрлица" }, result_summary: "2 записей, нужен менеджер", ms: 5 },
          { tool: "kb_search", by: "code", args: { query: "Скидки при покупке лицензий" }, result_summary: "3 записей", ms: 8 }
        ],
        answer: ans({
          text: "На сайте нет отсрочки и постоплаты. Могу дать скидку 5 % по купону " + COUPON + ": введите его при оформлении заказа. Цена со скидкой показана в карточке. Скидку больше 5 % или отсрочку по договору согласует менеджер: нажмите «Позвать оператора».",
          cards: cards, sources: [SRC_DISCOUNTS], quick_replies: [OP, "Оформить КП"], coupon: { code: COUPON, percent: 5 }
        })
      };
    },
    // «дадите скидку 15 %?»: the agent gives 5 % itself, more goes to the manager (the shop owner's rule)
    discount15: function (h) {
      var cards = (h.cards && h.cards.length ? h.cards : [KES_STD]).map(withCoupon);
      return {
        label: "Смотрю условия: скидка 15 %", path: "one_call", prefetch: ["kb_search"],
        steps: [
          { tool: "kb_search", by: "code", args: { query: "Скидки при покупке лицензий" }, result_summary: "3 записей", ms: 7 },
          { tool: "handoff", by: "model", args: { code: "special_terms", reason: "клиент просит скидку 15 %" }, result_summary: "в очереди менеджера", ms: 1 }
        ],
        answer: ans({
          text: "Скидку 5 % даю сразу: купон " + COUPON + ", цена с ним показана в карточке. Скидку 15 % согласует менеджер. Я передал ему диалог, он ответит здесь, в этом чате.",
          cards: cards, sources: [SRC_DISCOUNTS], coupon: { code: COUPON, percent: 5 }, handoff: true, handoff_code: "special_terms"
        })
      };
    },
    // a pasted list of positions (app/agent/spec.py): one table by code, no model call
    spec: {
      label: "Проверяю артикулы в каталоге: KL4863RAQFS, LBW-BC-12M-25-A3, FQC-10572", path: "spec",
      steps: [{ tool: "spec_check", by: "code", args: { rows: 6 }, result_summary: "сверка списка: " + SPEC_ANSWER.text, ms: 212 }],
      answer: ans(SPEC_ANSWER)
    },
    speckp: {
      label: "Готовлю черновик КП на точные позиции", path: "spec_kp",
      steps: [{ tool: "kp_draft", by: "code", args: { items: 3 }, result_summary: "КП KP-20261127-spec, 3 поз.", ms: 140 }],
      answer: ans({
        text: "Черновик КП на 3 точные позиции готов: итого 270 043,78 ₽. Менеджер проверит его и пришлёт финальную версию. 3 позиции без точного совпадения передал менеджеру одним запросом: он ответит здесь, в этом чате.",
        kp_url: "mock-kp-spec.pdf", handoff: true, handoff_code: "low_confidence"
      })
    },
    noprice: {
      label: "Ищу в каталоге: SolarWinds SEM, 800 узлов", path: "multi", prefetch: ["catalog_search"],
      steps: [
        { tool: "catalog_search", by: "code", args: { query: "SolarWinds Security Event Manager", quantity: 800 }, result_summary: "1 линеек", ms: 10 },
        { tool: "line_variants", by: "model", args: { line_id: "solarwinds/security-event-manager", slots: { term_months: 12 } }, result_summary: "49 предложений, открыто: edition, license_kind, band", ms: 5 },
        { tool: "handoff", by: "model", args: { code: "no_price", reason: "SolarWinds Security Event Manager: цена по запросу" }, result_summary: "в очереди менеджера", ms: 0 }
      ],
      answer: ans({
        text: "SolarWinds Security Event Manager есть в каталоге, на 12 месяцев есть пакет до 800 узлов. Цены на эту позицию на сайте нет, поэтому купить её на сайте сейчас нельзя. " + OWNER_TAIL,
        cards: [SOLARWINDS], handoff: true, handoff_code: "no_price"
      })
    },
    lowconf: {
      label: "Читаю ваш вопрос", path: "multi", prefetch: ["catalog_search", "kb_search"],
      steps: [
        { tool: "catalog_search", by: "code", args: { query: "запрос клиента" }, result_summary: "0 линеек", ms: 15 },
        { tool: "kb_search", by: "code", args: { query: "запрос клиента" }, result_summary: "0 записей", ms: 3 }
      ],
      answer: ans({
        text: "В каталоге и базе знаний точного ответа на этот вопрос нет. Это демо-режим: попробуйте один из примеров на странице.\n" + OPERATOR_OFFER,
        quick_replies: [OP, "Продолжить подбор"], confidence: "low"
      })
    }
  };

  function pickScene(text, h) {
    var t = text.toLowerCase();
    // 2+ lines with an article or a quantity: a pasted list (the server rule of app/agent/spec.py, simplified)
    var listLines = String(text).split(/\n|;/).filter(function (l) { return /[a-z]{2,}[\w-]*\d|\d+\s*(шт|лиц|пк|польз|мест)|\bx\d/i.test(l); });
    if (listLines.length >= 2) return "spec";
    if (h.stage === "spec" && /кп|оформ/.test(t)) return "speckp";
    if (/российск|отечествен|аналог/.test(t) && /office|офис/.test(t)) return "office";
    if (/российск|отечествен|аналог/.test(t)) return "russian";
    if (/(^|[^а-яё])кп([^а-яё]|$)|коммерческ/.test(t)) return "kp";
    if (/[a-z]{2}\d{3,}|lbw-|kl\d{4}/i.test(t) && /шт/.test(t)) return "list";
    if (/kl\d{4}|[a-z]{2}\d{4}[a-z]/i.test(t)) return "price";
    if (/скидк/.test(t) && /(1\d|[2-9]\d)\s*%/.test(t)) return "discount15";
    if (/скидк|отсрочк|постоплат/.test(t)) return "discount";
    if (/ключ/.test(t)) return "key";
    if (/solarwinds|siem/.test(t)) return "noprice";
    if (/mdaemon/.test(t)) return /\d+\s*польз/.test(t) ? "mdaemon25" : "mdaemon";
    if (/продолжить подбор/.test(t)) return "need1";
    if (/почт|файл|защит|не знаю, что/.test(t) && !h.stage) return "need1";
    if (h.stage === "need1") return "need2";
    if (h.stage === "need2") return "variants";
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
    var out = { text: was ? OPERATOR_AGAIN_TEXT : OPERATOR_TEXT, cards: [], quick_replies: [], sources: [], handoff: true,
                kp_url: null, handoff_code: "client_request", confidence: null, notice: null };
    if (!was) { h.status = "handoff"; h.handoffAt = Date.now(); h.code = "client_request"; }
    storeAnswer(h, out);
    return out;
  }
  // the server streams checked sentences of the text (app/agent/stream.py): split the same way, joined back = text
  function sentences(text) {
    return (String(text).match(/[^.!?…\n]*(?:[.!?…]+[»")]*\s*|\n+|$)/g) || []).filter(function (s) { return s; });
  }

  function chat(body, emit) {
    var h = load();
    if (!body.dialog_id || body.dialog_id !== h.id) {
      h = { id: "demo" + Date.now().toString(36).slice(-8), key: "k" + Math.random().toString(36).slice(2, 12),
            messages: [], stage: 0, status: "open" };
    }
    var t0 = Date.now();
    var opAsk = OPERATOR_RE.test(body.message);
    var name = opAsk ? "operator" : pickScene(body.message, h);
    var scene = opAsk ? null : SCENES[name];
    if (typeof scene === "function") scene = scene(h, body.message);
    // like the server: the client message is stored at once, the first step (n = 0) carries the dialog id + key
    h.messages.push({ ts: now(), role: "user", content: body.message });
    save(h);
    var label = opAsk ? "Передаю диалог оператору" : scene.label;
    return wait(120).then(function () {
      emit("step", { n: 0, tool: "start", args: {}, result_summary: label, label: label, human: true, ms: 0,
                     dialog_id: h.id, dialog_key: h.key });
      if (opAsk) {
        var out = operatorCore(h);
        save(h);
        return wait(60).then(function () {
          emit("answer", out);
          emit("done", { dialog_id: h.id, dialog_key: h.key, usage: { calls: 0, tokens_in: 0, tokens_out: 0, tokens_cached: 0, cost_rub: 0 },
                         ms: Date.now() - t0, path: "fast_operator", prefetch: [], retries: 0, repaired: 0 });
        });
      }
      var fast = /^fast_/.test(scene.path);
      var a = copy(scene.answer);
      a.notice = firstAnswer(h) ? AI_DISCLAIMER : null;
      var codeSteps = scene.steps.filter(function (s) { return s.by === "code"; });
      var modelSteps = scene.steps.filter(function (s) { return s.by !== "code"; });
      var n = 0;
      var chain = wait(250);
      // 1) code steps (prefetch, fast path): fast, before any model call
      codeSteps.forEach(function (s) {
        chain = chain.then(function () { n++; emit("step", Object.assign({ n: n }, s)); return wait(140); });
      });
      // 2) cards that code found, before the text
      if (scene.early && !fast) chain = chain.then(function () { emit("cards", { cards: copy(scene.early), final: false }); return wait(80); });
      // 3) model tool steps: one model call each
      modelSteps.forEach(function (s) {
        chain = chain.then(function () { return wait(950); }).then(function () { n++; emit("step", Object.assign({ n: n }, s)); });
      });
      // 4) the final model call streams the checked sentences of the text
      if (!fast) {
        chain = chain.then(function () { return wait(modelSteps.length ? 800 : 1050); });
        sentences(a.text).forEach(function (s, i) {
          chain = chain.then(function () { emit("delta", { text: s, i: i }); return wait(230); });
        });
      } else {
        chain = chain.then(function () { return wait(60); });
      }
      return chain.then(function () {
        if (a.coupon) h.coupon = a.coupon.code;
        if (a.cards.length && !/^discount/.test(name)) h.cards = a.cards.filter(function (c) { return c.price; });
        emit("answer", a);
        h.last = name;
        if (/^(need1|need2|spec)$/.test(name)) h.stage = name;
        else if (name !== "lowconf") h.stage = "done";
        if (a.handoff && h.status !== "handoff") { h.status = "handoff"; h.handoffAt = Date.now(); h.code = a.handoff_code; }
        storeAnswer(h, a, scene);
        save(h);
        var calls = fast ? 0 : modelSteps.length + 1;
        emit("done", {
          dialog_id: h.id, dialog_key: h.key,
          usage: { calls: calls, tokens_in: calls * 5200, tokens_out: calls * 140, tokens_cached: calls * 4300, cost_rub: +(calls * 0.034).toFixed(3) },
          ms: Date.now() - t0, path: scene.path, prefetch: scene.prefetch || [], retries: 0, repaired: 0
        });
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
  var MOCK_MANAGER_REPLY = {
    special_terms: "Добрый день! Это Анна, менеджер Store. Скидку 10 % на 50 узлов согласовала. Пришлю КП с новой ценой в течение часа.",
    other: "Добрый день! Это Анна, менеджер Store. Посмотрела ваш вопрос, отвечу здесь подробно в течение 10 минут."
  };
  var MOCK_REPLY_AFTER_MS = 6000;
  function getDialog(id) {
    var h = load();
    if (h.id !== id) return Promise.resolve(null);
    if (h.status === "handoff" && h.handoffAt && Date.now() - h.handoffAt > MOCK_REPLY_AFTER_MS) {
      h.messages.push({ ts: now(), role: "manager", content: MOCK_MANAGER_REPLY[h.code] || MOCK_MANAGER_REPLY.other });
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
      dialog: { id: h.id, status: h.status || "open", handoff_code: h.status === "handoff" ? (h.code || "client_request") : null, confidence: null },
      status: h.status || "open",
      messages: h.messages.map(function (m) { return { ts: m.ts, role: m.role, content: m.content, rendered: m.rendered || null }; }),
      slots: {}, steps: steps, masked: true, kp_customer: h.customer || null
    });
  }

  function reset() {
    try { window.sessionStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
  }

  // POST /api/dialogs/{id}/kp/customer (app/api/kp_customer.py): same checks (widget.js reqCheck), same answer shape
  function custLine(r) { return "Заказчик: " + r.company + ", ИНН " + r.inn + (r.kpp ? ", КПП " + r.kpp : ""); }
  function checkReq(body) {
    var chk = window.PodborReqCheck ? window.PodborReqCheck(body.company, body.inn, body.kpp) : { ok: true, req: body, errors: {} };
    if (!chk.ok) { var e = new Error("проверьте реквизиты"); e.fields = chk.errors; throw e; }
    return chk.req;
  }
  function kpCustomer(id, body) {
    return wait(350).then(function () {
      var h = load();
      if (!id || h.id !== id) throw new Error("нет доступа к диалогу");
      var hasKp = h.messages.some(function (m) { return m.rendered && m.rendered.kp_url; });
      if (!hasKp) throw new Error("в диалоге ещё нет черновика КП");
      var req = checkReq(body || {});
      h.customer = Object.assign({}, req, { line: custLine(req), author: "клиент" });
      save(h);
      var kp = h.messages.filter(function (m) { return m.rendered && m.rendered.kp_url; }).pop().rendered.kp_url;
      return { ok: true, customer: req, customer_line: custLine(req), kp_url: kp };
    });
  }

  // ---------------- manager mock: the shapes of app/api/manager.py + app/agent/memory.py ----------------
  function ago(min) { return now() - min * 60; }
  function msg(role, min, text, rendered, meta) {
    var m = { ts: ago(min), role: role, content: text, masked: role === "user" ? text : null, meta: Object.assign({}, meta || {}) };
    if (rendered) m.meta.rendered = Object.assign(ans({ text: text }), rendered);
    if (rendered) ["kp_url", "handoff", "confidence", "handoff_code"].forEach(function (k) { if (rendered[k] != null) m.meta[k] = rendered[k]; });
    return m;
  }
  // stored steps like app/agent/memory.py: a code step has args._by = "code"; the first tool step of a model call
  // carries that call's tokens and cost
  function steps(turn, list, min) {
    return (list || []).map(function (s, i) {
      var o = Object.assign({ turn: turn, n: i + 1, result_size: 400, tokens_in: 0, tokens_out: 0, cost_rub: 0, tokens_cached: 0, ts: ago(min) }, s);
      if (s.by === "code") o.args = Object.assign({}, s.args, { _by: "code" });
      else Object.assign(o, { tokens_in: 5200, tokens_out: 140, tokens_cached: 4300, cost_rub: 0.034 });
      delete o.by; delete o.label;
      return o;
    });
  }
  // meta.path of each agent answer (app/agent/loop.py _finish), from the steps of its turn
  function setPaths(d) {
    var turn = 0;
    d.messages.forEach(function (m) {
      if (m.role === "user") { turn++; return; }
      if (m.role !== "assistant") return;
      if (m.meta.operator_request || m.content === OPERATOR_TEXT) { m.meta.path = "fast_operator"; return; }
      var st = (d.steps || []).filter(function (s) { return s.turn === turn; });
      var fast = st.filter(function (s) { return /^fast_/.test(s.tool); })[0];
      var model = st.filter(function (s) { return s.tokens_in > 0; }).length;
      m.meta.path = fast ? fast.tool : model ? "multi" : "one_call";
    });
  }
  function dialogRow(d) {
    return {
      id: d.id, created: d.created, updated: d.updated, status: d.status, page_url: d.page_url || null,
      handoff_reason: d.handoff_reason || null, handoff_code: d.handoff_code || null, confidence: d.confidence || null,
      turns: d.messages.filter(function (m) { return m.role === "user"; }).length,
      usage: d.usage, has_draft: false,
      // wave 8: claim and the time of the hand-off (app/api/manager.py with_claims)
      claimed_by: d.claimed_by || null, claimed_at: d.claimed_at || null,
      handoff_at: d.status === "handoff" ? d.updated : null
    };
  }
  function U(calls, cost) { return { calls: calls, tokens_in: calls * 18000, tokens_out: calls * 260, tokens_cached: calls * 16500, cost_rub: cost }; }

  var DIALOGS = [
    {
      id: "fdbb87c2a1e0", status: "handoff", created: ago(9), updated: ago(2), confidence: "high", outcome: "handoff",
      page_url: "https://store.softline.ru/kaspersky/kl4863laqfs-4986/", usage: U(6, 0.22),
      handoff_code: "special_terms", handoff_reason: "скидка больше 5 % или цена за объём",
      // plain sentences: the server summary of wave 6 (the widget and the manager screen render any text)
      handoff_summary: "Клиент просит скидку 15 % и отсрочку 30 дней по договору. Купон 5 % он уже взял.\n" +
        "Юрлицо, нужна новая лицензия Kaspersky Endpoint Security для бизнеса Стандартный на 1 год, 50 узлов.\n" +
        "Показано: KL4863RAQFS, 50 × 2 715,30 ₽ = 135 765 ₽ (с купоном 128 976,75 ₽).\n\n" +
        "Нужно решение менеджера: размер скидки и отсрочка.",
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
        msg("assistant", 47, AI_DISCLAIMER + "\nПодходит **МойОфис Стандартный**, это российский вендор. Закупку по 44-ФЗ магазин на сайте не проводит. " + OWNER_TAIL,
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
      page_url: "https://store.softline.ru/kaspersky/kl4867laqfs-4857/", usage: U(7, 0.27), kp: "mock-kp-two",
      slots: { need: "защита почты и файлов", quantity: 50, term_months: 12, license_kind: "new", legal_form: "юрлицо", mail: "Exchange", platform: "Windows", budget: "средний", chosen_offers: ["4986", "229556"] },
      messages: [
        msg("user", 31, DEMO_QR[0]),
        msg("assistant", 31, AI_DISCLAIMER + "\n" + SCENES.need1.answer.text, { quick_replies: SCENES.need1.answer.quick_replies, confidence: "medium" }),
        msg("user", 30, "Exchange"),
        msg("assistant", 30, SCENES.need2.answer.text, { quick_replies: SCENES.need2.answer.quick_replies, confidence: "medium" }),
        msg("user", 29, "рабочие места Windows, бюджет средний"),
        msg("assistant", 28, SCENES.variants.answer.text, { cards: [KES_STD, DRWEB_50], sources: [SRC_FEED_KES, SRC_FEED_DRWEB], confidence: "high" }),
        msg("user", 27, "а есть ли российский аналог?"),
        msg("assistant", 27, SCENES.russian.answer.text, { sources: [SRC_KASPERSKY, SRC_DRWEB], confidence: "high" }),
        msg("user", 26, "берём оба, подготовьте КП"),
        msg("assistant", 26, SCENES.kp({}, "берём оба").answer.text, { kp_url: "mock-kp-two.pdf", confidence: "high" })
      ],
      steps: steps(1, SCENES.need1.steps, 31).concat(steps(2, SCENES.need2.steps, 30), steps(3, SCENES.variants.steps, 28),
                                                       steps(4, SCENES.russian.steps, 27), steps(5, SCENES.kp({}, "берём оба").steps, 26))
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
  DIALOGS.forEach(setPaths);
  var KPS = [{ id: "mock-kp-two", dialog_id: "7f3a21c90b44", ts: ago(26), status: "draft" }];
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
    var qs = (/[?&]q=([^&]*)/.exec(p) || [])[1];
    p = p.replace(/\?.*$/, "");
    if (p === "/stats") {
      // same keys as GET /api/manager/stats (app/agent/memory.py stats)
      var codes = { no_price: 7, not_in_catalog: 1, special_terms: 5, tender: 2, documents: 1, client_request: 4, low_confidence: 1, checker_fallback: 0, not_in_feed: 2 };
      // avg_first_text_ms: not in the real stats yet (the widget measures it per turn); the manager hides it when absent
      return { dialogs: 128, handoff: 23, avg_first_text_ms: 1900, handoff_share: 0.18, closed_without_manager: 74, closed_without_manager_share: 0.617,
               outcomes: { offer: 52, kb: 19, clarify: 31, handoff: 23, refuse: 3 }, turns: 301, avg_turn_ms: 6400,
               calls: 820, tokens_in: 13100000, tokens_out: 302000, tokens_cached: 11800000, cost_rub: 38.4,
               avg_cost_rub_per_dialog: 0.32, kb_added: KB.length, handoff_codes: codes,
               confidence: { high: 214, medium: 61, low: 26 },
               paths: { fast_exact: 21, fast_kb: 34, fast_operator: 9, fast_refuse: 3, one_call: 148, multi: 86 } };
    }
    if (p === "/queue") {
      return {
        dialogs: DIALOGS.filter(function (d) { return d.status === "handoff"; })
          .sort(function (a, b) { return a.updated - b.updated; }).map(dialogRow),
        kps: KPS.filter(function (k) { return k.status === "draft"; }), now: now()
      };
    }
    if (p === "/dialogs") {
      var needle = qs ? decodeURIComponent(qs.replace(/\+/g, " ")).toLowerCase() : "";
      return { now: now(), dialogs: DIALOGS.filter(function (d) {
        if (!needle) return true;
        return (d.id + " " + d.messages.map(function (x) { return x.content || ""; }).join(" ")).toLowerCase().indexOf(needle) >= 0;
      }).sort(function (a, b) { return b.updated - a.updated; }).map(dialogRow) };
    }
    if ((m = /^\/dialogs\/([^/]+)\/(claim|release)$/.exec(p)) && method === "POST") {
      var dl = DIALOGS.filter(function (x) { return x.id === m[1]; })[0];
      if (!dl) return null;
      var who = body && body.name;
      if (dl.claimed_by && dl.claimed_by !== who) return Promise.reject(Object.assign(new Error("диалог уже взял в работу менеджер " + dl.claimed_by), { status: 409 }));
      if (m[2] === "claim") { dl.claimed_by = who; dl.claimed_at = now(); } else { dl.claimed_by = null; dl.claimed_at = null; }
      return { dialog_id: dl.id, claimed_by: dl.claimed_by, claimed_at: dl.claimed_at };
    }
    if (p === "/kb") return { items: kbItems() };
    if (p === "/notify-test" && method === "POST") return { ok: true, sent: true, channel: "telegram (мок)" };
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
    if ((m = /^\/dialogs\/([^/]+)\/kp\/customer$/.exec(p)) && method === "POST") {
      var dc = DIALOGS.filter(function (y) { return y.id === m[1]; })[0];
      if (!dc) return null;
      var rq = checkReq(body || {});
      dc.customer = Object.assign({}, rq, { line: custLine(rq), author: "менеджер" });
      return { ok: true, customer: rq, customer_line: custLine(rq), kp_id: "mock-kp-two", kp_url: "mock-kp-two.pdf" };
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
        messages: x.messages, steps: x.steps || [], kp_customer: x.customer || null,
        kp: KPS.filter(function (k) { return k.dialog_id === x.id; }).map(function (k) { return { id: k.id, url: k.id + ".pdf", status: k.status }; })[0] || null
      };
    }
    return null;
  }

  window.PodborMock = {
    chat: chat, getDialog: getDialog, operator: operator, reset: reset, kpCustomer: kpCustomer,
    manager: function (method, path, body) {
      return wait(180).then(function () { return manager(method, path, body); });
    }
  };
})();
