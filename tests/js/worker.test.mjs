import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../../sorter/dashboard/_worker.js";

function kv() {
  const m = new Map();
  return { m, put: async (k, v, o) => { m.set(k, o); } };
}
const req = (body, headers = {}) => new Request("https://my-saves.pages.dev/api/taps", {
  method: "POST", body: JSON.stringify(body),
  headers: { "content-type": "application/json", "Cf-Access-Jwt-Assertion": "jwt", Origin: "https://my-saves.pages.dev", ...headers },
});

test("worker keeps clean taps in metadata with an expiry", async () => {
  const TAPS = kv();
  const r = await worker.fetch(req([{ id: "a1", k: "status", p: 7, t: 1000, v: "been", extra: "x" }, { k: "scrap", p: 7, t: 1001, v: "st:heart" }, { k: "rm -rf", p: 1, t: 1 }]), { TAPS });
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { kept: 2, ids: ["a1", null] });
  const [[key, opts]] = [...TAPS.m.entries()];
  assert.match(key, /^tap:1000:/);
  assert.deepEqual(opts.metadata, { k: "status", p: 7, t: 1000, v: "been" });
  assert.deepEqual([...TAPS.m.values()][1].metadata, { k: "scrap", p: 7, t: 1001, v: "st:heart" });
  assert.equal(opts.expirationTtl, 30 * 24 * 3600);
});

test("worker refuses without Access, from another site, or when not set up", async () => {
  const TAPS = kv();
  assert.equal((await worker.fetch(req([], { "Cf-Access-Jwt-Assertion": "" }), { TAPS })).status, 403);
  assert.equal((await worker.fetch(req([], { Origin: "https://evil.example" }), { TAPS })).status, 403);
  assert.equal((await worker.fetch(req([]), {})).status, 503);
  assert.equal((await worker.fetch(new Request("https://my-saves.pages.dev/api/taps"), { TAPS })).status, 405);
});

test("everything else is the static site", async () => {
  const ASSETS = { fetch: async () => new Response("page") };
  const r = await worker.fetch(new Request("https://my-saves.pages.dev/data/index.json"), { ASSETS });
  assert.equal(await r.text(), "page");
});

test("tap without Origin header (sent by Scriptable with the service token) is kept", async () => {
  const TAPS = kv();
  const r = await worker.fetch(new Request("https://my-saves.pages.dev/api/taps", {
    method: "POST", body: JSON.stringify([{ id: "s1", k: "letgo", p: 9, t: 2000 }]),
    headers: { "content-type": "application/json", "Cf-Access-Jwt-Assertion": "jwt" },
  }), { TAPS });
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { kept: 1, ids: ["s1"] });
});

test("worker keeps the To sort deck's answers", async () => {
  const TAPS = kv();
  const r = await worker.fetch(req([{ id: "a", k: "file", p: 7, t: 1000, v: "12" }, { id: "b", k: "sortignore", p: 8, t: 1001 },
    { id: "c", k: "sortskip", p: 9, t: 1002 }, { id: "d", k: "undo", p: 9, t: 1003 }]), { TAPS });
  assert.deepEqual(await r.json(), { kept: 3, ids: ["a", "b", "c"] });
  assert.deepEqual([...TAPS.m.values()].map((o) => o.metadata.k), ["file", "sortignore", "sortskip"]);
});
