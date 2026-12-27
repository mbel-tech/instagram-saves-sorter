import { test } from "node:test";
import assert from "node:assert/strict";
import * as L from "../../sorter/dashboard/logic.js";

const types = {
  places: { label: "Places", group_by: ["country", "city"], map: true, fields: [{ key: "name" }, { key: "city" }] },
  films_tv: { label: "Films and TV", group_by: ["kind", "genre", "status"], map: false, fields: [{ key: "title" }, { key: "status" }] },
  resources: { label: "Online resources", group_by: ["topic"], map: false, fields: [{ key: "status" }] },
  shopping: { label: "Shopping", group_by: ["brand"], map: false, fields: [] },
  none: { label: "No type yet", group_by: [], map: false, fields: [] },
};
const index = {
  types,
  boxes: [
    { id: 1, name: "Places", type: "places", parent: null, count: 3 },
    { id: 2, name: "Norway", type: "none", parent: 1, count: 2 },
    { id: 3, name: "Watch", type: "films_tv", parent: null, count: 2 },
    { id: 4, name: "Links", type: "resources", parent: null, count: 1 },
  ],
  posts: [
    { id: 10, saved: 3, boxes: [2], f: { country: "Norway", city: "Bergen" }, s: "café løv bergen" },
    { id: 11, saved: 2, boxes: [2], f: { country: "Norway", city: "bergen" }, s: "x" },
    { id: 12, saved: 1, boxes: [1], f: { country: "Italy", city: "Rome" }, s: "y" },
    { id: 20, saved: 5, boxes: [3], f: { status: "to watch", kind: "film" }, s: "dune" },
    { id: 21, saved: 4, boxes: [3], f: { status: "watched", kind: "series" }, s: "z" },
    { id: 30, saved: 6, boxes: [4], f: { status: "to try" }, s: "z" },
    { id: 40, saved: 7, boxes: [], f: {}, s: "inbox" },
  ],
};

test("upcoming keeps today's last day, drops yesterday, end null is one day", () => {
  const ev = [
    { start: "2027-01-01", end: "2027-01-10", title: "ends today" },
    { start: "2027-01-09", end: null, title: "yesterday" },
    { start: "2027-01-10", end: null, title: "today" },
    { start: "2027-02-01", end: null, title: "later" },
  ];
  assert.deepEqual(L.upcoming(ev, "2027-01-10").map((e) => e.title), ["ends today", "today", "later"]);
});

test("formatRange shapes", () => {
  assert.equal(L.formatRange("2027-01-09", null), "Sat 9 Jan");
  assert.equal(L.formatRange("2027-01-12", "2027-01-15"), "12–15 Jan");
  assert.equal(L.formatRange("2027-01-30", "2027-02-02"), "30 Jan – 2 Feb");
});

test("toIcs escapes and ends the next day", () => {
  const ics = L.toIcs({ post: 5, title: "Market, Bergen; 2\n", start: "2026-01-09", end: null, city: "Bergen" }, "https://x/");
  assert.match(ics, /SUMMARY:Market\\, Bergen\\; 2\\n\r\n/);
  assert.match(ics, /DTEND;VALUE=DATE:20260110\r\n/);
  assert.match(ics, /UID:5-2026-01-09@saves/);
  assert.ok(ics.endsWith("END:VCALENDAR\r\n"));
});

test("groupByWeek labels", () => {
  const g = L.groupByWeek([{ start: "2027-01-06" }, { start: "2027-01-12" }, { start: "2027-01-25" }], "2027-01-05");
  assert.deepEqual(g.map((x) => x.label), ["This week", "Next week", "Week of 25 Jan"]);
});

test("search folds accents and needs every term", () => {
  assert.deepEqual(L.searchPosts(index.posts, "cafe").map((p) => p.id), [10]);
  assert.deepEqual(L.searchPosts(index.posts, "CAFE bergen").map((p) => p.id), [10]);
  assert.deepEqual(L.searchPosts(index.posts, "cafe rome"), []);
});

test("chips: child boxes then country, then city, case merged", () => {
  const top = L.chips(index, 1, []);
  assert.deepEqual(top[0], { box: 2, value: "Norway", count: 2 });
  assert.deepEqual(top.slice(1).map((c) => [c.value, c.count]), [["Norway", 2], ["Italy", 1]]);
  const city = L.chips(index, 1, [{ field: "country", value: "norway" }]);
  assert.deepEqual(city.map((c) => [c.field, c.value, c.count]), [["city", "Bergen", 2]]);
});

test("status chips come before child boxes", () => {
  const idx = { ...index, boxes: [...index.boxes, { id: 5, name: "Series", type: "none", parent: 3, count: 1 }] };
  const c = L.chips(idx, 3, []);
  assert.equal(c[0].field, "status");
  assert.ok(c.findIndex((x) => x.box === 5) > c.findIndex((x) => x.field === "status"));
});

test("sortPosts by price puts missing prices last", () => {
  const ps = [{ id: 1, f: {} }, { id: 2, f: { price: "30" } }, { id: 3, f: { price: "9,5" } }];
  assert.deepEqual(L.sortPosts(ps, "price").map((p) => p.id), [3, 2, 1]);
});

test("todo lists", () => {
  assert.deepEqual(L.todoList(index, "watch").map((p) => p.id), [20]);
  assert.deepEqual(L.todoList(index, "read").map((p) => p.id), [30]); // no books type: resources still count
});

test("boxPosts includes descendants and the inbox", () => {
  assert.deepEqual(L.boxPosts(index, 1).map((p) => p.id), [10, 11, 12]);
  assert.deepEqual(L.boxPosts(index, "inbox").map((p) => p.id), [40]);
});

test("swatches and paths", () => {
  assert.deepEqual(L.swatches("#abc, red, #a1b2c3, #12"), ["#abc", "#a1b2c3"]);
  const p = [{ field: "city", value: "Rome, Italy: old" }];
  assert.deepEqual(L.parsePath(L.pathString(p)), p);
});

test("todayIn uses Oslo time", () => {
  assert.equal(L.todayIn("Europe/Oslo", new Date("2027-01-09T23:30:00Z")), "2027-01-10");
});

test("tags filter like any other field and the chips skip tags every post has", () => {
  const posts = [
    { id: 1, saved: 3, boxes: [], f: {}, t: ["wine", "bergen"], s: "" },
    { id: 2, saved: 2, boxes: [], f: {}, t: ["wine", "cosy"], s: "" },
    { id: 3, saved: 1, boxes: [], f: {}, s: "" },
  ];
  assert.deepEqual(L.postsWithTag(posts, "wine").map((p) => p.id), [1, 2]);
  assert.deepEqual(L.applyPath(posts, [{ field: "tag", value: "cosy" }]).map((p) => p.id), [2]);
  const chips = L.tagChips(posts);
  assert.equal(chips[0].value, "wine"); assert.equal(chips[0].count, 2);
  assert.deepEqual(L.tagChips(L.postsWithTag(posts, "wine"), [{ field: "tag", value: "wine" }]).map((c) => c.value).sort(), ["bergen", "cosy"]);
  assert.deepEqual(L.tagChips([posts[0]]).map((c) => c.value), ["bergen", "wine"]);
});

test("near me sorts pinned posts by distance and formats it", () => {
  const posts = [
    { id: 1, f: { lat: 45.48, lon: 9.22 } },
    { id: 2, f: {} },
    { id: 3, f: { lat: 45.465, lon: 9.19 } },
  ];
  const out = L.nearSort(posts, { lat: 45.4642, lon: 9.19 });
  assert.deepEqual(out.map((x) => x.post.id), [3, 1, 2]);
  assert.equal(out[2].km, null);
  assert.equal(L.formatDistance(0.347), "350 m");
  assert.equal(L.formatDistance(3.21), "3.2 km");
  assert.equal(L.formatDistance(42.4), "42 km");
});

test("trip shortlist puts want to go first and closed last", () => {
  const p = (id, status) => ({ id, f: { status } });
  const out = L.tripOrder([p(1, "closed"), p(2, "been"), p(3, ""), p(4, "Want to go"), p(5, "not for me")]);
  assert.deepEqual(out.map((x) => x.id), [4, 3, 2, 5, 1]);
});

test("filters beside search", () => {
  const idx = {
    types: { places: { label: "Places" }, films_tv: { label: "Films" }, none: { label: "None" } },
    boxes: [{ id: 1, name: "Places", type: "places", parent: null }, { id: 2, name: "Milan", type: "none", parent: 1 },
      { id: 3, name: "Watch", type: "films_tv", parent: null }],
    posts: [
      { id: 10, boxes: [2], f: { city: "Milan", status: "want to go" }, saved: 1766000000 },
      { id: 11, boxes: [1], f: { city: "Rome", status: "been" }, saved: 1700000000 },
      { id: 12, boxes: [3], f: { status: "to watch" }, saved: 1766000000000 },
    ],
  };
  const ids = (f) => L.filterPosts(idx, idx.posts, f).map((p) => p.id);
  assert.deepEqual(ids({ type: "places" }), [10, 11]);
  assert.deepEqual(ids({ box: "1" }), [10, 11]);
  assert.deepEqual(ids({ city: "milan" }), [10]);
  assert.deepEqual(ids({ status: "to watch" }), [12]);
  assert.deepEqual(ids({ year: "2025" }), [10, 12]);
  const o = L.filterOptions(idx);
  assert.deepEqual(o.cities, ["Milan", "Rome"]);
  assert.deepEqual(o.years, ["2025", "2023"]);
  assert.equal(L.boxPathName(idx, 2), "Places › Milan");
});

test("phone taps: queue, pending, shown status, answered doubts", () => {
  const a = L.newTap("status", 7, { v: "been" }, 1_000_000);
  const b = L.newTap("right", 8, { f: 3 }, 2_000_000);
  assert.equal(a.t, 1000);
  assert.equal(a.sent, false);
  assert.deepEqual(L.pendingTaps([a, b], 1000).map((t) => t.k), ["right"]);
  assert.deepEqual(L.pendingTaps([a, { k: "evil", t: 9999 }], 0).map((t) => t.k), ["status"]);
  assert.deepEqual(L.shownStatus([a], 7, "want to go"), { value: "been", waiting: true });
  assert.deepEqual(L.shownStatus([], 7, "want to go"), { value: "want to go", waiting: false });
  const later = L.newTap("status", 7, { v: "loved" }, 3_000_000);
  assert.equal(L.shownStatus([later, a], 7, "").value, "loved");
  assert.deepEqual(L.openFlags([{ id: 3 }, { id: 4 }], [b]).map((f) => f.id), [4]);
  assert.equal(L.newTap("wrong", 1, { v: "x".repeat(300) }).v.length, 200);
});

test("tileFor: by box name, then by type, else null", () => {
  assert.equal(L.tileFor("films_tv"), "films");
  assert.equal(L.tileFor("books"), "books");
  assert.equal(L.tileFor("games", "Videogames"), "videogames");
  assert.equal(L.tileFor("diy", "DIY ideas and tutorials"), "diy");
  assert.equal(L.tileFor("resources", "AI"), "ai");
  assert.equal(L.tileFor("resources", " Study  Resources "), "study");
  assert.equal(L.tileFor("none", "Art inspiration"), "art");
  assert.equal(L.tileFor("resources", "constructor"), null);
  assert.equal(L.tileFor("recipes"), "food");
  assert.equal(L.tileFor("tattoo_artists"), "tattoo");
  assert.equal(L.tileFor("resources"), null);
  assert.equal(L.tileFor(undefined), null);
});

test("layoutFor: posters, photos or rows", () => {
  assert.equal(L.layoutFor("films_tv"), "poster");
  assert.equal(L.layoutFor("podcasts"), "poster");
  assert.equal(L.layoutFor("recipes"), "photo");
  assert.equal(L.layoutFor("shopping"), "photo");
  assert.equal(L.layoutFor("places"), "list");
  assert.equal(L.layoutFor("none"), "list");
});

test("mapBox: first top box with a map, null when none", () => {
  assert.equal(L.mapBox(index), 1);
  assert.equal(L.mapBox({ ...index, boxes: index.boxes.filter((b) => b.id !== 1 && b.id !== 2) }), null);
});

test("tabFor: lights the right tab", () => {
  assert.equal(L.tabFor("#/", 1), "home");
  assert.equal(L.tabFor("", 1), "home");
  assert.equal(L.tabFor("#/search?q=x", 1), "search");
  assert.equal(L.tabFor("#/tag/yoga", 1), "search");
  assert.equal(L.tabFor("#/box/inbox", 1), "tosort");
  assert.equal(L.tabFor("#/map/1?path=", 1), "map");
  assert.equal(L.tabFor("#/map/7", 1), "");
  assert.equal(L.tabFor("#/card/5", 1), "");
});

test("pictures: the fetched cover first, then the post's own picture", () => {
  assert.deepEqual(L.pictures({ sc: "ABC", cv: "ABC-c17" }), ["thumbs/ABC-c17.webp", "thumbs/ABC.webp"]);
  assert.deepEqual(L.pictures({ sc: "ABC" }), ["thumbs/ABC.webp"]);
});
