"""Fixed filing rules the person asked for (2026-12-21).

1. Posts by the shops in SHOP_AUTHORS (example_shop_one, example_shop_two) go into your Shopping box, read or not.
2. Gift guides ("gift guide of 18 Brutalist-themed gifts", "idee regalo") go into your Shopping box.
3. Shopping posts that say "handmade" (in the caption, Claude's summary, the tags or the products) go into
   Shopping > Handmade too. ensure_boxes() makes Handmade once, like Profumi.
4. Posts by example_news are articles or podcasts: once read, a podcast goes into Podcasts, anything else into your
   Books and articles box.
5. Wineries, distilleries, breweries and other food makers you can visit go into Altri posti > Other food places
   (box_setup.json makes that box), not Restaurants or Shops.
6. Every tattoo post also goes into Art inspiration > Tattoos (box_setup.json makes that box). It stays in the
   tattoo artists box and every other box it is in.
7. A post that names a physical shop in Europe ("a design shop in Barcelona", "visit our store in Oslo") also goes
   into Altri posti > Shops, and into the city's box when there is one (Barcellonazione). It stays in Shopping.
   Empty place fields (name, category, city, country) are filled, so the address check looks the shop up.
8. Posts read as recipes go into your Food and recipes box too. If you have no recipes box at all,
   ensure_boxes() makes "Food and recipes".

"Your Shopping box" is the top box whose type is Shopping (the one with the most posts, if there are several);
"your Books and articles box" is the same for the Books type.

file_one() runs just after a post is read, and backfill() at app start. Both use only what the app already saved,
so they make no Claude call and no Instagram request:
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- a post you took out of a box is never put back there;
- a post the app had filed by itself into a box of the wrong kind is taken out of that box (rules 1, 2 and 4: a
  box of another type; rule 5: Restaurants or Shops). Boxes you or Instagram filed it into stay as they are;
- everything it does goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import re
import sqlite3

from . import db as D
from . import profumi as PF

SHOP_AUTHORS = ("example_shop_one", "example_shop_two")
ARTICLE_AUTHORS = ("example_news",)
HANDMADE_BOX = "Handmade"
HANDMADE_MARK = "handmade:made"
FOOD_PLACES_BOX = "Other food places"
FOOD_PLACES_PARENT = "Altri posti"
FOOD_BOX = "Food and recipes"
SHOPS_BOX = "Shops"
TATTOOS_BOX = "Tattoos"
TATTOOS_PARENT = "Art inspiration"
NOT_FOR_FOOD_MAKERS = ("restaurants", "shops")  # sibling boxes a winery is taken out of, when the app put it there

GIFT_GUIDE = re.compile(
    r"\b(?:gift[- ]?guides?|gift (?:ideas?|lists?|picks|edit)|gifts? for (?:him|her|them|everyone|men|women|kids|"
    r"the home|friends|mom|mum|dad)|christmas gifts?|holiday gifts?|stocking (?:stuffers|fillers)|"
    r"guida (?:ai |dei )?regali|idee regalo|regali di natale|gaveideer|julegave(?:r|ideer|tips)?|"
    r"id[ée]es? cadeaux?|geschenkideen)\b", re.IGNORECASE)
HANDMADE = re.compile(r"\b(?:hand[- ]?made|hand[- ]?crafted|fatt[oaie] a mano|h[åa]ndlag(?:et|de)|"
                      r"fait main)\b", re.IGNORECASE)
FOOD_MAKER = re.compile(
    r"\b(?:winer(?:y|ies)|vineyards?|wine (?:estates?|cellars?|farms?|tastings?|producers?)|wine ?makers?|"
    r"wine ?making|vignerons?|cantin[ae]|vignet[oi]|vignaiol[oaie]|viticolt(?:ore|ori|rice|rici)|"
    r"distiller(?:y|ies)|distillerie?a?|gin distiller(?:y|ies)|brewer(?:y|ies)|micro ?brewer(?:y|ies)|"
    r"birrifici?o?|cider(?:y|ies)|sidrer(?:ia|ie)|meader(?:y|ies)|sake brewer(?:y|ies)|caseifici?o?|"
    r"cheese ?makers?|creamer(?:y|ies)|acetai[ae]|frantoi?o?|oleifici?o?|olive oil (?:mills?|farms?|producers?)|"
    r"vingård(?:er)?|bryggeri(?:er)?|destilleri(?:er)?)\b", re.IGNORECASE)

TATTOO = re.compile(r"\b(?:tattoos?|tattooed|tattooing|tattoo ?artists?|tatuagg(?:io|i)|tatuat[oaie]|tatuat(?:ore|ori|rice)|"
                    r"tatover(?:ing|inger|er|t)|flash (?:sheets?|designs?)|fine ?line ink)\b", re.IGNORECASE)
# A physical shop: a shop word that means a place you walk into, or a street address.
PHYSICAL_SHOP = re.compile(
    r"\b(?:boutiques?|showrooms?|concept ?stores?|flagship(?: stores?)?|brick[- ]and[- ]mortar|"
    r"physical (?:shops?|stores?)|(?:design|vintage|second[- ]hand|ceramics?|furniture|book|record|interior|"
    r"homeware|plant|flower) (?:shops?|stores?)|(?:shops?|stores?) (?:in|at) "
    r"(?!(?:the |my |our )?(?:bio|link|online|website|stories|story|profile|webshop))|"
    r"our (?:shop|store|space|showroom)|visit (?:us|our|the) (?:shop|store|showroom|boutique|space)|"
    r"come (?:visit|by|say hi)|opening hours|orari(?:o)? (?:di )?apertura|negozi[oe]?|botteg[ae]|tiendas?|botigues|"
    r"botiga|butikk(?:en)?|butik(?:ken)?|magasin|laden|ladengesch[aä]ft|"
    r"supermarkets?|super ?markets?|hypermarkets?|minimarkets?|supermercat[oi]|ipermercat[oi]|grocer(?:y|ies)|"
    r"grocery (?:stores?|shops?)|food (?:markets?|halls?|stores?)|alimentari|delicatessen|delis?|"
    r"supermercados?|supermarked(?:et)?|matbutikk|dagligvare(?:butikk)?|market halls?|covered markets?|"
    r"mercato (?:di|coperto|centrale|rionale)|mercat de|flea markets?|"
    r"(?:branch(?:es)?|outlets?) (?:in|at)|(?:now )?open(?:ed|s)? (?:in|at)|new opening|"
    r"(?:souvenir|gift|local|independent|little|small|family[- ]run|corner|museum) (?:shops?|stores?)|"
    r"(?:shops?|stores?|boutiques?) (?:called|named)|negozio di souvenir|selling (?:\w+ ){0,3}souvenirs)\b"
    r"|\b(?:carrer|calle|avinguda|avenida|rue|strasse|stra[sß]e|gade|gata|gatan|ulica|pla[cç]a|plaza|piazza|"
    r"corso|viale)\s+(?:de |del |d'|de la |dei |della )?[A-ZÀ-Ý]", re.IGNORECASE)

# -- the boxes ------------------------------------------------------------------------------------------------

def _off_boxes(conn) -> set[int]:
    return D.left_alone_boxes(conn) | D.hidden_boxes(conn)


def _biggest_top(conn, type_: str) -> int | None:
    off = _off_boxes(conn)
    tops = [r[0] for r in conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND type = ? ORDER BY id",
                                       (type_,)) if r[0] not in off]
    if not tops:
        return None
    size = lambda cid: len(D.posts_in_boxes(conn, D.descendant_ids(conn, cid)))
    return max(tops, key=lambda cid: (size(cid), -cid))


def shopping_box(conn: sqlite3.Connection) -> int | None:
    """Your top Shopping box, if there is one that is not left alone or hidden."""
    return _biggest_top(conn, "shopping")


def articles_box(conn: sqlite3.Connection) -> int | None:
    """Your top Books and articles box, if there is one that is not left alone or hidden."""
    return _biggest_top(conn, "books")


def podcasts_box(conn: sqlite3.Connection) -> int | None:
    from . import podcasts
    box = podcasts.podcasts_box(conn)
    return None if box is None or box in _off_boxes(conn) else box


def handmade_box(conn: sqlite3.Connection) -> int | None:
    """The Handmade box inside a Shopping box, if it exists and is not left alone or hidden."""
    off = _off_boxes(conn)
    for r in conn.execute("SELECT id, parent_id FROM collections WHERE name = ? COLLATE NOCASE ORDER BY id",
                          (HANDMADE_BOX,)).fetchall():
        if r[0] not in off and r[1] is not None and D.effective_type(conn, r[0]) == "shopping":
            return r[0]
    return None


def food_places_box(conn: sqlite3.Connection) -> int | None:
    """Other food places, if it exists as a Places box and is not left alone or hidden."""
    off = _off_boxes(conn)
    for (cid,) in conn.execute("SELECT id FROM collections WHERE name = ? COLLATE NOCASE ORDER BY id",
                               (FOOD_PLACES_BOX,)).fetchall():
        if cid not in off and D.effective_type(conn, cid) == "places":
            return cid
    return None


def tattoos_box(conn: sqlite3.Connection) -> int | None:
    """Art inspiration > Tattoos, if it exists and is not left alone or hidden."""
    off = _off_boxes(conn)
    for cid, parent in conn.execute("SELECT id, parent_id FROM collections WHERE name = ? COLLATE NOCASE ORDER BY id",
                                    (TATTOOS_BOX,)).fetchall():
        p = D.get_collection(conn, parent) if parent else None
        if cid not in off and p is not None and " ".join(p["name"].split()).casefold() == TATTOOS_PARENT.casefold():
            return cid
    return None


def food_box(conn: sqlite3.Connection) -> int | None:
    """Your top Food and recipes box (type recipes), if there is one that is not left alone or hidden."""
    return _biggest_top(conn, "recipes")


def shops_box(conn: sqlite3.Connection) -> int | None:
    """Altri posti > Shops (or Altri posti itself when it has no Shops box), if not left alone or hidden."""
    off = _off_boxes(conn)
    top = next((r[0] for r in conn.execute("SELECT id, name FROM collections WHERE parent_id IS NULL ORDER BY id")
                if " ".join((r[1] or "").split()).casefold() == FOOD_PLACES_PARENT.casefold()), None)
    if top is None or top in off or D.effective_type(conn, top) != "places":
        return None
    shops = next((r[0] for r in conn.execute("SELECT id, name FROM collections WHERE parent_id = ? ORDER BY id", (top,))
                  if (r[1] or "").strip().casefold() == SHOPS_BOX.casefold()), None)
    if shops is not None:
        return None if shops in off else shops
    return top


def city_box(conn: sqlite3.Connection, place: dict) -> int | None:
    """The box inside Altri posti that is about this city (or this country, when no city box fits)."""
    from . import about as AB
    from .europe import norm
    top = shops_box(conn)
    if top is None:
        return None
    root = D.ancestors(conn, top)[0]["id"]
    off = _off_boxes(conn)
    by_country = None
    for cid in D.descendant_ids(conn, root):
        ab = AB.get_about(conn, cid) if cid not in off else None
        if not ab:
            continue
        if place["city"] and norm(ab.get("city")) == norm(place["city"]):
            return cid
        if not ab.get("city") and AB.country_key(ab.get("country")) == AB.country_key(place["country"]):
            by_country = by_country or cid
    return by_country


def ensure_boxes(conn: sqlite3.Connection) -> int | None:
    """Make Handmade inside the Shopping box, once, and Food and recipes when you have no recipes box at all.
    Returns Handmade's id, or None. (Other food places and Tattoos are made by box_setup.json.)"""
    conn.execute("CREATE TABLE IF NOT EXISTS setup_made (name TEXT PRIMARY KEY)")
    _ensure_food_box(conn)
    have = handmade_box(conn)
    if have is not None:
        return have
    if conn.execute("SELECT 1 FROM setup_made WHERE name = ?", (HANDMADE_MARK,)).fetchone():
        return None  # made before, then renamed, moved or deleted by you: not made again
    parent = shopping_box(conn)
    if parent is None:
        return None  # no Shopping box yet: try again next start
    cid = D.create_subbox(conn, parent, HANDMADE_BOX)
    D.set_collection_type(conn, cid, "shopping")
    with conn:
        conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (HANDMADE_MARK,))
    return cid


def _ensure_food_box(conn) -> int | None:
    """A top Food and recipes box, once, when no box of type recipes exists (a hidden or left-alone one counts: you
    chose that) and no box is called Food and recipes. Made once only: if you merged it into another box, renamed
    it or deleted it, it is not made again (it was made again at every start and offered for merging again)."""
    if conn.execute("SELECT 1 FROM setup_made WHERE name = ?", (FOOD_BOX.casefold(),)).fetchone():
        return None
    if any(D.effective_type(conn, r[0]) == "recipes" for r in conn.execute("SELECT id FROM collections")):
        return None
    if conn.execute("SELECT 1 FROM collections WHERE name = ? COLLATE NOCASE", (FOOD_BOX,)).fetchone():
        return None
    from .names import sibling_with_same_name
    if sibling_with_same_name(conn, FOOD_BOX, None):
        return None
    cid = D.create_box(conn, FOOD_BOX, "recipes")
    with conn:
        conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (FOOD_BOX.casefold(),))
    return cid


# -- what a post is -------------------------------------------------------------------------------------------

def _author(conn, pid: int) -> str:
    row = conn.execute("SELECT author FROM posts WHERE id = ?", (pid,)).fetchone()
    return (row[0] or "").strip().lstrip("@").casefold() if row else ""


def _read(conn, pid: int) -> bool:
    return conn.execute("SELECT 1 FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone() is not None


def _read_type(conn, pid: int) -> str:
    row = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
    return (row[0] or "") if row else ""


def _says(conn, pid: int, pattern: re.Pattern) -> bool:
    """Claude's own words say it. The caption, transcript and screen text count only when there is no summary."""
    own, _prods, other = PF._texts(conn, pid)
    if any(pattern.search(t or "") for t in own):
        return True
    return not (own and own[0].strip()) and any(pattern.search(t or "") for t in other)


def is_gift_guide(conn: sqlite3.Connection, pid: int) -> bool:
    return _read(conn, pid) and _says(conn, pid, GIFT_GUIDE)


def is_handmade(conn: sqlite3.Connection, pid: int) -> bool:
    """"handmade" in the caption, Claude's summary, the tags, the card fields or the products."""
    own, prods, other = PF._texts(conn, pid)
    return any(HANDMADE.search(t or "") for t in own + prods + other)


def is_food_maker(conn: sqlite3.Connection, pid: int) -> bool:
    """A winery, distillery, brewery, cheese maker... A bottle to buy (read as Shopping) or a recipe stays out."""
    return _read(conn, pid) and _read_type(conn, pid) not in ("shopping", "recipes") and _says(conn, pid, FOOD_MAKER)


def is_tattoo(conn: sqlite3.Connection, pid: int) -> bool:
    """Read as a tattoo artist post, in a tattoo artists box, or Claude's own words say tattoo."""
    if _read_type(conn, pid) == "tattoo_artists":
        return True
    if any(D.effective_type(conn, cid) == "tattoo_artists" for (cid,) in
           conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,)).fetchall()):
        return True
    return _read(conn, pid) and _says(conn, pid, TATTOO)


def physical_shop_in_europe(conn: sqlite3.Connection, pid: int) -> dict | None:
    """{"city", "country"} when one saved text (Claude's summary or fields, the caption, the transcript or the screen
    text) names a physical shop and a European city or country. None otherwise."""
    if not _read(conn, pid):
        return None
    from .europe import find_place
    own, _prods, other = PF._texts(conn, pid)
    for t in own + other:
        if not t:
            continue
        place = find_place(t)
        if place and (PHYSICAL_SHOP.search(t) or _city_shop(t, place)):
            return place
    return None


def _city_shop(text: str, place: dict) -> bool:
    """"A Vienna shop", "a Barcellona boutique": the city's name right before a shop word."""
    from .europe import names_of, norm
    t = norm(text)
    return any(re.search(r"\b" + re.escape(n) + r" (?:shops?|stores?|boutiques?|supermarkets?)\b", t)
               for n in names_of(place["city"]))


# -- filing ---------------------------------------------------------------------------------------------------

def _off_posts(conn: sqlite3.Connection) -> set[int]:
    """Posts never looked at: in a Leave alone or hidden box, merged as a duplicate, or let go."""
    off = _off_boxes(conn)
    skip = {pid for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections") if cid in off}
    skip |= {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    skip |= {r[0] for r in conn.execute("SELECT post_id FROM post_marks WHERE mark = 'let_go'")}
    return skip


def _in_tree(conn, pid: int, box: int) -> bool:
    tree = D.descendant_ids(conn, box)
    return conn.execute(f"SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id IN "
                        f"({','.join('?' * len(tree))})", (pid, *tree)).fetchone() is not None


def _add(conn, pid: int, box: int) -> bool:
    from .bulk import record_auto, was_taken_out
    if was_taken_out(conn, pid, box) or _in_tree(conn, pid, box):
        return False
    if D.add_to_box(conn, pid, box, how="auto"):
        record_auto(conn, pid, box)
        return True
    return False


def _take_out_of_wrong_auto_boxes(conn, pid: int, keep: set[int], wrong) -> int:
    """Take the post out of boxes the app filed it into by itself where wrong(box id) is True and the box is not
    in keep. Undoable from the day's "Auto-filed" batch. Returns how many boxes it left."""
    from .bulk import _append, _auto_batch
    n = 0
    for (cid,) in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ? AND how = 'auto'",
                               (pid,)).fetchall():
        if cid in keep or not wrong(cid):
            continue
        D.remove_from_box(conn, pid, cid)  # remembered, so auto-filing does not put it back there
        _append(conn, _auto_batch(conn), [{"op": "remove", "post": pid, "box": cid, "how": "auto"}])
        n += 1
    return n


def _file_typed(conn, pid: int, box: int, types: tuple[str, ...]) -> bool:
    """Into box, and out of the boxes of another type the app had put it in."""
    added = _add(conn, pid, box)
    if _in_tree(conn, pid, box):
        _take_out_of_wrong_auto_boxes(conn, pid, set(D.descendant_ids(conn, box)),
                                      lambda cid: D.effective_type(conn, cid) not in types)
    return added


def _shop_post(conn, pid: int, boxes: dict) -> bool:
    if boxes["shop"] is None or not (_author(conn, pid) in SHOP_AUTHORS or is_gift_guide(conn, pid)):
        return False
    return _file_typed(conn, pid, boxes["shop"], ("shopping",))


def _handmade_post(conn, pid: int, boxes: dict) -> bool:
    if boxes["hand"] is None or not PF._is_shopping(conn, pid) or not is_handmade(conn, pid):
        return False
    return _add(conn, pid, boxes["hand"])


def _article_post(conn, pid: int, boxes: dict) -> bool:
    if _author(conn, pid) not in ARTICLE_AUTHORS or not _read(conn, pid):
        return False  # unread: we don't know yet whether it is an article or a podcast
    from . import podcasts
    box = boxes["pods"] if podcasts.is_podcast_post(conn, pid) else boxes["articles"]
    if box is None:
        return False
    return _file_typed(conn, pid, box, ("books", "podcasts"))


def _food_place_post(conn, pid: int, boxes: dict) -> bool:
    box = boxes["food"]
    if box is None or not is_food_maker(conn, pid):
        return False
    added = _add(conn, pid, box)
    if _in_tree(conn, pid, box):
        parent = D.get_collection(conn, box)["parent_id"]
        siblings = {c for c, n in conn.execute("SELECT id, name FROM collections WHERE parent_id IS ?", (parent,))
                    if (n or "").strip().casefold() in NOT_FOR_FOOD_MAKERS}
        _take_out_of_wrong_auto_boxes(conn, pid, set(), lambda cid: cid in siblings)
    return added


def _tattoo_post(conn, pid: int, boxes: dict) -> bool:
    if boxes["tattoos"] is None or not is_tattoo(conn, pid):
        return False
    return _add(conn, pid, boxes["tattoos"])  # next to the boxes it is in; nothing is taken out


def _eu_shop_post(conn, pid: int, boxes: dict) -> bool:
    box = boxes["shops"]
    if box is None:
        return False
    place = physical_shop_in_europe(conn, pid)
    if place is None:
        return False
    added = _add(conn, pid, box)
    city = city_box(conn, place)
    if city is not None and city != box:
        added = _add(conn, pid, city) or added
    if _in_tree(conn, pid, D.ancestors(conn, box)[0]["id"]):
        _fill_place_fields(conn, pid, place)
    return added


def _fill_place_fields(conn, pid: int, place: dict) -> None:
    """Fill the empty place fields, so the address check can look the shop up. Fields you typed are never touched."""
    from .cards import get_card, save_card
    card = get_card(conn, pid)
    f = dict(card["fields"])
    new = {"name": f.get("shop") or f.get("brand") or "", "category": "shop", "city": place["city"],
           "country": place["country"]}
    filled = {k: v for k, v in new.items() if v and not str(f.get(k) or "").strip()}
    if filled:
        save_card(conn, pid, fields={**f, **filled}, sources={k: "ai" for k in filled})


def _food_post(conn, pid: int, boxes: dict) -> bool:
    if boxes["recipes"] is None or _read_type(conn, pid) != "recipes":
        return False
    if any(D.effective_type(conn, cid) == "recipes" for (cid,) in
           conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,)).fetchall()):
        return False  # already in a recipes box of yours
    return _add(conn, pid, boxes["recipes"])


RULES = (_shop_post, _article_post, _handmade_post, _food_place_post, _tattoo_post, _eu_shop_post, _food_post)  # Handmade after Shopping, on purpose


def _boxes(conn) -> dict:
    return {"shop": shopping_box(conn), "hand": handmade_box(conn), "articles": articles_box(conn),
            "pods": podcasts_box(conn), "food": food_places_box(conn), "tattoos": tattoos_box(conn),
            "shops": shops_box(conn), "recipes": food_box(conn)}


def file_one(conn: sqlite3.Connection, pid: int) -> int:
    """Just read: apply every rule to one post. Returns how many boxes it was added to."""
    if pid in _off_posts(conn):
        return 0
    boxes = _boxes(conn)
    return sum(rule(conn, pid, boxes) for rule in RULES)


def backfill(conn: sqlite3.Connection) -> int:
    """Apply every rule to the posts already in the library. Returns how many box additions it made."""
    boxes = _boxes(conn)
    if all(b is None for b in boxes.values()):
        return 0
    skip = _off_posts(conn)
    authors = SHOP_AUTHORS + ARTICLE_AUTHORS
    pids = {r[0] for r in conn.execute(
        f"SELECT id FROM posts WHERE lower(ltrim(trim(author), '@')) IN ({','.join('?' * len(authors))})", authors)}
    pids |= {r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'done'")}
    pids |= {r[0] for r in conn.execute("SELECT post_id FROM post_collections")}  # tattoo artists boxes, unread
    return sum(file_one_unchecked(conn, pid, boxes) for pid in sorted(pids - skip))


def file_one_unchecked(conn, pid: int, boxes: dict) -> int:
    return sum(rule(conn, pid, boxes) for rule in RULES)
