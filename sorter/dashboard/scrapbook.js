// The scrapbook: a paper notebook with one page per day. What is on a page comes from data/scrapbook.json plus the
// taps still waiting on this phone (logic.js, scrapState). Like the rest of the dashboard, every piece of data goes
// in with textContent or attributes, never innerHTML.
import * as L from "./logic.js";

const SVG = "http://www.w3.org/2000/svg";
function sv(tag, attrs = {}, ...kids) {
  const n = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) n.setAttribute(k, v);
  n.append(...kids.flat().filter(Boolean));
  return n;
}

// ---- stickers, drawn here: [fill, shape elements] in a box from -20 to 20 ------------------------------------------
const face = (mouth) => [["circle", { r: 15 }], ["circle", { cx: -5, cy: -4, r: 1.8, class: "dot" }], ["circle", { cx: 5, cy: -4, r: 1.8, class: "dot" }], ["path", { d: mouth, class: "line" }]];
const petal = (i) => ["circle", { cx: (8.2 * Math.sin((i * 2 * Math.PI) / 5)).toFixed(2), cy: (-8.2 * Math.cos((i * 2 * Math.PI) / 5)).toFixed(2), r: 6 }];
const DRAWN = {
  heart: ["#e5533d", [["path", { d: "M0 14C-16 2-15-10-7-11-3-11 0-8 0-5 0-8 3-11 7-11 15-10 16 2 0 14z", transform: "rotate(-8) scale(1.12)" }]], "Heart"],
  star: ["#f6d65b", [["path", { d: "M0-14L4-4 15-4 6 3 9 14 0 7-9 14-6 3-15-4-4-4z", transform: "rotate(10) scale(1.08)" }]], "Star"],
  smile: ["#f2a65a", face("M-6 4q6 7 12 0"), "Smile"],
  sad: ["#9fc3e8", face("M-6 7q6-6 12 0"), "Sad face"],
  fire: ["#e5533d", [["path", { d: "M0-16c3 7 11 9 11 19a11 11 0 0 1-22 0c0-4 2-6 4-8 0 3 1 4 3 5 1-6 1-10 4-16z" }]], "Fire"],
  sparkle: ["#b79be0", [["path", { d: "M0-16C2-5 5-2 16 0 5 2 2 5 0 16-2 5-5 2-16 0-5-2-2-5 0-16z" }]], "Sparkle"],
  crown: ["#f6c445", [["path", { d: "M-13 11L-15-8-6 0 0-13 6 0 15-8 13 11z" }]], "Crown"],
  flower: ["#f2a0b5", [...[0, 1, 2, 3, 4].map(petal), ["circle", { r: 4.6, class: "mid" }]], "Flower"],
};
function sticker(name, cls = "") {
  const d = DRAWN[name];
  if (!d) return null;
  const shapes = (c) => sv("g", { class: c, fill: d[0] }, d[1].map(([t, a]) => sv(t, a)));
  return sv("svg", { viewBox: "-21 -21 42 42", class: `sticker ${cls}`, "aria-hidden": "true" }, shapes("rim"), shapes("top"));
}

// ---- icons for the cutting choices ---------------------------------------------------------------------------------
const pictureIcon = () => sv("svg", { viewBox: "0 0 26 26", class: "cic", "aria-hidden": "true" }, sv("rect", { x: 3, y: 4, width: 20, height: 18, rx: 1.5 }), sv("path", { d: "M4 18l6-6 5 5 3-3 4 4" }));
const stampIcon = () => sv("svg", { viewBox: "-1 -1 26 28", class: "cic", "aria-hidden": "true" }, sv("path", { d: L.stampPath(24, 26, 6, 1.8) }), sv("rect", { x: 7, y: 8, width: 10, height: 10 }));
const scissorsIcon = () => sv("svg", { viewBox: "0 0 24 24", class: "cic", "aria-hidden": "true" }, sv("circle", { cx: 6, cy: 6, r: 3 }), sv("circle", { cx: 6, cy: 18, r: 3 }), sv("path", { d: "M8.5 7.8L20 17M8.5 16.2L20 7" }));

export function makeScrapbook({ el, icon, getIndex, getQueue, postById, typeOfPost, loadCard, tapMany, go }) {
  let data = null;   // data/scrapbook.json, or null when it never loaded
  let turned = "";   // which way the page last turned, for the animation

  async function load() {
    try {
      const r = await fetch("data/scrapbook.json", { cache: "no-cache" });
      if (!r.ok || r.redirected) throw new Error(String(r.status));
      data = await r.json();
    } catch { data = null; }
    tidyPhotos();
  }

  // Sharp photos have their own copy on the phone, so a new publish doesn't download them again.
  async function tidyPhotos() {
    if (!data || !("caches" in window)) return;
    try {
      const c = await caches.open("saves-big");
      const want = new Set(data.scraps.filter((s) => s.big).map((s) => new URL(photoUrl(postById(s.p), true), location.href).href));
      for (const req of await c.keys()) if (!want.has(req.url)) await c.delete(req);
    } catch { /* private mode */ }
  }

  const days = () => L.scrapDays(data, getQueue(), getIndex());
  const stateOf = (pid) => L.scrapState(data, getQueue(), getIndex()).get(pid);
  const send = (pid, values) => tapMany(values.map((v) => ["scrap", pid, { v }]));
  const photoUrl = (post, big) => `${big ? "big" : "thumbs"}/${post?.sc}.webp`;
  const hrefOf = (day) => `#/scrapbook/${day}`;

  // ---- one scrap ----------------------------------------------------------------------------------------------
  function tape(look, cls, n = 0) {
    const cut = (i, k) => ((look.seed >>> ((i * 3 + k * 5 + n * 7) % 24)) % 3) * 1.5;
    const ends = [];
    for (let i = 0; i <= 7; i++) ends.push(`${cut(i, 0)}% ${((i * 100) / 7).toFixed(0)}%`);
    for (let i = 7; i >= 0; i--) ends.push(`${100 - cut(i, 1)}% ${((i * 100) / 7).toFixed(0)}%`);
    const strip = el("span", { class: `washi ${look.tape}` });
    strip.style.clipPath = `polygon(${ends.join(",")})`;
    return el("span", { class: `tape ${cls}`, "aria-hidden": "true" }, strip);
  }
  const tapes = (look) => (look.corners ? [tape(look, "tl", 0), tape(look, "tr", 1)] : [tape(look, "mid", 0)]);

  const label = (post) => el("span", { class: "label", text: post.title || "Saved post" });

  // The whole photo: the sharp one when there is one, else the small one, else a paper label with the name.
  // A book, game or podcast shows its fetched cover: that is what you remember it by.
  function photo(post, s) {
    const cover = post.cv && ["books", "games", "podcasts"].includes(typeOfPost(post)) ? `thumbs/${post.cv}.webp` : "";
    const srcs = [cover, s.big && photoUrl(post, true), photoUrl(post, false)].filter(Boolean);
    const img = el("img", { alt: "", src: srcs.shift() });
    if (s.big && !cover) img.style.aspectRatio = `${s.big[0]} / ${s.big[1]}`;
    const box = el("span", { class: "print" }, img);
    img.addEventListener("load", () => { box.classList.toggle("wide", img.naturalWidth > img.naturalHeight); });
    img.addEventListener("error", () => {
      img.style.aspectRatio = "";
      if (srcs.length) img.src = srcs.shift();
      else box.replaceWith(label(post));
    });
    return box;
  }

  const sharpFor = (s, ratio) => !!s.big && L.cutFits(ratio, s.big[0], s.big[1]);

  // An SVG <image> of the whole photo, `w` wide: the sharp one when it is the same picture the cut was made on.
  function cutImage(post, s, ratio, attrs) {
    const sharp = sharpFor(s, ratio);
    const im = sv("image", { href: photoUrl(post, sharp), preserveAspectRatio: "none", ...attrs });
    if (sharp) im.addEventListener("error", () => im.setAttribute("href", photoUrl(post, false)), { once: true });
    return im;
  }

  function stampSvg(post, s, c, box) {
    const real = (c.h * c.ratio) / 1000 / c.w;  // the cut's own height for a width of 1
    const pad = 8, w = real > 1 ? box / Math.sqrt(real) : box, h = (w - 2 * pad) * real + 2 * pad;
    const iw = (w - 2 * pad) / c.w, ih = (iw * c.ratio) / 1000;
    return sv("svg", { viewBox: `0 0 ${w.toFixed(1)} ${h.toFixed(1)}`, width: w.toFixed(1), height: h.toFixed(1), class: "stamp" },
      sv("path", { d: L.stampPath(w, h), fill: "#fffef9" }),
      sv("svg", { x: pad, y: pad, width: w - 2 * pad, height: h - 2 * pad }, cutImage(post, s, c.ratio, { x: -c.x * iw, y: -c.y * ih, width: iw, height: ih })));
  }

  function roughSvg(post, s, o, box) {
    const xs = o.points.map((p) => p[0]), ys = o.points.map((p) => p[1]);
    const x0 = Math.min(...xs), y0 = Math.min(...ys), k = o.ratio / 1000;
    const w = Math.max(...xs) - x0, h = (Math.max(...ys) - y0) * k;
    const z = Math.min(box / w, (box * 1.25) / h), pts = o.points.map(([x, y]) => `${((x - x0) * z).toFixed(1)},${((y - y0) * k * z).toFixed(1)}`).join(" ");
    const id = `cut-${s.p}-${Math.random().toString(36).slice(2, 7)}`;
    return sv("svg", { viewBox: `-2 -2 ${(w * z + 4).toFixed(1)} ${(h * z + 4).toFixed(1)}`, width: (w * z + 4).toFixed(1), height: (h * z + 4).toFixed(1), class: "rough" },
      sv("clipPath", { id }, sv("polygon", { points: pts })),
      sv("g", { "clip-path": `url(#${id})` }, cutImage(post, s, o.ratio, { x: -x0 * z, y: -y0 * k * z, width: z, height: z * k })),
      sv("polygon", { points: pts, fill: "none", stroke: "#fff", "stroke-width": 2.4, "stroke-linejoin": "round" }));
  }

  // Photo, stamps or rough cut, with its tape and sticker. `box` is about how wide it may be, in pixels.
  function picture(post, s, look, box = 200, plain = false) {
    const { stamps, outline } = L.readCuts(s.cuts);
    let pic, held;
    if (stamps.length) {
      const each = stamps.length === 1 ? box * 0.78 : box * 0.56;
      pic = el("span", { class: `stamps n${stamps.length}` }, stamps.map((c) => stampSvg(post, s, c, each)));
      held = [tape(look, "mid")];
    } else if (outline) {
      pic = el("span", { class: "roughcut" }, roughSvg(post, s, outline, box));
      held = [tape(look, "mid")];
    } else { pic = photo(post, s); held = plain ? [tape(look, "mid")] : tapes(look); }
    return el("span", { class: "held" }, pic, held, sticker(s.st, "on"));
  }

  const whenText = (s) => [s.word, L.clockIn(s.at)].filter(Boolean).join(", ");

  function caption(post, s) {
    return el("span", { class: "cap" }, el("span", { class: "nm", text: post.title || "Saved post" }), el("span", { class: "wh", text: whenText(s) }));
  }

  function scrap(s, recipe) {
    const post = postById(s.p), look = L.scrapLook(s.p);
    const type = typeOfPost(post), cut = Object.keys(s.cuts || {}).length > 0;
    const pen = s.ln ? el("span", { class: look.seed % 4 === 0 ? "pen red" : "pen", text: s.ln }) : null;
    let body, kind = look.side;
    const lines = recipe && L.recipeLines(recipe);
    if (lines && (lines.ingredients.length || lines.steps.length)) {
      kind = "recipe";
      const sheet = el("span", { class: "squared" }, picture(post, s, { ...look, tape: look.tape === "sun" ? "dots" : "sun", corners: false }, 104, true),
        el("span", { class: "rt", text: post.title }),
        lines.ingredients.map((x) => el("span", { class: "ln", text: x })), lines.steps.length ? el("span", { class: "gap" }) : null,
        lines.steps.map((x, i) => el("span", { class: "ln", text: `${i + 1}. ${x}` })),
        lines.more ? el("span", { class: "ln more", text: "… the rest is in the save" }) : null);
      body = [el("span", { class: "held" }, sheet, tape(look, "tl", 0), tape(look, "tr", 1)), el("span", { class: "under" }, pen, caption(post, s))];
    } else if (type === "films_tv" && !cut) {
      body = [el("span", { class: "held" }, el("span", { class: "ticket" }, el("span", { class: "in" }, el("span", { class: "nm", text: post.title }), el("span", { class: "wh", text: whenText(s) }))),
        tape(look, "tr small"), sticker(s.st, "on")), pen];
    } else body = [picture(post, s, look), el("span", { class: "side" }, pen, caption(post, s))];
    const b = el("button", { type: "button", class: `scrap ${kind}`, "aria-label": `${post.title}, ${whenText(s)}${s.ln ? `. ${s.ln}` : ""}. Change it`, onclick: () => openSheet(s.p) }, body);
    b.style.setProperty("--tilt", `${look.tilt}deg`);
    b.style.setProperty("--shift", `${look.shift}px`);
    return b;
  }

  // ---- the pages ----------------------------------------------------------------------------------------------
  function book(...kids) {
    return el("div", { class: "book" }, el("a", { class: "cover", href: "#/" }, icon("back"), el("span", { text: "Saves" })),
      el("div", { class: `page ${turned}` }, kids));
  }

  function empty() {
    const t = L.dayTitle(L.todayIn());
    const look = { ...L.scrapLook(3), tape: "stripe", corners: false };
    const img = el("img", { src: "tiles/food.jpg", alt: "" });
    return book(el("h1", { class: "date" }, t.day, " ", el("small", { text: t.year })),
      el("p", { class: "pen first", text: "Nothing in here yet." }),
      el("p", { class: "tell", text: "Tap been, cooked or watched on a save and it lands on that day's page by itself. For a wish or some art, open the save and tap Tape it in." }),
      el("div", { class: "scrap left example" }, el("span", { class: "held" }, el("span", { class: "print wide" }, img), tape(look, "mid"), sticker("heart", "on")),
        el("span", { class: "side" }, el("span", { class: "pen", text: "best broth, went back twice" }), el("span", { class: "cap" }, el("span", { class: "nm", text: "Example" }), el("span", { class: "wh", text: "been, 13:20" })))));
  }

  async function screen(day) {
    if (!data) await load();  // no signal when the dashboard opened: try again now
    if (!data) return [book(el("h1", { class: "date", text: "Scrapbook" }), el("p", { class: "tell", text: "Your scrapbook couldn't load. Open it again when you have signal." }))];
    const all = days();
    if (!all.length) return [empty()];
    // A day with nothing on it (its last scrap was taken out): the nearest older page, else the newest.
    let i = day ? all.findIndex((d) => d.day <= day) : 0;
    if (i < 0) i = all.length - 1;
    const { day: iso, scraps } = all[i], older = all[i + 1], newer = all[i - 1];
    const recipes = await Promise.all(scraps.map((s) => (typeOfPost(postById(s.p)) === "recipes" ? loadCard(s.p).then((c) => c.fields).catch(() => null) : null)));
    const t = L.dayTitle(iso);
    const turn = (d, way) => { turned = way; go(hrefOf(d.day)); };
    const link = (d, way) => (d ? el("a", { href: hrefOf(d.day), class: way, "aria-label": `${way === "older" ? "Older" : "Newer"} page, ${L.dayTitle(d.day).short}`,
      onclick: (e) => { e.preventDefault(); turn(d, way); } }, way === "older" ? "‹ " : "", L.dayTitle(d.day).short, way === "newer" ? " ›" : "") : el("span"));
    const page = book(el("h1", { class: "date" }, t.day, " ", el("small", { text: t.year })),
      el("div", { class: "scraps" }, scraps.map((s, k) => scrap(s, recipes[k]))),
      el("nav", { class: "leaf-nav", "aria-label": "Pages" }, link(older, "older"), link(newer, "newer")));
    turned = "";
    swipe(page, (way) => { const d = way === "older" ? older : newer; if (d) turn(d, way); });
    return [page];
  }

  // Finger to the right: the older page, like turning back. The left edge stays free for the iPhone's own Back.
  function swipe(node, done) {
    let from = null;
    node.addEventListener("touchstart", (e) => {
      const t = e.touches[0];
      from = e.touches.length === 1 && t.clientX > 28 ? { x: t.clientX, y: t.clientY } : null;
    }, { passive: true });
    node.addEventListener("touchend", (e) => {
      if (!from) return;
      const t = e.changedTouches[0], dx = t.clientX - from.x, dy = t.clientY - from.y;
      from = null;
      if (Math.abs(dx) > 60 && Math.abs(dx) > 2 * Math.abs(dy)) done(dx > 0 ? "older" : "newer");
    }, { passive: true });
  }

  // ---- the sheet: sticker, line, day, cut, open, take out -------------------------------------------------------
  function dialog(cls, name, ...kids) {
    const d = el("dialog", { class: cls, "aria-label": name }, kids);
    d.addEventListener("close", () => d.remove());
    d.addEventListener("click", (e) => { if (e.target === d && cls === "sheet") d.close(); });
    document.body.append(d);
    d.showModal();
    return d;
  }
  window.addEventListener("hashchange", () => { for (const d of document.querySelectorAll("dialog.sheet, dialog.cutter")) d.close(); });

  function openSheet(pid) {
    const s = stateOf(pid), post = postById(pid);
    if (!s || s.out || !post) return;
    let st = s.st;
    const picks = L.STICKERS.map((n) => el("button", { type: "button", class: "pick", "aria-label": DRAWN[n][2], "aria-pressed": String(n === st),
      onclick: () => { st = st === n ? "" : n; picks.forEach((b, i) => b.setAttribute("aria-pressed", String(L.STICKERS[i] === st))); } }, sticker(n)));
    const line = el("input", { type: "text", class: "penline", maxlength: String(L.MAX_LINE), placeholder: "Write a line", "aria-label": "Your line", autocomplete: "off", enterkeyhint: "done" });
    line.value = s.ln;
    const day = el("input", { type: "date", max: L.todayIn(), "aria-label": "Day" });
    day.value = s.day;
    const save = () => {
      const v = [], ln = line.value.replace(/\s+/g, " ").trim();
      if (st !== s.st) v.push(`st:${st}`);
      if (ln !== s.ln) v.push(`ln:${ln}`);
      const moved = day.value && day.value !== s.day && day.value <= L.todayIn();
      if (moved) v.push(`day:${day.value}`);
      if (v.length) send(pid, v);
      return moved ? day.value : "";
    };
    const out = el("button", { type: "button", class: "btn ghost", text: "Take it out" });
    out.addEventListener("click", () => {
      if (!out.dataset.sure) { out.dataset.sure = "1"; out.textContent = "Tap again to take out"; return; }
      d.close();
      send(pid, ["out"]);
    });
    const d = dialog("sheet", post.title || "Scrap", el("form", { method: "dialog", onsubmit: (e) => { e.preventDefault(); const to = save(); d.close(); if (to && location.hash.startsWith("#/scrapbook")) go(hrefOf(to)); } },
      el("h2", { text: post.title || "Saved post" }), el("p", { class: "meta", text: "Pick a sticker, write a line, or skip both." }),
      el("div", { class: "picks" }, picks), line,
      el("label", { class: "dayrow" }, el("span", { text: "Day" }), day),
      el("div", { class: "two" }, el("button", { type: "button", class: "btn ghost", onclick: () => { save(); d.close(); openCutter(pid); } }, scissorsIcon(), " Cut the photo"),
        el("a", { class: "btn ghost", href: `#/card/${pid}`, onclick: () => { save(); d.close(); }, text: "Open the save" })),
      el("div", { class: "two" }, el("button", { type: "submit", class: "btn green", text: "Done" }), out)));
    d.focus();
  }

  // ---- the cutter ---------------------------------------------------------------------------------------------
  function openCutter(pid) {
    const s = stateOf(pid), post = postById(pid);
    if (!s || !post) return;
    const had = L.readCuts(s.cuts);
    let mode = had.outline ? "rough" : had.stamps.length ? "stamp" : "whole";
    let ratio = 0, W = 0, H = 0;           // the photo's shape and its size
    let view = null, turnedCutter = false; // stamp: {z, x, y} of the photo in the stage
    let moved = false, stamps = had.stamps.slice(), points = [], drawing = false;

    const img = el("img", { alt: "", draggable: "false" });
    const over = sv("svg", { class: "over", "aria-hidden": "true" });
    const stage = el("div", { class: "stage", tabindex: "0", role: "application", "aria-label": "The photo. Move it with one finger, zoom with two, or use the arrow keys and the zoom buttons." }, img, over);
    const title = el("h2"), hint = el("p");
    const tools = el("div", { class: "ctools" }), cuts = el("div", { class: "cutlist" });
    const main = el("button", { type: "button", class: "btn green", disabled: true });
    const choose = (m, text, ic) => el("button", { type: "button", "data-m": m, onclick: () => { mode = m; draw(); } }, ic, el("span", { text }));
    const seg = el("div", { class: "cseg" }, choose("whole", "Whole photo", pictureIcon()), choose("stamp", "Stamp", stampIcon()), choose("rough", "Rough cut", scissorsIcon()));
    const d = dialog("cutter", "Cut the photo", el("div", { class: "chead" }, el("button", { type: "button", class: "cancel", text: "Cancel", onclick: () => d.close() }), title, hint), stage,
      el("div", { class: "cbar" }, cuts, tools, seg, main));

    const size = () => ({ sw: stage.clientWidth, sh: stage.clientHeight });
    const hole = () => {
      const { sw, sh } = size(), k = Math.min(1, (sh - 40) / 196);
      const [w, h] = (turnedCutter ? [196, 164] : [164, 196]).map((v) => v * k);
      return { x: (sw - w) / 2, y: (sh - h) / 2, w, h };
    };
    const minZoom = (o) => Math.max(o.w / W, o.h / H);
    function settle() {  // the photo always covers the cutter
      const o = hole(), lo = minZoom(o);
      view.z = Math.min(lo * 10, Math.max(lo, view.z));
      view.x = Math.min(o.x, Math.max(o.x + o.w - W * view.z, view.x));
      view.y = Math.min(o.y, Math.max(o.y + o.h - H * view.z, view.y));
    }
    function zoom(k, cx = size().sw / 2, cy = size().sh / 2) {
      const o = hole(), z = Math.min(minZoom(o) * 10, Math.max(minZoom(o), view.z * k)), f = z / view.z;
      view = { z, x: cx - (cx - view.x) * f, y: cy - (cy - view.y) * f };
      moved = true;
      settle();
      draw();
    }
    const fitted = () => {  // whole photo and rough cut: all of the photo, with a little room around it
      const { sw, sh } = size(), z = Math.min((sw - 40) / W, (sh - 24) / H);
      return { z, x: (sw - W * z) / 2, y: (sh - H * z) / 2 };
    };
    const theStamp = () => {
      const o = hole();
      return L.packStamp({ x: (o.x - view.x) / (W * view.z), y: (o.y - view.y) / (H * view.z), w: o.w / (W * view.z), h: o.h / (H * view.z) }, ratio);
    };
    const cutHere = () => { stamps.push(L.readCuts({ c1: theStamp() }).stamps[0]); moved = false; };
    const willCut = () => stamps.length < 3 && (moved || !stamps.length);
    const outlineOk = () => points.length >= 3 && L.outlineArea(points) > 0.01;

    function draw() {
      if (!W) return;
      const { sw, sh } = size();
      if (!view) { const z = Math.max(minZoom(hole()), sw / W); view = { z, x: (sw - W * z) / 2, y: (sh - H * z) / 2 }; settle(); }
      const v = mode === "stamp" ? view : fitted();
      img.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.z})`;
      over.setAttribute("viewBox", `0 0 ${sw} ${sh}`);
      over.replaceChildren();
      for (const b of seg.children) b.setAttribute("aria-pressed", String(b.dataset.m === mode));
      const small = s.big ? "" : s.soft ? " There is no sharper photo of this one." : " It looks soft now. The sharp photo comes later, by itself.";
      tools.replaceChildren();
      cuts.replaceChildren();
      if (mode === "whole") {
        title.textContent = "Whole photo";
        hint.textContent = "Nothing is cut.";
        main.textContent = "Tape it in";
        main.disabled = false;
      } else if (mode === "stamp") {
        const o = hole();
        title.textContent = "Cut a stamp";
        hint.textContent = stamps.length === 3 ? "Three stamps is the most. Tap one below to remove it." : "Move and pinch the photo under the cutter." + small;
        over.append(sv("path", { "fill-rule": "evenodd", class: "dim", d: `M0 0H${sw}V${sh}H0ZM${o.x} ${o.y}h${o.w}v${o.h}h${-o.w}Z` }),
          sv("g", { transform: `translate(${o.x - 10} ${o.y - 10})` }, sv("path", { "fill-rule": "evenodd", class: "edge", d: `${L.stampPath(o.w + 20, o.h + 20)}M10 10h${o.w}v${o.h}h${-o.w}Z` })));
        const t = (text, name, fn, off) => el("button", { type: "button", class: "ctool", "aria-label": name, disabled: off, onclick: fn, text });
        tools.append(t("−", "Zoom out", () => zoom(1 / 1.25)), t("+", "Zoom in", () => zoom(1.25)),
          t("Turn cutter", "Turn the cutter", () => { turnedCutter = !turnedCutter; moved = true; settle(); draw(); }),
          t("Cut one more", "Cut this stamp and one more", () => { cutHere(); draw(); }, stamps.length >= 2 || !willCut()));
        cuts.append(...stamps.map((c, i) => el("button", { type: "button", class: "mini", "aria-label": `Remove stamp ${i + 1}`, onclick: () => { stamps.splice(i, 1); draw(); } }, stampSvg(post, s, c, 46), el("span", { "aria-hidden": "true", text: "×" }))));
        main.textContent = willCut() ? "Cut and tape it in" : "Tape it in";
        main.disabled = false;
      } else {
        title.textContent = "Rough cut";
        hint.textContent = !drawing && points.length && !outlineOk() ? "Draw all the way around it." : "Draw around it with your finger. Wobbly is fine." + small;
        const at = points.map(([x, y]) => [v.x + x * W * v.z, v.y + y * H * v.z]);
        const pts = at.map((p) => p.map((n) => n.toFixed(1)).join(",")).join(" ");
        if (!drawing && outlineOk()) over.append(sv("path", { "fill-rule": "evenodd", class: "dim", d: `M0 0H${sw}V${sh}H0ZM${at.map((p) => p.map((n) => n.toFixed(1)).join(" ")).join("L")}Z` }));
        if (at.length) over.append(sv(drawing ? "polyline" : "polygon", { points: pts, class: "dash" }));
        tools.append(el("button", { type: "button", class: "ctool", text: "Start over", disabled: !points.length, onclick: () => { points = []; draw(); } }));
        main.textContent = "Cut and tape it in";
        main.disabled = drawing || !outlineOk();
      }
    }

    // One finger moves (stamp) or draws (rough cut); two fingers pinch.
    const fingers = new Map();
    const where = (e) => { const r = stage.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    const onPhoto = (p) => { const v = fitted(); return [Math.min(1, Math.max(0, (p.x - v.x) / (W * v.z))), Math.min(1, Math.max(0, (p.y - v.y) / (H * v.z)))]; };
    stage.addEventListener("pointerdown", (e) => {
      if (!W || mode === "whole") return;
      stage.setPointerCapture(e.pointerId);
      fingers.set(e.pointerId, where(e));
      if (mode === "rough" && fingers.size === 1) { drawing = true; points = [onPhoto(where(e))]; draw(); }
    });
    stage.addEventListener("pointermove", (e) => {
      const was = fingers.get(e.pointerId);
      if (!was) return;
      const now = where(e);
      if (mode === "rough") {
        if (drawing && fingers.keys().next().value === e.pointerId) { points.push(onPhoto(now)); draw(); }
      } else if (mode === "stamp") {
        const other = [...fingers.entries()].find(([id]) => id !== e.pointerId)?.[1];
        if (other) {
          const d0 = Math.hypot(was.x - other.x, was.y - other.y), d1 = Math.hypot(now.x - other.x, now.y - other.y);
          view.x += (now.x - was.x) / 2;
          view.y += (now.y - was.y) / 2;
          if (d0 > 8) zoom(d1 / d0, (now.x + other.x) / 2, (now.y + other.y) / 2);
        } else { view.x += now.x - was.x; view.y += now.y - was.y; moved = true; settle(); draw(); }
      }
      fingers.set(e.pointerId, now);
    });
    const lift = (e) => {
      if (!fingers.delete(e.pointerId)) return;
      if (drawing && !fingers.size) { drawing = false; points = L.simplify(points); draw(); }
    };
    stage.addEventListener("pointerup", lift);
    stage.addEventListener("pointercancel", lift);
    stage.addEventListener("wheel", (e) => { if (mode === "stamp" && W) { e.preventDefault(); zoom(e.deltaY < 0 ? 1.1 : 1 / 1.1, where(e).x, where(e).y); } }, { passive: false });
    stage.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: [12, 0], ArrowRight: [-12, 0], ArrowUp: [0, 12], ArrowDown: [0, -12] }[e.key];
      if (mode !== "stamp" || !step || !W) return;
      e.preventDefault();
      view.x += step[0]; view.y += step[1]; moved = true; settle(); draw();
    });

    main.addEventListener("click", () => {
      const want = {};
      if (mode === "stamp") {
        if (willCut()) cutHere();
        stamps.forEach((c, i) => { want[`c${i + 1}`] = L.packStamp(c, c.ratio); });
      } else if (mode === "rough") want.cr = `${ratio}:${L.packOutline(points)}`;
      const v = [];
      if (mode === "whole") { if (Object.keys(s.cuts).length) v.push("cw"); }
      else if (mode === "rough") { if (want.cr !== s.cuts.cr) v.push(`cr:${want.cr}`); }
      else for (const k of ["c1", "c2", "c3"]) if ((want[k] || "") !== (s.cuts[k] || "")) v.push(`${k}:${want[k] || ""}`);
      d.close();
      if (v.length) send(pid, v);
    });

    img.addEventListener("load", () => {
      W = img.naturalWidth; H = img.naturalHeight; ratio = L.ratioOf(W, H);
      if (had.outline && L.cutFits(had.outline.ratio, W, H)) points = had.outline.points;
      draw();
    });
    let small = !s.big;
    img.addEventListener("error", () => {
      if (!small) { small = true; img.src = photoUrl(post, false); return; }
      title.textContent = "No photo";
      hint.textContent = "This save has no photo on your phone, so there is nothing to cut.";
      main.textContent = "Cut and tape it in";
    });
    img.src = photoUrl(post, !!s.big);
    const again = new ResizeObserver(() => { if (W && view) { settle(); draw(); } });
    again.observe(stage);
    d.addEventListener("close", () => again.disconnect());
  }

  // ---- on the other screens -----------------------------------------------------------------------------------
  // "Tape it in" on a card, or a link to its page. Nothing on a save that may not go in, or when the file is missing.
  function cardButton(post) {
    if (!data || (data.never || []).includes(post.id)) return null;
    const s = stateOf(post.id);
    if (s && !s.out) return el("div", { class: "taps" }, el("a", { class: "chip inbook", href: hrefOf(s.day) }, sticker("star"), "In your scrapbook"));
    return el("div", { class: "taps" }, el("button", { type: "button", class: "chip", text: "Tape it in", onclick: () => { send(post.id, ["in"]); openSheet(post.id); } }));
  }

  function homeEntry() {
    const newest = data ? days()[0] : null;
    return el("a", { class: "bookentry", href: "#/scrapbook" }, el("span", { class: "nm", text: "Scrapbook" }),
      el("span", { class: "wh", text: newest ? L.dayTitle(newest.day).day : data ? "Empty so far" : "" }), tape({ ...L.scrapLook(3), tape: "dots" }, "mid"));
  }

  return { load, screen, cardButton, homeEntry };
}
