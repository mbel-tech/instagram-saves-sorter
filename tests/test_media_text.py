import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from sorter import media_text as M

av = pytest.importorskip("av")


def make_video(path, seconds=10, fps=2, audio=False):
    with av.open(str(path), "w") as out:
        s = out.add_stream("mpeg4", rate=fps)
        s.codec_context.width, s.codec_context.height, s.codec_context.pix_fmt = 160, 120, "yuv420p"
        for i in range(seconds * fps):
            img = Image.new("RGB", (160, 120), (i * 10 % 255, 0, 0))
            for pkt in s.encode(av.VideoFrame.from_image(img)):
                out.mux(pkt)
        for pkt in s.encode():
            out.mux(pkt)
    return path


def test_keyframes_every_two_seconds_capped(tmp_path):
    v = make_video(tmp_path / "v.mp4", seconds=10)
    frames = M.keyframes(v, every_s=2.0, max_frames=4)
    assert len(frames) == 4 and all(isinstance(f, Image.Image) for f in frames)
    assert len(M.keyframes(v, every_s=2.0, max_frames=8)) == 5


def test_screen_text_drops_repeated_lines():
    class FakeOCR:
        def __init__(self):
            self.n = 0

        def __call__(self, arr):
            assert isinstance(arr, np.ndarray)
            self.n += 1
            if self.n == 3:
                return None, 0.1
            return [[None, "CAFÉ LULU", 0.9], [None, f"line {min(self.n, 2)}", 0.8], [None, "x", 0.2]], 0.1
    imgs = [Image.new("RGB", (10, 10))] * 4
    assert M.screen_text(imgs, engine=FakeOCR()) == "CAFÉ LULU\nline 1\nline 2"


def test_transcribe_uses_model_and_skips_silent_video(tmp_path):
    class Seg:
        def __init__(self, t):
            self.text = t

    class FakeModel:
        def transcribe(self, path, **kw):
            assert kw["vad_filter"] is True
            return iter([Seg(" Hello "), Seg("world.")]), None
    v = make_video(tmp_path / "silent.mp4", seconds=1)
    assert M.transcribe(v, model=FakeModel()) == ""  # no audio track: nothing to hear
    assert M.transcribe(v, model=FakeModel(), has_audio=lambda p: True) == "Hello world."


def test_real_ocr_reads_text_if_installed():
    pytest.importorskip("rapidocr_onnxruntime")
    img = Image.new("RGB", (640, 160), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 64)
    except OSError:
        pytest.skip("no font")
    d.text((20, 40), "OPEN 9-17", fill="black", font=font)
    assert "OPEN" in M.screen_text([img]).upper()


def test_av_compat_drops_metadata_errors_for_new_pyav():
    import types
    from sorter.media_text import av_compat
    calls = []

    def real_open(path, mode="r", **k):
        if "metadata_errors" in k:
            raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
        calls.append((path, mode))
        return "container"
    av = types.SimpleNamespace(open=real_open)
    av_compat(av)
    assert av.open("x.mp4", mode="r", metadata_errors="ignore") == "container" and calls == [("x.mp4", "r")]
    first = av.open
    av_compat(av)
    assert av.open is first  # patched once


def test_log_file_records_failures(tmp_path, monkeypatch):
    import logging
    from sorter import log as L
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    for h in list(L.LOG.handlers):
        L.LOG.removeHandler(h)
    path = L.setup()
    L.LOG.warning("post %s failed: %s", "ABC", "boom")
    for h in L.LOG.handlers:
        h.flush()
    assert "post ABC failed: boom" in path.read_text(encoding="utf-8")
    for h in list(L.LOG.handlers):
        h.close()
        L.LOG.removeHandler(h)
