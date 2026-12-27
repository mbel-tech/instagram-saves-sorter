// The dashboard's one small function: it keeps the phone's taps until the PC collects them.
// Everything else is the static dashboard, served as before. The whole site, this included, is behind
// Cloudflare Access, so only you reach it. A tap is stored in the key's metadata (one list call reads them all)
// and expires after 30 days if the PC never collects it.
const KINDS = new Set(["status", "keep", "letgo", "wrong", "right", "ignore", "file", "sortignore", "sortskip",
  "scrap"]);
const MAX_TAPS = 50;          // per request
const KEEP_SECONDS = 30 * 24 * 3600;

const answer = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json", "cache-control": "no-store" },
});

function clean(t) {
  if (!t || typeof t !== "object" || !KINDS.has(t.k)) return null;
  const p = Number(t.p), at = Number(t.t);
  if (!Number.isInteger(p) || p <= 0 || !Number.isInteger(at) || at <= 0) return null;
  const out = { k: t.k, p, t: at };
  if (t.v != null) out.v = String(t.v).slice(0, 200);
  if (t.f != null) {
    const f = Number(t.f);
    if (!Number.isInteger(f) || f <= 0) return null;
    out.f = f;
  }
  return out;
}

async function takeTaps(request, env) {
  if (!env.TAPS) return answer(503, { error: "Phone taps are not set up yet." });
  // Access puts this on every request it lets through; without it, refuse (belt and braces).
  if (!request.headers.get("Cf-Access-Jwt-Assertion")) return answer(403, { error: "Not logged in." });
  const origin = request.headers.get("Origin");
  if (origin && origin !== new URL(request.url).origin) return answer(403, { error: "Wrong site." });
  if (!(request.headers.get("content-type") || "").startsWith("application/json")) {
    return answer(415, { error: "JSON only." });
  }
  const text = await request.text();
  if (text.length > 64 * 1024) return answer(413, { error: "Too many taps at once." });
  let list;
  try { list = JSON.parse(text); } catch { return answer(400, { error: "Not JSON." }); }
  if (!Array.isArray(list)) list = [list];
  const kept = [];
  for (const raw of list.slice(0, MAX_TAPS)) {
    const t = clean(raw);
    if (!t) continue;
    const key = `tap:${t.t}:${crypto.randomUUID().slice(0, 8)}`;
    await env.TAPS.put(key, "", { metadata: t, expirationTtl: KEEP_SECONDS });
    kept.push(raw.id ?? null);
  }
  return answer(200, { kept: kept.length, ids: kept });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/taps") {
      if (request.method !== "POST") return answer(405, { error: "POST only." });
      return takeTaps(request, env);
    }
    return env.ASSETS.fetch(request);
  },
};
