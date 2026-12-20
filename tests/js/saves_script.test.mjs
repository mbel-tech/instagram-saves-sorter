import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const S = require("../../widget/saves.js");

test("parseTap reads the view's savestap:// links", () => {
  assert.deepEqual(S.parseTap("savestap://status/7/to%20watch"), { k: "status", p: 7, v: "to watch" });
  assert.deepEqual(S.parseTap("savestap://letgo/12"), { k: "letgo", p: 12 });
  assert.deepEqual(S.parseTap("savestap://keep/3"), { k: "keep", p: 3 });
  assert.equal(S.parseTap("savestap://letgo/x"), null);
  assert.equal(S.parseTap("savestap://wrong/7"), null);
  assert.equal(S.parseTap("savestap://status/7"), null);
  assert.equal(S.parseTap("https://example.com"), null);
});

test("tileCaption: to-do count when there is one, else the count", () => {
  assert.equal(S.tileCaption({ id: "media", count: 4, todo: 3 }), "3 to do");
  assert.equal(S.tileCaption({ id: "places", count: 212, todo: 0 }), "212");
});

test("fillView puts the data in and cannot end the page's script early", () => {
  const html = S.fillView("<script>window.SAVES = /*__SAVES_DATA__*/null;</script>", { label: "</script><b>x", posts: [] });
  assert.ok(!html.includes("/*__SAVES_DATA__*/"));
  assert.equal(html.match(/<\/script>/g).length, 1);
  assert.ok(html.includes("\\u003c/script>"));
  assert.ok(S.fillView("X /*__SAVES_DATA__*/null", { a: "$&" }).includes('"$&"'));
});

test("applyLocal hides binned posts and shows new statuses made after the data was built", () => {
  const data = { updated_at: 100, posts: [{ id: 1, status: "to watch" }, { id: 2 }, { id: 3 }] };
  const out = S.applyLocal(data, [{ k: "letgo", p: 2, t: 150 }, { k: "status", p: 1, t: 160, v: "watched" },
    { k: "letgo", p: 3, t: 50 }]);
  assert.deepEqual(out.posts.map((p) => p.id), [1, 3]);
  assert.equal(out.posts[0].status, "watched");
});

test("markSent keeps taps made while sending and drops old sent ones", () => {
  const now = 2_000_000_000;
  const queue = [
    { id: "a", k: "keep", p: 1, t: now - 10, sent: false },
    { id: "b", k: "keep", p: 2, t: now - 5, sent: false },   // tapped while "a" was being sent
    { id: "old", k: "keep", p: 3, t: now - 40 * 24 * 3600, sent: true },
  ];
  const out = S.markSent(queue, ["a"], now);
  assert.deepEqual(out.map((t) => [t.id, t.sent]), [["a", true], ["b", false]]);
});

test("parseTap reads the To sort deck's links", () => {
  assert.deepEqual(S.parseTap("savestap://file/7/12"), { k: "file", p: 7, v: "12" });
  assert.equal(S.parseTap("savestap://file/7"), null);
  assert.equal(S.parseTap("savestap://file/7/x"), null);
  assert.deepEqual(S.parseTap("savestap://sortignore/7"), { k: "sortignore", p: 7 });
  assert.deepEqual(S.parseTap("savestap://sortskip/7"), { k: "sortskip", p: 7 });
  assert.deepEqual(S.parseTap("savestap://undo/7"), { k: "undo", p: 7 });
});

test("undoTap drops the newest unsent tap for that post only", () => {
  const q = [{ id: "a", p: 7, k: "file", sent: false }, { id: "b", p: 8, k: "sortskip", sent: false },
    { id: "c", p: 7, k: "sortignore", sent: false }, { id: "d", p: 9, k: "file", sent: true }];
  assert.deepEqual(S.undoTap(q, 7).map((t) => t.id), ["a", "b", "d"]);
  assert.deepEqual(S.undoTap(q, 9).map((t) => t.id), ["a", "b", "c", "d"]);
});

test("applyLocal takes answered To sort posts out of the deck", () => {
  const data = { updated_at: 100, posts: [{ id: 1 }, { id: 2 }, { id: 3 }, { id: 4 }] };
  const taps = [{ k: "file", p: 1, t: 150, v: "5" }, { k: "sortignore", p: 2, t: 150 }, { k: "sortskip", p: 3, t: 150 },
    { k: "file", p: 4, t: 50, v: "5" }];
  assert.deepEqual(S.applyLocal(data, taps).posts.map((p) => p.id), [4]);
});
