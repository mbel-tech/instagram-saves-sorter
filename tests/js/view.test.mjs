import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// view.js runs in a browser page; here it only defines globalThis.SavesView (it starts itself when a document exists).
new Function(readFileSync(new URL("../../sorter/dashboard/phone/view.js", import.meta.url), "utf8"))();
const V = globalThis.SavesView;

const posts = [
  { id: 1, title: "Alien", type: "films_tv", kind: "Movies", status: "to watch", statuses: ["to watch", "watched"] },
  { id: 2, title: "Shogun", type: "films_tv", kind: "TV series", status: "watched", statuses: ["to watch", "watched"] },
  { id: 3, title: "Dune", type: "books", kind: "Books", status: "to read", statuses: ["to read", "read"] },
];

test("filterPosts by kind and status", () => {
  assert.deepEqual(V.filterPosts(posts, "All", "").map((p) => p.id), [1, 2, 3]);
  assert.deepEqual(V.filterPosts(posts, "Movies", "").map((p) => p.id), [1]);
  assert.deepEqual(V.filterPosts(posts, "All", "watched").map((p) => p.id), [2]);
  assert.deepEqual(V.filterPosts(posts, "Books", "to read").map((p) => p.id), [3]);
});

test("chipsFor: Media gets kind chips, statuses follow the kind", () => {
  const media = { id: "media", view: "list", posts };
  assert.deepEqual(V.chipsFor(media, "All").kinds, ["All", "Movies", "TV series", "Books", "Videogames", "Podcasts"]);
  assert.deepEqual(V.chipsFor(media, "Books").statuses, ["to read", "read"]);
  assert.deepEqual(V.chipsFor({ id: "places", view: "map", posts: [] }, "All").kinds, []);
});

test("tapUrl", () => {
  assert.equal(V.tapUrl("status", { id: 7 }, "to watch"), "savestap://status/7/to%20watch");
  assert.equal(V.tapUrl("letgo", { id: 7 }), "savestap://letgo/7");
  assert.equal(V.tapUrl("keep", { id: 12 }), "savestap://keep/12");
});

test("todo status means each post's first status (to watch, to read)", () => {
  assert.deepEqual(V.filterPosts(posts, "All", "todo").map((p) => p.id), [1, 3]);
});

test("todo also shows posts with no status yet", () => {
  const more = [...posts, { id: 4, title: "New", type: "films_tv", kind: "Movies", statuses: ["to watch", "watched"] }];
  assert.deepEqual(V.filterPosts(more, "All", "todo").map((p) => p.id), [1, 3, 4]);
});

test("swipeAction: far enough sideways answers, up and down never does", () => {
  assert.equal(V.swipeAction(120, 10), "yes");
  assert.equal(V.swipeAction(-120, 10), "skip");
  assert.equal(V.swipeAction(60, 0), null);
  assert.equal(V.swipeAction(100, 140), null);
});

test("tapUrl for the To sort deck", () => {
  assert.equal(V.tapUrl("file", { id: 7 }, 12), "savestap://file/7/12");
  assert.equal(V.tapUrl("sortignore", { id: 7 }), "savestap://sortignore/7");
  assert.equal(V.tapUrl("undo", { id: 7 }), "savestap://undo/7");
});
