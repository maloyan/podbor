/*
 * Pilot features of the manager screen (loads after manager.js, uses window.PodborMgr):
 * - tab «Черновики на проверке»: review mode (app/api/review.py), the mode switch, the pilot exit numbers;
 * - the review panel of a waiting draft in the dialog card: «Отправить», «Править и отправить», «Не отправлять»;
 * - the copilot draft reply in the reply box after a hand-off (app/api/copilot.py);
 * - tab «Проблемные диалоги» (app/api/mgr_tools.py) with «В проверочный набор»;
 * - tab «Каталог»: freshness and «Обновить каталог сейчас» (app/api/catalog_ops.py);
 * - the review stat tile, the daily budget notice, the CSV export, the demo lock (?demo=1).
 */
(function () {
  "use strict";
  var M = window.PodborMgr;
  if (!M) return;
  var el = M.el, $ = M.$, api = M.api, state = M.state;
  var OWN = { review: 1, problems: 1 };
  var P = { review: [], rstats: null, mode: null, problems: [], catalog: null, copilot: {}, inserted: {}, open: {} };
  var MODE_RU = { off: "выключен: агент отвечает сразу", selective: "выборочно: цена, КП, купон, низкая уверенность", all: "все ответы агента" };
  var RULE_RU = {};

  function pct(v) { return v == null ? "-" : Math.round(100 * v) + " %"; }
  function secsRu(s) {
    if (s == null) return "-";
    s = Math.round(+s);
    return s < 60 ? s + " с" : Math.floor(s / 60) + " мин " + (s % 60 ? (s % 60) + " с" : "");
  }
  function waitChip(it) {
    var s = it.wait_s || 0;
    var cls = it.late ? "wait-late" : it.warn ? "wait-warn" : "wait-ok";
    var c = el("span", "wait " + cls, "ждёт " + (s < 60 ? "< 1 мин" : Math.floor(s / 60) + " мин"));
    c.title = "черновик ждёт проверки; цель: до " + ((P.rstats && P.rstats.sla_min) || 2) + " мин";
    return c;
  }
  function priceOf(c) {
    var t = c.total_after_coupon || c.total || c.price;
    return t == null || t === "" || +t === 0 ? "цена по запросу" : M.money(t);
  }
  function lockDemo(box) {
    if (!M.demo || !box) return;
    Array.prototype.forEach.call(box.querySelectorAll("button, textarea, input, select"), function (x) {
      if (x.classList.contains("back") || x.closest(".pl-keep")) return;
      x.disabled = true;
      x.title = "демо-режим: действия отключены";
    });
  }

  // ---------- data ----------
  function onRefresh(stats) {
    renderStatsExtra(stats || {});
    api("GET", "/api/manager/review/queue").then(function (q) {
      P.review = (q && q.items) || [];
      P.rstats = (q && q.stats) || P.rstats;
      if (P.rstats) P.mode = P.rstats.mode;
      var n = $("n-review"); if (n) n.textContent = P.review.length;
      mountModeSwitch();
      if (M.renderCounts) M.renderCounts();
      if (state.tab === "review") M.renderList();
      var cur = state.current;
      if (cur && cur.dialog_id) {
        var box = $("detail");
        var it = byId(cur.dialog_id);
        var shown = box.querySelector(".rv");
        if ((it && !shown) || (!it && shown)) { state.currentJson = ""; M.loadDialog(cur.dialog_id); }
      }
    }, function () { /* an old server with no review endpoints */ });
    api("GET", "/api/manager/problems").then(function (p) {
      P.problems = (p && p.items) || [];
      RULE_RU = (p && p.rules) || RULE_RU;
      var n = $("n-problems"); if (n) n.textContent = P.problems.length;
      if (state.tab === "problems") M.renderList();
    }, function () {});
    if (state.tab === "system") loadCatalog();
  }
  function byId(id) { return P.review.filter(function (x) { return x.dialog_id === id; })[0] || null; }

  function renderStatsExtra(s) {
    var rv = s.review || {};
    var tile = $("s-review");
    if (tile) {
      // always one of the five header tiles; «-» until the review mode decided a draft
      $("s-review-v").textContent = rv.decided ? pct(rv.share_sent) : "-";
      $("s-review-sub").textContent = rv.decided ? "из " + rv.decided + " · цель пилота ≥ 80 %"
        : rv.mode && rv.mode !== "off" ? "режим проверки включён, решений пока нет" : "режим проверки выключен";
    }
    var b = s.budget || {};
    var ba = $("budget-alert");
    if (ba) {
      ba.hidden = !b.over;
      if (b.over) ba.textContent = "Дневной лимит расходов на модель исчерпан: " + (+b.spent_today_rub).toFixed(2).replace(".", ",") + " ₽ из " +
        (+b.limit_rub).toFixed(0) + " ₽. Агент отвечает в режиме без модели до конца суток (МСК).";
    }
  }

  // ---------- lists ----------
  function renderList(tab, list) {
    list.textContent = "";
    $("filter").hidden = true;
    if (tab === "review") return renderReviewList(list);
    if (tab === "problems") return renderProblems(list);
    if (tab === "catalog") return renderCatalog(list);
  }

  // the review-mode switch sits in the sub-tab row of «Очередь» (#mode-slot)
  function mountModeSwitch() {
    var slot = $("mode-slot");
    if (!slot) return;
    if (slot.querySelector(".mode-confirm")) return;  // a one-line confirm is open: the poll must not close it
    var cur = slot.querySelector("select");
    if (cur && document.activeElement === cur) return;
    if (cur && cur.value === (P.mode || "off") && cur.disabled === !!M.demo) return;
    slot.textContent = "";
    var lb = el("label", null, "Ответ проверяет менеджер:");
    lb.setAttribute("for", "rv-mode");
    slot.appendChild(lb);
    slot.appendChild(modeSelect());
  }
  function modeSelect() {
    var sel = el("select");
    sel.id = "rv-mode";
    ["off", "selective", "all"].forEach(function (m) {
      var o = el("option", null, MODE_RU[m]); o.value = m; sel.appendChild(o);
    });
    sel.value = P.mode || "off";
    sel.disabled = M.demo;
    function apply() {
      sel.disabled = true;
      return api("POST", "/api/manager/review/settings", { mode: sel.value }).then(function (r) {
        P.mode = r.mode; if (P.rstats) P.rstats.mode = r.mode;
        M.alertMsg("");
        if (state.tab === "review") M.renderList();
      }, function (e) { M.alertMsg("Режим не сохранён: " + e.message); sel.value = P.mode || "off"; })
        .then(function () { sel.disabled = M.demo; });
    }
    sel.addEventListener("change", function () {
      // a mode that holds client answers needs a one-line confirm in the same row (no browser dialog)
      var turnsOn = sel.value !== "off" && sel.value !== (P.mode || "off");
      if (!turnsOn) { apply(); return; }
      var slot = $("mode-slot");
      var want = sel.value;
      slot.textContent = "";
      var box = el("span", "mode-confirm");
      box.appendChild(el("b", null, "Ответы клиентам будут ждать проверки."));
      var yes = el("button", "btn sm", "Включить"); yes.type = "button";
      var no = el("button", "btn ghost sm", "Отмена"); no.type = "button";
      yes.addEventListener("click", function () {
        slot.textContent = "";
        var s2 = modeSelect(); s2.value = want; slot.appendChild(el("label", null, "Ответ проверяет менеджер:")); slot.appendChild(s2);
        s2.disabled = true;
        api("POST", "/api/manager/review/settings", { mode: want }).then(function (r) {
          P.mode = r.mode; if (P.rstats) P.rstats.mode = r.mode;
          M.alertMsg("");
          if (state.tab === "review") M.renderList();
        }, function (e) { M.alertMsg("Режим не сохранён: " + e.message); })
          .then(function () { slot.textContent = ""; mountModeSwitch(); });
      });
      no.addEventListener("click", function () { slot.textContent = ""; mountModeSwitch(); });
      box.appendChild(yes); box.appendChild(no);
      slot.appendChild(box);
      yes.focus();
    });
    return sel;
  }
  function modeHead() {
    var h = el("div", "pl-head pl-keep");
    var s = P.rstats || {};
    h.appendChild(el("p", "hint", "Режим «Ответ проверяет менеджер»: " + (MODE_RU[P.mode || "off"] || P.mode) + ". Переключатель в строке вкладок выше."));
    h.appendChild(el("p", "hint", "Первая стадия пилота: ответ агента ждёт менеджера, клиент видит «ответ проверяется» и ход работы агента. Цель: до " + (s.sla_min || 2) + " мин."));
    var mt = el("div", "pl-metrics");
    function chip(label, v, cls) { var c = el("span", cls || null); c.appendChild(el("b", null, v)); c.appendChild(document.createTextNode(label)); mt.appendChild(c); }
    chip("без правок", s.decided ? s.sent + " · " + pct(s.share_sent) : "0", s.decided && s.share_sent >= 0.8 ? "good" : null);
    chip("с правками", s.decided ? s.edited + " · " + pct(s.share_edited) : "0");
    chip("отклонено", s.decided ? s.rejected + " · " + pct(s.share_rejected) : "0");
    if (s.auto) chip("по таймауту", String(s.auto));
    chip("медиана ожидания", secsRu(s.median_wait_s));
    h.appendChild(mt);
    return h;
  }

  function renderReviewList(list) {
    list.appendChild(modeHead());
    if (!P.review.length) {
      list.appendChild(el("div", "empty", P.mode === "off" || !P.mode ? "Режим выключен: агент отвечает клиенту сразу. Включите «выборочно» или «все ответы», чтобы ответы ждали проверки."
        : "Черновиков на проверке нет."));
      return;
    }
    P.review.forEach(function (it) {
      var b = el("button", "item" + (it.late ? " late" : it.warn ? " warn" : ""));
      b.type = "button";
      if (state.current && state.current.dialog_id === it.dialog_id) b.setAttribute("aria-current", "true");
      var top = el("div", "item-top");
      top.appendChild(el("span", "badge kp", "на проверке"));
      var idEl = el("span", "item-id", "#" + it.dialog_id.slice(0, 6)); idEl.title = it.dialog_id;
      top.appendChild(idEl);
      top.appendChild(el("span", "item-time")).appendChild(waitChip(it));
      b.appendChild(top);
      if (it.question) b.appendChild(el("div", "item-q", "«" + it.question + "»"));
      b.appendChild(el("div", "item-sum", (it.reason_ru ? it.reason_ru + ": " : "") + (it.text || "").replace(/\*\*/g, "")));
      b.addEventListener("click", function () { M.select(it.dialog_id); });
      list.appendChild(b);
    });
  }

  function renderProblems(list) {
    var h = el("div", "pl-head");
    h.appendChild(el("p", "hint", "Диалоги, где агент, по правилам кода, мог ошибиться. «В проверочный набор» сохраняет сообщения клиента (замаскированные) как заготовку теста в var/eval_candidates/: инженер дописывает ожидания."));
    list.appendChild(h);
    if (!P.problems.length) { list.appendChild(el("div", "empty", "Проблемных диалогов нет.")); return; }
    P.problems.forEach(function (it) {
      var w = el("div", "pr-item");
      var top = el("div", "item-top");
      var idEl = el("span", "item-id", "#" + it.dialog_id.slice(0, 6)); idEl.title = it.dialog_id;
      top.appendChild(idEl);
      top.appendChild(el("span", "item-time", M.when(new Date((it.updated || 0) * 1000).toISOString())));
      w.appendChild(top);
      if (it.question) w.appendChild(el("div", "item-q", "«" + it.question + "»"));
      var rs = el("div", "rules");
      (it.rules || []).forEach(function (r) {
        var c = el("span", "rule", r.label || RULE_RU[r.code] || r.code);
        if (r.detail) c.title = r.detail;
        rs.appendChild(c);
      });
      w.appendChild(rs);
      var acts = el("div", "acts");
      var open = el("button", "btn ghost sm", "Открыть диалог");
      open.type = "button";
      open.addEventListener("click", function () { M.select(it.dialog_id); });
      var add = el("button", "btn sm", it.in_eval ? "В наборе" : "В проверочный набор");
      add.type = "button";
      add.disabled = !!it.in_eval || M.demo;
      add.addEventListener("click", function () {
        add.disabled = true;
        api("POST", "/api/manager/problems/" + encodeURIComponent(it.dialog_id) + "/eval-case").then(function (r) {
          it.in_eval = true; add.textContent = "В наборе";
          $("status").textContent = "заготовка теста сохранена: " + (r && r.name || "");
        }, function (e) { add.disabled = false; M.alertMsg("Не сохранено: " + e.message); });
      });
      acts.appendChild(open); acts.appendChild(add);
      w.appendChild(acts);
      list.appendChild(w);
    });
  }

  // ---------- catalog ----------
  var catTimer = null, catLoading = false;
  function loadCatalog() {
    return api("GET", "/api/manager/catalog/status").then(function (s) {
      P.catalog = s;
      if (state.tab === "system") M.renderList();
      clearTimeout(catTimer);
      if (s && s.running && state.tab === "system") catTimer = setTimeout(loadCatalog, 2000);
    }, function (e) { P.catalog = { error: e.message }; if (state.tab === "system") M.renderList(); });
  }
  function nf(n) { try { return new Intl.NumberFormat("ru-RU").format(n); } catch (e) { return String(n); } }
  function renderCatalog(list) {
    var s = P.catalog;
    var box = el("div", "cat");
    box.appendChild(el("b", null, "Каталог: фид store.softline.ru"));
    if (!s) { box.appendChild(el("div", "status", "Загружаю…")); list.appendChild(box); if (!catLoading) { catLoading = true; loadCatalog().then(function () { catLoading = false; }); } return; }
    if (s.error) { box.appendChild(el("div", "status", "Статус не загрузился: " + s.error)); list.appendChild(box); return; }
    var dl = el("dl");
    function row(k, v) { dl.appendChild(el("dt", null, k)); dl.appendChild(el("dd", null, v == null || v === "" ? "-" : String(v))); }
    row("Цены фида на", s.feed_date);
    row("Каталог собран", s.built_at);
    row("Предложений", s.offers != null ? nf(s.offers) : null);
    row("С ценой", s.priced != null ? nf(s.priced) + (s.offers ? " (" + Math.round(100 * s.priced / s.offers) + " %)" : "") : null);
    row("Обновление", s.every_h ? "каждые " + s.every_h + " ч" : "по кнопке");
    row("Следующее", s.next_at || (s.every_h ? "-" : "не запланировано"));
    box.appendChild(dl);
    var last = s.last;
    if (s.running) {
      box.appendChild(el("div", "res run", "Обновление идёт: скачиваю фид, собираю и проверяю новый каталог. Старый каталог работает до замены."));
    } else if (last) {
      var r = el("div", "res" + (last.ok ? "" : " bad"));
      if (last.ok) {
        r.textContent = "Последнее обновление " + (last.finished || "") + ": успешно. Цены изменились у " + nf(last.price_changed || 0) +
          " позиций, добавлено " + nf(last.added || 0) + ", снято " + nf(last.removed || 0) + ".";
      } else {
        r.textContent = "Последнее обновление " + (last.finished || "") + " не прошло: " + (last.error || "ошибка") + ". Работает прежний каталог.";
      }
      box.appendChild(r);
    }
    var btn = el("button", "btn", s.running ? "Обновление идёт…" : "Обновить каталог сейчас");
    btn.type = "button";
    btn.disabled = !!s.running || M.demo;
    btn.addEventListener("click", function () {
      btn.disabled = true; btn.textContent = "Запускаю…";
      api("POST", "/api/manager/catalog/refresh").then(function () { loadCatalog(); }, function (e) {
        M.alertMsg(e.status === 409 ? "Обновление уже идёт." : "Не запущено: " + e.message); loadCatalog();
      });
    });
    box.appendChild(btn);
    list.appendChild(box);
  }

  // ---------- dialog card: review panel + copilot ----------
  function reviewPanel(d, it, box) {
    var p = el("section", "rv" + (it.late ? " late" : ""));
    p.setAttribute("aria-label", "Черновик на проверке");
    var h = el("h3");
    h.appendChild(document.createTextNode("Черновик ответа на проверке"));
    h.appendChild(waitChip(it));
    if (it.reason_ru) h.appendChild(el("span", "badge", it.reason_ru));
    var cc = M.confChip(it.confidence);
    if (cc) h.appendChild(cc);
    p.appendChild(h);
    if (it.question) p.appendChild(el("p", "q", "Клиент: «" + it.question + "»"));
    var open = P.open[d.dialog_id] || {};
    var txt = el("div", "draft-text");
    txt.appendChild(M.richText(it.text || ""));
    var ta = el("textarea");
    ta.setAttribute("aria-label", "Текст ответа клиенту");
    ta.value = open.text != null ? open.text : (it.text || "");
    ta.addEventListener("input", function () { open.text = ta.value; P.open[d.dialog_id] = open; });
    if (open.edit) p.appendChild(ta); else p.appendChild(txt);
    if ((it.cards || []).length) {
      var cs = el("div", "cards");
      it.cards.forEach(function (c) {
        var r = el("div", "c");
        r.appendChild(el("div", "nm", c.name || c.offer_id));
        r.appendChild(el("div", "pr", priceOf(c)));
        r.appendChild(el("div", "sub", (c.article || "ID Store " + c.offer_id) + (c.quantity ? " · " + c.quantity + " шт." : "")));
        cs.appendChild(r);
      });
      p.appendChild(cs);
      p.appendChild(el("p", "lock", "Карточки собирает сервер из каталога: цены и суммы здесь не правятся."));
    }
    var facts = el("div", "facts");
    (it.sources || []).forEach(function (s) { facts.appendChild(el("span", null, "источник: " + (s.title || s.id || s))); });
    if (it.kp_url) facts.appendChild(el("span", null, "приложен черновик КП"));
    if (it.coupon && it.coupon.code) facts.appendChild(el("span", null, "купон " + it.coupon.code + " −" + (it.coupon.percent || 5) + " %"));
    if (facts.firstChild) p.appendChild(facts);
    if ((it.steps || []).length) {
      var det = el("details", "steps");
      det.appendChild(el("summary", null, "Шаги агента (" + it.steps.length + ")"));
      var ol = el("ol");
      it.steps.forEach(function (s) {
        var li = el("li");
        li.appendChild(el("b", null, s.tool));
        li.appendChild(document.createTextNode(": " + (s.result_summary || "")));
        ol.appendChild(li);
      });
      det.appendChild(ol);
      p.appendChild(det);
    }
    // «сохранить как знание»: the sent answer becomes a knowledge base entry under the editable question
    var kb = el("div", "kbline");
    var chkL = el("label", "chk");
    var chk = el("input"); chk.type = "checkbox"; chk.checked = !!open.kb;
    chkL.appendChild(chk); chkL.appendChild(document.createTextNode(" сохранить как знание"));
    var q = el("input"); q.type = "text"; q.placeholder = "Вопрос для базы знаний";
    q.value = open.q != null ? open.q : (it.kb_question || it.question || "");
    q.hidden = !chk.checked;
    chk.addEventListener("change", function () { open.kb = chk.checked; q.hidden = !chk.checked; P.open[d.dialog_id] = open; });
    q.addEventListener("input", function () { open.q = q.value; P.open[d.dialog_id] = open; });
    kb.appendChild(chkL); kb.appendChild(q);
    var err = el("div", "err");
    var acts = el("div", "acts");
    function done(msg) { delete P.open[d.dialog_id]; $("status").textContent = msg; state.currentJson = ""; M.refresh(); }
    function body(withText) {
      var b = { author: M.myName() || "менеджер" };
      if (withText) b.text = ta.value;
      if (chk.checked) { b.save_to_kb = true; b.question = q.value; }
      return b;
    }
    var send = el("button", "btn", open.edit ? "Отправить с правкой" : "Отправить");
    send.type = "button";
    send.addEventListener("click", function () {
      send.disabled = true; err.textContent = "";
      api("POST", "/api/manager/review/" + encodeURIComponent(d.dialog_id) + "/send", body(!!open.edit)).then(function (r) {
        done(r && r.outcome === "edited" ? "ответ с правкой отправлен клиенту" : "ответ отправлен клиенту");
      }, function (e) { send.disabled = false; err.textContent = e.message; });
    });
    var edit = el("button", "btn ghost", open.edit ? "Отменить правку" : "Править и отправить");
    edit.type = "button";
    edit.addEventListener("click", function () {
      open.edit = !open.edit; if (!open.edit) open.text = null; P.open[d.dialog_id] = open;
      state.currentJson = ""; M.loadDialog(d.dialog_id);
    });
    var rej = el("button", "btn ghost danger", "Не отправлять");
    rej.type = "button";
    rej.title = "Черновик не уйдёт клиенту; диалог останется у вас, ответьте сами в поле «Ответить клиенту»";
    rej.addEventListener("click", function () {
      rej.disabled = true; err.textContent = "";
      api("POST", "/api/manager/review/" + encodeURIComponent(d.dialog_id) + "/reject", { author: M.myName() || "менеджер" }).then(function () {
        done("черновик не отправлен: напишите ответ клиенту сами");
      }, function (e) { rej.disabled = false; err.textContent = e.message; });
    });
    acts.appendChild(send); acts.appendChild(edit); acts.appendChild(rej);
    p.appendChild(acts);
    p.appendChild(kb);
    p.appendChild(err);
    return p;
  }

  function copilotNote(d, box) {
    var ta = box.querySelector("#reply-text");
    if (!ta || !M.isHandoff(d)) return;
    var id = d.dialog_id;
    var note = el("div", "copilot-note wait", "готовлю черновик ответа…");
    var row = ta.closest(".reply-row");
    if (row) row.parentNode.insertBefore(note, row);
    function show(c) {
      if (!c || c.status === "none" || c.status === "failed") { note.remove(); return; }
      if (c.status !== "ready") return;
      note.className = "copilot-note";
      note.textContent = "";
      note.appendChild(document.createTextNode("✎ " + (c.label || "черновик ответа, проверьте перед отправкой")));
      note.appendChild(el("span", "src", c.source === "model" ? "· подготовлен моделью по фактам диалога" : "· шаблон по причине передачи"));
      var key = id + "|" + (c.text || "").length;
      if (!P.inserted[key] && !ta.value.trim()) {
        P.inserted[key] = true;
        ta.value = c.text || "";
        state.draft = { id: id, text: ta.value, save: false, question: (box.querySelector("#kb-q") || {}).value };
      } else if (!ta.value.trim() && P.inserted[key]) {
        var ins = el("button", "btn ghost sm", "Вставить черновик");
        ins.type = "button";
        ins.addEventListener("click", function () { ta.value = c.text || ""; state.draft = { id: id, text: ta.value }; ta.focus(); });
        note.appendChild(ins);
      }
    }
    var cached = P.copilot[id];
    if (cached && cached.status === "ready") { show(cached); return; }
    function poll(n) {
      api("GET", "/api/manager/dialogs/" + encodeURIComponent(id) + "/copilot").then(function (c) {
        P.copilot[id] = c;
        if (!note.isConnected) return;
        show(c);
        if (c && c.status === "preparing" && n < 30) setTimeout(function () { poll(n + 1); }, 1500);
      }, function () { note.remove(); });
    }
    poll(0);
  }

  function afterDetail(d, box) {
    var it = byId(d.dialog_id);
    if (it) {
      var p = reviewPanel(d, it, box);
      var anchor = box.querySelector("h2");
      var meta = anchor && anchor.nextSibling;
      if (meta && meta.nextSibling) box.insertBefore(p, meta.nextSibling); else box.appendChild(p);
    }
    copilotNote(d, box);
    lockDemo(box);
  }

  // ---------- CSV export (the token goes in the header, so a fetch, then a file) ----------
  var ex = $("export-csv");
  if (ex) {
    ex.hidden = M.mock;
    ex.addEventListener("click", function () {
      if (M.demo) { M.alertMsg("Демо-режим: выгрузка отключена."); return; }
      ex.disabled = true;
      fetch("/api/manager/export.csv", { headers: { "X-Manager-Token": sessionStorage.getItem("podbor.manager_token") || "" } })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.blob(); })
        .then(function (b) {
          var a = document.createElement("a");
          a.href = URL.createObjectURL(b);
          a.download = "podbor_dialogs.csv";
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
        }, function (e) { M.alertMsg("CSV не выгружен: " + e.message); })
        .then(function () { ex.disabled = false; });
    });
  }

  window.PodborPilot = {
    owns: function (tab) { return !!OWN[tab]; },
    // section «Система»: the catalog card (load = fetch the status again)
    renderCatalog: function (box, load) {
      if (!box) return;
      if (load) loadCatalog();
      box.textContent = "";
      renderCatalog(box);
    },
    renderList: renderList,
    onRefresh: onRefresh,
    afterDetail: afterDetail
  };
  // the pilot tabs have no search and no reason filter (manager.js selectTab sets the class «pl-tab»)
})();
