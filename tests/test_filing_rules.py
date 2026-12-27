"""Fixed filing rules (sorter/filing_rules.py): shops and gift guides into Shopping, a Handmade sub-box, example_news
into Books and articles or Podcasts, wineries into Altri posti > Other food places. No Claude call, no Instagram
request, and posts in Leave alone or hidden boxes are never touched."""
import pytest

from sorter import box_setup as BS, bulk, db as D, filing_rules as FR, products as PR
from sorter.cards import save_card
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    boxes["Shopping"] = D.create_box(conn, "Shopping", "shopping")
    return conn, ids, boxes


def _author(conn, pid, name):
    with conn:
        conn.execute("UPDATE posts SET author = ? WHERE id = ?", (name, pid))


def _read(conn, pid, stype="none", summary="", tags="", caption=""):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', ?)",
                 (pid, stype))
    conn.commit()
    save_card(conn, pid, fields={}, summary=summary, tags=tags)
    if caption:
        conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                     "read_at INTEGER)")
        conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption) VALUES (?, ?)", (pid, caption))
        conn.commit()


def _in(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def _auto(conn, pid, cid):
    D.add_to_box(conn, pid, cid, how="auto")
    bulk.record_auto(conn, pid, cid)


# -- shops -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["example_shop_one", "example_shop_two", "@Example_shop_two"])
def test_shop_posts_go_into_shopping_even_unread(tmp_path, export_data, monkeypatch, name):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]  # in To sort, not read yet
    _author(conn, pid, name)
    assert FR.backfill(conn) == 1 and _in(conn, pid, boxes["Shopping"])
    assert FR.backfill(conn) == 0  # cheap to run again


def test_a_shop_post_leaves_a_wrong_box_the_app_chose_but_not_yours(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    art = D.create_box(conn, "Art", "none")
    places = D.create_box(conn, "Altri posti", "places")
    pid = ids["DEF456"]  # yours: Workouts and Cafés from Instagram
    _author(conn, pid, "example_shop_one")
    D.add_to_box(conn, pid, places, how="auto")  # filed by the app on an earlier day
    D.add_to_box(conn, pid, art, how="auto")
    assert FR.file_one(conn, pid) == 1
    assert _in(conn, pid, boxes["Shopping"]) and not _in(conn, pid, places) and not _in(conn, pid, art)
    assert _in(conn, pid, boxes["Workouts"]) and _in(conn, pid, boxes["Cafés"])  # Instagram's filing stays
    batch = bulk.auto_filed(conn)[2]
    bulk.undo(conn, batch["id"], backup=False)
    assert _in(conn, pid, places) and _in(conn, pid, art) and not _in(conn, pid, boxes["Shopping"])


def test_a_post_you_took_out_of_shopping_stays_out(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _author(conn, pid, "example_shop_two")
    FR.backfill(conn)
    D.remove_from_box(conn, pid, boxes["Shopping"])
    assert FR.backfill(conn) == 0 and not _in(conn, pid, boxes["Shopping"])


# -- gift guides -----------------------------------------------------------------------------------------------

def test_gift_guides_go_into_shopping(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    guide, plain, it = ids["GHI789"], ids["ABC123"], ids["DEF456"]
    _read(conn, guide, stype="furniture", summary="A gift guide of 18 Brutalist-themed gifts for design lovers.")
    _read(conn, plain, stype="workouts", summary="A leg workout.", caption="Perfect gift for him!")
    _read(conn, it, caption="Le mie idee regalo per Natale")  # no summary yet: the caption counts
    assert FR.file_one(conn, guide) == 1 and _in(conn, guide, boxes["Shopping"])
    assert FR.file_one(conn, plain) == 0
    assert FR.file_one(conn, it) == 1


# -- Handmade --------------------------------------------------------------------------------------------------

def test_handmade_is_made_once_inside_shopping(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    cid = FR.ensure_boxes(conn)
    row = D.get_collection(conn, cid)
    assert row["name"] == "Handmade" and row["parent_id"] == boxes["Shopping"]
    assert D.effective_type(conn, cid) == "shopping" and FR.ensure_boxes(conn) == cid
    with conn:
        conn.execute("UPDATE collections SET name = 'Fatto a mano' WHERE id = ?", (cid,))
    assert FR.ensure_boxes(conn) is None  # renamed by you: not made again


def test_handmade_shopping_posts_go_into_handmade(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    hand = FR.ensure_boxes(conn)
    tagged, caption, product, other_type = ids["GHI789"], ids["DEF456"], ids["ABC123"], None
    _read(conn, tagged, stype="shopping", summary="Ceramic mugs.", tags="ceramics, handmade")
    _read(conn, caption, stype="shopping", summary="Linen bags.", caption="Tutto fatto a mano nel nostro studio")
    _read(conn, product, stype="diy", summary="How to sew a handmade bag.")  # DIY, not Shopping: stays out
    assert FR.file_one(conn, tagged) == 1 and _in(conn, tagged, hand)
    assert FR.file_one(conn, caption) == 1 and _in(conn, caption, hand)
    assert FR.file_one(conn, product) == 0
    with conn:
        conn.execute("DELETE FROM post_collections WHERE collection_id = ?", (hand,))
    assert FR.backfill(conn) == 2


def test_a_shop_post_saying_handmade_lands_in_shopping_and_handmade(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    hand = FR.ensure_boxes(conn)
    pid = ids["GHI789"]
    _author(conn, pid, "example_shop_one")
    _read(conn, pid, stype="none", summary="Prints from a small studio.")
    PR.save(conn, pid, [{"name": "Handmade linocut print", "looks_like": "print"}])
    assert FR.file_one(conn, pid) == 2 and _in(conn, pid, boxes["Shopping"]) and _in(conn, pid, hand)


# -- example_news ---------------------------------------------------------------------------------------------------

def test_example_news_goes_to_articles_or_podcasts_once_read(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    books = D.create_box(conn, "Da leggere", "books")
    pods = D.create_box(conn, "Podcasts", "podcasts")
    article, podcast = ids["GHI789"], ids["ABC123"]
    _author(conn, article, "example_news")
    _author(conn, podcast, "example_news")
    assert FR.backfill(conn) == 0  # not read yet: article or podcast is not known
    _read(conn, article, stype="books", summary="An article on Italian elections.")
    _read(conn, podcast, stype="resources", summary="A new episode of the Il Post podcast Morning.")
    _auto(conn, podcast, boxes["Shopping"])  # a wrong guess by the app
    assert FR.backfill(conn) == 2
    assert _in(conn, article, books) and not _in(conn, article, pods)
    assert _in(conn, podcast, pods) and not _in(conn, podcast, books) and not _in(conn, podcast, boxes["Shopping"])
    assert _in(conn, podcast, boxes["Workouts"])  # Instagram's filing stays


# -- Other food places -----------------------------------------------------------------------------------------

def _food_lib(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    places = D.create_box(conn, "Altri posti", "places")
    rest = D.create_subbox(conn, places, "Restaurants")
    milan = D.create_subbox(conn, places, "Milanazione")
    BS.create_missing(conn, BS.load_setup())
    food = FR.food_places_box(conn)
    return conn, ids, boxes, places, rest, milan, food


def test_other_food_places_is_made_inside_altri_posti(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, places, rest, milan, food = _food_lib(tmp_path, export_data, monkeypatch)
    assert food is not None and D.get_collection(conn, food)["parent_id"] == places


def test_wineries_go_into_other_food_places_not_restaurants(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, places, rest, milan, food = _food_lib(tmp_path, export_data, monkeypatch)
    winery, bottle, recipe = ids["GHI789"], ids["DEF456"], ids["ABC123"]
    _read(conn, winery, stype="places", summary="Cibotoday feature on Agnese Rostagno, a winemaker in Langhe.")
    _auto(conn, winery, rest)  # Claude had picked Restaurants
    _auto(conn, winery, milan)  # a city box is not the wrong kind: it stays
    _read(conn, bottle, stype="shopping", summary="A Barolo from a small winery, to buy online.")
    _read(conn, recipe, stype="recipes", summary="Risotto with wine from a local winery.")
    assert FR.file_one(conn, winery) == 1
    assert _in(conn, winery, food) and not _in(conn, winery, rest) and _in(conn, winery, milan)
    FR.file_one(conn, bottle)
    FR.file_one(conn, recipe)  # goes to Food and recipes (rule 8), not here
    assert not _in(conn, bottle, food) and not _in(conn, recipe, food)


@pytest.mark.parametrize("summary", ["A gin distillery in Oslo with tours.", "Una cantina in Valpolicella.",
                                     "A craft brewery in Copenhagen."])
def test_distilleries_breweries_and_cantine_count(tmp_path, export_data, monkeypatch, summary):
    conn, ids, boxes, places, rest, milan, food = _food_lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], stype="places", summary=summary)
    assert FR.file_one(conn, ids["GHI789"]) == 1


# -- Leave alone and hidden ------------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_posts_are_never_touched(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes, places, rest, milan, food = _food_lib(tmp_path, export_data, monkeypatch)
    hand = FR.ensure_boxes(conn)
    D.create_box(conn, "Da leggere", "books")  # Podcasts comes from box_setup.json
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]  # in Workouts
    _auto(conn, pid, rest)  # in another box too: still never looked at
    before = conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ? ORDER BY 1", (pid,)).fetchall()
    for author, stype, summary in [("example_shop_one", "shopping", "A handmade gift guide."),
                                   ("example_news", "books", "An article."),
                                   ("someone", "places", "A winery in Langhe.")]:
        _author(conn, pid, author)
        _read(conn, pid, stype=stype, summary=summary, tags="handmade")
        assert FR.file_one(conn, pid) == 0 and FR.backfill(conn) == 0
    after = conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ? ORDER BY 1", (pid,)).fetchall()
    assert before == after


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_a_left_alone_target_box_takes_nothing(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Shopping"], True)
    else:
        BS.hide_box(conn, boxes["Shopping"])
    pid = ids["GHI789"]
    _author(conn, pid, "example_shop_two")
    assert FR.ensure_boxes(conn) is None and FR.backfill(conn) == 0 and not _in(conn, pid, boxes["Shopping"])


# -- Art inspiration > Tattoos ---------------------------------------------------------------------------------

def _tattoo_lib(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    D.create_box(conn, "Art inspiration", "none")
    artists = D.create_box(conn, "Tattoo artists", "tattoo_artists")
    BS.create_missing(conn, BS.load_setup())
    return conn, ids, boxes, artists, FR.tattoos_box(conn)


def test_tattoos_is_made_inside_art_inspiration(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, artists, tattoos = _tattoo_lib(tmp_path, export_data, monkeypatch)
    parent = D.get_collection(conn, D.get_collection(conn, tattoos)["parent_id"])
    assert parent["name"] == "Art inspiration"


def test_every_tattoo_post_also_goes_into_tattoos(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, artists, tattoos = _tattoo_lib(tmp_path, export_data, monkeypatch)
    in_artists, read_tattoo, italian, other = ids["GHI789"], ids["ABC123"], ids["DEF456"], None
    D.add_to_box(conn, in_artists, artists)  # yours, not read yet
    _read(conn, read_tattoo, stype="none", summary="Fine line botanical tattoo designs.")
    assert FR.backfill(conn) == 2
    assert _in(conn, in_artists, tattoos) and _in(conn, in_artists, artists)  # stays in the artists box too
    assert _in(conn, read_tattoo, tattoos) and _in(conn, read_tattoo, boxes["Workouts"])
    _read(conn, italian, stype="none", summary="Un tatuaggio giapponese su tutto il braccio.")
    assert FR.file_one(conn, italian) == 1


def test_a_post_not_about_tattoos_stays_out(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, artists, tattoos = _tattoo_lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], stype="workouts", summary="A leg workout.", caption="love my new tattoo")
    assert FR.file_one(conn, ids["ABC123"]) == 0  # a stranger's caption does not count when there is a summary


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_tattoo_rule_skips_leave_alone_and_hidden(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes, artists, tattoos = _tattoo_lib(tmp_path, export_data, monkeypatch)
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]  # in Workouts
    D.add_to_box(conn, pid, artists)
    _read(conn, pid, stype="tattoo_artists", summary="A tattoo artist in Oslo.")
    assert FR.file_one(conn, pid) == 0 and FR.backfill(conn) == 0 and not _in(conn, pid, tattoos)


def test_a_left_alone_art_inspiration_gets_nothing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, artists, tattoos = _tattoo_lib(tmp_path, export_data, monkeypatch)
    art = D.get_collection(conn, tattoos)["parent_id"]
    D.set_leave_alone(conn, art, True)
    _read(conn, ids["ABC123"], stype="tattoo_artists", summary="A tattoo artist in Oslo.")
    assert FR.tattoos_box(conn) is None and FR.backfill(conn) == 0


# -- physical shops in Europe -> Altri posti > Shops -----------------------------------------------------------

def _eu_lib(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    places = D.create_box(conn, "Altri posti", "places")
    shops = D.create_subbox(conn, places, "Shops")
    bcn = D.create_subbox(conn, places, "Barcellonazione")
    from sorter import about as AB
    AB.set_about(conn, bcn, "Barcelona", "Spain", lat=41.38, lon=2.17)
    return conn, ids, boxes, places, shops, bcn


def test_designplace_barcelona_goes_to_shops_and_barcellonazione(tmp_path, export_data, monkeypatch):
    from sorter.cards import get_card
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary="DesignPlace, a design shop in Barcellona with lamps and chairs.")
    save_card(conn, pid, fields={"shop": "DesignPlace", "product": "Lamp"})
    D.add_to_box(conn, pid, boxes["Shopping"], how="auto")
    assert FR.file_one(conn, pid) == 1
    assert _in(conn, pid, shops) and _in(conn, pid, bcn) and _in(conn, pid, boxes["Shopping"])  # stays in Shopping
    f = get_card(conn, pid)["fields"]
    assert (f["name"], f["city"], f["country"], f["product"]) == ("DesignPlace", "Barcelona", "Spain", "Lamp")
    from sorter import placecheck as PC
    assert PC.is_place(conn, pid) and pid in PC.unchecked(conn)  # the address check will look it up


def test_a_field_you_typed_is_not_changed(tmp_path, export_data, monkeypatch):
    from sorter.cards import get_card
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary="A vintage shop in Barcelona.")
    save_card(conn, pid, fields={"shop": "Flamingos", "city": "Gràcia"}, sources={"city": "you"})
    FR.file_one(conn, pid)
    assert get_card(conn, pid)["fields"]["city"] == "Gràcia"


@pytest.mark.parametrize("text, where", [
    ("Visit our store in Oslo, open every day.", "Oslo"),
    ("Una bottega di ceramiche a Firenze.", "Florence"),
    ("Showroom at Carrer de Verdi 12, Gràcia, Barcelona.", "Barcelona"),
    ("Come by our concept store in København!", "Copenhagen"),
])
def test_physical_shop_words_and_european_places(tmp_path, export_data, monkeypatch, text, where):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary=text)
    assert FR.physical_shop_in_europe(conn, pid)["city"] == where
    assert FR.file_one(conn, pid) >= 1 and _in(conn, pid, shops)


@pytest.mark.parametrize("text", [
    "Shop in bio! Handmade in Italy, shipping worldwide.",
    "A lamp from an online shop in the US, shop in Brooklyn.",
    "A design shop in Tokyo.",
    "Nice chairs, made in Spain.",
])
def test_online_shops_and_shops_outside_europe_stay_out(tmp_path, export_data, monkeypatch, text):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary=text)
    assert FR.physical_shop_in_europe(conn, pid) is None and not _in(conn, pid, shops)


def test_no_shops_box_means_altri_posti_itself(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    places = D.create_box(conn, "Altri posti", "places")
    pid = ids["GHI789"]
    _read(conn, pid, stype="furniture", summary="A furniture shop in Milano.")
    assert FR.file_one(conn, pid) == 1 and _in(conn, pid, places)


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_eu_shop_rule_skips_leave_alone_and_hidden(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]  # in Workouts
    _read(conn, pid, stype="shopping", summary="A design shop in Barcelona.")
    assert FR.file_one(conn, pid) == 0 and FR.backfill(conn) == 0 and not _in(conn, pid, shops)


def test_a_hidden_altri_posti_takes_nothing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    BS.hide_box(conn, places)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary="A design shop in Barcelona.")
    assert FR.shops_box(conn) is None and FR.file_one(conn, pid) == 0


# -- Food and recipes ------------------------------------------------------------------------------------------

def test_food_and_recipes_is_made_when_there_is_no_recipes_box(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    FR.ensure_boxes(conn)
    food = FR.food_box(conn)
    assert food is not None and D.get_collection(conn, food)["name"] == "Food and recipes"
    assert D.effective_type(conn, food) == "recipes"
    FR.ensure_boxes(conn)
    assert conn.execute("SELECT COUNT(*) FROM collections WHERE type = 'recipes'").fetchone()[0] == 1


def test_your_own_recipes_box_is_used_and_none_is_made(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    mine = D.create_box(conn, "Ricette", "recipes")
    FR.ensure_boxes(conn)
    assert FR.food_box(conn) == mine
    assert not conn.execute("SELECT 1 FROM collections WHERE name = 'Food and recipes'").fetchone()


def test_a_hidden_recipes_box_is_not_replaced(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    mine = D.create_box(conn, "Ricette", "recipes")
    BS.hide_box(conn, mine)
    FR.ensure_boxes(conn)
    assert FR.food_box(conn) is None
    assert not conn.execute("SELECT 1 FROM collections WHERE name = 'Food and recipes'").fetchone()


def test_recipe_posts_go_into_food_and_recipes(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    FR.ensure_boxes(conn)
    food = FR.food_box(conn)
    recipe, workout, filed = ids["GHI789"], ids["ABC123"], ids["DEF456"]
    _read(conn, recipe, stype="recipes", summary="Pasta e ceci, 30 minutes.")
    _read(conn, workout, stype="workouts", summary="Leg day.")
    _read(conn, filed, stype="recipes", summary="Cinnamon buns.")
    assert FR.backfill(conn) == 2
    assert _in(conn, recipe, food) and not _in(conn, workout, food)
    assert _in(conn, filed, food) and _in(conn, filed, boxes["Cafés"])  # next to the boxes it is in


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_food_rule_skips_leave_alone_and_hidden(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    FR.ensure_boxes(conn)
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]
    _read(conn, pid, stype="recipes", summary="A recipe.")
    assert FR.file_one(conn, pid) == 0 and not _in(conn, pid, FR.food_box(conn))


def test_food_and_recipes_is_not_made_again_after_you_merge_it_away(tmp_path, export_data, monkeypatch):
    from sorter import box_merge as BM
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    FR.ensure_boxes(conn)
    food = FR.food_box(conn)
    cooking = D.create_box(conn, "Recipes and cooking")
    with conn:
        conn.execute("UPDATE collections SET type = 'none' WHERE id = ?", (food,))  # as an older merge left it
    BM.merge(conn, cooking, food, backup=False)
    with conn:
        conn.execute("UPDATE collections SET type = 'none' WHERE id = ?", (cooking,))
    FR.ensure_boxes(conn)
    assert not conn.execute("SELECT 1 FROM collections WHERE name = 'Food and recipes'").fetchone()


@pytest.mark.parametrize("text", [
    "Mix Markt, a German chain supermarket in Rome.",
    "A German supermarket chain with a branch in Roma.",
    "Un piccolo alimentari a Roma, Trastevere.",
])
def test_supermarkets_in_rome_go_to_romanazione(tmp_path, export_data, monkeypatch, text):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    rome = D.create_subbox(conn, places, "Romanazione")
    from sorter import about as AB
    AB.set_about(conn, rome, "Rome", "Italy", lat=41.9, lon=12.5)
    pid = ids["GHI789"]
    _read(conn, pid, stype="places", summary=text)
    assert FR.file_one(conn, pid) == 1 and _in(conn, pid, rome) and _in(conn, pid, shops)
    assert not _in(conn, pid, bcn)


def test_food_in_a_city_is_not_a_shop(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="recipes", summary="The best carbonara I ate in Rome, and how to make it.")
    assert FR.physical_shop_in_europe(conn, pid) is None


def test_mix_markt_gets_its_address_from_the_check(tmp_path, export_data, monkeypatch):
    """The shop rule fills name and city; a confirmed address check then fills the empty address, once."""
    from sorter import placecheck as PC
    from sorter.cards import get_card
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    rome = D.create_subbox(conn, places, "Romanazione")
    from sorter import about as AB
    AB.set_about(conn, rome, "Rome", "Italy", lat=41.9, lon=12.5)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary="Mix Markt, a German chain supermarket in Rome.")
    save_card(conn, pid, fields={"brand": "Mix Markt"})
    FR.file_one(conn, pid)
    calls = []

    def checker(fields):
        calls.append(dict(fields))
        return {"status": "confirmed", "found_address": "Via Tuscolana 123, 00181 Roma", "source": "openstreetmap",
                "url": "", "note": "", "lat": "41.87", "lon": "12.53", "osm": "node/1"}
    PC.check_post(conn, pid, checker=checker)
    f = get_card(conn, pid)["fields"]
    assert calls[0]["name"] == "Mix Markt" and calls[0]["city"] == "Rome"
    assert f["address"] == "Via Tuscolana 123, 00181 Roma" and get_card(conn, pid)["sources"]["address"] == "confirmed"
    assert pid not in PC.unchecked(conn)  # filling the address does not start a second look-up
    PC.check_post(conn, pid, checker=checker)
    assert len(calls) == 1


def test_an_address_you_typed_is_never_replaced_by_the_check(tmp_path, export_data, monkeypatch):
    from sorter import placecheck as PC
    from sorter.cards import get_card
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="places", summary="A bakery.")
    save_card(conn, pid, fields={"name": "Forno", "address": "Via Roma 1", "city": "Rome"}, sources={"address": "you"})
    PC.check_post(conn, pid, checker=lambda f: {"status": "confirmed", "found_address": "Via Roma 1, 00100 Roma",
                                                 "source": "openstreetmap", "url": "", "note": "", "lat": None,
                                                 "lon": None})
    assert get_card(conn, pid)["fields"]["address"] == "Via Roma 1"


@pytest.mark.parametrize("text", [
    "A Vienna shop called Wier im Hof selling local Viennese-themed souvenirs.",
    "A Vienna shop selling local souvenirs.",
    "A small souvenir shop in Wien.",
])
def test_wier_im_hof_vienna_goes_to_shops(tmp_path, export_data, monkeypatch, text):
    from sorter.cards import get_card
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary=text)
    save_card(conn, pid, fields={"shop": "Wier im Hof"})
    assert FR.file_one(conn, pid) == 1 and _in(conn, pid, shops) and not _in(conn, pid, bcn)
    f = get_card(conn, pid)["fields"]
    assert (f["name"], f["city"], f["country"]) == ("Wier im Hof", "Vienna", "Austria")  # ready for the address check


@pytest.mark.parametrize("text", ["A Vienna online shop, ships everywhere.", "Shop in bio, we ship from Vienna.",
                                  "My souvenir from Rome."])
def test_city_words_without_a_walk_in_shop_stay_out(tmp_path, export_data, monkeypatch, text):
    conn, ids, boxes, places, shops, bcn = _eu_lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, stype="shopping", summary=text)
    assert FR.physical_shop_in_europe(conn, pid) is None
