// Phone dashboard screens. Every piece of data goes in with textContent, never innerHTML. A few taps (a status,
// Keep or Let go, "this is wrong", answers on Needs a look) wait on the phone and go to your PC through the
// dashboard's small function; the PC takes them in at its next publish.
import * as L from "./logic.js";
import { makeScrapbook } from "./scrapbook.js";

const app = document.getElementById("app");
let index = null;
const cardCache = new Map();

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}

// Icons are inline SVG line drawings in one stroke weight (no emoji): they follow the text colour.
const ICONS = {
  home: "M4 10.5 12 4l8 6.5V20h-5v-5.5H9V20H4z",
  search: "M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13zM15.5 15.5 20 20",
  map: "M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2zM9 4v14M15 6v14",
  tray: "M4 13h4l1.5 2.5h5L16 13h4M4 13l2.5-8h11l2.5 8v6H4z",
  back: "M15 5l-7 7 7 7",
  chev: "M9 5l7 7-7 7",
  look: "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18zM9.6 9.4a2.5 2.5 0 1 1 3.4 2.4c-.6.3-1 .8-1 1.5v.6M12 17h.01",
  calendar: "M5 6h14v14H5zM5 10h14M9 4v4M15 4v4",
  film: "M4 5h16v14H4zM8 5v14M16 5v14M4 9h4M4 15h4M16 9h4M16 15h4",
  book: "M5 4h9a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h9",
};
const SVG = "http://www.w3.org/2000/svg";
function icon(name, cls = "ic") {
  const svg = document.createElementNS(SVG, "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", class: cls, "aria-hidden": "true", fill: "none", stroke: "currentColor",
    "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round" })) svg.setAttribute(k, v);
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name] || "");
  svg.append(path);
  return svg;
}

const today = () => L.todayIn();
const boxById = (id) => index.boxes.find((b) => b.id === id);
const postById = (id) => index.posts.find((p) => p.id === id);
const typeOf = (boxId) => (boxId === "inbox" ? "none" : L.boxType(index, boxId));
const label = (type) => index.types[type]?.label || "";

function thumb(post, cls = "thumb") {
  const sw = L.swatches(post.f?.colors);
  if (sw.length) return swatchStrip(sw, cls);
  const srcs = L.pictures(post.cv ? post : postById(post.id) || post);  // the fetched cover first, then the post's own picture
  const img = el("img", { class: cls, alt: "", loading: "lazy", src: srcs.shift() });
  img.addEventListener("error", () => {
    if (srcs.length) img.src = srcs.shift();
    else if (cls === "hero") img.remove();
    else if (!img.src.endsWith("placeholder.svg")) img.src = "placeholder.svg";
  });
  return img;
}

function swatchStrip(sw, cls = "thumb", withHex = false) {
  return el("div", { class: `${cls} swatches` }, sw.map((c) => {
    const s = el("span", { class: "sw", "aria-label": c, title: c });
    s.style.background = c;
    return withHex ? el("span", { class: "swcell" }, s, el("small", { text: c })) : s;
  }));
}

function row(post, distance = "") {
  const meta = [distance, post.n > 1 ? `saved ${post.n} times` : "", post.f?.city, ...(index.types[postType(post)]?.group_by || []).filter((g) => g !== "city").map((g) => post.f?.[g]), post.author && "@" + post.author]
    .filter(Boolean).join(" · ");
  return el("a", { class: "row", href: `#/card/${post.id}` }, thumb(post),
    el("div", { class: "rowtext" }, el("div", { class: "title", text: post.title }),
      post.summary ? el("div", { class: "sum", text: post.summary }) : null,
      meta ? el("div", { class: "meta", text: meta }) : null));
}

// A shopping post that shows several products (a gift guide, a carousel): one row per product, each with the
// picture cut out of its slide. A post with one product shows that product's picture.
function productImg(post, x, cls = "thumb") {
  if (!x?.img) return thumb(post, cls);
  const img = el("img", { class: cls, alt: x.n || "", loading: "lazy", src: `thumbs/${post.sc}-p${x.i}.webp` });
  img.addEventListener("error", () => { img.src = `thumbs/${post.sc}.webp`; }, { once: true });
  return img;
}

function productRows(post, distance = "") {
  const prs = post.pr || [];
  if (prs.length < 2) {
    if (!prs[0]?.img) return [row(post, distance)];
    const r = row(post, distance);
    r.replaceChild(productImg(post, prs[0]), r.firstChild);
    return [r];
  }
  return prs.map((x, i) => el("a", { class: "row", href: `#/card/${post.id}` }, productImg(post, x),
    el("div", { class: "rowtext" }, el("div", { class: "title", text: x.n }),
      el("div", { class: "meta", text: [x.b, x.p, x.st, `${i + 1} of ${prs.length} · @${post.author}`].filter(Boolean).join(" · ") }))));
}

function postType(post) {
  for (const b of post.boxes) { const t = L.boxType(index, b); if (t !== "none") return t; }
  return "none";
}

function eventRow(e) {
  const p = postById(e.post);
  return el("a", { class: "ev", href: `#/card/${e.post}` }, el("span", { class: "when", text: L.formatRange(e.start, e.end) }),
    el("span", { class: "what", text: e.title || p?.title || "" }), e.city ? el("span", { class: "meta", text: e.city }) : null);
}

function header(title, back = "#/") {
  return el("header", { class: "nav" },
    el("a", { class: "back", href: back, "aria-label": "Back" }, icon("back"), el("span", { text: "Back" })),
    el("h1", { class: "large", text: title }));
}

// Boxes with no stock photo get one of these calm colours, the same one every time.
// Each one keeps white text at 4.5:1 or better.
const TINTS = ["#4B49C8", "#1A7F93", "#7D6346", "#23803B", "#B35500", "#C4224B", "#0B6BCB", "#636366"];
function boxTile(b) {
  const g = L.tileFor(typeOf(b.id), b.name);
  const a = el("a", { class: g ? "tile photo" : "tile plain", href: `#/box/${b.id}` },
    el("span", { class: "name", text: b.name }), el("span", { class: "count", text: b.count.toLocaleString("en-GB") }));
  if (g) a.style.backgroundImage = `url("tiles/${g}.jpg")`;
  else a.style.setProperty("--tint", TINTS[Math.abs(Number(b.id) || 0) % TINTS.length]);
  return a;
}

function cell(iconName, color, text, n, href) {
  const box = el("span", { class: "ibox" }, icon(iconName));
  box.style.background = color;
  return el("a", { class: "cell", href }, box, el("span", { class: "lbl", text }),
    n != null ? el("span", { class: "n", text: n.toLocaleString("en-GB") }) : null, icon("chev", "chev"));
}

function screenHome() {
  const q = el("input", { type: "search", placeholder: "Search saves", "aria-label": "Search saves" });
  const form = el("form", { class: "search", onsubmit: (ev) => { ev.preventDefault(); location.hash = `#/search?q=${encodeURIComponent(q.value)}`; } },
    icon("search"), q);
  const watch = L.todoList(index, "watch").length, read = L.todoList(index, "read").length;
  const tops = index.boxes.filter((b) => b.parent == null);
  const inboxN = L.boxPosts(index, "inbox").length;
  const up = L.upcoming(index.events, today());
  const nDoubts = L.openFlags(index.flags || [], tapQueue()).length;
  const todo = [
    inboxN ? cell("tray", "#FF9500", "To sort", inboxN, "#/box/inbox") : null,
    nDoubts ? cell("look", "#FF3B30", "Needs a look", nDoubts, "#/doubts") : null,
    cell("calendar", "#34C759", "Coming up", up.length, "#/coming-up"),
    watch ? cell("film", "#5E5CE6", "To watch", watch, "#/list/watch") : null,
    read ? cell("book", "#30B0C7", "To read", read, "#/list/read") : null,
  ].filter(Boolean);
  const todayPicks = (index.picks?.[today()] || []).map(postById).filter(Boolean);
  const picksSec = todayPicks.length ? el("section", {}, el("h2", { text: "Three from your saves" }), el("div", { class: "list" }, todayPicks.map((p) => row(p)))) : null;
  const digest = index.digest ? el("p", { class: "banner digest", text: `Last weekly check: ${index.digest}` }) : null;
  const recent = el("section", {}, el("h2", { text: "Recently added" }), el("div", { class: "list" }, L.sortPosts(index.posts).slice(0, 5).map((p) => row(p))));
  const topTags = L.tagChips(index.posts, [], 24);
  const tagsSec = topTags.length ? el("section", {}, el("h2", { text: "Tags" }), el("div", { class: "chips tags" },
    topTags.map((c) => el("a", { class: "chip tag", href: `#/tag/${encodeURIComponent(c.value)}`, text: `#${c.value} ${c.count}` })))) : null;
  const head = el("header", { class: "home" }, el("h1", { class: "large", text: "Saves" }),
    el("p", { class: "meta", text: `${index.posts.length.toLocaleString("en-GB")} saves · updated ${L.relativeTime(index.updated_at)}` }));
  return [head, form, digest, book.homeEntry(),
    el("section", {}, el("h2", { text: "Boxes" }), el("div", { class: "tiles" }, tops.map(boxTile))),
    el("section", {}, el("h2", { text: "To do" }), el("div", { class: "group" }, todo)),
    picksSec, recent, tagsSec];
}

function parseHashQuery(qs) {
  return Object.fromEntries(new URLSearchParams(qs || ""));
}

// The phone's position, asked only when you press Near me. It stays in this page: it is never sent anywhere.
let here = null;
function askHere(done, fail) {
  if (!navigator.geolocation) { fail("This browser can't tell where you are."); return; }
  navigator.geolocation.getCurrentPosition((pos) => { here = { lat: pos.coords.latitude, lon: pos.coords.longitude }; done(here); },
    (err) => fail(err && err.code === 1 ? "Allow location for this site in Settings to use Near me." : "Couldn't find where you are right now."),
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
}

function tripRow(post, distance = "") {
  const link = L.mapsLink(post);
  return el("div", { class: "triprow" }, row(post, distance),
    link ? el("a", { class: "mapslink", href: link, target: "_blank", rel: "noopener noreferrer", text: "Open in Maps" }) : null);
}

function screenBox(idStr, qs) {
  const boxId = idStr === "inbox" ? "inbox" : Number(idStr);
  const box = boxId === "inbox" ? { id: "inbox", name: "To sort", parent: null } : boxById(boxId);
  if (!box) return [header("Not found"), el("p", { class: "muted", text: "This box isn't on the dashboard." })];
  const params = parseHashQuery(qs);
  const path = L.parsePath(params.path || "");
  const sort = params.sort === "price" ? "price" : "new";
  const type = typeOf(boxId);
  const back = box.parent != null ? `#/box/${box.parent}` : "#/";
  const out = [header(box.name, back)];
  const near = params.near === "1" && here != null;
  const href = (p, s = sort, n = near) => `#/box/${idStr}?path=${encodeURIComponent(L.pathString(p))}${s === "price" ? "&sort=price" : ""}${n ? "&near=1" : ""}`;
  const tools = el("div", { class: "tools" });
  const nearNote = el("p", { class: "meta", hidden: true });
  if (index.types[type]?.map) {
    tools.append(el("div", { class: "seg" }, el("a", { class: "on", href: href(path), text: "List" }),
      el("a", { href: `#/map/${idStr}?path=${encodeURIComponent(L.pathString(path))}`, text: "Map" })));
    const btn = el("button", { type: "button", class: near ? "chip on" : "chip", text: near ? "Near me ✓" : "Near me" });
    btn.addEventListener("click", () => {
      if (near) { location.hash = href(path, sort, false); return; }
      btn.textContent = "Finding you …";
      askHere(() => { location.hash = href(path, sort, true); if (params.near === "1") render(); },
        (msg) => { btn.textContent = "Near me"; nearNote.textContent = msg; nearNote.hidden = false; });
    });
    tools.append(btn);
  }
  if (type === "shopping" || type === "furniture") {
    tools.append(el("div", { class: "seg" }, el("a", { class: sort === "new" ? "on" : "", href: href(path, "new"), text: "Newest" }),
      el("a", { class: sort === "price" ? "on" : "", href: href(path, "price"), text: "Price" })));
  }
  if (tools.childNodes.length) out.push(tools);
  if (path.length) {
    out.push(el("nav", { class: "crumbs" }, el("a", { href: href([]), text: "All" }),
      path.map((p, i) => [" › ", el("a", { href: href(path.slice(0, i + 1)), text: p.value })])));
  }
  let posts = L.sortPosts(L.applyPath(L.boxPosts(index, boxId), path), sort);
  const city = type === "places" ? path.find((x) => x.field === "city") : null;
  if (city) posts = L.tripOrder(posts);
  if (type === "tattoo_artists") {
    const ids = new Set(L.boxPosts(index, boxId).map((p) => p.id));
    const spots = L.upcoming(index.events.filter((e) => e.kind === "guest_spot" && ids.has(e.post)), today());
    if (spots.length) out.push(el("section", { class: "strip" }, el("h2", { text: "Upcoming guest spots" }), spots.map(eventRow)));
  }
  const cs = L.chips(index, boxId, path);
  if (cs.length) {
    out.push(el("div", { class: "chips" }, cs.map((c) => c.box != null
      ? el("a", { class: "chip box", href: `#/box/${c.box}`, text: `${c.value} ${c.count}` })
      : el("a", { class: "chip", href: href([...path, { field: c.field, value: c.value }]), text: `${c.value} ${c.count}` }))));
  }
  const tc = L.tagChips(posts, path);
  if (tc.length) out.push(el("div", { class: "chips tags" }, tc.map((c) => el("a", { class: "chip tag", href: href([...path, { field: "tag", value: c.value }]), text: `#${c.value} ${c.count}` }))));
  const pfm = pickForMe(posts);
  if (pfm) out.push(pfm);
  out.push(nearNote);
  if (city) out.push(el("h2", { text: `Shortlist for ${city.value}` }), el("p", { class: "meta", text: "Places you want to go to come first." }));
  const listed = near ? L.nearSort(posts, here) : posts.map((p) => ({ post: p, km: null }));
  const products = type === "shopping";
  const layout = city || near ? "list" : L.layoutFor(type);
  if (layout !== "list" && listed.length) {
    out.push(el("div", { class: `grid ${layout}` }, listed.flatMap((x) => gridCells(x.post, layout, products))));
    return out;
  }
  const draw = (x) => (city ? tripRow : products ? productRows : row)(x.post, x.km == null ? "" : L.formatDistance(x.km));
  out.push(el("div", { class: "list" }, listed.length ? listed.flatMap(draw) : el("p", { class: "muted empty", text: "Nothing here." })));
  return out;
}

// Poster and picture grids on box pages. A shopping post with several products gets one picture per product.
function gridCell(post, pic, title, meta) {
  return el("a", { class: "gcell", href: `#/card/${post.id}` }, el("div", { class: "gpic" }, pic),
    el("div", { class: "gt", text: title || post.author && "@" + post.author || "Saved post" }), meta ? el("div", { class: "gm", text: meta }) : null);
}

function gridCells(post, layout, products) {
  const f = post.f || {};
  const prs = products ? (post.pr || []) : [];
  if (prs.length > 1) return prs.map((x) => gridCell(post, productImg(post, x, "gimg"), x.n || post.title, [x.b, x.p].filter(Boolean).join(" · ")));
  const pic = prs.length === 1 && prs[0].img ? productImg(post, prs[0], "gimg") : thumb(post, "gimg");
  const meta = layout === "poster" ? [f.kind, f.year, f.status].filter(Boolean).join(" · ")
    : [f.price ? `${f.price}${f.currency ? " " + f.currency : ""}` : "", f.city, post.author && "@" + post.author].filter(Boolean).join(" · ");
  return [gridCell(post, pic, post.title, meta)];
}

function screenTag(enc) {
  const tag = decodeURIComponent(enc || "");
  const posts = L.sortPosts(L.postsWithTag(index.posts, tag));
  const more = L.tagChips(posts, [{ field: "tag", value: tag }], 12);
  return [header("#" + tag),
    more.length ? el("div", { class: "chips tags" }, more.map((c) => el("a", { class: "chip tag", href: `#/tag/${encodeURIComponent(c.value)}`, text: `#${c.value} ${c.count}` }))) : null,
    el("div", { class: "list" }, posts.length ? posts.map((p) => row(p)) : el("p", { class: "muted", text: "No saves with this tag." }))];
}

async function loadCard(id) {
  if (!cardCache.has(id)) {
    const r = await fetch(`data/cards/${id}.json`);
    if (!r.ok) throw new Error("missing");
    cardCache.set(id, await r.json());
  }
  return cardCache.get(id);
}

function download(name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/calendar" }));
  const a = el("a", { href: url, download: name });
  document.body.append(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(url); a.remove(); }, 1000);
}

async function screenCard(idStr) {
  const id = Number(idStr);
  const post = postById(id);
  if (!post) return [header("Not found"), el("p", { class: "muted", text: "This card isn't on the dashboard." })];
  let card;
  try { card = await loadCard(id); } catch { card = null; }
  const back = post.boxes.length ? `#/box/${post.boxes[0]}` : "#/";
  const out = [header(post.title, back)];
  // Go back inside the dashboard only; a card opened from a link goes to its box instead of leaving the site.
  out[0].querySelector(".back").addEventListener("click", (e) => { if (inAppSteps > 0) { e.preventDefault(); history.back(); } });
  const sw = L.swatches(post.f?.colors);
  const prs = post.pr || [];
  out.push(sw.length ? swatchStrip(sw, "hero", true) : prs.length === 1 && prs[0].img ? productImg(post, prs[0], "hero") : thumb(post, "hero"));
  if (!card) { out.push(el("p", { class: "muted", text: "Open this card once with signal to see its details." })); return out; }
  const type = postType(post);
  const defs = index.types[type]?.fields || [];
  const known = new Set(defs.map((d) => d.key));
  const rows = [...defs.filter((d) => card.fields[d.key] != null && card.fields[d.key] !== "" && !["lat", "lon", "colors"].includes(d.key)),
    ...Object.keys(card.fields).filter((k) => !known.has(k) && !["lat", "lon", "colors"].includes(k)).map((k) => ({ key: k, label: k.replace(/_/g, " ") }))];
  const guessed = new Set(card.guessed || []);
  if (rows.length) out.push(el("table", { class: "fields" }, rows.map((d) => el("tr", {}, el("th", { text: d.label }),
    el("td", {}, String(card.fields[d.key]), guessed.has(d.key) && ["address", "city", "name", "date", "start_date", "where_to_watch"].includes(d.key) ? el("span", { class: "unconfirmed", text: " not confirmed" }) : null)))));
  if (card.check) {
    const c = card.check;
    const src = /^https?:\/\//.test(c.url || "") ? el("a", { href: c.url, target: "_blank", rel: "noopener noreferrer", text: "source" }) : null;
    const where = c.address && (c.status !== "confirmed" || !card.fields.address) ? `: ${c.address}` : "";
    out.push(el("p", { class: `check ${c.status}` }, el("strong", { text: c.label }), where, src ? " (" : "", src, src ? ")" : ""));
  }
  if (prs.length > 1) {
    out.push(el("h3", { class: "sub", text: `Products (${prs.length})` }),
      el("div", { class: "list" }, prs.map((x) => el("div", { class: "row" }, productImg(post, x),
        el("div", { class: "rowtext" }, el("div", { class: "title", text: x.n }),
          [x.b, x.p, x.st].some(Boolean) ? el("div", { class: "meta", text: [x.b, x.p, x.st].filter(Boolean).join(" · ") }) : null)))));
  }
  if (card.summary) out.push(el("p", { class: "summary", text: card.summary }));
  if (card.saved_times > 1) out.push(el("p", {}, el("span", { class: "chip", text: `saved ${card.saved_times} times` })));
  if (card.notes) out.push(el("p", { class: "notes", text: card.notes }));
  if (post.t?.length) out.push(el("div", { class: "chips" }, post.t.map((t) => el("a", { class: "chip tag", href: `#/tag/${encodeURIComponent(t)}`, text: "#" + t }))));
  for (const e of card.events || []) {
    out.push(el("div", { class: "evcard" }, el("div", {}, el("strong", { text: L.formatRange(e.start, e.end) }), " ", e.title || ""),
      [e.place, e.city].some(Boolean) ? el("div", { class: "meta", text: [e.place, e.city].filter(Boolean).join(", ") }) : null,
      el("button", { type: "button", class: "btn ghost", onclick: () => download(`${(e.title || "event").replace(/[\\/:*?"<>|]/g, "")}.ics`, L.toIcs(e, card.url)), text: "Add to calendar" })));
  }
  const own = /^https:\/\/(?!www\.instagram\.com\/)/.test(card.url || "");  // a film added by hand has no Instagram post
  const actions = el("div", { class: "actions" }, el("a", { class: "btn", href: own ? card.url : `https://www.instagram.com/p/${post.sc}/`, target: "_blank", rel: "noopener", text: own ? "Open the film's page" : "Open in Instagram" }));
  const lat = post.f?.lat, lon = post.f?.lon;
  if ((lat != null && lon != null) || card.fields.address) {
    const q = encodeURIComponent(post.title);
    const mapsUrl = lat != null && lon != null ? `https://maps.apple.com/?q=${q}&ll=${lat},${lon}` : `https://maps.apple.com/?q=${encodeURIComponent([post.title, card.fields.address, card.fields.city].filter(Boolean).join(", "))}`;
    actions.append(el("a", { class: "btn ghost", href: mapsUrl, target: "_blank", rel: "noopener", text: "Open in Maps" }));
  }
  if (/^https:\/\/www\.google\.com\/maps\//.test(card.gmaps || "")) actions.append(el("a", { class: "btn ghost", href: card.gmaps, target: "_blank", rel: "noopener", text: "Google Maps" }));
  out.push(actions);
  out.push(...cardTaps(post, card));
  const alike = (card.looks_like || []).map((x) => postById(x.id)).filter(Boolean).slice(0, 8);
  if (alike.length) {
    out.push(el("h3", { class: "sub", text: "Looks like" }),
      el("div", { class: "alike" }, alike.map((p) => el("a", { href: `#/card/${p.id}`, "aria-label": p.title, title: p.title },
        thumb(p, "mini")))));
  }
  if (card.transcript) out.push(el("details", {}, el("summary", { text: "Transcript" }), el("p", { text: card.transcript })));
  if (card.screen_text) out.push(el("details", {}, el("summary", { text: "On-screen text" }), el("p", { class: "pre", text: card.screen_text })));
  return out;
}

// --- phone taps ---------------------------------------------------------------------------------------------------
const TAPS_KEY = "phone-taps";
let tapsNote = "";  // shown when sending failed for a reason other than no signal

function tapQueue() {
  try { return L.pendingTaps(JSON.parse(localStorage.getItem(TAPS_KEY) || "[]"), index?.taps_seen || 0); } catch { return []; }
}
function storeTaps(q) { localStorage.setItem(TAPS_KEY, JSON.stringify(q.slice(-500))); }

function tap(kind, post, extra = {}) { tapMany([[kind, post, extra]]); }

function tapMany(list) {
  const q = tapQueue();
  for (const [kind, post, extra] of list) q.push(L.newTap(kind, post, extra, L.tapTime(q)));
  storeTaps(q);
  sendTaps();
  render();
}

const book = makeScrapbook({ el, icon, getIndex: () => index, getQueue: tapQueue, postById, typeOfPost: postType, loadCard, tapMany,
  go: (href) => location.replace(href) });

let sending = false;
async function sendTaps() {
  if (sending) return;
  const unsent = tapQueue().filter((t) => !t.sent);
  if (!unsent.length) return;
  sending = true;
  const before = tapsNote;
  try {
    const r = await fetch("api/taps", { method: "POST", headers: { "content-type": "application/json" }, credentials: "same-origin",
      body: JSON.stringify(unsent.slice(0, 50).map(({ sent, ...t }) => t)) });
    if (r.ok && !r.redirected) {
      const ids = new Set(((await r.json()).ids || []).filter(Boolean));
      storeTaps(tapQueue().map((t) => (ids.has(t.id) ? { ...t, sent: true } : t)));
      tapsNote = "";
      const tried = new Set(unsent.slice(0, 50).map((t) => t.id));
      if (tapQueue().some((t) => !t.sent && !tried.has(t.id))) setTimeout(sendTaps, 0);  // more, or tapped meanwhile
    } else if (r.status === 503) tapsNote = "Taps are kept on this phone: the PC side isn't set up yet.";
    else if (r.status === 403 || r.redirected) tapsNote = "Taps are kept on this phone: open the page again to log in.";
  } catch { /* no signal: sent when it's back */ } finally { sending = false; }
  if (tapsNote !== before) render();
}
window.addEventListener("online", sendTaps);

const waitingNote = () => el("span", { class: "waiting", text: " waiting for your PC" });

function tapButton(text, onTap, on = false) {
  return el("button", { type: "button", class: on ? "chip on" : "chip", "aria-pressed": on ? "true" : "false", onclick: onTap, text });
}

function cardTaps(post, card) {
  const q = tapQueue();
  const out = [];
  if (card.statuses?.length) {
    const shown = L.shownStatus(q, post.id, card.fields.status);
    out.push(el("div", { class: "taps" }, el("span", { class: "muted", text: "Status:" }),
      card.statuses.map((s) => tapButton(s, () => tap("status", post.id, { v: s }), s === shown.value)),
      shown.waiting ? waitingNote() : null));
  }
  out.push(book.cardButton(post));
  const mark = L.lastTap(q, post.id, ["keep", "letgo"]);
  out.push(el("div", { class: "taps" },
    tapButton("Still want it", () => tap("keep", post.id), mark?.k === "keep"),
    tapButton("Let go", () => tap("letgo", post.id), mark?.k === "letgo"),
    mark ? waitingNote() : null));
  const flags = L.openFlags((index.flags || []).filter((f) => f.post === post.id), q);
  for (const f of flags) out.push(flagBox(f));
  const wrong = L.lastTap(q, post.id, ["wrong"]);
  if (wrong) out.push(el("p", { class: "muted" }, "You said this card is wrong.", waitingNote()));
  else {
    const note = el("input", { type: "text", maxlength: "200", placeholder: "What's wrong? (optional)", "aria-label": "What's wrong" });
    out.push(el("details", { class: "wrong" }, el("summary", { text: "This is wrong" }),
      el("form", { onsubmit: (ev) => { ev.preventDefault(); tap("wrong", post.id, { v: note.value.trim() }); } }, note,
        el("button", { type: "submit", class: "btn ghost", text: "Send to Needs a look" }))));
  }
  if (tapsNote) out.push(el("p", { class: "banner", text: tapsNote }));
  return out;
}

function flagBox(f, withTitle = false) {
  return el("div", { class: "flag" },
    withTitle ? el("a", { href: `#/card/${f.post}`, text: f.title || "Open card" }) : null,
    el("div", {}, el("strong", { text: f.kind }), " ", f.msg),
    el("div", { class: "taps" }, tapButton("It's right", () => tap("right", f.post, { f: f.id })),
      tapButton("Ignore", () => tap("ignore", f.post, { f: f.id }))));
}

function screenDoubts() {
  const q = tapQueue();
  const flags = L.openFlags(index.flags || [], q);
  const answered = q.filter((t) => t.k === "right" || t.k === "ignore").length;
  return [header("Needs a look"),
    answered ? el("p", { class: "muted" }, `${answered} answered here,`, waitingNote()) : null,
    flags.length ? flags.map((f) => flagBox(f, true)) : el("p", { class: "muted", text: "Nothing needs a look." }),
    el("p", { class: "muted", text: "Bigger fixes (a wrong box, a wrong name) are easier on the PC." })];
}

function screenComing() {
  const groups = L.groupByWeek(L.upcoming(index.events, today()), today());
  return [header("Coming up"), groups.length ? groups.map((g) => el("section", {}, el("h2", { text: g.label }), el("div", { class: "list" }, g.items.map(eventRow))))
    : el("p", { class: "muted", text: "Nothing dated coming up." })];
}

function pickForMe(posts) {
  if (!posts.length) return null;
  const b = el("button", { type: "button", class: "chip", text: "Pick for me" });
  b.addEventListener("click", () => { location.hash = `#/card/${posts[Math.floor(Math.random() * posts.length)].id}`; });
  return el("div", { class: "tools" }, b);
}

function screenList(kind) {
  const posts = L.todoList(index, kind);
  return [header(kind === "watch" ? "To watch" : "To read", "#/"), pickForMe(posts),
    posts.length ? el("div", { class: "grid poster" }, posts.flatMap((p) => gridCells(p, "poster", false)))
      : el("p", { class: "muted empty", text: "Nothing on this list." })];
}

const SAVED_KEY = "saved-searches";
function savedSearches() {
  try { const v = JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"); return Array.isArray(v) ? v : []; } catch { return []; }
}
function storeSearches(list) {
  try { localStorage.setItem(SAVED_KEY, JSON.stringify(list.slice(0, 30))); } catch { /* private mode: not kept */ }
}

function screenSearch(qs) {
  const params = parseHashQuery(qs);
  const keys = ["type", "box", "city", "status", "year"];
  const opts = L.filterOptions(index);
  const input = el("input", { type: "search", value: params.q || "", placeholder: "Search everything", "aria-label": "Search everything" });
  const select = (name, label, pairs) => {
    const s = el("select", { name, "aria-label": label }, el("option", { value: "", text: label }),
      pairs.map(([v, t]) => el("option", { value: String(v), text: t })));
    s.value = params[name] || "";
    return s;
  };
  const boxes = index.boxes.map((b) => [b.id, L.boxPathName(index, b.id)]);
  const sel = {
    type: select("type", "Any type", opts.types),
    box: select("box", "Any box", boxes),
    city: select("city", "Any city", opts.cities.map((c) => [c, c])),
    status: select("status", "Any status", opts.statuses.map((c) => [c, c])),
    year: select("year", "Any year saved", opts.years.map((c) => [c, c])),
  };
  const results = el("div", { class: "list" });
  const count = el("p", { class: "meta" });
  const current = () => Object.fromEntries([["q", input.value.trim()], ...keys.map((k) => [k, sel[k].value])].filter(([, v]) => v));
  const savedBox = el("div", { class: "chips" });
  const drawSaved = () => {
    const list = savedSearches();
    savedBox.replaceChildren(...list.map((x) => el("a", { class: "chip", href: "#/search?" + new URLSearchParams(x.params).toString(), text: x.name })));
  };
  const run = () => {
    const f = current();
    const any = Object.keys(f).length > 0;
    let found = f.q ? L.searchPosts(index.posts, f.q) : (any ? index.posts.slice().sort((a, b) => (b.saved || 0) - (a.saved || 0)) : []);
    found = L.filterPosts(index, found, f);
    results.replaceChildren(...found.slice(0, 200).map((p) => row(p)));
    count.textContent = any ? `${found.length} found${found.length > 200 ? ", showing 200" : ""}` : "";
    if (any && !found.length) results.append(el("p", { class: "muted", text: "No matches." }));
  };
  input.addEventListener("input", run);
  for (const k of keys) sel[k].addEventListener("change", run);
  const nameIn = el("input", { type: "text", placeholder: "Name this search", "aria-label": "Name this search" });
  const save = el("button", { type: "submit", class: "chip", text: "Save" });
  const saveForm = el("form", { class: "savesearch", onsubmit: (e) => {
    e.preventDefault();
    const f = current();
    const name = nameIn.value.trim();
    if (!Object.keys(f).length || !name) return;
    storeSearches([...savedSearches().filter((x) => x.name !== name), { name, params: f }]);
    nameIn.value = "";
    drawSaved();
  } }, nameIn, save);
  drawSaved();
  run();
  setTimeout(() => input.focus(), 0);
  return [header("Search"), el("form", { class: "search", onsubmit: (e) => e.preventDefault() }, icon("search"), input),
    el("div", { class: "filters" }, ...keys.map((k) => sel[k])), el("div", { class: "tools" }, count, saveForm), savedBox, results];
}

// ---- map ------------------------------------------------------------------------------------------------
let afterRender = null;
let leafletReady = null;

function loadLeaflet() {
  if (leafletReady) return leafletReady;
  const css = (href) => document.head.append(el("link", { rel: "stylesheet", href }));
  const js = (src) => new Promise((ok, fail) => document.head.append(el("script", { src, onload: ok, onerror: fail })));
  css("leaflet/leaflet.css");
  css("leaflet/markercluster/MarkerCluster.css");
  css("leaflet/markercluster/MarkerCluster.Default.css");
  leafletReady = js("leaflet/leaflet.js").then(() => js("leaflet/markercluster/leaflet.markercluster.js"));
  leafletReady.catch(() => { leafletReady = null; });
  return leafletReady;
}

const coord = (v, max) => (typeof v === "number" && Number.isFinite(v) && Math.abs(v) <= max ? v : null);

async function screenMap(idStr, qs) {
  const boxId = Number(idStr);
  const box = boxById(boxId);
  const type = typeOf(boxId);
  if (!box || !index.types[type]?.map) return screenBox(idStr, qs);
  const params = parseHashQuery(qs);
  const path = L.parsePath(params.path || "");
  const pathQ = encodeURIComponent(L.pathString(path));
  const posts = L.applyPath(L.boxPosts(index, boxId), path)
    .filter((p) => coord(p.f?.lat, 90) != null && coord(p.f?.lon, 180) != null);
  const inBox = new Set(L.boxPosts(index, boxId).map((p) => p.id));
  const events = L.upcoming(index.events, today()).filter((e) => coord(e.lat, 90) != null && coord(e.lon, 180) != null
    && (inBox.has(e.post) || (type === "places" && e.kind === "market")));
  try {
    await loadLeaflet();
  } catch {
    return [header(box.name, `#/box/${idStr}?path=${pathQ}`), el("p", { class: "banner", text: "Map needs signal. Lists still work offline." })];
  }
  const nearBtn = el("button", { type: "button", class: "chip", text: "Near me" });
  const tools = el("div", { class: "tools" }, el("div", { class: "seg" },
    el("a", { href: `#/box/${idStr}?path=${pathQ}`, text: "List" }), el("a", { class: "on", href: location.hash, text: "Map" })), nearBtn);
  const banner = el("p", { class: "banner", hidden: true, text: "Map needs signal. Lists still work offline." });
  const holder = el("div", { class: "map", id: "map" });
  const count = el("p", { class: "meta", text: `${posts.length} on the map${events.length ? `, ${events.length} coming up` : ""}` });
  afterRender = () => {
    const Lf = window.L;
    const map = Lf.map(holder, { zoomControl: true, attributionControl: true });
    // OpenStreetMap needs to see which site asks for its tiles (the rest of the page sends no referrer).
    const tiles = Lf.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxZoom: 19, attribution: "© OpenStreetMap contributors", referrerPolicy: "strict-origin-when-cross-origin" }).addTo(map);
    tiles.on("tileerror", () => {
      banner.textContent = navigator.onLine ? "The map couldn't load right now. Lists still work."
        : "Map needs signal. Lists still work offline.";
      banner.hidden = false;
    });
    const group = Lf.markerClusterGroup({ showCoverageOnHover: false, maxClusterRadius: 40 });
    const pts = [];
    for (const p of posts) {
      const ll = [p.f.lat, p.f.lon];
      const pop = el("div", { class: "pop" }, el("strong", { text: p.title || p.author || "Saved post" }),
        p.f.city ? el("div", { class: "meta", text: p.f.city }) : null,
        el("a", { href: `#/card/${p.id}`, text: "Open card" }));
      group.addLayer(Lf.marker(ll, { icon: Lf.divIcon({ className: "pin", iconSize: [26, 26] }), title: p.title || "" }).bindPopup(pop));
      pts.push(ll);
    }
    for (const e of events) {
      const ll = [e.lat, e.lon];
      const when = L.formatRange(e.start, e.end);
      const pop = el("div", { class: "pop" }, el("strong", { text: e.title || "Event" }),
        el("div", { class: "meta", text: [when, e.place, e.city].filter(Boolean).join(" · ") }),
        el("a", { href: `#/card/${e.post}`, text: "Open card" }));
      group.addLayer(Lf.marker(ll, { icon: Lf.divIcon({ className: "pin pin-event", iconSize: [26, 26], html: "" }),
        title: `${when} ${e.title || ""}` }).bindPopup(pop));
      pts.push(ll);
    }
    map.addLayer(group);
    let me = null;
    nearBtn.addEventListener("click", () => {
      nearBtn.textContent = "Finding you …";
      askHere((pos) => {
        nearBtn.textContent = "Near me ✓";
        if (me) me.remove();
        me = Lf.circleMarker([pos.lat, pos.lon], { radius: 8, weight: 3, color: "#1a73e8", fillOpacity: 0.9 }).addTo(map);
        map.setView([pos.lat, pos.lon], 15);
      }, (msg) => { nearBtn.textContent = "Near me"; banner.textContent = msg; banner.hidden = false; });
    });
    if (pts.length) map.fitBounds(pts, { padding: [30, 30], maxZoom: 15 });
    else map.setView([64.5, 11], 4);
    requestAnimationFrame(() => map.invalidateSize());
  };
  return [el("div", { class: "mapscreen" }, header(box.name, box.parent != null ? `#/box/${box.parent}` : "#/"), tools, count, banner, holder)];
}

function tabBar(route) {
  const mapId = L.mapBox(index);
  const on = L.tabFor(route, mapId);
  const tabs = [["home", "#/", "Home", "home"], ["search", "#/search", "Search", "search"],
    mapId != null ? ["map", `#/map/${mapId}`, "Map", "map"] : null, ["tosort", "#/box/inbox", "To sort", "tray"]].filter(Boolean);
  return el("nav", { class: "tabbar", "aria-label": "Sections" }, tabs.map(([k, href, text, ic]) =>
    el("a", { class: k === on ? "tab on" : "tab", href, "aria-current": k === on ? "page" : null }, icon(ic), el("span", { text }))));
}

let renderSeq = 0;
let lastHash = null;
let inAppSteps = -1;  // hash changes since the page opened; the first render doesn't count

async function render() {
  const seq = ++renderSeq;
  inAppSteps++;
  const [route, qs] = (location.hash.replace(/^#/, "") || "/").split("?");
  const parts = route.split("/").filter(Boolean);
  let view;
  try {
    if (!parts.length) view = screenHome();
    else if (parts[0] === "box") view = screenBox(parts[1], qs);
    else if (parts[0] === "card") view = await screenCard(parts[1]);
    else if (parts[0] === "coming-up") view = screenComing();
    else if (parts[0] === "doubts") view = screenDoubts();
    else if (parts[0] === "list") view = screenList(parts[1]);
    else if (parts[0] === "search") view = screenSearch(qs);
    else if (parts[0] === "tag") view = screenTag(parts.slice(1).join("/"));
    else if (parts[0] === "scrapbook") view = await book.screen(parts[1]);
    else if (parts[0] === "map") view = await screenMap(parts[1], qs);
    else view = screenHome();
  } catch (e) {
    view = [el("p", { class: "muted", text: "Something went wrong showing this page." })];
    console.error(e);
  }
  const mount = afterRender;
  afterRender = null;
  if (seq !== renderSeq) return;  // a newer screen was asked for while this one loaded: drop it
  app.replaceChildren(...[view].flat(2).filter(Boolean), tabBar(location.hash));
  document.body.classList.toggle("on-map", parts[0] === "map");
  document.body.classList.toggle("on-book", parts[0] === "scrapbook");
  if (mount) { try { mount(); } catch (e) { console.error(e); } }
  const stay = parts[0] === "search" || (parts[0] === "scrapbook" && lastHash === location.hash);  // a scrap changed
  lastHash = location.hash;
  if (!stay) window.scrollTo(0, 0);
}

async function start() {
  try {
    const r = await fetch("data/index.json", { cache: "no-cache" });
    if (!r.ok) throw new Error(String(r.status));
    index = await r.json();
  } catch {
    app.replaceChildren(el("p", { class: "muted", text: "Can't load your saves. Connect to the internet and open the page again." }));
    return;
  }
  await Promise.race([book.load(), new Promise((r) => setTimeout(r, 2500))]);  // never holds up your saves
  window.addEventListener("hashchange", render);
  storeTaps(tapQueue());  // forget the taps the PC already took in
  render();
  sendTaps();
  offlineReady();
}

// Offline: a service worker keeps the page, your saves and thumbnails; after each new snapshot it fetches all
// thumbnails once in the background so they show without signal too.
function offlineReady() {
  if (!("serviceWorker" in navigator)) return;
  navigator.serviceWorker.register("sw.js").catch(() => {});
  const key = "saves-thumbs-" + index.updated_at;
  if (localStorage.getItem(key)) return;
  if (!("caches" in window)) return;
  // Fill the thumbnail cache straight from the page, so it doesn't matter which worker version is running.
  (async () => {
    const c = await caches.open("saves-thumbs");
    const codes = index.posts.flatMap((p) => [p.sc, p.cv, ...(p.pr || []).filter((x) => x.img).map((x) => `${p.sc}-p${x.i}`)])
      .filter((sc) => /^[A-Za-z0-9_-]{1,64}$/.test(sc || ""));
    const want = new Set(codes.map((sc) => new URL(`thumbs/${sc}.webp`, location.href).href));
    for (const req of await c.keys()) if (!want.has(req.url)) await c.delete(req);  // removed from the dashboard
    const todo = [];
    for (const u of want) if (!(await c.match(u))) todo.push(u);
    for (let i = 0; i < todo.length; i += 6) {
      await Promise.all(todo.slice(i, i + 6).map(async (u) => {
        try {
          const r = await fetch(u);
          if (r.ok && r.type === "basic" && !r.redirected) await c.put(u, r);
        } catch { /* offline: next time */ }
      }));
    }
    for (const k of Object.keys(localStorage)) if (k.startsWith("saves-thumbs-")) localStorage.removeItem(k);
    localStorage.setItem(key, "1");
  })().catch(() => {});
}

start();
