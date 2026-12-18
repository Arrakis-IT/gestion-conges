// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services
//
// Component tests of the date-range picker (pure functions). Run: node --test tests/js/range-picker.test.js

"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const RP = require("../../app/static/js/range-picker.js");

const config = {
  min: "2027-01-01",
  max: "2027-12-31",
  today: "2026-12-18",
  holidays: { "2027-05-06": "Ascension" },
  off: ["2027-03-06", "2027-03-07"], // Saturday, Sunday
  partial: ["2027-03-03"],
  absences: [
    { start: "2027-03-10", end: "2027-03-11", status: "pending" },
    { start: "2027-03-11", end: "2027-03-12", status: "approved" },
  ],
};
const idx = RP.index(config);

test("ISO dates, weekdays and months", () => {
  assert.equal(RP.addDays("2027-02-28", 1), "2027-03-01");
  assert.equal(RP.addDays("2028-02-28", 1), "2028-02-29"); // leap year
  assert.equal(RP.weekday("2027-03-01"), 0); // Monday
  assert.equal(RP.weekday("2027-03-07"), 6); // Sunday
  assert.equal(RP.addMonths("2027-01-31", 1), "2027-02-28"); // clamped
  assert.equal(RP.addMonths("2027-01-15", -1), "2026-12-15");
  assert.deepEqual(RP.months("2027-11-20", "2028-02-01"), [
    "2027-11-01",
    "2027-12-01",
    "2028-01-01",
    "2028-02-01",
  ]);
});

test("month grid starts on Monday and pads with null", () => {
  const weeks = RP.monthGrid(2027, 2); // March 2027 starts on a Monday
  assert.equal(weeks[0][0], "2027-03-01");
  assert.equal(weeks.flat().filter(Boolean).length, 31);
  assert.ok(weeks.every((w) => w.length === 7));
  const may = RP.monthGrid(2027, 4); // 1 May 2027 is a Saturday
  assert.deepEqual(may[0].slice(0, 5), [null, null, null, null, null]);
  assert.equal(may[0][5], "2027-05-01");
});

test("first tap, last tap, third tap starts again", () => {
  let state = { start: null, end: null };
  state = RP.select(state, "2027-03-01", idx);
  assert.deepEqual(state, { start: "2027-03-01", end: null });
  state = RP.select(state, "2027-03-05", idx);
  assert.deepEqual(state, { start: "2027-03-01", end: "2027-03-05" });
  assert.ok(RP.inSelection(state, "2027-03-03"));
  assert.ok(!RP.inSelection(state, "2027-03-08"));
  state = RP.select(state, "2027-03-09", idx);
  assert.deepEqual(state, { start: "2027-03-09", end: null });
});

test("same day twice is a single day; an earlier day restarts", () => {
  let state = RP.select({ start: null, end: null }, "2027-03-02", idx);
  assert.deepEqual(RP.select(state, "2027-03-02", idx), { start: "2027-03-02", end: "2027-03-02" });
  assert.deepEqual(RP.select(state, "2027-03-01", idx), { start: "2027-03-01", end: null });
});

test("days off and days outside the span cannot be first or last day", () => {
  const state = RP.select({ start: null, end: null }, "2027-03-05", idx);
  assert.equal(RP.select(state, "2027-03-06", idx), state); // Saturday off: unchanged
  assert.equal(RP.select({ start: null, end: null }, "2026-12-31", idx).start, null);
  // A span may contain days off.
  assert.deepEqual(RP.select(state, "2027-03-08", idx), { start: "2027-03-05", end: "2027-03-08" });
  // Holidays and own absences are marked but selectable.
  assert.ok(RP.selectable(idx, "2027-05-06"));
});

test("day information: holiday, day off, half-day only, own absences", () => {
  assert.equal(RP.info(idx, "2027-05-06").holiday, "Ascension");
  assert.ok(RP.info(idx, "2027-03-06").off);
  assert.ok(RP.info(idx, "2027-03-03").partial);
  assert.equal(RP.info(idx, "2027-03-10").absence, "pending");
  assert.equal(RP.info(idx, "2027-03-11").absence, "approved"); // approved wins
  assert.ok(RP.info(idx, "2028-01-01").outside);
});

test("keyboard moves, clamped to the span", () => {
  assert.equal(RP.keyTarget("2027-03-03", "ArrowRight", config.min, config.max), "2027-03-04");
  assert.equal(RP.keyTarget("2027-03-03", "ArrowUp", config.min, config.max), "2027-02-24");
  assert.equal(RP.keyTarget("2027-03-03", "Home", config.min, config.max), "2027-03-01");
  assert.equal(RP.keyTarget("2027-03-03", "End", config.min, config.max), "2027-03-07");
  assert.equal(RP.keyTarget("2027-03-31", "PageDown", config.min, config.max), "2027-04-30");
  assert.equal(RP.keyTarget("2027-01-02", "ArrowUp", config.min, config.max), "2027-01-01");
  assert.equal(RP.keyTarget("2027-12-30", "PageDown", config.min, config.max), "2027-12-31");
  assert.equal(RP.keyTarget("2027-03-03", "a", config.min, config.max), null);
});

test("label templates", () => {
  assert.equal(RP.format("du %(start)s au %(end)s", { start: "1", end: "5" }), "du 1 au 5");
});
