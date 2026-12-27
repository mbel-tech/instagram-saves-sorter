// The phone's box views. Scriptable fills window.SAVES with one box group (data/phone/<group>.json) and shows this
// page itself, so there is no login. Taps become savestap:// links, which Scriptable catches and sends to the PC.
(function () {
  "use strict";
  const KINDS = ["All", "Movies", "TV series", "Books", "Videogames", "Podcasts"];
  const DONE_LABEL = { places: "Been", films_tv: "Watched", books: "Read", games: "Played", podcasts: "Listened", recipes: "Cooked" };

  function filterPosts(posts, kind, status) {
    return posts.filter((p) => (!kind || kind === "All" || p.kind === kind) &&
      (!status || (status === "todo" ? ["", String((p.statuses || [])[0] || "")].includes(String(p.status || "").toLowerCase())
        : String(p.status || "").toLowerCase() === status)));
  }

  function chipsFor(group, kind) {
    if (group.view !== "list") return { kinds: [], statuses: [] };
    const pick = filterPosts(group.posts, kind, "");
    const statuses = [];
    for (const p of pick) for (const s of p.statuses || []) if (!statuses.includes(s)) statuses.push(s);
    return { kinds: group.id === "media" ? KINDS.slice() : [], statuses };
  }

  function tapUrl(kind, post, value) {
    const base = "savestap://" + kind + "/" + post.id;
    return value == null ? base : base + "/" + encodeURIComponent(value);
  }

  // The To sort deck: a swipe far enough sideways answers the card (right = Yes to the AI's box, left = Skip).
  // Mostly-vertical moves are scrolling, never an answer.
  const SWIPE = 90;
  function swipeAction(dx, dy) {
    if (Math.abs(dx) < SWIPE || Math.abs(dy) > Math.abs(dx)) return null;
    return dx > 0 ? "yes" : "skip";
  }

  const api = { filterPosts, chipsFor, tapUrl, swipeAction };
  globalThis.SavesView = api;
  if (typeof document === "undefined" || !globalThis.SAVES) return;

  // ---- page -------------------------------------------------------------------------------------------------------
  const G = globalThis.SAVES;
  const app = document.getElementById("app");
  const state = { kind: "All", status: "", city: "", mode: G.view === "map" ? "map" : "list" };
  let map = null;
  if (G.view === "list") state.status = "todo";  // the to-watch / to-read list first

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const meta = (p) => [p.kind, p.year, p.city, p.where, p.price ? p.price + (p.currency ? " " + p.currency : "") : "", p.author ? "@" + p.author : ""]
    .filter(Boolean).join(" · ");
  const doneLabel = (p) => DONE_LABEL[p.type] || "Done";

  function toast(msg) {
    const t = document.createElement("div");
    t.className = "toast";
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 1600);
  }

  function send(kind, post, value) {
    location.href = tapUrl(kind, post, value);
    if (kind === "letgo") {
      G.posts = G.posts.filter((p) => p.id !== post.id);
      toast("Binned");
    } else if (kind === "status") {
      post.status = value;
      toast("Marked " + value);
    } else {
      post.kept = true;
      toast("Kept");
    }
    closeSheet();
    render();
  }

  function closeSheet() {
    document.querySelectorAll(".veil,.sheet").forEach((n) => n.remove());
  }

  function openSheet(p) {
    closeSheet();
    const veil = document.createElement("div");
    veil.className = "veil";
    veil.onclick = closeSheet;
    const s = document.createElement("div");
    s.className = "sheet";
    s.innerHTML = (p.thumb ? `<img alt="" src="${esc(p.thumb)}">` : "") +
      `<h2>${esc(p.title)}</h2><p>${esc(meta(p))}${p.status ? " · " + esc(p.status) : ""}${p.kept ? " · kept" : ""}</p>` +
      `<div class="acts"><button class="k">Keep</button>${p.done ? `<button class="d">${esc(doneLabel(p))}</button>` : ""}<button class="x">Bin</button></div>` +
      (p.url ? `<button class="ig">${p.url.startsWith("https://www.instagram.com/") ? "Open in Instagram" : "Open the film's page"}</button>` : "");
    s.querySelector(".k").onclick = () => send("keep", p);
    if (p.done) s.querySelector(".d").onclick = () => send("status", p, p.done);
    s.querySelector(".x").onclick = () => send("letgo", p);
    if (p.url) s.querySelector(".ig").onclick = () => { location.href = p.url; };
    document.body.append(veil, s);
  }

  function chipRow(values, current, onPick) {
    const row = document.createElement("div");
    row.className = "chips";
    for (const v of values) {
      const b = document.createElement("button");
      b.className = "chip" + (v.value === current ? " on" : "");
      b.textContent = v.label;
      b.onclick = () => onPick(v.value);
      row.appendChild(b);
    }
    return row;
  }

  function header() {
    const h = document.createElement("header");
    const when = G.updated_at ? new Date(G.updated_at * 1000).toLocaleDateString() : "";
    h.innerHTML = `<h1>${esc(G.label)}</h1><div class="upd">${G.posts.length} saves${when ? " · updated " + esc(when) : ""}</div>`;
    return h;
  }

  const CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

  // Media: a poster grid (covers and posters), filtered by kind and status. Tap a poster for Keep / Done / Bin.
  function renderList(posts) {
    const c = chipsFor(G, state.kind);
    if (c.kinds.length) app.appendChild(chipRow(c.kinds.map((k) => ({ label: k, value: k })), state.kind, (k) => {
      state.kind = k;
      const st = chipsFor(G, k).statuses;
      if (state.status !== "todo" && !st.includes(state.status)) state.status = "todo";
      render();
    }));
    if (c.statuses.length) app.appendChild(chipRow([{ label: "To do", value: "todo" }, { label: "All", value: "" }, ...c.statuses.map((s) => ({ label: s, value: s }))],
      state.status, (s) => { state.status = s; render(); }));
    const shown = filterPosts(posts, state.kind, state.status);
    if (!shown.length) return empty();
    const g = document.createElement("div");
    g.className = "posters";
    for (const p of shown) {
      const b = document.createElement("button");
      const done = p.done && String(p.status || "").toLowerCase() === p.done;
      b.innerHTML = `<div class="pic">${done ? `<span class="ok" aria-label="${esc(doneLabel(p))}">${CHECK}</span>` : ""}</div>` +
        `<b>${esc(p.title)}</b><small>${esc([p.kind, p.year, p.where].filter(Boolean).join(" · "))}</small>`;
      if (p.thumb) b.querySelector(".pic").style.backgroundImage = `url("${p.thumb}")`;
      b.onclick = () => openSheet(p);
      g.appendChild(b);
    }
    app.appendChild(g);
  }

  // Places: the map on top and the list in a sheet under it, like Apple Maps.
  function renderPull(posts, title) {
    const s = document.createElement("div");
    s.className = "pull";
    s.innerHTML = `<div class="grab"></div><h2>${esc(title)}<small>${posts.length} ${posts.length === 1 ? "place" : "places"}</small></h2>`;
    for (const p of posts) {
      const r = document.createElement("button");
      r.className = "prow";
      r.innerHTML = `<div class="th"></div><div class="t"><b>${esc(p.title)}</b><small>${esc([p.city, p.status].filter(Boolean).join(" · "))}</small></div>`;
      if (p.thumb) r.querySelector(".th").style.backgroundImage = `url("${p.thumb}")`;
      r.onclick = () => openSheet(p);
      s.appendChild(r);
    }
    app.appendChild(s);
  }

  function renderGrid(posts) {
    if (!posts.length) return empty();
    const g = document.createElement("div");
    g.className = "grid";
    for (const p of posts) {
      const b = document.createElement("button");
      if (p.thumb) b.style.backgroundImage = `url("${p.thumb}")`;
      b.innerHTML = `<span>${esc(p.title)}</span>`;
      b.onclick = () => openSheet(p);
      g.appendChild(b);
    }
    app.appendChild(g);
  }

  function renderMap(posts) {
    const pinned = posts.filter((p) => typeof p.lat === "number" && typeof p.lon === "number");
    const div = document.createElement("div");
    div.id = "map";
    app.appendChild(div);
    if (map) { map.remove(); map = null; }
    if (typeof L === "undefined") { div.innerHTML = `<div class="empty">The map could not load.</div>`; return; }
    map = L.map(div, { zoomControl: false, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19,
      attribution: "© OpenStreetMap" }).addTo(map);
    const icon = L.divIcon({ className: "", html: '<div class="pin"></div>', iconSize: [30, 30], iconAnchor: [15, 30] });
    const pts = [];
    for (const p of pinned) {
      L.marker([p.lat, p.lon], { icon }).addTo(map).on("click", () => openSheet(p));
      pts.push([p.lat, p.lon]);
    }
    if (pts.length) map.fitBounds(pts, { padding: [30, 30], maxZoom: 14 });
    else map.setView([50, 10], 3);
  }

  function empty() {
    const e = document.createElement("div");
    e.className = "empty";
    e.textContent = "Nothing here.";
    app.appendChild(e);
  }

  function render() {
    app.innerHTML = "";
    app.appendChild(header());
    let posts = G.posts;
    if (G.view === "map") {
      const cities = [];
      for (const p of posts) if (p.city && !cities.includes(p.city)) cities.push(p.city);
      if (cities.length > 1) app.appendChild(chipRow([{ label: "All", value: "" }, ...cities.slice(0, 20).map((c) => ({ label: c, value: c }))],
        state.city, (c) => { state.city = c; render(); }));
      if (state.city) posts = posts.filter((p) => p.city === state.city);
      app.appendChild(chipRow([{ label: "Map", value: "map" }, { label: "Pictures", value: "list" }], state.mode,
        (m) => { state.mode = m; render(); }));
      if (state.mode !== "map") return renderGrid(posts);
      renderMap(posts);
      return renderPull(posts, state.city || G.label);
    }
    if (G.view === "list") return renderList(posts);
    return renderGrid(posts);
  }

  // ---- To sort deck -------------------------------------------------------------------------------------------
  const deck = { queue: G.view === "deck" ? G.posts.slice() : [], done: [], total: G.posts.length };

  function answer(p, kind, box) {
    if (kind === "file") location.href = tapUrl("file", p, box.id);
    else location.href = tapUrl(kind === "ignore" ? "sortignore" : "sortskip", p);
    deck.queue.shift();
    deck.done.push(p);
    toast(kind === "file" ? "→ " + box.path : kind === "ignore" ? "Ignored" : "Skipped");
    renderDeck();
  }

  function undo() {
    const p = deck.done.pop();
    if (!p) return;
    location.href = tapUrl("undo", p);
    deck.queue.unshift(p);
    toast("Undone");
    renderDeck();
  }

  function renderDeck() {
    app.innerHTML = "";
    const h = document.createElement("header");
    const n = deck.done.length + 1;
    h.innerHTML = `<h1>To sort</h1><div class="upd">${deck.queue.length ? `${n} of ${deck.total}` : `${deck.total} done`}` +
      `${G.left > deck.total ? " · " + esc(G.left - deck.total) + " more after the next publish" : ""}</div>`;
    app.appendChild(h);
    const p = deck.queue[0];
    if (!p) {
      const e = document.createElement("div");
      e.className = "empty";
      e.textContent = deck.total ? `${deck.total} done. The next ones come after your PC publishes.`
        : "Nothing to sort here. The next ones come after your PC publishes.";
      app.appendChild(e);
      if (deck.done.length) app.appendChild(undoButton());
      return;
    }
    const card = document.createElement("div");
    card.className = "deck";
    card.innerHTML = (p.thumb ? `<img alt="" src="${esc(p.thumb)}">` : `<div class="ph"></div>`) +
      `<h2>${esc(p.title || (p.author ? "@" + p.author : "Post"))}</h2>` +
      `<p>${esc(p.author ? "@" + p.author : "")}</p>` + (p.summary ? `<p class="sum">${esc(p.summary)}</p>` : "");
    app.appendChild(card);
    const yes = document.createElement("button");
    yes.className = "yes";
    yes.textContent = "Yes → " + p.box.path;
    yes.onclick = () => answer(p, "file", p.box);
    app.appendChild(yes);
    if (p.chips && p.chips.length) {
      app.appendChild(chipRow(p.chips.map((b) => ({ label: b.path, value: b.id })), null,
        (id) => answer(p, "file", p.chips.find((b) => b.id === id))));
    }
    const row = document.createElement("div");
    row.className = "acts deckacts";
    row.innerHTML = `<button class="d">Skip</button><button class="x">Ignore</button>`;
    row.querySelector(".d").onclick = () => answer(p, "skip");
    row.querySelector(".x").onclick = () => answer(p, "ignore");
    app.appendChild(row);
    if (deck.done.length) app.appendChild(undoButton());
    if (p.url) {
      const ig = document.createElement("button");
      ig.className = "ig";
      ig.textContent = "Open in Instagram";
      ig.onclick = () => { location.href = p.url; };
      app.appendChild(ig);
    }
    let x0 = null, y0 = 0;
    card.addEventListener("touchstart", (e) => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
    card.addEventListener("touchmove", (e) => {
      if (x0 == null) return;
      const dx = e.touches[0].clientX - x0;
      card.style.transform = `translateX(${dx}px) rotate(${dx / 30}deg)`;
      card.classList.toggle("toyes", dx > SWIPE);
      card.classList.toggle("toskip", dx < -SWIPE);
    }, { passive: true });
    card.addEventListener("touchend", (e) => {
      if (x0 == null) return;
      const t = e.changedTouches[0];
      const act = swipeAction(t.clientX - x0, t.clientY - y0);
      x0 = null;
      card.style.transform = "";
      card.classList.remove("toyes", "toskip");
      if (act === "yes") answer(p, "file", p.box);
      else if (act === "skip") answer(p, "skip");
    });
  }

  function undoButton() {
    const b = document.createElement("button");
    b.className = "ig";
    b.textContent = "Undo";
    b.onclick = undo;
    return b;
  }

  if (G.view === "deck") { renderDeck(); return; }

  render();
})();
