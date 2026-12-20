// Saves: Home Screen widget and box views for Scriptable (free, App Store). Replaces saves-widget.js.
// The widget shows photo tiles for a few of your boxes. Tap a tile: the box opens right here in Scriptable, with
// no login, because this script downloads the box with your Cloudflare service token (kept in Scriptable's
// Keychain on this phone, never in this file). Keep / Done / Bin taps go back to your PC the same way.
// Set up: run this script once inside Scriptable and paste your dashboard address and token.

const KEYS = ["saves_url", "saves_cf_id", "saves_cf_secret"];
const TAP_KINDS = ["keep", "letgo", "status", "file", "sortignore", "sortskip", "undo"];
const GONE_KINDS = ["letgo", "file", "sortignore", "sortskip"];  // the post leaves the view (To sort: answered)

// ---- small pure helpers (also tested on the PC) -------------------------------------------------------------------

function parseTap(url) {
  const m = /^savestap:\/\/([a-z]+)\/(\d+)(?:\/(.*))?$/.exec(String(url || ""));
  if (!m || !TAP_KINDS.includes(m[1])) return null;
  const tap = { k: m[1], p: Number(m[2]) };
  if (m[1] === "status") {
    if (!m[3]) return null;
    try { tap.v = decodeURIComponent(m[3]); } catch (e) { return null; }
  }
  if (m[1] === "file") {
    if (!/^\d+$/.test(m[3] || "")) return null;
    tap.v = m[3];
  }
  return tap;
}

// The To sort deck's Undo: drop the newest tap for that post that has not gone to the PC yet.
function undoTap(queue, postId) {
  for (let i = queue.length - 1; i >= 0; i--) {
    if (queue[i].p === postId && !queue[i].sent) return [...queue.slice(0, i), ...queue.slice(i + 1)];
  }
  return queue;
}

function tileCaption(group) {
  return group.todo > 0 ? `${group.todo} to do` : String(group.count);
}

function fillView(template, data) {
  const json = JSON.stringify(data).replace(/</g, "\\u003c");  // no "</script>" can end the page's script early
  return template.replace("/*__SAVES_DATA__*/null", () => json);
}

// Taps not yet in the published data (made after it was built) are shown on the phone already.
// Marks the server-confirmed taps as sent and drops sent ones older than 30 days. Takes the queue as it
// is now, so taps made while the request was out are kept.
function markSent(queue, okIds, now) {
  const ok = new Set(okIds || []);
  const cutoff = now - 30 * 24 * 3600;
  return queue.map((t) => (ok.has(t.id) ? { ...t, sent: true } : t)).filter((t) => !t.sent || t.t > cutoff);
}

function applyLocal(data, taps) {
  const after = (data.updated_at || 0);
  const recent = taps.filter((t) => t.t >= after);
  const gone = new Set(recent.filter((t) => GONE_KINDS.includes(t.k)).map((t) => t.p));
  const status = new Map(recent.filter((t) => t.k === "status").map((t) => [t.p, t.v]));
  const posts = data.posts.filter((p) => !gone.has(p.id))
    .map((p) => (status.has(p.id) ? { ...p, status: status.get(p.id) } : p));
  return { ...data, posts };
}

if (typeof Script === "undefined") {
  module.exports = { parseTap, tileCaption, fillView, applyLocal, markSent, undoTap };
} else {
  main().catch((e) => { console.error(e); Script.complete(); });
}

// ---- Scriptable only below ----------------------------------------------------------------------------------------

async function main() {
  const fm = FileManager.local();
  const dir = fm.joinPath(fm.documentsDirectory(), "saves");
  if (!fm.fileExists(dir)) fm.createDirectory(dir, true);
  const file = (name) => fm.joinPath(dir, name);
  const readJSON = (name, dflt) => {
    try { return fm.fileExists(file(name)) ? JSON.parse(fm.readString(file(name))) : dflt; } catch (e) { return dflt; }
  };
  const writeJSON = (name, v) => fm.writeString(file(name), JSON.stringify(v));
  const ready = () => KEYS.every((k) => Keychain.contains(k));
  const base = () => Keychain.get(KEYS[0]);

  function request(path, method = "GET") {
    const r = new Request(base() + path);
    r.method = method;
    r.timeoutInterval = 20;
    r.headers = { "CF-Access-Client-Id": Keychain.get(KEYS[1]), "CF-Access-Client-Secret": Keychain.get(KEYS[2]) };
    return r;
  }

  async function fresh(path, name) {  // fetch JSON, keep a copy; offline or refused: the last copy
    try {
      const data = await request(path).loadJSON();
      if (data && data.v === 2) { writeJSON(name, data); return { data, fresh: true }; }
    } catch (e) { /* offline or not allowed */ }
    return { data: readJSON(name, null), fresh: false };
  }

  async function tileImage(id, stamp) {
    const name = `tile-${id}-${stamp}.jpg`;
    if (fm.fileExists(file(name))) return fm.readImage(file(name));
    try {
      const img = await request(`/tiles/${id}.jpg`).loadImage();
      for (const f of fm.listContents(dir)) if (f.startsWith(`tile-${id}-`)) fm.remove(file(f));
      fm.writeImage(file(name), img);
      return img;
    } catch (e) {
      const old = fm.listContents(dir).find((f) => f.startsWith(`tile-${id}-`));
      return old ? fm.readImage(file(old)) : null;
    }
  }

  async function viewTemplate(stamp) {
    const name = `view-${stamp}.html`;
    if (fm.fileExists(file(name))) return fm.readString(file(name));
    try {
      const html = await request("/phone/view.html").loadString();
      if (html.includes("/*__SAVES_DATA__*/null")) {
        for (const f of fm.listContents(dir)) if (f.startsWith("view-")) fm.remove(file(f));
        fm.writeString(file(name), html);
        return html;
      }
    } catch (e) { /* use the last copy */ }
    const old = fm.listContents(dir).find((f) => f.startsWith("view-"));
    return old ? fm.readString(file(old)) : null;
  }

  async function sendTaps() {
    const queue = readJSON("pending-taps.json", []);
    const waiting = queue.filter((t) => !t.sent);
    if (!waiting.length || !ready()) return;
    try {
      const r = request("/api/taps", "POST");
      r.headers = { ...r.headers, "content-type": "application/json" };
      r.body = JSON.stringify(waiting.map(({ id, k, p, t, v }) => (v == null ? { id, k, p, t } : { id, k, p, t, v })));
      const res = await r.loadJSON();
      writeJSON("pending-taps.json", markSent(readJSON("pending-taps.json", []), res && res.ids, Date.now() / 1000));
    } catch (e) { /* offline: try again next time */ }
  }

  function addTap(tap) {
    const now = Math.floor(Date.now() / 1000);
    const queue = readJSON("pending-taps.json", []);
    queue.push({ id: now.toString(36) + Math.random().toString(36).slice(2, 6), ...tap, t: now, sent: false });
    writeJSON("pending-taps.json", queue);
  }

  async function askForKeys() {
    const a = new Alert();
    a.title = "Saves";
    a.message = "Paste your dashboard address and the Cloudflare service token (Client ID and Client Secret).";
    a.addTextField("https://my-saves.pages.dev", Keychain.contains(KEYS[0]) ? Keychain.get(KEYS[0]) : "");
    a.addTextField("Client ID", "");
    a.addSecureTextField("Client Secret", "");
    a.addAction("Save");
    a.addCancelAction("Cancel");
    if ((await a.presentAlert()) === -1) return;
    const url = a.textFieldValue(0).trim().replace(/[#?].*$/, "").replace(/\/+$/, "");
    if (!/^https:\/\/[\w.-]+$/.test(url)) {
      const bad = new Alert();
      bad.title = "That address didn't work";
      bad.message = "Use the dashboard's address, like https://my-saves.pages.dev";
      bad.addAction("OK");
      await bad.presentAlert();
      return;
    }
    Keychain.set(KEYS[0], url);
    if (a.textFieldValue(1).trim()) Keychain.set(KEYS[1], a.textFieldValue(1).trim());
    if (a.textFieldValue(2).trim()) Keychain.set(KEYS[2], a.textFieldValue(2).trim());
  }

  async function buildWidget() {
    const w = new ListWidget();
    w.backgroundColor = Color.dynamic(new Color("#f2f2f7"), new Color("#1b1e24"));
    w.refreshAfterDate = new Date(Date.now() + 30 * 60 * 1000);
    w.setPadding(6, 6, 6, 6);
    if (!ready()) {
      const t = w.addText("Open Scriptable and run Saves once to set it up.");
      t.font = Font.systemFont(12);
      return w;
    }
    const { data: index, fresh: isFresh } = await fresh("/data/phone/index.json", "index.json");
    if (!index || !index.widget || !index.widget.length) {
      const t = w.addText(index ? "Nothing to show yet. Publish from your PC." : "Can't reach your saves yet.");
      t.font = Font.systemFont(12);
      return w;
    }
    const family = config.widgetFamily || "medium";
    const groups = index.widget.map((id) => index.groups.find((g) => g.id === id)).filter(Boolean)
      .slice(0, family === "small" ? 1 : 3);
    const row = w.addStack();
    row.spacing = 6;
    for (const g of groups) {
      const tile = row.addStack();
      tile.layoutVertically();
      tile.cornerRadius = 16;
      // Widgets have no "share the width" layout, so each tile gets a fixed share of a ~330 pt wide widget.
      const width = family === "small" ? 0 : Math.floor((330 - 6 * (groups.length - 1)) / groups.length);
      tile.size = family === "small" ? new Size(0, 0) : new Size(width, family === "large" ? 330 : 145);
      const img = await tileImage(g.id, index.updated_at);
      if (img) tile.backgroundImage = img;
      else tile.backgroundColor = new Color("#555b66");
      tile.url = URLScheme.forRunningScript() + "?group=" + encodeURIComponent(g.id);
      tile.setPadding(6, 6, 6, 6);
      tile.addSpacer();
      const glass = tile.addStack();
      glass.layoutVertically();
      glass.backgroundColor = new Color("#1e1e28", 0.35);
      glass.borderColor = new Color("#ffffff", 0.45);
      glass.borderWidth = 1;
      glass.cornerRadius = 11;
      glass.setPadding(5, 8, 5, 8);
      const name = glass.addText(g.label);
      name.font = Font.boldSystemFont(14);
      name.textColor = Color.white();
      name.lineLimit = 1;
      const cap = glass.addText(tileCaption(g));
      cap.font = Font.mediumSystemFont(11);
      cap.textColor = new Color("#ffffff", 0.9);
      cap.lineLimit = 1;
      if (family === "small") w.url = tile.url;
    }
    if (!isFresh) {
      w.addSpacer(2);
      const f = w.addText(`Updated ${new Date((index.updated_at || 0) * 1000).toLocaleDateString()}`);
      f.font = Font.systemFont(9);
      f.textColor = Color.gray();
    }
    return w;
  }

  async function showGroup(id) {
    if (!ready()) { await askForKeys(); return; }
    const sending = sendTaps();  // in the background: the box opens without waiting for it
    const { data } = await fresh(`/data/phone/${encodeURIComponent(id)}.json`, `group-${id}.json`);
    const template = data && await viewTemplate(data.updated_at);
    if (!data || !template) {
      const a = new Alert();
      a.title = "Can't open this box";
      a.message = "Check your signal, then try again. The box opens offline after it has opened once.";
      a.addAction("OK");
      await a.presentAlert();
      return;
    }
    const shown = applyLocal(data, readJSON("pending-taps.json", []));
    const wv = new WebView();
    wv.shouldAllowRequest = (req) => {
      const url = String(req.url || "");
      if (url.startsWith("savestap://")) {
        const tap = parseTap(url);
        if (tap && tap.k === "undo") writeJSON("pending-taps.json", undoTap(readJSON("pending-taps.json", []), tap.p));
        else if (tap) addTap(tap);
        return false;
      }
      if (url.startsWith("https://www.instagram.com/")) {
        Safari.open(url);
        return false;
      }
      return true;
    };
    await wv.loadHTML(fillView(template, shown), base() + "/");
    await wv.present(true);
    await sending;
    await sendTaps();
  }

  const group = args.queryParameters && args.queryParameters.group;
  if (config.runsInWidget) {
    Script.setWidget(await buildWidget());
  } else if (group) {
    await showGroup(group);
  } else {
    const index = ready() ? (await fresh("/data/phone/index.json", "index.json")).data : null;
    const toSort = index && index.tosort ? index.tosort.count : 0;
    const menu = new Alert();
    menu.title = "Saves";
    const acts = [];
    if (toSort) { menu.addAction(`Sort To sort (${toSort})`); acts.push("tosort"); }
    menu.addAction("Show the widget"); acts.push("widget");
    menu.addAction("Change address or token"); acts.push("keys");
    menu.addCancelAction("Close");
    const pick = ready() ? acts[await menu.presentSheet()] : "keys";
    if (pick === "keys") await askForKeys();
    if (pick === "widget") (await buildWidget()).presentMedium();
    if (pick === "tosort") await showGroup("tosort");
    await sendTaps();
  }
  Script.complete();
}
