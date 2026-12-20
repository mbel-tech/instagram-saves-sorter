import json
from pathlib import Path

from sorter.export_parser import (
    SavedPost, fix_text, parse_collections, parse_saved_posts, shortcode_from_url,
)

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_shortcode_variants():
    for u in ["https://www.instagram.com/p/ABC123/",
              "https://www.instagram.com/reel/ABC123",
              "https://www.instagram.com/reels/ABC123/?igsh=xyz"]:
        assert shortcode_from_url(u) == "ABC123"
    assert shortcode_from_url("https://example.com") is None


def test_fix_text():
    assert fix_text("CafÃ©") == "Café"
    assert fix_text("Café") == "Café"
    assert fix_text("Tattoo ✨") == "Tattoo ✨"


def test_parse_saved_posts_fixture():
    posts = parse_saved_posts(load("saved_posts.json"))
    assert len(posts) == 3
    assert posts[0] == SavedPost("ABC123", "https://www.instagram.com/p/ABC123/", "coach_anna", 1700000000)


def test_parse_collections_fixture():
    cols = parse_collections(load("saved_collections.json"))
    assert [c.name for c in cols] == ["Workouts", "Cafés"]
    assert [len(c.posts) for c in cols] == [2, 1]


def test_parse_label_values_variant():
    data = {"saved_saved_media": [{"timestamp": 1700002000, "label_values": [
        {"label": "URL", "value": "https://www.instagram.com/reel/XYZ999/"},
        {"label": "Username", "value": "shop_kim"}]}]}
    posts = parse_saved_posts(data)
    assert len(posts) == 1
    assert posts[0].shortcode == "XYZ999"
    assert posts[0].author == "shop_kim"
    assert posts[0].saved_at == 1700002000


def test_rows_without_url_are_skipped():
    data = {"saved_saved_media": [{"title": "nobody", "string_map_data": {"Saved on": {"timestamp": 1}}}]}
    assert parse_saved_posts(data) == []


# --- Task 2: reading a zip or folder ---
import zipfile

import pytest

from sorter.export_parser import read_export


def _post(code, author, ts):
    return {"title": author, "string_map_data": {"Saved on": {"href": f"https://www.instagram.com/p/{code}/", "timestamp": ts}}}


def make_export_zip(path):
    prefix = "your_instagram_activity/saved/"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(prefix + "saved_posts_1.json", json.dumps({"saved_saved_media": [_post("ABC123", "coach_anna", 1700000000), _post("DEF456", "cafe_lulu", 1700000500)]}))
        z.writestr(prefix + "saved_posts_2.json", json.dumps({"saved_saved_media": [_post("GHI789", "inkby_mia", 1700001000)]}))
        z.writestr(prefix + "saved_collections.json", (FIX / "saved_collections.json").read_text(encoding="utf-8"))
    return path


def test_read_zip_with_split_files(tmp_path):
    data = read_export(make_export_zip(tmp_path / "export.zip"))
    assert len(data.posts) == 3
    assert [c.name for c in data.collections] == ["Workouts", "Cafés"]


def test_read_folder_flat(tmp_path):
    (tmp_path / "saved_posts.json").write_text((FIX / "saved_posts.json").read_text(encoding="utf-8"), encoding="utf-8")
    assert len(read_export(tmp_path).posts) == 3


def test_missing_saved_files_raises(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("your_instagram_activity/likes/liked_posts.json", "{}")
    with pytest.raises(ValueError, match="saved_posts"):
        read_export(p)


def test_duplicate_posts_across_parts_deduped(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts_1.json", json.dumps({"saved_saved_media": [_post("ABC123", "a", 1700000900)]}))
        z.writestr("saved_posts_2.json", json.dumps({"saved_saved_media": [_post("ABC123", "a", 1700000000)]}))
    posts = read_export(p).posts
    assert len(posts) == 1 and posts[0].saved_at == 1700000000


def test_not_a_zip_raises_valueerror(tmp_path):
    p = tmp_path / "x.zip"
    p.write_text("hello")
    with pytest.raises(ValueError):
        read_export(p)


# --- Final review fixes ---
def test_localised_collection_header():
    data = {"saved_saved_collections": [
        {"title": "Raccolta", "string_map_data": {"Nome": {"value": "Allenamenti"}, "Ora": {"timestamp": 1}}},
        {"string_map_data": {"Nome": {"href": "https://www.instagram.com/p/AAA111/", "value": "x"}}}]}
    cols = parse_collections(data)
    assert [c.name for c in cols] == ["Allenamenti"] and len(cols[0].posts) == 1


def test_label_values_owner_link_before_url():
    data = {"saved_saved_media": [{"timestamp": 5, "label_values": [
        {"label": "Owner", "value": "shop_kim", "href": "https://www.instagram.com/shop_kim/"},
        {"label": "URL", "value": "https://www.instagram.com/p/BBB222/"}]}]}
    posts = parse_saved_posts(data)
    assert [p.shortcode for p in posts] == ["BBB222"]


def test_audio_and_share_urls_are_not_shortcodes():
    assert shortcode_from_url("https://www.instagram.com/reels/audio/123456/") is None


def test_skipped_rows_are_counted(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", json.dumps({"saved_saved_media": [_post("ABC123", "a", 1), {"title": "no url"}]}))
    assert read_export(p).skipped == 1


def test_oversized_entry_refused(tmp_path, monkeypatch):
    import sorter.export_parser as ep
    monkeypatch.setattr(ep, "MAX_ENTRY_BYTES", 10)
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", json.dumps({"saved_saved_media": [_post("ABC123", "a", 1)]}))
    with pytest.raises(ValueError, match="too large"):
        read_export(p)


def test_non_dict_json_is_friendly_error(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", "[1, 2]")
    with pytest.raises(ValueError):
        read_export(p)


# The 2026 export (seen Dec 2026, Italian account): both files are top-level lists, every
# label is in the account's language, and the owner and collection items sit in nested "dict"s.
def _lv_post(code, user, caption="", kind="reel"):
    url = f"https://www.instagram.com/{kind}/{code}/"
    return [
        {"label": "URL", "value": url, "href": url},
        {"label": "Didascalia", "value": caption},
        {"label": "Titolo", "value": ""},
        {"dict": [{"dict": [{"label": "Nome", "value": "tag"}], "title": ""}], "title": "Hashtag"},
        {"dict": [{"dict": [{"label": "URL", "value": f"https://www.instagram.com/{user}"},
                            {"label": "Nome", "value": "Display Name"},
                            {"label": "Nome utente", "value": user}], "title": ""}],
         "title": "Titolare"},
        {"dict": [{"dict": [{"label": "URL", "value": "https://www.instagram.com/somebrand"},
                            {"label": "Nome", "value": "Brand"},
                            {"label": "Nome utente", "value": "somebrand"}], "title": ""}],
         "title": "Brand partner"},
    ]


def _list_posts():
    return [
        {"timestamp": 1714761892, "media": [], "label_values": _lv_post("AAA111", "coach_anna", "Leg day")},
        {"timestamp": 1714761900, "media": [], "label_values": _lv_post("BBB222", "cafe_lisboa", "", "p")},
    ]


def _list_collections():
    return [
        {"timestamp": 1711641638, "media": [], "label_values": [
            {"label": "Nome", "value": "Altri posti"},
            {"label": "Tipo", "value": "Predefinito"},
            {"label": "Privacy", "value": "Collaborative"},
            {"label": "Data e ora dell'aggiornamento", "timestamp_value": 1714761892},
            {"dict": [{"dict": _lv_post("BBB222", "cafe_lisboa", "", "p"), "title": ""},
                      {"dict": _lv_post("CCC333", "gelato_roma"), "title": ""}],
             "title": "Contenuti multimediali"},
        ]},
        {"timestamp": 1711641000, "media": [], "label_values": [
            {"label": "Nome", "value": "Vuota"},
            {"label": "Tipo", "value": "Predefinito"},
            {"dict": [], "title": "Contenuti multimediali"},
        ]},
    ]


def test_list_shaped_saved_posts():
    posts = parse_saved_posts(_list_posts())
    assert posts == [
        SavedPost("AAA111", "https://www.instagram.com/p/AAA111/", "coach_anna", 1714761892),
        SavedPost("BBB222", "https://www.instagram.com/p/BBB222/", "cafe_lisboa", 1714761900),
    ]


def test_list_shaped_collections():
    cols = parse_collections(_list_collections())
    assert [c.name for c in cols] == ["Altri posti", "Vuota"]
    assert cols[0].created_at == 1711641638
    assert [(p.shortcode, p.author) for p in cols[0].posts] == [("BBB222", "cafe_lisboa"),
                                                                ("CCC333", "gelato_roma")]
    assert cols[1].posts == []


def test_list_shaped_owner_without_profile_url_uses_last_value():
    lv = _lv_post("DDD444", "x")
    lv[4]["dict"][0]["dict"] = [{"label": "Name", "value": "Shown"}, {"label": "Username", "value": "real_user"}]
    lv[4]["title"] = "Owner"
    assert parse_saved_posts([{"timestamp": 1, "media": [], "label_values": lv}])[0].author == "real_user"


def test_list_shaped_zip_reads_end_to_end(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("your_instagram_activity/saved/saved_posts.json", json.dumps(_list_posts()))
        z.writestr("your_instagram_activity/saved/saved_collections.json", json.dumps(_list_collections()))
        z.writestr("your_instagram_activity/saved/saved_music.json", json.dumps([{"label_values": []}]))
    data = read_export(p)
    assert sorted(x.shortcode for x in data.posts) == ["AAA111", "BBB222"]
    assert [c.name for c in data.collections] == ["Altri posti", "Vuota"]
    assert data.skipped == 0


def test_empty_list_file_is_fine(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", json.dumps(_list_posts()))
        z.writestr("saved_collections.json", "[]")
    assert len(read_export(p).posts) == 2


def test_list_shaped_owner_prefers_username_over_redirect_link():
    lv = _lv_post("EEE555", "real_user")
    lv[4]["dict"][0]["dict"][0]["value"] = "https://l.instagram.com/?u=https%3A%2F%2Fexample.com&e=AT0"
    assert parse_saved_posts([{"timestamp": 1, "media": [], "label_values": lv}])[0].author == "real_user"


def test_2026_export_keeps_caption_hashtags_partners_and_kind(tmp_path):
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", json.dumps(_list_posts()))
        z.writestr("saved_collections.json", json.dumps(_list_collections()))
    by = {x.shortcode: x for x in read_export(p).posts}
    assert by["AAA111"].caption == "Leg day" and by["AAA111"].kind == "reel"
    assert by["AAA111"].hashtags == "tag" and by["AAA111"].partners == "somebrand"
    assert by["BBB222"].kind == "p" and by["BBB222"].caption == ""


def test_caption_mojibake_is_fixed():
    from sorter.export_parser import _post_from_entries
    garbled = "Caff\u00c3\u00a8 \u00f0\u009f\u0098\u008d"
    got = _post_from_entries(_lv_post("AAA111", "u", garbled), 0)
    assert got.caption == "Caffè 😍"


def test_import_stores_export_meta_and_reimport_fills_it(tmp_path):
    from sorter import db as D, importer as I
    from sorter.export_parser import ExportData, SavedPost
    conn = D.connect(tmp_path / "l.db")
    I.import_export(conn, ExportData([SavedPost("AAA111", "u", "a", 1)], []))
    assert I.export_meta(conn, 1)["caption"] == ""
    I.import_export(conn, ExportData([SavedPost("AAA111", "u", "a", 1, caption="Leg day", kind="reel")], []))
    assert I.export_meta(conn, 1) == {"caption": "Leg day", "hashtags": "", "partners": "", "kind": "reel"}
    I.import_export(conn, ExportData([SavedPost("AAA111", "u", "a", 1)], []))  # an older export never wipes it
    assert I.export_meta(conn, 1)["caption"] == "Leg day"
