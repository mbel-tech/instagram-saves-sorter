"""`py -m sorter sync`: check for new saves, then have them read and published.

If the sorter is open on this PC, it is asked to read the new posts (so there is only ever one reader);
otherwise this command reads them itself and publishes to the phone when it's done."""
import contextlib
import sys
import threading
import time
import urllib.error
import urllib.request

from . import config


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def ask_open_app_to_read(port: int | None = None) -> bool:
    """True if the sorter is open on this PC and took the request to read (it answers with a redirect home)."""
    url = f"http://127.0.0.1:{port or config.port()}/understand/all"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())  # no system proxy
    req = urllib.request.Request(url, data=b"", method="POST")
    try:
        with opener.open(req, timeout=30) as r:
            return False  # a 2xx is some other program on this port, not the sorter
    except urllib.error.HTTPError as e:
        return e.code == 303 and (e.headers.get("Location") or "").endswith("/")
    except (OSError, ValueError):
        return False


def read_here() -> str:
    from . import db as D
    from . import pipeline as PL
    from .runner import Runner
    data_dir = config.data_dir()

    def publish_after():
        from .publish import deploy as DP
        from .publish.snapshot import load_settings
        if not load_settings(data_dir).get("cloudflare_project"):
            return ""
        DP.publish(D.connect(config.db_path()), data_dir, config.site_dir())
        return "Published to your phone."
    r = Runner(config.db_path(), PL.Stages(), threading.Lock(), on_done=publish_after)
    r.start()
    r.wait()
    return r.status().get("message", "")


def run(*, resume: bool = False, scheduled: bool = False, sync=None, ask=None, reader=None) -> int:
    from . import db as D
    from . import sync as S
    sync = sync or S.run_sync
    ask = ask or ask_open_app_to_read
    reader = reader or read_here
    data_dir = config.data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    log = open(data_dir / "sync.log", "a", encoding="utf-8") if scheduled else None
    out = log or sys.stdout or open(data_dir / "sync.log", "a", encoding="utf-8")  # pythonw has no console
    try:
        def say(msg: str) -> None:
            line = time.strftime("%Y-%m-%d %H:%M ") + msg if scheduled else msg
            try:
                print(line, file=out, flush=True)
            except UnicodeEncodeError:  # an old Windows console and an emoji in a message
                print(line.encode("ascii", "replace").decode(), file=out, flush=True)
        if resume:
            S.resume(data_dir)
            say("Resumed.")
        conn = D.connect(config.db_path())
        res = sync(conn, data_dir)
        say(res.message)
        from .pipeline import second_tries_due
        due = second_tries_due(conn) if res.status == "ok" else 0
        if due:
            say(f"{due} post{'s' if due != 1 else ''} that came back empty a week ago get a second try.")
        if res.status == "ok" and (res.new_posts or due):
            if ask():
                say("The open sorter is reading the new posts.")
            else:
                say("Reading the new posts here (one every 20 to 30 seconds) ...")
                say(reader() or "Done.")
        return 0 if res.status in ("ok", "busy", "off") else 1
    finally:
        if log:
            log.close()
        with contextlib.suppress(Exception):
            if out is not sys.stdout and out is not log:
                out.close()
