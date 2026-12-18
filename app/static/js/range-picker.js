// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services
//
// Date-range picker of the absence forms. No third-party code, served from 'self'.
//
// * Tap the first day, then the last day: the span is highlighted. A third tap starts a new
//   selection. The same day twice is a single day.
// * Holidays, days off (not selectable as first or last day) and the employee's own pending
//   or approved absences are marked (text for screen readers, a glyph for sighted users,
//   never colour alone).
// * Mobile: a full-screen sheet with the months in a vertical scroll. Desktop: two months
//   side by side with previous / next.
// * Keyboard: the months are ARIA grids with a roving tab stop; arrows move by day / week,
//   Home / End to the start / end of the week, Page Up / Page Down by month, Enter or Space
//   selects, Escape closes the sheet.
// * It writes the plain date fields of the form (hidden while it runs) and fires a
//   "rangechange" event on the form when the selection changes (the live summary listens to
//   it; the fields stay empty until the last day is chosen). Without JavaScript the plain
//   fields are used.
//
// The pure functions (dates, month grid, selection, keyboard moves) are exported for the
// tests (tests/js/range-picker.test.js, run with `node --test`).

(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.RangePicker = api;
    if (typeof document !== "undefined") {
      var start = function () {
        document.querySelectorAll("[data-range-picker]").forEach(api.init);
      };
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
      else start();
    }
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // --- Pure functions ------------------------------------------------------------------

  var DAY_MS = 86400000;

  function parseISO(iso) {
    var p = iso.split("-");
    return Date.UTC(+p[0], +p[1] - 1, +p[2]);
  }

  function toISO(ms) {
    var d = new Date(ms);
    var m = d.getUTCMonth() + 1;
    var day = d.getUTCDate();
    return d.getUTCFullYear() + "-" + (m < 10 ? "0" : "") + m + "-" + (day < 10 ? "0" : "") + day;
  }

  function addDays(iso, n) {
    return toISO(parseISO(iso) + n * DAY_MS);
  }

  // 0 = Monday … 6 = Sunday
  function weekday(iso) {
    return (new Date(parseISO(iso)).getUTCDay() + 6) % 7;
  }

  function daysInMonth(year, month) {
    return new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  }

  function addMonths(iso, n) {
    var p = iso.split("-");
    var total = +p[0] * 12 + (+p[1] - 1) + n;
    var year = Math.floor(total / 12);
    var month = total % 12;
    var day = Math.min(+p[2], daysInMonth(year, month));
    return toISO(Date.UTC(year, month, day));
  }

  function monthStart(iso) {
    return iso.slice(0, 8) + "01";
  }

  // Weeks of a month (Monday first); days outside the month are null.
  function monthGrid(year, month) {
    var first = toISO(Date.UTC(year, month, 1));
    var count = daysInMonth(year, month);
    var cells = [];
    var i;
    for (i = 0; i < weekday(first); i++) cells.push(null);
    for (i = 0; i < count; i++) cells.push(addDays(first, i));
    while (cells.length % 7) cells.push(null);
    var weeks = [];
    for (i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
    return weeks;
  }

  function months(minIso, maxIso) {
    var list = [];
    var cursor = monthStart(minIso);
    while (cursor <= maxIso) {
      list.push(cursor);
      cursor = addMonths(cursor, 1);
    }
    return list;
  }

  // Lookup tables built once from the server's data.
  function index(config) {
    var off = {};
    var partial = {};
    (config.off || []).forEach(function (d) { off[d] = true; });
    (config.partial || []).forEach(function (d) { partial[d] = true; });
    return { config: config, off: off, partial: partial };
  }

  function info(idx, iso) {
    var cfg = idx.config;
    var absence = null;
    (cfg.absences || []).forEach(function (a) {
      if (a.start <= iso && iso <= a.end && absence !== "approved") absence = a.status;
    });
    return {
      outside: iso < cfg.min || iso > cfg.max,
      holiday: (cfg.holidays || {})[iso] || null,
      off: !!idx.off[iso],
      partial: !!idx.partial[iso],
      absence: absence,
    };
  }

  // Can be the first or the last day of a selection.
  function selectable(idx, iso) {
    var i = info(idx, iso);
    return !i.outside && !i.off;
  }

  // Next selection after a tap on `iso`: first tap = first day, second = last day (an
  // earlier day starts again), third = a new selection. Unselectable days change nothing.
  function select(state, iso, idx) {
    if (!selectable(idx, iso)) return state;
    if (!state.start || state.end) return { start: iso, end: null };
    if (iso < state.start) return { start: iso, end: null };
    return { start: state.start, end: iso };
  }

  function inSelection(state, iso) {
    if (!state.start) return false;
    if (!state.end) return iso === state.start;
    return state.start <= iso && iso <= state.end;
  }

  // Day focused after a key, clamped to [min, max]; null for other keys.
  function keyTarget(iso, key, minIso, maxIso) {
    var target;
    switch (key) {
      case "ArrowLeft": target = addDays(iso, -1); break;
      case "ArrowRight": target = addDays(iso, 1); break;
      case "ArrowUp": target = addDays(iso, -7); break;
      case "ArrowDown": target = addDays(iso, 7); break;
      case "Home": target = addDays(iso, -weekday(iso)); break;
      case "End": target = addDays(iso, 6 - weekday(iso)); break;
      case "PageUp": target = addMonths(iso, -1); break;
      case "PageDown": target = addMonths(iso, 1); break;
      default: return null;
    }
    if (target < minIso) return minIso;
    if (target > maxIso) return maxIso;
    return target;
  }

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_m, name) {
      return values[name] !== undefined ? values[name] : "";
    });
  }

  // --- DOM -----------------------------------------------------------------------------

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (name) {
      if (attrs[name] !== null && attrs[name] !== undefined) node.setAttribute(name, attrs[name]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function init(container) {
    var form = container.closest("form");
    if (!form || container.dataset.ready) return;
    container.dataset.ready = "1";
    var cfg = JSON.parse(container.dataset.config);
    var L = JSON.parse(container.dataset.labels);
    var idx = index(cfg);
    var lang = document.documentElement.lang || "fr";
    var longDate = new Intl.DateTimeFormat(lang, { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
    var shortDate = new Intl.DateTimeFormat(lang, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
    var monthName = new Intl.DateTimeFormat(lang, { month: "long", year: "numeric", timeZone: "UTC" });
    var dayShort = new Intl.DateTimeFormat(lang, { weekday: "short", timeZone: "UTC" });
    var dayLong = new Intl.DateTimeFormat(lang, { weekday: "long", timeZone: "UTC" });
    var startInput = form.querySelector("[name=start_date]");
    var endInput = form.querySelector("[name=end_date]");
    var dateFields = form.querySelector("[data-date-fields]");
    var halfFields = form.querySelector("[data-half-fields]");
    var desktop = window.matchMedia("(min-width: 768px)");

    var state = { start: startInput.value || null, end: null };
    if (state.start) state.end = endInput.value || state.start;
    var focusIso = state.start || (cfg.today >= cfg.min && cfg.today <= cfg.max ? cfg.today : cfg.min);
    var view = monthStart(focusIso);

    // The hidden fields are written by the picker: the server checks them.
    startInput.required = false;
    if (dateFields) dateFields.hidden = true;
    container.hidden = false;

    var summary = el("p", { class: "rp-summary", "aria-live": "polite" });
    var opener = el("button", { type: "button", class: "rp-open" });
    var sheet = el("div", { class: "rp-sheet", role: "dialog", "aria-modal": "true", "aria-label": L.dialog });
    var nav = el("div", { class: "rp-nav" });
    var prev = el("button", { type: "button", class: "rp-prev", "aria-label": L.previous }, "‹");
    var next = el("button", { type: "button", class: "rp-next", "aria-label": L.next }, "›");
    nav.append(prev, next);
    var monthsBox = el("div", { class: "rp-months" });
    var actions = el("div", { class: "rp-actions" });
    var clear = el("button", { type: "button", class: "rp-clear" }, L.clear);
    var done = el("button", { type: "button", class: "primary rp-done" }, L.done);
    actions.append(clear, done);
    // Mobile sheet: the prompt ("Select the first day…") above the months, the legend below.
    var sheetStatus = el("p", { class: "rp-sheet-status", "aria-live": "polite" });
    var legend = container.querySelector(".rp-legend");
    sheet.append(sheetStatus, nav, monthsBox);
    if (legend) sheet.append(legend);
    sheet.append(actions);
    container.prepend(summary, opener, sheet);

    function label(iso) {
      var i = info(idx, iso);
      var parts = [longDate.format(parseISO(iso))];
      if (iso === state.start) parts.push(L.first);
      if (state.end && iso === state.end && state.end !== state.start) parts.push(L.last);
      if (inSelection(state, iso)) parts.push(L.selected);
      if (i.holiday) parts.push(L.holiday + " (" + i.holiday + ")");
      if (i.off) parts.push(L.off);
      if (i.partial) parts.push(L.partial);
      if (i.absence) parts.push(L[i.absence]);
      return parts.join(", ");
    }

    function renderMonth(first) {
      var year = +first.slice(0, 4);
      var month = +first.slice(5, 7) - 1;
      var id = container.id + "-m-" + first.slice(0, 7);
      var box = el("div", { class: "rp-month" });
      box.append(el("h3", { id: id, class: "rp-month-title" }, monthName.format(parseISO(first))));
      var table = el("table", { role: "grid", "aria-labelledby": id });
      var head = el("tr");
      for (var w = 0; w < 7; w++) {
        var sample = addDays("2024-01-01", w); // a Monday
        head.append(el("th", { scope: "col", abbr: dayLong.format(parseISO(sample)) }, dayShort.format(parseISO(sample))));
      }
      var thead = el("thead");
      thead.append(head);
      table.append(thead);
      var body = el("tbody");
      monthGrid(year, month).forEach(function (week) {
        var row = el("tr");
        week.forEach(function (iso) {
          if (!iso) { row.append(el("td", { role: "gridcell", "aria-hidden": "true" })); return; }
          var i = info(idx, iso);
          var chosen = inSelection(state, iso);
          var cell = el("td", { role: "gridcell", "aria-selected": chosen ? "true" : "false" });
          var classes = ["rp-day"];
          if (i.outside) classes.push("rp-outside");
          if (i.off) classes.push("rp-off");
          if (i.holiday) classes.push("rp-holiday");
          if (i.absence) classes.push("rp-abs-" + i.absence);
          if (chosen) classes.push("rp-in");
          if (iso === state.start) classes.push("rp-start");
          if (state.end && iso === state.end) classes.push("rp-end");
          if (iso === cfg.today) classes.push("rp-today");
          var button = el("button", {
            type: "button",
            class: classes.join(" "),
            "data-date": iso,
            tabindex: iso === focusIso ? "0" : "-1",
            "aria-label": label(iso),
            "aria-disabled": selectable(idx, iso) ? null : "true",
          });
          button.append(el("span", { class: "rp-num", "aria-hidden": "true" }, String(+iso.slice(8))));
          var mark = i.holiday ? "*" : (i.absence === "approved" ? "■" : (i.absence === "pending" ? "□" : ""));
          if (mark) button.append(el("span", { class: "rp-mark", "aria-hidden": "true" }, mark));
          cell.append(button);
          row.append(cell);
        });
        body.append(row);
      });
      table.append(body);
      box.append(table);
      return box;
    }

    function visibleMonths() {
      if (desktop.matches) {
        var list = [view, addMonths(view, 1)];
        return list.filter(function (m) { return m <= cfg.max && addMonths(m, 1) > cfg.min; });
      }
      return months(cfg.min, cfg.max);
    }

    function render() {
      monthsBox.replaceChildren.apply(monthsBox, visibleMonths().map(renderMonth));
      prev.disabled = !desktop.matches || view <= monthStart(cfg.min);
      next.disabled = !desktop.matches || addMonths(view, 1) >= monthStart(cfg.max);
      nav.hidden = !desktop.matches;
      actions.hidden = desktop.matches;
      done.disabled = !state.end;
      var text;
      if (!state.start) text = L.pickFirst;
      else if (!state.end) text = L.pickLast;
      else if (state.start === state.end) text = format(L.single, { date: shortDate.format(parseISO(state.start)) });
      else text = format(L.range, { start: shortDate.format(parseISO(state.start)), end: shortDate.format(parseISO(state.end)) });
      // Desktop: the prompt or the dates above the months. Mobile: next to the button only
      // the dates chosen; the prompts are in the sheet.
      if (desktop.matches) summary.textContent = text;
      else if (!sheet.classList.contains("open")) summary.textContent = state.end ? text : "";
      summary.hidden = !summary.textContent;
      sheetStatus.textContent = desktop.matches ? "" : text;
      opener.textContent = state.end ? L.change : L.choose;
      opener.hidden = desktop.matches;
      if (halfFields) halfFields.hidden = !state.end;
    }

    function focusDay(iso) {
      focusIso = iso;
      if (desktop.matches && (iso < view || iso >= addMonths(view, 2))) {
        view = monthStart(iso < view ? iso : addMonths(iso, -1));
      }
      render();
      var button = monthsBox.querySelector('[data-date="' + iso + '"]');
      if (button) button.focus();
    }

    function commit() {
      startInput.value = state.end ? state.start : "";
      endInput.value = state.end ? state.end : "";
      form.dispatchEvent(new CustomEvent("rangechange", { bubbles: true }));
    }

    function choose(iso) {
      var before = state;
      state = select(state, iso, idx);
      if (state === before) return;
      focusIso = iso;
      commit();
      render();
      var button = monthsBox.querySelector('[data-date="' + iso + '"]');
      if (button) button.focus();
    }

    monthsBox.addEventListener("click", function (event) {
      var button = event.target.closest("[data-date]");
      if (button) choose(button.dataset.date);
    });
    monthsBox.addEventListener("keydown", function (event) {
      var button = event.target.closest("[data-date]");
      if (!button) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        choose(button.dataset.date);
        return;
      }
      var target = keyTarget(button.dataset.date, event.key, cfg.min, cfg.max);
      if (target) {
        event.preventDefault();
        focusDay(target);
      }
    });
    prev.addEventListener("click", function () { view = addMonths(view, -1); render(); });
    next.addEventListener("click", function () { view = addMonths(view, 1); render(); });
    clear.addEventListener("click", function () { state = { start: null, end: null }; commit(); render(); });

    function openSheet() {
      sheet.classList.add("open");
      document.body.classList.add("rp-locked");
      render();
      var target = monthsBox.querySelector('[data-date="' + focusIso + '"]');
      if (target) { target.scrollIntoView({ block: "center" }); target.focus(); }
    }
    function closeSheet() {
      sheet.classList.remove("open");
      document.body.classList.remove("rp-locked");
      render();
      opener.focus();
    }
    opener.addEventListener("click", openSheet);
    done.addEventListener("click", closeSheet);
    sheet.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && sheet.classList.contains("open")) { event.preventDefault(); closeSheet(); }
    });
    desktop.addEventListener("change", function () {
      sheet.classList.remove("open");
      document.body.classList.remove("rp-locked");
      render();
    });
    render();
  }

  return {
    parseISO: parseISO,
    toISO: toISO,
    addDays: addDays,
    addMonths: addMonths,
    weekday: weekday,
    monthGrid: monthGrid,
    months: months,
    index: index,
    info: info,
    selectable: selectable,
    select: select,
    inSelection: inSelection,
    keyTarget: keyTarget,
    format: format,
    init: init,
  };
});
