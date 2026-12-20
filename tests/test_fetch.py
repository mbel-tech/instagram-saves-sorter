from pathlib import Path

import pytest
from PIL import Image

from sorter import fetch as F


def fake_factory(files: dict, info: dict, seen: list):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            seen.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            home = Path(self.opts["paths"]["home"])
            for name, kind in files.items():
                p = home / name
                if kind == "img":
                    Image.new("RGB", (1080, 1350), "red").save(p)
                else:
                    p.write_bytes(b"video")
            if isinstance(info, Exception):
                raise info
            return info
    return FakeYDL


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(F, "wait_turn", lambda: None)


def test_reel_with_comments(tmp_path, monkeypatch):
    monkeypatch.delenv("SORTER_COOKIES", raising=False)
    seen = []
    info = {"description": "Best café in Lisbon?", "comments": [
        {"id": "1", "text": "Café Lulu!", "author": "x", "like_count": 3, "author_thumbnail": "u"}]}
    got = F.fetch_post("ABC", "https://www.instagram.com/reel/ABC/", tmp_path,
                       ydl_factory=fake_factory({"0.mp4": "video", "0.jpg": "img"}, info, seen))
    assert got.caption == "Best café in Lisbon?"
    assert got.comments == [{"id": "1", "text": "Café Lulu!", "author": "x", "likes": 3}]
    assert got.video.name == "0.mp4" and got.thumb_src.name == "0.jpg"
    opts = seen[0]
    assert opts["cookiesfrombrowser"] == ("firefox",) and opts["getcomments"] and opts["ignore_no_formats_error"]


def test_photo_carousel_without_video(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_COOKIES", str(tmp_path / "cookies.txt"))
    seen = []
    info = {"_type": "playlist", "description": "Two chairs", "entries": [
        {"description": "Two chairs", "comments": [{"id": "9", "text": "where from?"}]}, {}]}
    got = F.fetch_post("P1", "https://www.instagram.com/p/P1/", tmp_path / "m",
                       ydl_factory=fake_factory({"1.jpg": "img", "2.jpg": "img"}, info, seen))
    assert got.video is None and [p.name for p in got.images] == ["1.jpg", "2.jpg"]
    assert got.comments[0]["text"] == "where from?"
    assert seen[0]["cookiefile"] == str(tmp_path / "cookies.txt") and "cookiesfrombrowser" not in seen[0]


class DownloadError(Exception):
    """Stands in for yt_dlp.utils.DownloadError: the fetcher catches any exception yt-dlp raises, so the test
    doesn't need yt-dlp installed (it isn't in the cloud, only on the PC)."""


def test_download_error_is_friendly(tmp_path, monkeypatch):
    def no_page(code, dest, **kw):
        raise F.FetchError("Could not read the post X: Instagram said 401 (not allowed).")
    monkeypatch.setattr(F, "fetch_photos", no_page)
    boom = DownloadError("ERROR: login required")
    with pytest.raises(F.FetchError, match="Firefox"):
        F.fetch_post("X", "https://www.instagram.com/p/X/", tmp_path, ydl_factory=fake_factory({}, boom, []))


def test_make_thumb_is_small_webp(tmp_path):
    src = tmp_path / "big.jpg"
    Image.new("RGB", (1080, 1920), "blue").save(src)
    out = F.make_thumb(src, tmp_path / "thumbs" / "ABC.webp")
    with Image.open(out) as im:
        assert im.format == "WEBP" and im.width == 320 and im.height == 569


def test_wait_turn_spaces_calls(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("SORTER_FETCH_GAP", "20")
    t = [1000.0]
    slept = []
    lim = F.RateLimiter(clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)),
                        jitter=lambda a, b: 0.0)
    lim.wait()
    t[0] += 5
    lim.wait()
    assert slept == [15.0]


def test_media_id_from_shortcode():
    assert F.media_id("B") == "1" and F.media_id("BA") == "64"
    assert F.media_id("DgsY62kg1dX") == F.media_id("DgsY62kg1dXextra")


class FakeClient:
    def __init__(self, info, comments=None, paused=False):
        self.info, self.comments, self.paused, self.calls = info, comments or [], paused, []

    def json(self, path, params=None, *, list_key="items"):
        from sorter import sync as S
        self.calls.append(path)
        if self.paused:
            raise S.Paused("Instagram said 429 (too many requests).")
        return {"items": [self.info]} if list_key == "items" else {"comments": self.comments}


CDN = "https://scontent-x.cdninstagram.com/v/"


def fake_download(url, out):
    Image.new("RGB", (100, 100), "blue").save(out, "JPEG")
    return out


def test_photo_post_falls_back_to_instagram_page(tmp_path, monkeypatch):
    info = {"caption": {"text": "Best café in Oslo"},
            "carousel_media": [{"image_versions2": {"candidates": [{"url": CDN + "a.jpg", "width": 1440},
                                                                   {"url": CDN + "b.jpg", "width": 1080}]}},
                               {"image_versions2": {"candidates": [{"url": "https://evil.example/x.jpg", "width": 1}]}},
                               {"video_versions": [{"url": CDN + "v.mp4", "width": 720}],
                                "image_versions2": {"candidates": [{"url": CDN + "c.jpg", "width": 720}]}}]}
    client = FakeClient(info, [{"pk": 7, "text": "Kaffebar!", "user": {"username": "u"}}])
    got = F.fetch_photos("DgsY62kg1dX", tmp_path, client=client, download=fake_download)
    assert got.caption == "Best café in Oslo" and [p.name for p in got.images] == ["0.jpg", "2.jpg"]
    assert got.video and got.video.name == "2.mp4" and got.comments[0]["text"] == "Kaffebar!"
    assert client.calls[0] == f"/api/v1/media/{F.media_id('DgsY62kg1dX')}/info/"


def test_no_video_error_uses_photo_reader(tmp_path, monkeypatch):
    seen = []
    called = []
    monkeypatch.setattr(F, "fetch_photos", lambda code, dest, **kw: called.append(code) or F.Fetched(caption="x"))
    err = Exception("ERROR: [Instagram] DgsY62kg1dX: No video formats found!")
    got = F.fetch_post("DgsY62kg1dX", "u", tmp_path, ydl_factory=fake_factory({}, err, seen))
    assert called == ["DgsY62kg1dX"] and got.caption == "x"
    assert hasattr(seen[0]["logger"], "error")  # yt-dlp's own ERROR lines stay out of the console


def test_photo_reader_pause_is_a_friendly_fetch_error(tmp_path):
    with pytest.raises(F.FetchError, match="429"):
        F.fetch_photos("DgsY62kg1dX", tmp_path, client=FakeClient({}, paused=True), download=fake_download)


def test_download_refuses_non_instagram_hosts(tmp_path):
    assert F._download("https://evil.example/x.jpg", tmp_path / "x.jpg") is None


def test_deleted_post_is_gone_not_a_login_problem(tmp_path, monkeypatch):
    from sorter import sync as S

    class Gone(FakeClient):
        def json(self, path, params=None, *, list_key="items"):
            raise S.Paused("Instagram answered 400 media not found or unavailable.")
    with pytest.raises(F.FetchError) as e:
        F.fetch_photos("DgsY62kg1dX", tmp_path, client=Gone({}), download=fake_download)
    assert getattr(e.value, "empty", False)
    empty = FakeClient(None)
    empty.json = lambda path, params=None, list_key="items": {"items": []}
    with pytest.raises(F.FetchError) as e:
        F.fetch_photos("DgsY62kg1dX", tmp_path, client=empty, download=fake_download)
    assert e.value.empty


def test_ytdlp_failure_falls_back_and_keeps_gone(tmp_path, monkeypatch):
    def gone(code, dest, **kw):
        err = F.FetchError("DgsY62kg1dX is gone: it was deleted or made private.")
        err.empty = True
        raise err
    monkeypatch.setattr(F, "fetch_photos", gone)
    boom = Exception("ERROR: [Instagram] X: Requested content is not available, rate-limit reached or login required")
    with pytest.raises(F.FetchError) as e:
        F.fetch_post("X", "u", tmp_path, ydl_factory=fake_factory({}, boom, []))
    assert e.value.empty and "gone" in str(e.value)


def test_instagram_push_back_stops_without_more_requests(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(F, "fetch_photos", lambda code, dest, **kw: called.append(code))
    err = Exception("ERROR: [Instagram] X: Unable to download webpage: HTTP Error 429: Too Many Requests")
    with pytest.raises(F.LoginTrouble, match="429"):
        F.fetch_post("X", "u", tmp_path, ydl_factory=fake_factory({}, err, []))
    assert called == []  # no photo-path request after a push-back


def test_app_id_matches_instagram_web():
    from sorter import sync as S
    assert S.APP_ID == "936619743392459"
