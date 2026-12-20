"""Turn a downloaded video into words, all on this computer and free: speech (faster-whisper) and
on-screen text (RapidOCR on a few frames)."""
import os
import threading
from pathlib import Path

from .fetch import need

_model = None
_ocr = None
_load_lock = threading.Lock()
MIN_OCR_SCORE = 0.5


def keyframes(video: Path, every_s: float = 2.0, max_frames: int = 8) -> list:
    """One frame every few seconds, at most max_frames, as PIL images."""
    av = need("av")
    frames = []
    next_t = 0.0
    with av.open(str(video)) as c:
        if not c.streams.video:
            return []
        stream = c.streams.video[0]
        for frame in c.decode(stream):
            t = frame.time if frame.time is not None else 0.0
            if t + 1e-6 >= next_t:
                frames.append(frame.to_image())
                next_t = t + every_s
                if len(frames) >= max_frames:
                    break
    return frames


def edge_times(duration: float, n: int = 3) -> list[float]:
    """n frame times in the first 3 s and n in the last 3 s: where a recipe reel usually shows the finished plate."""
    if not duration or duration <= 0:
        return []
    start = [i + 0.5 for i in range(n)]
    end = [duration - (n - i) + 0.5 for i in range(n)]
    out = []
    for t in start + end:
        if 0 <= t < duration and all(abs(t - o) >= 0.5 for o in out):
            out.append(round(t, 3))
    return out


def edge_frames(video: Path, n: int = 3) -> list:
    """Frames at edge_times() as PIL images (one pass over the video, no extra download)."""
    av = need("av")
    with av.open(str(video)) as c:
        if not c.streams.video:
            return []
        stream = c.streams.video[0]
        dur = float(stream.duration * stream.time_base) if stream.duration else (c.duration or 0) / 1_000_000
        wanted = edge_times(dur, n)
        frames, i = [], 0
        for frame in c.decode(stream):
            if i >= len(wanted):
                break
            t = frame.time if frame.time is not None else 0.0
            if t + 1e-6 >= wanted[i]:
                frames.append(frame.to_image())
                while i < len(wanted) and t + 1e-6 >= wanted[i]:
                    i += 1
    return frames


def text_boxes(image, engine=None) -> list[tuple[int, int, int, int]]:
    """Where on-screen text sits in a frame, as (x0, y0, x1, y1) boxes."""
    np = need("numpy")
    engine = engine or _engine()
    result, _ = engine(np.asarray(image.convert("RGB")))
    out = []
    for box, text, score in result or []:
        if float(score) < MIN_OCR_SCORE:
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append((int(min(xs)), int(min(ys)), int(max(xs)) + 1, int(max(ys)) + 1))
    return out


def _engine():
    global _ocr
    with _load_lock:
        if _ocr is None:
            _ocr = need("rapidocr_onnxruntime").RapidOCR()
    return _ocr


def screen_text(images, engine=None) -> str:
    """Text shown on screen, each line once, in the order it first appears."""
    np = need("numpy")
    engine = engine or _engine()
    seen, lines = set(), []
    for im in images:
        result, _ = engine(np.asarray(im.convert("RGB")))
        for _box, text, score in result or []:
            text = (text or "").strip()
            key = text.casefold()
            if text and float(score) >= MIN_OCR_SCORE and key not in seen:
                seen.add(key)
                lines.append(text)
    return "\n".join(lines)


def _has_audio(video: Path) -> bool:
    av = need("av")
    with av.open(str(video)) as c:
        return bool(c.streams.audio)


def av_compat(av) -> None:
    """faster-whisper passes metadata_errors= to av.open, which PyAV 15+ no longer takes: drop it there."""
    if getattr(av.open, "_sorter_compat", False):
        return
    real = av.open

    def open_(*a, **k):
        try:
            return real(*a, **k)
        except TypeError as e:
            if "metadata_errors" in k and "metadata_errors" in str(e):
                k.pop("metadata_errors")
                return real(*a, **k)
            raise
    open_._sorter_compat = True
    av.open = open_


def _whisper():
    global _model
    with _load_lock:
        if _model is None:
            av_compat(need("av"))
            fw = need("faster_whisper")
            _model = fw.WhisperModel(os.environ.get("SORTER_WHISPER_MODEL", "small"), device="auto",
                                     compute_type="int8")
    return _model


def transcribe(video: Path, model=None, has_audio=_has_audio) -> str:
    """What is said in the video, in its own language. Empty when there is no sound track."""
    if not has_audio(video):
        return ""
    model = model or _whisper()
    segments, _info = model.transcribe(str(video), vad_filter=True, beam_size=1)
    return " ".join(s.text.strip() for s in segments if s.text.strip())
