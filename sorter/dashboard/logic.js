// Pure logic for the phone dashboard. No DOM here, so it can be tested with `node --test`.

const MULTI = new Set(["styles"]);
const DAY = 86400000;

export function todayIn(tz = "Europe/Oslo", now = new Date()) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

const asDate = (iso) => new Date(iso + "T00:00:00Z");
const isoOf = (d) => d.toISOString().slice(0, 10);

export function upcoming(events, today) {
  return events
    .filter((e) => e.start && (e.end || e.start) >= today)
    .sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1 : (a.title || "").localeCompare(b.title || "")));
}

function mondayOf(iso) {
  const d = asDate(iso);
  const dow = (d.getUTCDay() + 6) % 7;
  return isoOf(new Date(d.getTime() - dow * DAY));
}

export function groupByWeek(events, today = todayIn()) {
  const thisWeek = mondayOf(today);
  const nextWeek = isoOf(new Date(asDate(thisWeek).getTime() + 7 * DAY));
  const groups = [];
  for (const e of events) {
    // an event that started before this week but is still on belongs to this week
    const wk = mondayOf(e.start) < thisWeek ? thisWeek : mondayOf(e.start);
    const label = wk === thisWeek ? "This week" : wk === nextWeek ? "Next week" : "Week of " + dayMonth(wk);
    let g = groups[groups.length - 1];
    if (!g || g.label !== label) groups.push((g = { label, items: [] }));
    g.items.push(e);
  }
  return groups;
}

function dayMonth(iso, locale = "en-GB") {
  return new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", timeZone: "UTC" }).format(asDate(iso));
}

export function formatRange(start, end, locale = "en-GB") {
  if (!end || end === start) {
    return new Intl.DateTimeFormat(locale, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" })
      .format(asDate(start)).replace(",", "");
  }
  const a = asDate(start), b = asDate(end);
  if (a.getUTCMonth() === b.getUTCMonth() && a.getUTCFullYear() === b.getUTCFullYear()) {
    return `${a.getUTCDate()}–${dayMonth(end, locale)}`;
  }
  return `${dayMonth(start, locale)} – ${dayMonth(end, locale)}`;
}

function icsText(s) {
  return String(s ?? "").replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\r\n|\r|\n/g, "\\n");
}

export function toIcs(event, url) {
  const d = (iso) => iso.replace(/-/g, "");
  const endExclusive = isoOf(new Date(asDate(event.end || event.start).getTime() + DAY));
  const where = [event.place, event.city, event.country].filter(Boolean).join(", ");
  const lines = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//saves//dashboard//EN", "BEGIN:VEVENT",
    `UID:${event.post}-${event.start}@saves`,
    `DTSTAMP:${new Date().toISOString().replace(/[-:]/g, "").slice(0, 15)}Z`,
    `DTSTART;VALUE=DATE:${d(event.start)}`, `DTEND;VALUE=DATE:${d(endExclusive)}`,
    `SUMMARY:${icsText(event.title)}`,
  ];
  if (where) lines.push(`LOCATION:${icsText(where)}`);
  if (url) lines.push(`URL:${url}`, `DESCRIPTION:${icsText(url)}`);
  lines.push("END:VEVENT", "END:VCALENDAR");
  return lines.join("\r\n") + "\r\n";
}

export function fold(s) {
  return String(s ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

export function searchPosts(posts, q) {
  const terms = fold(q).split(/\s+/).filter(Boolean);
  if (!terms.length) return [];
  return posts.filter((p) => {
    const s = fold(p.s);
    return terms.every((t) => s.includes(t));
  });
}

function boxMap(index) {
  return new Map(index.boxes.map((b) => [b.id, b]));
}

export function descendants(index, boxId) {
  const out = new Set([boxId]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const b of index.boxes) if (b.parent != null && out.has(b.parent) && !out.has(b.id)) { out.add(b.id); grew = true; }
  }
  return out;
}

export function boxType(index, boxId) {
  const m = boxMap(index);
  const seen = new Set();
  let b = m.get(boxId);
  while (b && !seen.has(b.id)) {
    seen.add(b.id);
    if (b.type && b.type !== "none") return b.type;
    b = b.parent != null ? m.get(b.parent) : null;
  }
  return "none";
}

export function boxPosts(index, boxId) {
  if (boxId === "inbox") return index.posts.filter((p) => !p.boxes.length);
  const ids = descendants(index, boxId);
  return index.posts.filter((p) => p.boxes.some((b) => ids.has(b)));
}

function values(post, field) {
  if (field === "tag") return Array.isArray(post.t) ? post.t : [];
  const v = post.f?.[field];
  if (v == null || v === "") return [];
  const parts = MULTI.has(field) ? String(v).split(",") : [String(v)];
  return parts.map((x) => x.trim()).filter(Boolean);
}

export function applyPath(posts, path) {
  return posts.filter((p) => path.every(({ field, value }) => values(p, field).some((v) => fold(v) === fold(value))));
}

function countValues(posts, field) {
  const m = new Map();
  for (const p of posts) {
    for (const v of new Set(values(p, field).map((x) => x))) {
      const k = fold(v);
      const e = m.get(k) || { field, value: v, count: 0 };
      if (/^\p{Lu}/u.test(v) && !/^\p{Lu}/u.test(e.value)) e.value = v;
      e.count += 1;
      m.set(k, e);
    }
  }
  return [...m.values()].sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
}

export function chips(index, boxId, path = []) {
  const type = boxType(index, boxId);
  const def = index.types[type] || { group_by: [], fields: [] };
  const posts = applyPath(boxPosts(index, boxId), path);
  const used = new Set(path.map((p) => p.field));
  const out = [];
  const hasStatus = (def.fields || []).some((f) => f.key === "status");
  if (hasStatus && !used.has("status")) out.push(...countValues(posts, "status"));
  if (!path.length && boxId !== "inbox") {
    for (const b of index.boxes.filter((b) => b.parent === boxId)) out.push({ box: b.id, value: b.name, count: b.count });
  }
  const next = (def.group_by || []).find((f) => f !== "status" && !used.has(f) && countValues(posts, f).length);
  if (next) out.push(...countValues(posts, next));
  return out;
}

// The most used tags among posts (leaving out ones already picked), as chips {field: "tag", value, count}.
export function tagChips(posts, path = [], n = 12) {
  const picked = new Set(path.filter((p) => p.field === "tag").map((p) => fold(p.value)));
  // a tag on every post here filters nothing, so it is left out (unless there is only one post)
  return countValues(posts, "tag")
    .filter((c) => !picked.has(fold(c.value)) && (posts.length === 1 || c.count < posts.length))
    .slice(0, n);
}

export function postsWithTag(posts, tag) {
  return posts.filter((p) => values(p, "tag").some((v) => fold(v) === fold(tag)));
}

export function sortPosts(posts, mode = "new") {
  const copy = [...posts];
  if (mode === "price") {
    const price = (p) => { const n = parseFloat(String(p.f?.price ?? "").replace(",", ".")); return Number.isFinite(n) ? n : Infinity; };
    return copy.sort((a, b) => price(a) - price(b) || (b.saved || 0) - (a.saved || 0));
  }
  return copy.sort((a, b) => (b.saved || 0) - (a.saved || 0));
}

const TODO = {
  watch: { types: ["films_tv"], statuses: ["to watch"] },
  read: { types: ["books", "resources"], statuses: ["to read", "reading", "to try"] },
};

export function todoList(index, kind) {
  const rule = TODO[kind];
  if (!rule) return [];
  const boxes = new Set(index.boxes.filter((b) => rule.types.includes(boxType(index, b.id)) && index.types[boxType(index, b.id)]).map((b) => b.id));
  return sortPosts(index.posts.filter((p) => p.boxes.some((b) => boxes.has(b)) && rule.statuses.includes(fold(p.f?.status))));
}

export function swatches(colors) {
  return String(colors ?? "").split(",").map((c) => c.trim()).filter((c) => /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(c));
}

export function relativeTime(ts, now = Date.now()) {
  const sec = Math.max(0, Math.round(now / 1000 - ts));
  if (sec < 90) return "just now";
  const min = Math.round(sec / 60);
  if (min < 60) return `${min} minutes ago`;
  const h = Math.round(min / 60);
  if (h < 36) return `${h} hour${h === 1 ? "" : "s"} ago`;
  const d = Math.round(h / 24);
  return `${d} days ago`;
}

export function parsePath(str) {
  if (!str) return [];
  return str.split(",").map((part) => {
    const i = part.indexOf(":");
    return i < 0 ? null : { field: decodeURIComponent(part.slice(0, i)), value: decodeURIComponent(part.slice(i + 1)) };
  }).filter(Boolean);
}

export function pathString(path) {
  return path.map(({ field, value }) => `${encodeURIComponent(field)}:${encodeURIComponent(value)}`).join(",");
}

// ---- near me, trips, filters ------------------------------------------------------------------------------

export function distanceKm(a, b) {
  const r = (d) => (d * Math.PI) / 180;
  const dLat = r(b.lat - a.lat), dLon = r(b.lon - a.lon);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(r(a.lat)) * Math.cos(r(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function formatDistance(km) {
  if (!Number.isFinite(km)) return "";
  if (km < 1) return `${Math.max(10, Math.round((km * 1000) / 10) * 10)} m`;
  if (km < 10) return `${km.toFixed(1)} km`;
  return `${Math.round(km)} km`;
}

const okCoord = (v, max) => typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= max;

// Posts with a pin, nearest first, each with its distance; posts without a pin come last, in their order.
export function nearSort(posts, here) {
  const pinned = [], rest = [];
  for (const p of posts) {
    if (okCoord(p.f?.lat, 90) && okCoord(p.f?.lon, 180)) pinned.push({ post: p, km: distanceKm(here, { lat: p.f.lat, lon: p.f.lon }) });
    else rest.push({ post: p, km: null });
  }
  pinned.sort((a, b) => a.km - b.km);
  return [...pinned, ...rest];
}

// A city's shortlist: places you want to go to first, then no status, been, loved; not for me and closed last.
const TRIP_RANK = { "want to go": 0, "": 1, loved: 2, been: 3, "not for me": 4, closed: 5 };
export function tripOrder(posts) {
  const rank = (p) => TRIP_RANK[fold(p.f?.status || "").trim()] ?? 1;
  return posts.map((p, i) => [p, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([p]) => p);
}

export function mapsLink(post) {
  const f = post.f || {};
  const q = [post.title, f.city].filter(Boolean).join(", ");
  if (okCoord(f.lat, 90) && okCoord(f.lon, 180)) {
    return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(`${f.lat},${f.lon}`)}`;
  }
  return q ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(q)}` : "";
}

export function yearOf(saved) {
  const n = Number(saved);
  if (!n) return "";
  return String(new Date((n > 1e11 ? n : n * 1000)).getUTCFullYear());
}

function postTypes(index, post) {
  const out = new Set();
  for (const b of post.boxes) { const t = boxType(index, b); if (t !== "none") out.add(t); }
  return out;
}

// filters: {type, box, city, status, year}; any left empty means "any".
export function filterPosts(index, posts, filters = {}) {
  const box = filters.box ? descendants(index, Number(filters.box)) : null;
  return posts.filter((p) => (!filters.type || postTypes(index, p).has(filters.type))
    && (!box || p.boxes.some((b) => box.has(b)))
    && (!filters.city || fold(p.f?.city || "").trim() === fold(filters.city).trim())
    && (!filters.status || fold(p.f?.status || "").trim() === fold(filters.status).trim())
    && (!filters.year || yearOf(p.saved) === String(filters.year)));
}

export function filterOptions(index) {
  const cities = new Map(), statuses = new Set(), years = new Set();
  for (const p of index.posts) {
    if (p.f?.city) cities.set(fold(p.f.city).trim(), String(p.f.city).trim());
    if (p.f?.status) statuses.add(String(p.f.status).trim());
    const y = yearOf(p.saved);
    if (y) years.add(y);
  }
  return {
    types: Object.entries(index.types).filter(([k]) => k !== "none").map(([k, t]) => [k, t.label]),
    cities: [...cities.values()].sort((a, b) => a.localeCompare(b)),
    statuses: [...statuses].sort(),
    years: [...years].sort().reverse(),
  };
}

export function boxPathName(index, boxId) {
  const m = boxMap(index);
  const names = [];
  const seen = new Set();
  let b = m.get(boxId);
  while (b && !seen.has(b.id)) { seen.add(b.id); names.unshift(b.name); b = b.parent != null ? m.get(b.parent) : null; }
  return names.join(" › ");
}

// --- phone taps: a queue kept on the phone until the PC has taken the taps in ------------------------------------

export const TAP_KINDS = ["status", "keep", "letgo", "wrong", "right", "ignore", "scrap"];

export function newTap(kind, post, extra = {}, now = Date.now()) {
  const t = { id: `${now.toString(36)}${Math.random().toString(36).slice(2, 6)}`, k: kind, p: post, t: Math.floor(now / 1000), sent: false };
  if (extra.v != null) t.v = String(extra.v).slice(0, 200);
  if (extra.f != null) t.f = extra.f;
  return t;
}

// Taps the PC has not taken in yet (it took in everything up to `seen`, in seconds).
export function pendingTaps(queue, seen = 0) {
  return (queue || []).filter((t) => t && TAP_KINDS.includes(t.k) && t.t > (seen || 0));
}

export function lastTap(queue, post, kinds) {
  let out = null;
  for (const t of queue || []) if (t.p === post && kinds.includes(t.k) && (!out || t.t >= out.t)) out = t;
  return out;
}

// The status to show: a waiting tap beats the published value.
export function shownStatus(queue, post, published) {
  const t = lastTap(queue, post, ["status"]);
  return t ? { value: t.v, waiting: true } : { value: published || "", waiting: false };
}

// Open doubts, minus the ones answered on this phone and not yet taken in.
export function openFlags(flags, queue) {
  const answered = new Set((queue || []).filter((t) => t.k === "right" || t.k === "ignore").map((t) => t.f));
  return (flags || []).filter((f) => !answered.has(f.id));
}

// ---- iPhone-style screens -----------------------------------------------------------------------------------------
// The stock photo a top box shows on Home (tiles/<name>.jpg, made by tools/make_tiles.py). Some boxes share a type
// (AI, Repos and Study resources are all "resources"), so a few go by the box's name first. Any other box gets a
// calm colour instead.
const TILE_OF_NAME = { "ai": "ai", "repos": "repos", "study resources": "study", "art inspiration": "art" };
const TILE_OF_TYPE = {
  films_tv: "films", books: "books", games: "videogames", podcasts: "podcasts", places: "places", recipes: "food",
  workouts: "workouts", shopping: "shopping", tattoo_artists: "tattoo", furniture: "furniture", diy: "diy",
};
export function tileFor(type, name = "") {
  const key = fold(name).trim().replace(/\s+/g, " ");
  if (Object.hasOwn(TILE_OF_NAME, key)) return TILE_OF_NAME[key];
  return Object.hasOwn(TILE_OF_TYPE, type) ? TILE_OF_TYPE[type] : null;
}

// Where a save's picture is, best first: the fetched cover, poster or landmark photo, then the post's own picture.
export const pictures = (post) => [post.cv, post.sc].filter(Boolean).map((n) => `thumbs/${n}.webp`);

// How a box page lays out its saves: posters (2:3) for things you watch, read, play or listen to; a picture
// grid for things you look at; rows for everything else.
const POSTER_TYPES = new Set(["films_tv", "books", "games", "podcasts"]);
const PHOTO_TYPES = new Set(["recipes", "shopping", "furniture", "tattoo_artists", "workouts"]);
export function layoutFor(type) {
  return POSTER_TYPES.has(type) ? "poster" : PHOTO_TYPES.has(type) ? "photo" : "list";
}

// The Map tab opens the first top box that has a map (Places, usually); none means no Map tab.
export function mapBox(index) {
  const b = index.boxes.find((x) => x.parent == null && index.types[boxType(index, x.id)]?.map);
  return b ? b.id : null;
}

// Which tab a route belongs to, so the tab bar can light it up.
export function tabFor(route, mapId) {
  const parts = String(route || "").replace(/^#?\/?/, "").split("?")[0].split("/").filter(Boolean);
  if (!parts.length) return "home";
  if (parts[0] === "search" || parts[0] === "tag") return "search";
  if (parts[0] === "box" && parts[1] === "inbox") return "tosort";
  if (parts[0] === "map" && mapId != null && Number(parts[1]) === mapId) return "map";
  return "";
}

// ---- the scrapbook ------------------------------------------------------------------------------------------------
// The published scraps with the taps still waiting on this phone applied on top. The rules are the ones the PC uses
// (sorter/scrapbook.py), so a page looks the same before and after your PC has taken the taps in.

export const DONE = new Set(["been", "loved", "watched", "read", "played", "listened", "cooked", "made it", "done", "bought"]);
export const STICKERS = ["heart", "star", "smile", "sad", "fire", "sparkle", "crown", "flower"];
export const MAX_LINE = 120;
export const MAX_POINTS = 24;

// The word under the name of a save taped in by hand.
export function scrapWord(index, post, status) {
  if (DONE.has(status)) return status;
  if (post.boxes.some((b) => ["shopping", "furniture"].includes(boxType(index, b)))) return "wishlist";
  const names = boxMap(index);
  if (post.boxes.some((b) => fold(names.get(b)?.name).trim() === "art inspiration")) return "art";
  return "saved";
}

function scrapTap(s, value, fresh) {
  const i = value.indexOf(":");
  const kind = i < 0 ? value : value.slice(0, i), text = i < 0 ? "" : value.slice(i + 1);
  if (value === "out") return s && { ...s, out: true };
  if (value === "in") return s && !s.out ? s : fresh();
  if (s?.out) return s;
  const n = { ...(s || fresh()) };
  if (kind === "day") { n.day = text; n.at = 0; }
  else if (kind === "st") n.st = text;
  else if (kind === "ln") n.ln = text;
  else if (kind === "cw") n.cuts = {};
  else if (kind === "cr") n.cuts = text ? { cr: text } : {};
  else if (["c1", "c2", "c3"].includes(kind)) {
    const { cr, [kind]: old, ...rest } = n.cuts;
    n.cuts = text ? { ...rest, [kind]: text } : old ? rest : n.cuts;
  } else return s;
  return n;
}

// Map of post id -> scrap ({p, day, at, how, word, st, ln, cuts, big, out}); out means you took it out.
export function scrapState(data, queue, index) {
  const all = new Map((data?.scraps || []).map((s) => [s.p, { ...s, out: false }]));
  for (const p of data?.out || []) all.set(p, { p, out: true, st: "", ln: "", cuts: {} });
  if (!data) return all;
  const never = new Set(data.never || []);
  const posts = new Map(index.posts.map((p) => [p.id, p]));
  const status = new Map();
  for (const t of [...(queue || [])].sort((a, b) => a.t - b.t)) {
    const post = posts.get(t.p);
    if (!post || never.has(t.p)) continue;
    const word = (st) => scrapWord(index, post, st);
    const now = () => status.get(t.p) ?? post.f?.status ?? "";
    const fresh = (how, w) => ({ p: t.p, day: todayIn("Europe/Oslo", new Date(t.t * 1000)), at: t.t, how, word: w, st: "", ln: "", cuts: {}, out: false });
    const s = all.get(t.p);
    if (t.k === "status") {
      status.set(t.p, t.v);
      if (DONE.has(t.v)) {
        if (!s) all.set(t.p, fresh("auto", t.v));
        else if (!s.out) all.set(t.p, { ...s, word: t.v });
      } else if (s && !s.out) {
        if (s.how === "hand") all.set(t.p, { ...s, word: word(t.v) });
        else if (!s.st && !s.ln && !Object.keys(s.cuts).length) all.delete(t.p);
      }
    } else if (t.k === "scrap") {
      const n = scrapTap(s, String(t.v || ""), () => fresh("hand", word(now())));
      if (n) all.set(t.p, n);
    }
  }
  return all;
}

// [{day, scraps}], newest day first. In a day: by time, then the ones whose day you set by hand.
export function scrapDays(data, queue, index) {
  const shown = new Set(index.posts.map((p) => p.id));
  const letGo = new Map();
  for (const t of queue || []) if (t.k === "keep" || t.k === "letgo") letGo.set(t.p, t.k === "letgo");
  const days = new Map();
  for (const s of scrapState(data, queue, index).values()) {
    if (s.out || !shown.has(s.p) || letGo.get(s.p)) continue;
    if (!days.has(s.day)) days.set(s.day, []);
    days.get(s.day).push(s);
  }
  return [...days.entries()].sort((a, b) => (a[0] < b[0] ? 1 : -1))
    .map(([day, scraps]) => ({ day, scraps: scraps.sort((a, b) => (a.at || Infinity) - (b.at || Infinity) || a.p - b.p) }));
}

// Tape, tilt and side come from the save's number, so a page looks the same at every opening.
const TAPES = ["stripe", "dots", "check", "sun", "leaf"];
export function scrapLook(id) {
  let h = 2166136261;
  for (const c of `scrap${id}`) h = Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0;
  h = Math.imul(h ^ (h >>> 15), 2246822507) >>> 0;
  return { tape: TAPES[h % TAPES.length], tilt: (((h >>> 4) % 9) - 4) / 2 || 1, side: (h >>> 9) % 2 ? "right" : "left",
    corners: (h >>> 11) % 3 === 0, shift: (h >>> 13) % 24, seed: h };
}

export function dayTitle(iso, locale = "en-GB") {
  const f = (o) => new Intl.DateTimeFormat(locale, { ...o, timeZone: "UTC" }).format(asDate(iso));
  return { day: `${f({ weekday: "short" })} ${f({ day: "numeric" })} ${f({ month: "short" })}`, short: dayMonth(iso, locale), year: iso.slice(0, 4) };
}

export function clockIn(at, tz = "Europe/Oslo") {
  return at ? new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit" }).format(new Date(at * 1000)) : "";
}

// Taps are kept to the second and the PC applies them in that order, so two taps never share one.
export function tapTime(queue, now = Date.now()) {
  const last = Math.max(0, ...(queue || []).map((t) => t.t || 0));
  return Math.max(now, (last + 1) * 1000);
}

// What fits on a recipe sheet: the first lines, and whether there is more.
export function recipeLines(fields, maxIng = 6, maxSteps = 5) {
  const lines = (v) => String(v ?? "").split(/\r?\n/).map((x) => x.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, "").trim()).filter(Boolean);
  const ing = lines(fields?.ingredients), steps = lines(fields?.steps);
  return { ingredients: ing.slice(0, maxIng), steps: steps.slice(0, maxSteps), more: ing.length > maxIng || steps.length > maxSteps };
}

// ---- cutting: every number is a share of the photo's width and height, so a cut fits any size of the same photo ----

// The outline of a stamp: small half-circles bitten out of all four edges.
export function stampPath(w, h, pitch = 11, r = 3.4) {
  const nx = Math.max(2, Math.round(w / pitch)), ny = Math.max(2, Math.round(h / pitch)), px = w / nx, py = h / ny;
  const n = (v) => Number(v.toFixed(2));
  let d = "M0 0";
  for (let i = 0; i < nx; i++) d += `H${n(i * px + px / 2 - r)}a${r} ${r} 0 0 0 ${2 * r} 0`;
  d += `H${n(w)}`;
  for (let i = 0; i < ny; i++) d += `V${n(i * py + py / 2 - r)}a${r} ${r} 0 0 0 0 ${2 * r}`;
  d += `V${n(h)}`;
  for (let i = 0; i < nx; i++) d += `H${n(w - i * px - px / 2 + r)}a${r} ${r} 0 0 0 ${-2 * r} 0`;
  d += "H0";
  for (let i = 0; i < ny; i++) d += `V${n(h - i * py - py / 2 + r)}a${r} ${r} 0 0 0 0 ${-2 * r}`;
  return d + "Z";
}

// Fewer points, same shape: drop the point that changes the outline least until `max` are left.
export function simplify(points, max = MAX_POINTS) {
  const pts = points.filter((p, i) => !i || p[0] !== points[i - 1][0] || p[1] !== points[i - 1][1]);
  const area = (a, b, c) => Math.abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]));
  while (pts.length > max) {
    let best = 0, least = Infinity;
    for (let i = 0; i < pts.length; i++) {
      const v = area(pts[(i + pts.length - 1) % pts.length], pts[i], pts[(i + 1) % pts.length]);
      if (v < least) { least = v; best = i; }
    }
    pts.splice(best, 1);
  }
  return pts;
}

export function outlineArea(points) {
  let a = 0;
  for (let i = 0; i < points.length; i++) {
    const [x, y] = points[i], [x2, y2] = points[(i + 1) % points.length];
    a += x * y2 - x2 * y;
  }
  return Math.abs(a / 2);
}

const byte = (v) => Math.round(Math.min(1, Math.max(0, v)) * 255).toString(16).padStart(2, "0");
export const packOutline = (points) => points.map(([x, y]) => byte(x) + byte(y)).join("");
export function unpackOutline(hex) {
  const out = [];
  for (let i = 0; i + 4 <= hex.length; i += 4) out.push([parseInt(hex.slice(i, i + 2), 16) / 255, parseInt(hex.slice(i + 2, i + 4), 16) / 255]);
  return out;
}

export const ratioOf = (w, h) => Math.round((1000 * h) / w);

export function packStamp({ x, y, w, h }, ratio) {
  const k = (v) => Math.round(v * 1000);
  const W = Math.min(1000, Math.max(20, k(w))), H = Math.min(1000, Math.max(20, k(h)));
  return `${ratio}:${Math.min(1000 - W, Math.max(0, k(x)))},${Math.min(1000 - H, Math.max(0, k(y)))},${W},${H}`;
}

// {stamps: [{slot, ratio, x, y, w, h}], outline: {ratio, points}} out of a scrap's cuts; bad ones are left out.
export function readCuts(cuts) {
  const stamps = [];
  for (const slot of ["c1", "c2", "c3"]) {
    const m = /^(\d+):(\d+),(\d+),(\d+),(\d+)$/.exec(cuts?.[slot] || "");
    if (m) stamps.push({ slot, ratio: +m[1], x: m[2] / 1000, y: m[3] / 1000, w: m[4] / 1000, h: m[5] / 1000 });
  }
  const m = /^(\d+):((?:[0-9a-f]{4}){3,24})$/.exec(cuts?.cr || "");
  return { stamps, outline: m ? { ratio: +m[1], points: unpackOutline(m[2]) } : null };
}

// Is this the same photo the cut was made on? Its shape says so: within 2%.
export function cutFits(ratio, width, height) {
  return width > 0 && ratio > 0 && Math.abs((1000 * height) / width / ratio - 1) <= 0.02;
}
