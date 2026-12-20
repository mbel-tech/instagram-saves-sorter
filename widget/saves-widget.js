// Saves: Home Screen widget for Scriptable (free, App Store). Shows what's coming up from your phone dashboard.
// Your dashboard address and Cloudflare service token are kept in Scriptable's Keychain on the phone,
// never in this file. Run the script once inside Scriptable to enter them.

const KEYS = ["saves_url", "saves_cf_id", "saves_cf_secret"];
const fm = FileManager.local();
const cachePath = fm.joinPath(fm.documentsDirectory(), "saves-widget.json");

const ink = Color.dynamic(new Color("#16181D"), new Color("#F2F3F5"));
const muted = Color.dynamic(new Color("#5B616E"), new Color("#A3A9B5"));
const dateCol = Color.dynamic(new Color("#B4471A"), new Color("#FF9D6B"));
const bg = Color.dynamic(new Color("#FFFFFF"), new Color("#1B1E24"));

async function askForKeys() {
  const a = new Alert();
  a.title = "Saves widget";
  a.message = "Paste your dashboard address and the Cloudflare service token (Client ID and Client Secret).";
  a.addTextField("https://my-saves.pages.dev", Keychain.contains(KEYS[0]) ? Keychain.get(KEYS[0]) : "");
  a.addTextField("Client ID", "");
  a.addSecureTextField("Client Secret", "");
  a.addAction("Save");
  a.addCancelAction("Cancel");
  if ((await a.presentAlert()) === -1) return false;
  const url = a.textFieldValue(0).trim().replace(/[#?].*$/, "").replace(/\/+$/, "");
  if (!/^https:\/\/[\w.-]+$/.test(url)) {
    const bad = new Alert();
    bad.title = "That address didn't work";
    bad.message = "Use the dashboard's address, like https://my-saves.pages.dev";
    bad.addAction("OK");
    await bad.presentAlert();
    return false;
  }
  Keychain.set(KEYS[0], url);
  if (a.textFieldValue(1).trim()) Keychain.set(KEYS[1], a.textFieldValue(1).trim());
  if (a.textFieldValue(2).trim()) Keychain.set(KEYS[2], a.textFieldValue(2).trim());
  return true;
}

function todayOslo() {
  return new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Oslo" });  // YYYY-MM-DD, same "today" as the dashboard
}

let lastLoadFresh = false;

async function load() {
  lastLoadFresh = false;
  if (!KEYS.every((k) => Keychain.contains(k))) return null;
  try {
    const r = new Request(Keychain.get(KEYS[0]) + "/data/widget.json");
    r.headers = { "CF-Access-Client-Id": Keychain.get(KEYS[1]), "CF-Access-Client-Secret": Keychain.get(KEYS[2]) };
    r.timeoutInterval = 20;
    const data = await r.loadJSON();
    if (data && data.v === 1) {
      fm.writeString(cachePath, JSON.stringify(data));
      lastLoadFresh = true;
      return data;
    }
  } catch (e) { /* offline or not allowed: fall back to the last good copy */ }
  return fm.fileExists(cachePath) ? JSON.parse(fm.readString(cachePath)) : null;
}

function short(iso) {
  const d = new Date(iso + "T12:00:00Z");
  const f = new DateFormatter();
  f.dateFormat = "EEE d MMM";
  return f.string(d);
}

function when(e) {
  return e.end && e.end !== e.start ? `${short(e.start)} – ${short(e.end)}` : short(e.start);
}

function addItem(w, e, big) {
  const d = w.addText(when(e));
  d.font = Font.semiboldSystemFont(big ? 13 : 11);
  d.textColor = dateCol;
  const t = w.addText(e.title || "Saved event");
  t.font = Font.semiboldSystemFont(big ? 15 : 13);
  t.textColor = ink;
  t.lineLimit = big ? 3 : 1;
  if (e.city) {
    const c = w.addText(e.city);
    c.font = Font.systemFont(11);
    c.textColor = muted;
    c.lineLimit = 1;
  }
}

async function build() {
  const w = new ListWidget();
  w.backgroundColor = bg;
  w.refreshAfterDate = new Date(Date.now() + 30 * 60 * 1000);
  const data = await load();
  if (!data) {
    const t = w.addText("Open Scriptable and run Saves once to set it up.");
    t.font = Font.systemFont(12);
    t.textColor = muted;
    return w;
  }
  w.url = data.url;
  const today = todayOslo();
  const coming = (data.coming || []).filter((e) => (e.end || e.start) >= today);
  const family = config.widgetFamily || "medium";
  const head = w.addText("Coming up");
  head.font = Font.boldSystemFont(12);
  head.textColor = muted;
  w.addSpacer(4);
  if (!coming.length) {
    const t = w.addText("Nothing coming up");
    t.font = Font.systemFont(13);
    t.textColor = ink;
  } else if (family === "small") {
    addItem(w, coming[0], true);
  } else {
    for (const e of coming.slice(0, family === "large" ? 6 : 3)) { addItem(w, e, false); w.addSpacer(3); }
  }
  const picks = (data.picks || {})[today] || [];
  if (family === "large" && picks.length) {  // three from your saves, a new set each day
    w.addSpacer(6);
    const ph = w.addText("From your saves");
    ph.font = Font.boldSystemFont(12);
    ph.textColor = muted;
    for (const t of picks.slice(0, 3)) {
      const line = w.addText("• " + t);
      line.font = Font.systemFont(12);
      line.textColor = ink;
      line.lineLimit = 1;
    }
  }
  if (family !== "small") {
    w.addSpacer();
    const age = lastLoadFresh ? "" : ` · saved ${new Date((data.updated_at || 0) * 1000).toLocaleDateString()}`;
    const f = w.addText(`To watch ${data.to_watch ?? 0} · To read ${data.to_read ?? 0}${age}`);
    f.font = Font.mediumSystemFont(11);
    f.textColor = muted;
  }
  return w;
}

if (!config.runsInWidget) {
  if (!KEYS.every((k) => Keychain.contains(k))) {
    await askForKeys();
  } else {
    const menu = new Alert();
    menu.title = "Saves widget";
    menu.addAction("Show the widget");
    menu.addAction("Change address or token");
    if ((await menu.presentSheet()) === 1) await askForKeys();
  }
}
const widget = await build();
if (config.runsInWidget) Script.setWidget(widget);
else {
  if (!lastLoadFresh && KEYS.every((k) => Keychain.contains(k))) {
    const warn = new Alert();
    warn.title = "Couldn't reach your dashboard";
    warn.message = "Showing the last saved copy, if any. Check your signal, or choose Change address or token next time.";
    warn.addAction("OK");
    await warn.presentAlert();
  }
  await widget.presentMedium();
}
Script.complete();
