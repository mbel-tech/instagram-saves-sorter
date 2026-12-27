import { test } from "node:test";
import assert from "node:assert/strict";
import * as L from "../../sorter/dashboard/logic.js";

const index = {
  types: {}, boxes: [{ id: 1, name: "Places", type: "places", parent: null }, { id: 2, name: "Shopping", type: "shopping", parent: null },
    { id: 3, name: "Lamps", type: "none", parent: 2 }, { id: 4, name: "Art inspiration", type: "none", parent: null }],
  posts: [{ id: 7, boxes: [1], f: { status: "want to go" } }, { id: 8, boxes: [3], f: {} }, { id: 9, boxes: [4], f: {} }, { id: 10, boxes: [1], f: {} }],
};
const LATE = Date.UTC(2026, 11, 20, 22, 58) / 1000;  // 23:58 in Oslo
const tap = (k, p, v, t = LATE) => ({ k, p, v, t });
const none = { scraps: [], out: [], never: [] };
const flat = (days) => days.flatMap((d) => d.scraps.map((s) => [d.day, s.p, s.word]));

test("a waiting done status shows at once, on its own Oslo day", () => {
  assert.deepEqual(flat(L.scrapDays(none, [tap("status", 7, "been")], index)), [["2026-12-20", 7, "been"]]);
  assert.deepEqual(flat(L.scrapDays(none, [tap("status", 7, "want to go")], index)), []);
});

test("undone before the PC collected it: gone, unless you added something", () => {
  const q = [tap("status", 7, "been"), tap("status", 7, "want to go", LATE + 5)];
  assert.deepEqual(flat(L.scrapDays(none, q, index)), []);
  assert.equal(flat(L.scrapDays(none, [q[0], tap("scrap", 7, "ln:yum", LATE + 1), q[1]], index)).length, 1);
});

test("taped in by hand gets the word of its box", () => {
  const q = [tap("scrap", 7, "in"), tap("scrap", 8, "in", LATE + 1), tap("scrap", 9, "in", LATE + 2)];
  assert.deepEqual(flat(L.scrapDays(none, q, index)).map((x) => x[2]), ["saved", "wishlist", "art"]);
});

test("published scraps and waiting taps merge; days newest first", () => {
  const data = { scraps: [{ p: 7, day: "2026-12-06", at: LATE - 14 * 86400, how: "auto", word: "been", st: "", ln: "old", cuts: { c1: "1250:0,0,500,500" }, big: [1080, 1350] }], out: [], never: [] };
  const q = [tap("status", 7, "loved"), tap("scrap", 7, "st:heart", LATE + 1), tap("scrap", 7, "cr:1250:00ff80ff8000", LATE + 2), tap("scrap", 8, "in", LATE + 3)];
  const days = L.scrapDays(data, q, index);
  assert.deepEqual(days.map((d) => d.day), ["2026-12-20", "2026-12-06"]);
  const s = days[1].scraps[0];
  assert.deepEqual([s.word, s.st, s.ln, s.cuts, s.big], ["loved", "heart", "old", { cr: "1250:00ff80ff8000" }, [1080, 1350]]);
});

test("out sticks, in brings it back, a day set by hand has no time", () => {
  const q = [tap("status", 7, "been"), tap("scrap", 7, "out", LATE + 1), tap("status", 7, "loved", LATE + 2)];
  assert.deepEqual(flat(L.scrapDays(none, q, index)), []);
  assert.equal(flat(L.scrapDays(none, [...q, tap("scrap", 7, "in", LATE + 3)], index)).length, 1);
  assert.deepEqual(flat(L.scrapDays({ ...none, out: [7] }, [q[0]], index)), []);
  const [d] = L.scrapDays(none, [q[0], tap("scrap", 7, "day:2026-12-19", LATE + 1)], index);
  assert.equal(d.day, "2026-12-19");
  assert.equal(L.clockIn(d.scraps[0].at), "");
  assert.equal(L.clockIn(LATE), "23:58");
});

test("closed saves, saves not on the phone and saves let go never show", () => {
  const q = [tap("status", 7, "been"), tap("scrap", 7, "in", LATE + 1)];
  assert.deepEqual(flat(L.scrapDays({ ...none, never: [7] }, q, index)), []);
  assert.deepEqual(flat(L.scrapDays(none, [tap("scrap", 99, "in")], index)), []);
  assert.deepEqual(flat(L.scrapDays(none, [...q, tap("letgo", 7, undefined, LATE + 2)], index)), []);
  assert.deepEqual(flat(L.scrapDays(null, q, index)), []);  // the scrapbook file didn't load: no guessing
});

test("scrap taps wait in the queue and never share a second", () => {
  assert.equal(L.pendingTaps([tap("scrap", 7, "in")], 0).length, 1);
  assert.equal(L.tapTime([], 5000), 5000);
  assert.equal(L.tapTime([{ t: 9 }], 5000), 10000);
});

test("a page looks the same every time", () => {
  assert.deepEqual(L.scrapLook(7), L.scrapLook(7));
  const looks = Array.from({ length: 60 }, (_, i) => L.scrapLook(i + 1));
  assert.equal(new Set(looks.map((x) => x.tape)).size, 5);
  assert.ok(looks.every((x) => Math.abs(x.tilt) <= 2 && x.tilt !== 0));
});

test("a long recipe is shortened and says so", () => {
  const r = L.recipeLines({ ingredients: Array.from({ length: 30 }, (_, i) => `${i} g thing`).join("\n"), steps: "1. Boil\n2) Peel\n" });
  assert.equal(r.ingredients.length, 6);
  assert.deepEqual(r.steps, ["Boil", "Peel"]);
  assert.equal(r.more, true);
  assert.deepEqual(L.recipeLines({}), { ingredients: [], steps: [], more: false });
  assert.deepEqual(L.recipeLines({ ingredients: "2 eggs\n1.5 dl milk" }).ingredients, ["2 eggs", "1.5 dl milk"]);
});

test("outlines: 400 points become 24, pack and unpack within 1/255, and fit in a tap", () => {
  const ring = Array.from({ length: 400 }, (_, i) => [0.5 + 0.45 * Math.cos(i / 63.66), 0.5 + 0.45 * Math.sin(i / 63.66)]);
  const few = L.simplify(ring);
  assert.equal(few.length, 24);
  assert.ok(L.outlineArea(few) > 0.95 * L.outlineArea(ring));
  const back = L.unpackOutline(L.packOutline(few));
  back.forEach(([x, y], i) => assert.ok(Math.abs(x - few[i][0]) <= 1 / 255 && Math.abs(y - few[i][1]) <= 1 / 255));
  assert.ok(`cr:10000:${L.packOutline(few)}`.length <= 200);
  assert.deepEqual(L.readCuts({ cr: `1250:${L.packOutline(few)}` }).outline.points.length, 24);
});

test("stamps stay inside the photo", () => {
  assert.equal(L.packStamp({ x: 0.9, y: -0.1, w: 0.2, h: 0.001 }, 1250), "1250:800,0,200,20");
  assert.deepEqual(L.readCuts({ c2: "1250:100,200,300,400", c1: "junk" }).stamps, [{ slot: "c2", ratio: 1250, x: 0.1, y: 0.2, w: 0.3, h: 0.4 }]);
  assert.match(L.stampPath(120, 140), /^M0 0H.*Z$/);
});

test("a cut fits the same photo only", () => {
  assert.equal(L.cutFits(1250, 1080, 1350), true);
  assert.equal(L.cutFits(1250, 1080, Math.round(1350 * 1.019)), true);
  assert.equal(L.cutFits(1250, 1080, Math.round(1350 * 1.05)), false);
});

test("taped in again starts fresh, like on the PC", () => {
  const q = [tap("scrap", 7, "ln:old"), tap("scrap", 7, "out", LATE + 1), tap("scrap", 7, "in", LATE + 2)];
  const [d] = L.scrapDays(none, q, index);
  assert.deepEqual([d.scraps[0].ln, d.scraps[0].cuts], ["", {}]);
});
