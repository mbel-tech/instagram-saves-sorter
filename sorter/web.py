"""Local web app: browse boxes and sub-boxes, edit catalogue cards, search, map places, import exports."""
import csv
import io
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .log import log_path
from . import config, dupes, geocode as geo, linkinfo, placecheck as PC
from . import db as D
from . import pipeline as PL
from .cards import get_card, groups_from_posts, in_group, save_card, search
from .box_setup import apply_setup, create_missing, load_setup, refile_suggested
from .export_parser import read_export
from .publish.snapshot import load_settings, set_phone_hidden
from .runner import Runner
from .importer import import_export
from .types import BUY_STATUSES, RESOURCE_STATUSES, STATUSES, TYPES

TYPE_LABELS = {k: t.label for k, t in TYPES.items()}
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024
PICTURE_MAX_BYTES = 20 * 1024 * 1024


def _date(ts: int) -> str:
    if not ts:
        return ""
    if ts > 100_000_000_000:  # milliseconds
        ts //= 1000
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return ""


def _cell(v) -> str:
    """Stop spreadsheet apps from running a cell as a formula."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def _float(v) -> float | None:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


SHORTCODE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


BUSY_PUBLISHING = "The phone dashboard is already being published. Wait a minute, then try again."


def create_app(db_path: Path, stages: "PL.Stages | None" = None, auto_understand: bool | None = None) -> FastAPI:
    app = FastAPI(title="Instagram sorter")
    here = Path(__file__).parent
    templates = Jinja2Templates(directory=str(here / "templates"))
    templates.env.filters["date"] = _date
    app.mount("/static", StaticFiles(directory=str(here / "static")), name="static")
    conn = D.connect(db_path)
    lock = threading.RLock()  # one shared connection; serialise every use of it
    try:
        create_missing(conn, load_setup())  # boxes the setup file asks for, such as new sub-boxes
        refile_suggested(conn)  # read posts whose suggested box now files by itself
        from . import repos as RP
        RP.backfill(conn)  # posts read before the Repos box existed (no Claude call)
        from . import ai_box as AI
        AI.backfill(conn)  # AI posts read before the AI box existed (no Claude call)
        from . import podcasts as PODS
        PODS.backfill(conn)  # podcast posts read before the Podcasts box existed (no Claude call)
        from . import games_box as GAMES
        GAMES.backfill(conn)  # game posts read before the Videogames box existed (no Claude call)
        from . import profumi as PF
        PF.ensure_box(conn)  # Profumi inside your Shopping box, made once
        PF.backfill(conn)  # perfume posts read before Profumi existed (no Claude call)
    except Exception:  # noqa: BLE001 - a bad setup file never stops the app starting
        pass
    try:
        from . import recipes as RC
        from . import recipes_doc as RD
        RC.refresh_all(conn)  # recipe files catch up with anything changed while the app was off
        RD.start_background(config.data_dir())  # and the Google Doc, when it is set up
    except Exception as e:  # noqa: BLE001 - recipes never stop the app starting
        from .log import LOG
        LOG.warning("recipe files not updated at start: %s", e)
    stages = stages or PL.Stages()
    busy = threading.Lock()  # one post is understood at a time
    publishing = threading.Lock()  # one build or upload of the phone dashboard at a time
    if auto_understand is None:
        auto_understand = os.environ.get("SORTER_AUTO_UNDERSTAND", "1") != "0"
    def publish_after_run():
        from .publish import deploy as DP
        from .publish.snapshot import load_settings as _ls
        if not _ls(config.data_dir()).get("cloudflare_project"):
            return ""
        with publishing:  # waits for a publish you started by hand
            DP.publish(conn, config.data_dir(), site_root(), lock=lock)
        return "Published to your phone."

    from . import usage
    usage.enable(db_path)
    runner = Runner(db_path, stages, busy, on_done=publish_after_run)

    def first_catch_up():
        from . import checks as CK
        try:
            counts = CK.catch_up(conn, lock=lock)
            try:
                from . import tidy as TD
                with lock:
                    TD.refresh(conn)
            except Exception:  # noqa: BLE001 - spelling suggestions are a bonus
                pass
        except Exception as e:  # never stop the app for this; the page says it didn't finish
            with lock:
                D.set_state(conn, "checks_catchup", json.dumps({"error": str(e)}))
            return
        with lock:
            D.set_state(conn, "checks_catchup", json.dumps(counts))
    with lock:
        caught_up = D.get_state(conn, "checks_catchup") is not None
    if not caught_up:
        threading.Thread(target=first_catch_up, name="checks-catch-up", daemon=True).start()
    if auto_understand:
        runner.resume_if_wanted()  # the PC was switched off mid-run: carry on

    def pictures_at_start():
        """Covers, posters and landmark photos for posts read before pictures existed (free catalogues only,
        no Instagram, no Claude). Before, this ran only when an Understand all run finished."""
        from . import pictures as PX
        try:
            PX.fetch_all(conn, data_dir=config.data_dir(), lock=lock)
        except Exception as e:  # noqa: BLE001 - pictures are a bonus
            from .log import LOG
            LOG.warning("pictures at start stopped: %s", e)
    if auto_understand:
        threading.Thread(target=pictures_at_start, name="pictures-at-start", daemon=True).start()

    catching = {"thread": None, "stop": threading.Event(), "done": 0, "total": 0, "result": None}

    def catch_up_info() -> dict:
        from . import catch_up as CU
        from . import settings as ST
        t = catching["thread"]
        running = bool(t and t.is_alive())
        info = {"running": running, "done": catching["done"], "total": catching["total"],
                "result": catching["result"]}
        if not running:
            with lock:
                info.update(CU.estimate(conn, ST.load(config.data_dir())))
        return info

    @app.post("/catch-up/start")
    def catch_up_start():
        from . import catch_up as CU
        t = catching["thread"]
        if t and t.is_alive():
            return RedirectResponse("/settings#catch-up", status_code=303)
        if runner.status().get("running"):
            msg = "Posts are being read right now. Press Catch up again when that run has finished."
            return RedirectResponse(f"/settings?message={quote(msg)}#catch-up", status_code=303)
        with lock:
            ids = CU.candidates(conn)
        catching.update(stop=threading.Event(), done=0, total=len(ids), result=None)

        def go():
            own = D.connect(db_path)
            try:
                def progress(pid, out):
                    catching["done"] += 1
                catching["result"] = CU.run(own, stages, ids=ids, should_stop=catching["stop"].is_set,
                                            on_post=progress)
            except Exception as e:  # noqa: BLE001 - shown on the Settings page
                catching["result"] = {"read": 0, "recipes": 0, "shopping": 0, "failed": 0, "stopped": "fatal",
                                      "error": str(e)}
            finally:
                own.close()
        catching["thread"] = threading.Thread(target=go, name="catch-up", daemon=True)
        catching["thread"].start()
        return RedirectResponse("/settings#catch-up", status_code=303)

    def same_boxes() -> list[dict]:
        from . import box_merge as BM
        with lock:
            pairs = BM.find(conn)
            for p_ in pairs:
                p_["swap"] = BM._can_go(conn, p_["keep"])  # both made here: you can pick which one stays
        return pairs

    @app.post("/boxes/merge")
    def boxes_merge(keep: int = Form(...), goes: int = Form(...)):
        from . import box_merge as BM
        with lock:
            try:
                n = BM.merge(conn, keep, goes)
            except ValueError as e:
                return RedirectResponse(f"/settings?message={quote(str(e))}#same-boxes", status_code=303)
        msg = f"Merged. {n} post{'' if n == 1 else 's'} moved. Undo it on Recent changes."
        return RedirectResponse(f"/settings?message={quote(msg)}#same-boxes", status_code=303)

    @app.post("/boxes/not-same")
    def boxes_not_same(a: int = Form(...), b: int = Form(...)):
        from . import box_merge as BM
        with lock:
            BM.not_same(conn, a, b)
        return RedirectResponse("/settings#same-boxes", status_code=303)

    @app.post("/catch-up/stop")
    def catch_up_stop():
        catching["stop"].set()
        return RedirectResponse("/settings#catch-up", status_code=303)

    syncing = {"thread": None}

    def sync_status() -> dict:
        from . import sync as SY
        t = syncing["thread"]
        with lock:
            last = SY.last_run(conn)
        st = SY.load_state(config.data_dir())
        st.pop("held", None)  # a list of shortcodes: the page doesn't need it
        return {"running": bool(t and t.is_alive()), "last": last, **st}

    def start_sync() -> bool:
        from . import sync as SY
        t = syncing["thread"]
        if t and t.is_alive():
            return False

        def go():
            res = SY.run_sync(conn, config.data_dir(), lock=lock)
            with lock:
                due = PL.second_tries_due(conn)
            if res.status == "ok" and (res.new_posts or due) and auto_understand:
                runner.start()  # new saves, and posts that came back empty a week ago get their second try
        syncing["thread"] = threading.Thread(target=go, name="sync", daemon=True)
        syncing["thread"].start()
        return True

    def run_status() -> dict:
        from .status import hours_left
        st = runner.status()
        with lock:
            st["left"] = PL.unread_count(conn)
            st["failed_total"] = PL.failed_count(conn)
            st["eta"] = hours_left(conn, st["left"]) if st.get("running") else ""
            from .status import progress
            st["progress"] = progress(conn)
            order, first = PL.read_order(conn)
        st["order"], st["inbox_first"], st["orders"] = order, first, PL.READ_ORDERS
        return st

    sched_cache = {"at": 0.0, "value": None}

    def schedule_on(fresh: bool = False):
        import time as _t
        from . import schedule as SC
        if fresh or _t.monotonic() - sched_cache["at"] > 60:  # schtasks takes a moment; ask at most once a minute
            sched_cache.update(at=_t.monotonic(), value=SC.is_on())
        return sched_cache["value"]

    updating = {"thread": None, "message": ""}

    def thumb_url(shortcode: str) -> str:
        if SHORTCODE.match(shortcode or "") and (Path(stages.thumbs_dir) / f"{shortcode}.webp").exists():
            return f"/thumbs/{shortcode}.webp"
        return ""

    templates.env.globals["thumb"] = thumb_url
    templates.env.filters["swatches"] = lambda v: [c for c in (x.strip() for x in str(v or "").split(","))
                                                   if re.fullmatch(r"#[0-9a-fA-F]{6}", c)]

    # Only answer requests addressed to this computer (blocks DNS rebinding) ...
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    # ... and refuse form posts sent from other websites.
    @app.middleware("http")
    async def same_origin_posts(request: Request, call_next):
        if request.method == "POST":
            own = f"{request.url.scheme}://{request.headers.get('host', '')}"
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            if origin is not None:
                ok = origin == own
            elif referer:
                ok = referer == own or referer.startswith(own + "/")
            else:
                ok = True  # no browser sends a cross-site form post without Origin today
            if not ok:
                return PlainTextResponse("Cross-site request refused", status_code=403)
        return await call_next(request)

    @app.exception_handler(HTTPException)
    async def html_errors(request: Request, exc: HTTPException):
        if "application/json" in request.headers.get("accept", "") or request.url.path.endswith(".json"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return page(request, "error.html", status=exc.status_code, message=exc.detail)

    def page(request, name, status=200, **ctx):
        from . import checks as CK
        with lock:
            tree, inbox = D.box_tree(conn), D.inbox_count(conn)
            dup_count = len(dupes.find_duplicates(conn))
            look_count = CK.open_total(conn) + conn.execute(
                "SELECT COUNT(*) FROM name_merges WHERE status = 'open'").fetchone()[0]
        return templates.TemplateResponse(
            request, name, {"type_labels": TYPE_LABELS, "tree": tree, "inbox": inbox, "dup_count": dup_count,
                            "look_count": look_count, **ctx},
            status_code=status)

    def box_or_404(cid):
        c = D.get_collection(conn, cid)
        if c is None:
            raise HTTPException(404, "No such box")
        return c

    def post_types(post_id) -> list[str]:
        out = []
        for b in D.boxes_for_post(conn, post_id):
            t = D.effective_type(conn, b["id"])
            if t != "none" and t not in out:
                out.append(t)
        return out

    def back(request, fallback="/"):
        ref = request.headers.get("referer") or ""
        return ref if urlsplit(ref).hostname in LOCAL_HOSTS else fallback

    def recheck(pid: int) -> None:
        from . import checks as CK
        CK.run_checks(conn, pid)

    @app.get("/needs-a-look", response_class=HTMLResponse)
    def needs_a_look(request: Request, show: str = ""):
        from . import checks as CK
        with lock:
            groups = CK.groups(conn)
            first = D.get_state(conn, "checks_catchup")
            from . import tidy as TD
            names = TD.suggestions(conn)
        try:
            first_counts = json.loads(first["value"]) if first else None
        except ValueError:
            first_counts = None
        return page(request, "needs_a_look.html", title="Needs a look", groups=groups, show=show, names=names,
                    first_counts=first_counts, kinds=CK.KINDS, running=first is None)

    def flag_or_404(flag_id: int) -> dict:
        from . import checks as CK
        f = CK.get_flag(conn, flag_id)
        if f is None:
            raise HTTPException(404, "No such doubt")
        return f

    @app.post("/flags/{flag_id}/{answer}")
    def flag_answer(request: Request, flag_id: int, answer: str, value: str = Form(""), target_id: int = Form(0)):
        from . import checks as CK
        with lock:
            flag_or_404(flag_id)
            try:
                if answer == "right":
                    CK.its_right(conn, flag_id)
                elif answer == "ignore":
                    CK.ignore(conn, flag_id)
                elif answer == "fix":
                    CK.fix(conn, flag_id, value)
                elif answer == "move":
                    CK.move(conn, flag_id, target_id)
                elif answer == "pick":
                    CK.pick_match(conn, flag_id, target_id)
                elif answer == "closed":
                    CK.mark_closed(conn, flag_id)
                elif answer == "next_year":
                    CK.next_year(conn, flag_id)
                else:
                    raise HTTPException(400, "Unknown answer")
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, "/needs-a-look"), status_code=303)

    @app.post("/tidy/{mid}/use")
    def tidy_use(mid: int, value: str = Form(...)):
        from . import tidy as TD
        with lock:
            try:
                TD.accept(conn, mid, value)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse("/needs-a-look#names", status_code=303)

    @app.post("/tidy/{mid}/decline")
    def tidy_decline(mid: int):
        from . import tidy as TD
        with lock:
            TD.decline(conn, mid)
        return RedirectResponse("/needs-a-look#names", status_code=303)

    @app.post("/tidy/refresh")
    def tidy_refresh():
        from . import tidy as TD
        with lock:
            TD.refresh(conn)
        return RedirectResponse("/needs-a-look#names", status_code=303)

    @app.post("/needs-a-look/ignore-all")
    def flags_ignore_all(request: Request, check: str = Form(...)):
        from . import checks as CK
        if check not in CK.KINDS:
            raise HTTPException(400, "Unknown kind")
        with lock:
            CK.ignore_all(conn, check)
        return RedirectResponse("/needs-a-look", status_code=303)

    @app.post("/posts/{pid}/unhide")
    def post_unhide(request: Request, pid: int, collection_id: int = Form(...)):
        from . import checks as CK
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            CK.unhide(conn, pid, collection_id)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        from . import status as STS
        run, sync = run_status(), sync_status()
        project = str(load_settings(config.data_dir()).get("cloudflare_project") or "")
        on = schedule_on()
        with lock:
            cols = D.flat_boxes(conn, include_hidden=True)
            alone = {r[0] for r in conn.execute("SELECT id FROM collections WHERE leave_alone = 1")}
            alone_any = D.left_alone_boxes(conn)
            hid = D.hidden_boxes(conn)
            D.ensure_hidden(conn)
            hid_self = {r[0] for r in conn.execute("SELECT collection_id FROM box_hidden")}
            lines = STS.lines(conn, config.data_dir(), run=run, sync=sync, schedule_on=on, publish_project=project)
            credits = STS.credits(conn, config.data_dir())
            gone_count = conn.execute("SELECT COUNT(*) FROM posts WHERE gone = 1 AND id NOT IN "
                                      "(SELECT post_id FROM merges)").fetchone()[0]
        off_phone = set(load_settings(config.data_dir())["hidden_boxes"])
        for c in cols:
            c.update(alone=c["id"] in alone, alone_above=c["id"] in alone_any and c["id"] not in alone,
                     hidden=c["id"] in hid_self, hidden_above=c["id"] in hid and c["id"] not in hid_self,
                     on_phone=c["id"] not in off_phone)
        from . import rediscover as RD
        with lock:
            week = RD.digest_text(RD.digest(conn))
        if week:
            lines.append({"what": "Weekly", "ok": None, "text": "Last weekly check: " + week})
        if updating["message"]:
            lines.insert(0, {"what": "Update", "ok": None, "text": updating["message"]})
        return page(request, "home.html", collections=cols, run=run, sync=sync, status_lines=lines, credits=credits,
                    gone_count=gone_count, log_file=str(log_path()))

    def settings_page(request, status=200, **extra):
        from . import backup as B
        from . import settings as ST
        from .status import credits as _credits
        with lock:
            credits = _credits(conn, config.data_dir())
        return page(request, "settings.html", status=status, title="Settings", sync=sync_status(),
                    schedule_on=schedule_on(), settings=ST.load(config.data_dir()), credits=credits,
                    backups=[b.name for b in B.list_backups(config.data_dir())],
                    backups_dir=str(B.backups_dir(config.data_dir())), update_state=updating["message"],
                    recipes=recipes_info(), catch_up=catch_up_info(), same_boxes=same_boxes(), **extra)

    def recipes_info() -> dict:
        from . import recipes as RC
        from . import recipes_doc as RD
        return {**RC.status(config.data_dir()), "default": str(config.data_dir() / "recipes"),
                "doc": RD.status(config.data_dir())}

    @app.get("/settings", response_class=HTMLResponse)
    def settings_get(request: Request, message: str = ""):
        return settings_page(request, message=message[:300])

    @app.post("/settings/save", response_class=HTMLResponse)
    def settings_save(request: Request, backup_dir: str = Form(""), price_input: str = Form(""),
                      price_output: str = Form(""), price_search: str = Form(""), tmdb_api_key: str = Form(""),
                      tmdb_region: str = Form("IT"), recipes_dir: str = Form(""),
                      igdb_client_id: str = Form(""), igdb_client_secret: str = Form("")):
        from . import settings as ST
        region = tmdb_region.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", region):
            return settings_page(request, status=400, error="The country must be two letters, like IT or NO.")
        changes = {"backup_dir": backup_dir.strip(), "tmdb_api_key": tmdb_api_key.strip(), "tmdb_region": region,
                   "igdb_client_id": igdb_client_id.strip(), "igdb_client_secret": igdb_client_secret.strip(),
                   "recipes_dir": recipes_dir.strip().strip('"')}
        for k, v in (("price_input", price_input), ("price_output", price_output), ("price_search", price_search)):
            try:
                f = float(v.replace(",", ".").replace("$", "").strip())
            except ValueError:
                return settings_page(request, status=400, error=f"{v!r} is not a number.")
            if f < 0:
                return settings_page(request, status=400, error="Prices can't be negative.")
            changes[k] = f
        moved = changes["recipes_dir"] != str(ST.load(config.data_dir()).get("recipes_dir") or "")
        ST.save(config.data_dir(), **changes)
        if moved:
            with lock:
                recipes_follow()  # write every recipe into the new folder
        return RedirectResponse("/settings?message=Saved.", status_code=303)

    @app.post("/settings/backup", response_class=HTMLResponse)
    def settings_backup(request: Request):
        from .backup import backup_conn
        with lock:
            made = backup_conn(conn, "by-hand")
        if made is None:
            return settings_page(request, status=500, error="The backup failed. Is the disk full?")
        return RedirectResponse(f"/settings?message=Backed up to {quote(made.name)}.", status_code=303)

    @app.post("/settings/schedule", response_class=HTMLResponse)
    def settings_schedule(request: Request, state: str = Form(...)):
        from . import schedule as SC
        try:
            msg = SC.install() if state == "on" else SC.remove()
        except RuntimeError as e:
            return settings_page(request, status=400, error=str(e))
        schedule_on(fresh=True)
        return RedirectResponse("/settings?message=" + quote(msg), status_code=303)

    @app.post("/settings/update")
    def settings_update():
        from . import updater as UP
        t = updating["thread"]
        if t and t.is_alive():
            return RedirectResponse("/settings#update", status_code=303)

        def go():
            updating["message"] = "Updating: getting the newest version ..."
            res = UP.update()
            updating["message"] = res.message
            if not (res.ok and res.changed):
                return
            if runner.status().get("running"):
                updating["message"] = "Updated. Finishing the post being read, then restarting ..."
                runner.stop(keep_wanted=True)  # reading carries on after the restart
                runner.wait(15 * 60)
            updating["message"] = "Updated. Restarting: a new sorter window opens in a moment."
            UP.start_fresh_copy(config.port())
            import time as _t
            _t.sleep(1)
            os._exit(0)
        updating["thread"] = threading.Thread(target=go, name="update", daemon=True)
        updating["thread"].start()
        return RedirectResponse("/settings#update", status_code=303)

    @app.get("/gone", response_class=HTMLResponse)
    def gone_page(request: Request):
        with lock:
            posts = conn.execute("""SELECT p.*, COALESCE(c.summary, '') AS summary FROM posts p
                                    LEFT JOIN cards c ON c.post_id = p.id WHERE p.gone = 1
                                    AND p.id NOT IN (SELECT post_id FROM merges) ORDER BY p.saved_at DESC""").fetchall()
        return page(request, "list.html", title="No longer on Instagram", posts=posts)

    @app.get("/understand/status")
    def understand_status():
        return run_status()

    @app.get("/sync/status")
    def sync_status_json():
        return sync_status()

    @app.post("/sync/run")
    def sync_run():
        start_sync()
        return RedirectResponse("/settings#sync", status_code=303)

    @app.post("/sync/resume")
    def sync_resume():
        from . import sync as SY
        SY.resume(config.data_dir())
        start_sync()
        return RedirectResponse("/settings#sync", status_code=303)

    @app.post("/understand/all")
    def understand_all():
        runner.start()
        return RedirectResponse("/", status_code=303)

    @app.post("/understand/order")
    async def understand_order(request: Request):
        form = await request.form()
        with lock:
            PL.set_read_order(conn, str(form.get("order") or ""), bool(form.get("inbox_first")))
        return RedirectResponse("/#understand", status_code=303)

    @app.post("/understand/retry-failed")
    def understand_retry():
        runner.start(retry_failed=True)
        return RedirectResponse("/", status_code=303)

    @app.post("/understand/stop")
    def understand_stop():
        runner.stop()
        return RedirectResponse("/", status_code=303)

    def rows_for(ids: list[int]) -> list[dict]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        got = {r["id"]: dict(r) for r in conn.execute(
            f"""SELECT p.*, COALESCE(c.summary, '') AS summary FROM posts p LEFT JOIN cards c ON c.post_id = p.id
                WHERE p.id IN ({marks})""", ids)}
        return [got[i] for i in ids if i in got]

    @app.get("/inbox", response_class=HTMLResponse)
    def inbox(request: Request):
        from . import bulk as BK
        with lock:
            groups = BK.inbox_groups(conn)
            for g in groups:
                g["preview"] = rows_for(g["ids"][:BK.PREVIEW])
            auto_total, auto_rows, auto_last = BK.auto_filed(conn)
            wins = [g for g in groups if g["kind"] == "box"][:3]
            hard_total = sum(g["count"] for g in groups if g["kind"] in ("type", "new", "none"))
            read_total = hard_total + sum(g["count"] for g in groups if g["kind"] == "box")
            from . import sorting as SO
            sort_size = SO.get_size(conn)
            boxes = [b for b in D.flat_boxes(conn) if b["id"] not in D.left_alone_boxes(conn)]
        return page(request, "inbox.html", title="To sort", groups=groups, auto_total=auto_total, boxes=boxes,
                    wins=wins, hard_total=hard_total, sort_size=sort_size, read_total=read_total,
                    auto_rows=auto_rows, auto_last=auto_last, auto_on=BK.auto_on(config.data_dir()),
                    total=sum(g["count"] for g in groups))

    @app.get("/inbox/group", response_class=HTMLResponse)
    def inbox_group(request: Request, key: str = ""):
        from . import bulk as BK
        with lock:
            g = BK.group_by_key(conn, key)
            if g is None:
                return RedirectResponse("/inbox", status_code=303)
            posts = rows_for(g["ids"])
            boxes = [b for b in D.flat_boxes(conn) if b["id"] not in D.left_alone_boxes(conn)]
        return page(request, "inbox_group.html", title=g["title"], group=g, posts=posts, boxes=boxes)

    # -- the easier To sort page: a page of 12 for one box, a focus card for the hard ones, Ignore --------------
    def _count(form, k: str) -> int:
        try:
            return max(0, int(form.get(k) or 0))
        except ValueError:
            return 0

    def _form_list(form, name: str) -> list[int]:
        try:
            return list(dict.fromkeys(int(x) for x in form.getlist(name)))
        except ValueError:
            raise HTTPException(400, "Bad post id")

    def _batch_ids(form) -> list[int]:
        try:
            return [int(x) for x in str(form.get("u") or "").split(",") if x.strip()]
        except ValueError:
            return []

    def _undo_these(batch_ids: list[int]) -> dict:
        """Undo only the filing or Ignore this sorting screen just made (never older history).
        Returns how many posts went back from filing and from Ignore, and the last post touched."""
        from . import bulk as BK
        out = {"file": 0, "ignore": 0, "post": None}
        for bid in reversed(batch_ids):
            row = conn.execute("SELECT kind, detail FROM batches WHERE id = ? AND undone_at IS NULL "
                               "AND kind IN ('file', 'ignore')", (bid,)).fetchone()
            if row is None:
                continue
            steps = json.loads(row["detail"] or "[]")
            BK.undo(conn, bid, backup=False)
            out[row["kind"]] += len({x.get("post") for x in steps if x.get("post")})
            out["post"] = out["post"] or (steps[-1]["post"] if steps else None)
        return out

    def _group_ids(form) -> list[int]:
        """The posts of a To sort group, by its key (big groups would pass Starlette's 1,000-field limit as ids)."""
        from . import bulk as BK
        key = str(form.get("key") or "")
        if key and not form.getlist("ids"):
            g = BK.group_by_key(conn, key)
            if g is None:
                raise HTTPException(400, "That group has changed. Go back to To sort and try again.")
            return g["ids"]
        return form_ids(form)

    @app.post("/bulk/ignore")
    async def bulk_ignore(request: Request):
        from . import sorting as SO
        form = await request.form()
        with lock:
            ids = _group_ids(form)
            if not ids:
                raise HTTPException(400, "Tick at least one post.")
            SO.ignore_posts(conn, ids)
        back_to = str(form.get("back") or "")
        return RedirectResponse(back_to if back_to.startswith("/") and not back_to.startswith("//") else "/inbox",
                                status_code=303)

    @app.get("/sort", response_class=HTMLResponse)
    def sort_page(request: Request, key: str = "", f: int = 0, i: int = 0, l: int = 0, u: str = "",
                  size: str = ""):
        from . import sorting as SO
        with lock:
            if size:
                SO.set_size(conn, size)
            p = SO.page(conn, key)
            n_size = SO.get_size(conn)
            n_skipped = 0 if p else len(SO.skipped(conn, "box"))
            posts = rows_for(p["ids"]) if p else []
            box = D.get_collection(conn, p["group"]["box_id"]) if p else None
        return page(request, "sort_page.html", title="Sort", p=p, posts=posts, box=box, u=re.sub(r"[^0-9,]", "", u),
                    size=n_size, skipped=n_skipped,
                    f=max(0, f), i=max(0, i), l=max(0, l))

    @app.post("/sort/file")
    async def sort_file(request: Request):
        from . import bulk as BK
        from . import sorting as SO
        form = await request.form()
        shown, ticked = _form_list(form, "all"), set(_form_list(form, "ids"))
        f, i, l = _count(form, "f"), _count(form, "i"), _count(form, "l")
        try:
            box_id = int(form.get("box_id") or 0)
        except ValueError:
            raise HTTPException(400, "Pick a box.")
        with lock:
            box_or_404(box_id)
            if box_id not in {b["id"] for b in SO.target_boxes(conn)}:
                raise HTTPException(400, "That box is marked Leave alone or hidden.")
            inbox = {p["id"] for p in D.list_posts(conn, None)}
            ticked_now = [x for x in shown if x in ticked and x in inbox]
            rest = [x for x in shown if x not in ticked and x in inbox]
            made = []
            if ticked_now:
                made.append(BK.file_posts(conn, ticked_now, box_id))
                f += len(ticked_now)
            if rest and form.get("ignore_rest"):
                made.append(SO.ignore_posts(conn, rest))
                i += len(rest)
            elif rest:
                SO.skip(conn, rest)
                l += len(rest)
        u = ",".join(str(b) for b in made if b)
        return RedirectResponse(f"/sort?key={quote(str(form.get('key') or ''))}&f={f}&i={i}&l={l}&u={u}",
                                status_code=303)

    @app.post("/sort/ignore")
    async def sort_ignore(request: Request):
        """Ignore every post on the page."""
        from . import sorting as SO
        form = await request.form()
        shown = _form_list(form, "all")
        f, i, l = _count(form, "f"), _count(form, "i"), _count(form, "l")
        with lock:
            inbox = {p["id"] for p in D.list_posts(conn, None)}
            todo = [x for x in shown if x in inbox]
            made = SO.ignore_posts(conn, todo)
        return RedirectResponse(f"/sort?key={quote(str(form.get('key') or ''))}&f={f}&i={i + len(todo)}&l={l}"
                                f"&u={made or ''}", status_code=303)

    @app.post("/sort/skipped")
    async def sort_skipped(request: Request):
        """The skipped posts: show them again, or ignore them all."""
        from . import sorting as SO
        form = await request.form()
        what = form.get("what") if form.get("what") in ("hard", "all") else "box"
        with lock:
            if form.get("do") == "ignore":
                SO.ignore_posts(conn, SO.skipped(conn, what))
            SO.unskip(conn, what)
        return RedirectResponse({"hard": "/sort/hard", "all": "/sort/hard?all=1"}.get(what, "/sort"), status_code=303)

    @app.post("/sort/skip")
    async def sort_skip(request: Request):
        from . import sorting as SO
        form = await request.form()
        shown = _form_list(form, "all")
        f, i, l = _count(form, "f"), _count(form, "i"), _count(form, "l")
        with lock:
            SO.skip(conn, shown)
        return RedirectResponse(f"/sort?key={quote(str(form.get('key') or ''))}&f={f}&i={i}&l={l + len(shown)}",
                                status_code=303)

    @app.post("/sort/undo")
    async def sort_undo(request: Request):
        form = await request.form()
        f, i, l = _count(form, "f"), _count(form, "i"), _count(form, "l")
        with lock:
            back_n = _undo_these(_batch_ids(form))
        f, i = max(0, f - back_n["file"]), max(0, i - back_n["ignore"])
        return RedirectResponse(f"/sort?key={quote(str(form.get('key') or ''))}&f={f}&i={i}&l={l}", status_code=303)

    @app.get("/sort/end", response_class=HTMLResponse)
    def sort_end(request: Request, f: int = 0, i: int = 0, l: int = 0):
        from . import sorting as SO
        with lock:
            n_size = SO.get_size(conn)
        return page(request, "sort_page.html", title="Sort", p=None, posts=[], box=None, ended=True, size=n_size,
                    f=max(0, f), i=max(0, i), l=max(0, l))

    @app.get("/sort/hard", response_class=HTMLResponse)
    def sort_hard(request: Request, n: int = 0, f: int = 0, i: int = 0, s: int = 0, pid: int = 0, u: str = "",
                  size: str = "", all: int = 0):
        """One card at a time: the hard ones (no existing box named), or with all=1 every read post in To sort."""
        what = "all" if all else "hard"
        from . import sorting as SO
        n = max(0, n)
        with lock:
            if size:
                SO.set_size(conn, size)
            n_size = SO.get_size(conn)
            queue = SO.hard_queue(conn, what)
            if pid and pid in queue:
                current = pid
            else:
                current = queue[0] if queue else None
            done = n >= n_size or current is None
            n_skipped = len(SO.skipped(conn, what)) if done else 0
            p = None if done else rows_for([current])[0]
            ch = SO.choices(conn, current) if p else {"yes": None, "chips": []}
            boxes = SO.target_boxes(conn) if p else []
        return page(request, "sort_card.html", title="One at a time" if all else "Sort the hard ones", p=p, choices=ch, boxes=boxes,
                    n=n, f=max(0, f), i=max(0, i), s=max(0, s), done=done, empty=not queue, size=n_size, skipped=n_skipped, all=1 if all else 0, what=what,
                    u=re.sub(r"[^0-9,]", "", u))

    @app.post("/sort/hard/act")
    async def sort_hard_act(request: Request):
        from . import bulk as BK
        from . import sorting as SO
        form = await request.form()
        n, f, i, s = (_count(form, k) for k in ("n", "f", "i", "s"))
        try:
            pid = int(form.get("pid") or 0)
        except ValueError:
            raise HTTPException(400, "Bad post id")
        action = form.get("action") or "file"
        made = None
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            in_inbox = pid in {p["id"] for p in D.list_posts(conn, None)}
            if action == "file":
                targets = SO.target_boxes(conn)
                path = str(form.get("box_path") or "").strip()
                try:
                    want = int(form.get("box_id") or 0)
                except ValueError:
                    want = 0
                if path:  # the Other box field wins: Enter in it also sends the Yes button's box
                    box = next((b for b in targets if b["path"].casefold() == path.casefold()), None)
                else:
                    box = next((b for b in targets if want and b["id"] == want), None)
                if box is None:
                    raise HTTPException(400, "Pick an existing box. Leave alone and hidden boxes can't be used.")
                if in_inbox:
                    made = BK.new_batch(conn, "file", f'Filed into "{box["path"].split(" > ")[-1]}"',
                                        BK.file_steps(conn, [pid], box["id"], "hand"))
                    recheck(pid)
                    f += 1
            elif action == "ignore":
                made = SO.ignore_posts(conn, [pid])
                if made:
                    i += 1
            elif action == "skip":
                SO.skip(conn, [pid])
                s += 1
            else:
                raise HTTPException(400, "Unknown action")
        mode = "&all=1" if form.get("all") == "1" else ""
        return RedirectResponse(f"/sort/hard?n={n + 1}&f={f}&i={i}&s={s}&u={made or ''}{mode}", status_code=303)

    @app.post("/sort/hard/undo")
    async def sort_hard_undo(request: Request):
        form = await request.form()
        n, f, i, s = (_count(form, k) for k in ("n", "f", "i", "s"))
        mode = "&all=1" if form.get("all") == "1" else ""
        with lock:
            back_n = _undo_these(_batch_ids(form))
        if back_n["post"] is None:
            return RedirectResponse(f"/sort/hard?n={n}&f={f}&i={i}&s={s}{mode}", status_code=303)
        f, i = max(0, f - back_n["file"]), max(0, i - back_n["ignore"])
        return RedirectResponse(f"/sort/hard?n={max(0, n - 1)}&f={f}&i={i}&s={s}&pid={back_n['post']}{mode}",
                                status_code=303)

    def form_ids(form) -> list[int]:
        try:
            return sorted({int(x) for x in form.getlist("ids")})
        except ValueError:
            raise HTTPException(400, "Bad post id")

    @app.post("/bulk/file")
    async def bulk_file(request: Request):
        from . import bulk as BK
        form = await request.form()
        try:
            box_id = int(form.get("box_id", "0"))
        except ValueError:
            raise HTTPException(400, "Pick a box.")
        with lock:
            ids = _group_ids(form)
            if not ids:
                raise HTTPException(400, "Tick at least one post.")
            box_or_404(box_id)
            try:
                BK.file_posts(conn, ids, box_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(form.get("back") or "/inbox", status_code=303)

    @app.post("/bulk/new")
    async def bulk_new(request: Request):
        from . import bulk as BK
        form = await request.form()
        type_ = str(form.get("type") or "none")
        if type_ not in config.COLLECTION_TYPES:
            raise HTTPException(400, f"Unknown type: {type_}")
        with lock:
            ids = _group_ids(form)
            if not ids:
                raise HTTPException(400, "Tick at least one post.")
            try:
                BK.make_box_and_file(conn, ids, str(form.get("name") or ""), type_)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse("/inbox", status_code=303)

    @app.post("/bulk/same")
    async def bulk_same(request: Request):
        """ "Same as box": this proposed name means one of your boxes. File the group there and remember it."""
        from . import bulk as BK
        from . import names as N
        form = await request.form()
        try:
            box_id = int(form.get("box_id", "0"))
        except ValueError:
            raise HTTPException(400, "Pick a box.")
        with lock:
            ids = _group_ids(form)
            if not ids:
                raise HTTPException(400, "Tick at least one post.")
            box = box_or_404(box_id)
            try:
                N.remember(conn, str(form.get("name") or ""), box_id)
                BK.file_posts(conn, ids, box_id, label=f'"{form.get("name")}" is the same as "{box["name"]}": '
                                                       f'filed {len(ids)}')
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(form.get("back") or "/inbox", status_code=303)

    @app.post("/bulk/selected")
    async def bulk_selected(request: Request):
        """The tick boxes on a box page: move, tag or take out."""
        from . import bulk as BK
        form = await request.form()
        ids = form_ids(form)
        if not ids:
            raise HTTPException(400, "Tick at least one post.")
        try:
            here = int(form.get("here", "0"))
            target = int(form.get("target", "0") or 0)
        except ValueError:
            raise HTTPException(400, "Bad box")
        action = form.get("action")
        with lock:
            box_or_404(here)
            try:
                if action == "move":
                    box_or_404(target)
                    BK.move_posts(conn, ids, here, target)
                elif action == "tag":
                    BK.tag_posts(conn, ids, str(form.get("tag") or ""))
                elif action == "out":
                    BK.take_out_posts(conn, ids, here)
                else:
                    raise HTTPException(400, "Unknown action")
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(f"/collections/{here}", status_code=303)

    @app.post("/bulk/auto")
    def bulk_auto(on: str = Form("")):
        from . import settings as ST
        ST.save(config.data_dir(), auto_file=(on == "on"))
        return RedirectResponse("/inbox", status_code=303)

    @app.post("/bulk/undo-auto")
    def bulk_undo_auto(request: Request, post_id: int = Form(...), box_id: int = Form(...)):
        from . import bulk as BK
        with lock:
            BK.undo_one(conn, post_id, box_id)
        return RedirectResponse(back(request, "/inbox"), status_code=303)

    @app.get("/changes", response_class=HTMLResponse)
    def changes(request: Request):
        from . import bulk as BK
        with lock:
            batches = BK.recent(conn)
        return page(request, "changes.html", title="Recent changes", batches=batches)

    @app.post("/changes/{batch_id}/undo")
    def change_undo(request: Request, batch_id: int):
        from . import bulk as BK
        with lock:
            try:
                BK.undo(conn, batch_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, "/changes"), status_code=303)

    @app.post("/changes/undo-last")
    def change_undo_last(request: Request):
        """Z on a To sort post: undo the last filing you made."""
        from . import bulk as BK
        with lock:
            row = conn.execute("SELECT id FROM batches WHERE undone_at IS NULL AND kind = 'file' "
                               "ORDER BY at DESC, id DESC LIMIT 1").fetchone()
            if row is None:
                raise HTTPException(400, "Nothing to undo.")
            pid = json.loads(conn.execute("SELECT detail FROM batches WHERE id = ?", (row[0],)).fetchone()[0])[-1]["post"]
            BK.undo(conn, row[0], backup=False)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/collections/{cid}", response_class=HTMLResponse)
    def collection(request: Request, cid: int, group: str = "", value: str = ""):
        with lock:
            c = box_or_404(cid)
            crumbs = D.ancestors(conn, cid)
            kind = D.effective_type(conn, cid)
            tdef = TYPES.get(kind, TYPES["none"])
            posts = D.posts_in_boxes(conn, D.descendant_ids(conn, cid))
            groups = {f: groups_from_posts(posts, f) for f in tdef.group_by}
            if group and value:
                posts = [p for p in posts if in_group(p, group, value)]
            kids = D.children(conn, cid)
            alone = D.is_left_alone(conn, cid)
            alone_self = bool(conn.execute("SELECT leave_alone FROM collections WHERE id = ?", (cid,)).fetchone()[0])
            hidden_self = D.is_hidden_self(conn, cid)
            inside = set(D.descendant_ids(conn, cid))
            targets = [b for b in D.flat_boxes(conn) if b["id"] not in inside]
            above = [a["id"] for a in D.ancestors(conn, cid)][:-1]
            alone_all = D.left_alone_boxes(conn)
            file_targets = [b for b in D.flat_boxes(conn) if b["id"] not in alone_all and b["id"] != cid]
            from . import about as AB
            from . import stillopen as SO
            about = AB.get_about(conn, cid)
            about_above = next((AB.get_about(conn, a["id"]) for a in reversed(D.ancestors(conn, cid)[:-1])
                                if AB.get_about(conn, a["id"])), {})
            still = SO.status(conn)
            still_n = len(SO.candidates(conn, cid)) if kind == "places" else 0
        hidden_ids = set(load_settings(config.data_dir())["hidden_boxes"])
        on_phone = cid not in hidden_ids
        hidden_above = any(a in hidden_ids for a in above)
        row_statuses = STATUSES.get(kind, ())
        status_of = {}
        if row_statuses:
            for p_ in posts:
                try:
                    status_of[p_["id"]] = (json.loads(p_["card_fields"] or "{}") or {}).get("status") or ""
                except (ValueError, IndexError, KeyError):
                    status_of[p_["id"]] = ""
        products = {}
        if kind in ("shopping",):
            from . import products as PR
            with lock:
                products = PR.for_posts(conn, [p_["id"] for p_ in posts])
        return page(request, "list.html", title=c["name"], collection=c, crumbs=crumbs, kind=kind, products=products, buy_statuses=BUY_STATUSES, row_statuses=row_statuses, status_of=status_of, about=about, about_above=about_above, still=still, still_n=still_n,
                    tdef=tdef, posts=posts, groups=groups, kids=kids, group=group, value=value, on_phone=on_phone,
                    hidden_above=hidden_above, alone=alone, alone_self=alone_self, move_targets=targets,
                    file_targets=file_targets,
                    hidden_self=hidden_self)

    @app.post("/collections/{cid}/about")
    def set_box_about(cid: int, city: str = Form(""), country: str = Form("")):
        from . import about as AB
        from . import checks as CK
        with lock:
            box_or_404(cid)
            need = bool(city.strip()) and AB.city_coords(conn, city, country) is None
        hit = None
        if need:  # one free OpenStreetMap look-up, outside the lock
            from . import geocode as G
            try:
                hit = G.search(", ".join(x for x in (city.strip(), country.strip()) if x))
            except Exception:  # noqa: BLE001 - offline: saved without a position, the check skips it
                hit = None
        with lock:
            AB.set_about(conn, cid, city, country, lookup=lambda _q: hit)
            for p in D.posts_in_boxes(conn, D.descendant_ids(conn, cid)):
                CK.run_checks(conn, p["id"])
        return RedirectResponse(f"/collections/{cid}", status_code=303)

    @app.get("/collections/{cid}/still-open")
    def still_open_page(request: Request, cid: int):
        from . import stillopen as SO
        with lock:
            c = box_or_404(cid)
            n = len(SO.candidates(conn, cid))
            st = SO.status(conn)
        from . import settings as ST
        each = SO.cost_each(ST.load(config.data_dir()))
        return page(request, "still_open.html", title="Check these are still open", collection=c, n=n,
                    each=each, total=each * n, st=st)

    @app.post("/collections/{cid}/still-open")
    def still_open_go(cid: int):
        from . import stillopen as SO
        with lock:
            box_or_404(cid)
            st = SO.status(conn)
            if st and st.get("running"):
                raise HTTPException(409, "A check is already running.")
            ids = SO.candidates(conn, cid)
        if ids:
            SO.start(conn, cid, ids, lock=lock)
        return RedirectResponse(f"/collections/{cid}/still-open", status_code=303)

    @app.post("/collections/{cid}/leave-alone")
    def set_leave_alone(cid: int, on: str = Form(""), to: str = Form("")):
        with lock:
            box_or_404(cid)
            D.set_leave_alone(conn, cid, on == "on")
            recipes_follow()
        return after(cid, to)

    @app.post("/collections/{cid}/move")
    def move_box(cid: int, parent_id: int = Form(0)):
        with lock:
            box_or_404(cid)
            if parent_id:
                box_or_404(parent_id)
            try:
                D.move_box(conn, cid, parent_id or None)
            except ValueError as e:
                raise HTTPException(400, str(e))
            recipes_follow()
        return RedirectResponse(f"/collections/{cid}", status_code=303)

    def recipes_follow():
        """A box was hidden, left alone, moved or given a type: the recipe files follow (under the lock)."""
        try:
            from .recipes import refresh_all
            refresh_all(conn)
        except Exception as e:  # noqa: BLE001
            from .log import LOG
            LOG.warning("recipe files not updated: %s", e)

    def after(cid: int, to: str):
        return RedirectResponse("/#boxes" if to == "home" else f"/collections/{cid}", status_code=303)

    @app.post("/collections/{cid}/publish")
    def set_on_phone(cid: int, show: str = Form(""), to: str = Form("")):
        with lock:
            box_or_404(cid)
            set_phone_hidden(config.data_dir(), cid, show != "on")
        return after(cid, to)

    @app.post("/collections/{cid}/hide")
    def set_hide(cid: int, on: str = Form(""), to: str = Form("")):
        with lock:
            box_or_404(cid)
            D.set_hidden(conn, cid, on == "on")
            set_phone_hidden(config.data_dir(), cid, on == "on")
            recipes_follow()
        return after(cid, to)

    @app.post("/collections/{cid}/type")
    def set_type(cid: int, type: str = Form(...)):
        if type not in config.COLLECTION_TYPES:
            raise HTTPException(400, f"Unknown type: {type}")
        with lock:
            box_or_404(cid)
            D.set_collection_type(conn, cid, type)
            recipes_follow()
        return RedirectResponse("/", status_code=303)

    @app.post("/collections/{cid}/children")
    def new_subbox(cid: int, name: str = Form("")):
        with lock:
            box_or_404(cid)
            try:
                new = D.create_subbox(conn, cid, name)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(f"/collections/{new}", status_code=303)

    @app.get("/collections/{cid}/export.csv")
    def export_csv(cid: int):
        with lock:
            c = box_or_404(cid)
            kind = D.effective_type(conn, cid)
            keys = [f.key for f in TYPES.get(kind, TYPES["none"]).fields]
            rows = []
            for p in D.posts_in_boxes(conn, D.descendant_ids(conn, cid)):
                card = get_card(conn, p["id"])
                rows.append({"url": p["url"], "author": p["author"], "saved": _date(p["saved_at"]),
                             "summary": card["summary"], "tags": card["tags"], "notes": card["notes"],
                             **{k: card["fields"].get(k, "") for k in keys}})
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["url", "author", "saved", "summary", "tags", "notes", *keys])
        w.writeheader()
        w.writerows({k: _cell(v) for k, v in r.items()} for r in rows)
        ascii_name = "".join(ch for ch in c["name"] if ch.isascii() and (ch.isalnum() or ch in " -_")).strip() or "box"
        disp = f'attachment; filename="{ascii_name}.csv"; filename*=UTF-8\'\'{quote(c["name"])}.csv'
        return Response(("\ufeff" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": disp})

    @app.get("/collections/{cid}/export.kml")
    def export_kml(cid: int, city: str = ""):
        from . import kml as K
        with lock:
            c = box_or_404(cid)
            alone = D.left_alone_posts(conn)
            marks, skipped = [], 0
            for p in D.posts_in_boxes(conn, D.descendant_ids(conn, cid)):
                if p["id"] in alone:
                    continue
                card = get_card(conn, p["id"])
                f = card["fields"]
                if city and " ".join(str(f.get("city") or "").casefold().split()) != " ".join(city.casefold().split()):
                    continue
                m = K.placemark(f.get("name") or card["summary"][:60] or p["author"], f.get("lat"), f.get("lon"),
                                K.describe(f, card["notes"], p["url"]))
                if m:
                    marks.append(m)
                else:
                    skipped += 1
        title = c["name"] + (f" – {city}" if city else "")
        name = title
        ascii_name = "".join(ch for ch in name if ch.isascii() and (ch.isalnum() or ch in " -_")).strip() or "places"
        disp = f'attachment; filename="{ascii_name}.kml"; filename*=UTF-8\'\'{quote(name)}.kml'
        return Response(K.document(title, marks).encode("utf-8"), media_type="application/vnd.google-earth.kml+xml",
                        headers={"Content-Disposition": disp, "X-Places-Without-Pin": str(skipped)})

    @app.get("/collections/{cid}/places.json")
    def places_json(cid: int):
        out = []
        with lock:
            box_or_404(cid)
            for p in D.posts_in_boxes(conn, D.descendant_ids(conn, cid)):
                f = json.loads(p["card_fields"] or "{}")
                lat, lon = _float(f.get("lat")), _float(f.get("lon"))
                if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    continue
                out.append({"id": p["id"], "name": f.get("name") or p["author"], "lat": lat, "lon": lon,
                            "city": f.get("city", ""), "summary": p["summary"], "author": p["author"],
                            "url": p["url"]})
        return JSONResponse(out)

    @app.get("/collections/{cid}/map", response_class=HTMLResponse)
    def place_map(request: Request, cid: int):
        with lock:
            c = box_or_404(cid)
            crumbs = D.ancestors(conn, cid)
            kids = D.children(conn, cid)
            groups = groups_from_posts(D.posts_in_boxes(conn, D.descendant_ids(conn, cid)), "city")
        return page(request, "map.html", title=c["name"], collection=c, crumbs=crumbs, kids=kids, groups=groups)

    @app.get("/posts/{pid}", response_class=HTMLResponse)
    def post_page(request: Request, pid: int, message: str = ""):
        with lock:
            p = D.get_post(conn, pid)
            if p is None:
                raise HTTPException(404, "No such post")
            card = get_card(conn, pid)
            kinds = post_types(pid)
            boxes = D.boxes_for_post(conn, pid)
            alone_boxes = D.left_alone_boxes(conn)
            all_boxes = [b for b in D.flat_boxes(conn) if b["id"] not in alone_boxes]
            analysis = conn.execute("SELECT * FROM analysis WHERE post_id = ?", (pid,)).fetchone()
            events = conn.execute("SELECT * FROM events WHERE post_id = ? ORDER BY start_date", (pid,)).fetchall()
            into = dupes.merged_into(conn, pid)
            into_post = D.get_post(conn, into) if into else None
            matches = [D.get_post(conn, m) for m in dupes.matches_for(conn, pid)] if into is None else []
            merged_here = [D.get_post(conn, r[0]) for r in
                           conn.execute("SELECT post_id FROM merges WHERE into_id = ? ORDER BY post_id", (pid,))]
            fits, nb_box = [], None
            if analysis and analysis["status"] == "done":
                inside = {x["id"] for x in boxes}
                named = [b for b in all_boxes if b["path"] == analysis["suggested_box"] and b["id"] not in inside]
                typed = [b for b in all_boxes if analysis["suggested_type"] not in ("", "none")
                         and D.effective_type(conn, b["id"]) == analysis["suggested_type"]
                         and b["id"] not in inside and b not in named]
                from . import names as N
                nb = analysis["new_box_name"] or (TYPES[analysis["suggested_type"]].label
                                                  if analysis["suggested_type"] in TYPES
                                                  and analysis["suggested_type"] != "none" else "")
                nb_box = N.same_box(conn, nb) if nb else None
                if nb_box and nb_box["id"] not in inside:
                    named = [b for b in all_boxes if b["id"] == nb_box["id"]] + [b for b in named if b["id"] != nb_box["id"]]
                    typed = [b for b in typed if b["id"] != nb_box["id"]]
                fits = (named + typed)[:9]
            check = PC.current_check(conn, pid)
        seen, sections = set(), []
        for k in kinds:
            fs = [f for f in TYPES[k].fields if f.key not in seen]
            seen.update(f.key for f in fs)
            sections.append((TYPES[k].label, fs))
        from . import checks as CK
        with lock:
            flags = CK.for_post(conn, pid)
            hidden = CK.hidden_from(conn, pid)
            in_inbox = not boxes and into is None
            following = next_inbox(pid) if in_inbox else None
        from . import rediscover as RD
        with lock:
            let_go = RD.is_let_go(conn, pid)
            saved_times = RD.times_saved(conn).get(pid, 1)
        post_statuses = []
        for k in kinds:
            for st_word in STATUSES.get(k, ()):
                if st_word not in post_statuses:
                    post_statuses.append(st_word)
        from . import products as PR
        with lock:
            products = PR.for_post(conn, pid)
        return page(request, "post.html", post=p, card=card, kinds=kinds, sections=sections, products=products,
                    buy_statuses=BUY_STATUSES,
                    post_statuses=post_statuses, message=message[:200], let_go=let_go, saved_times=saved_times,
                    boxes=boxes, all_boxes=all_boxes, title=p["author"], analysis=analysis, events=events,
                    into=into_post, matches=matches, fits=fits, merged_here=merged_here, check=check,
                    check_label=PC.LABELS.get(check["status"], "") if check else "",
                    gmaps=PC.maps_link(card["fields"]), flags=flags, hidden_from=hidden,
                    in_inbox=in_inbox, following=following, nb_box=nb_box)

    @app.post("/posts/{pid}/understand")
    def post_understand(pid: int):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "Another post is being read right now. Wait for it to finish, then try again.")
        try:
            PL.understand_post(conn, pid, stages, lock=lock)
        finally:
            busy.release()
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.post("/posts/{pid}/accept")
    def post_accept(request: Request, pid: int, action: str = Form(...), collection_id: int = Form(0),
                    name: str = Form(""), type: str = Form("none"), next: str = Form("")):
        from . import bulk as BK
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            following = next_inbox(pid) if next else None
            if action == "box":
                box = box_or_404(collection_id)
                if box["id"] in D.left_alone_boxes(conn):
                    raise HTTPException(400, "That box is marked Leave alone.")
                target = box["id"]
            elif action == "new":
                if type not in config.COLLECTION_TYPES:
                    raise HTTPException(400, f"Unknown type: {type}")
                name = name.strip()
                from . import names as N
                found = N.same_box(conn, name)  # already a box with this name: file there, no second box
                try:
                    target = found["id"] if found else D.create_box(conn, name, type)
                except ValueError as e:
                    raise HTTPException(400, str(e))
            else:
                raise HTTPException(400, "Unknown action")
            box = D.get_collection(conn, target)
            BK.new_batch(conn, "file", f'Filed into "{box["name"]}"', BK.file_steps(conn, [pid], target, "hand"))
            recheck(pid)
        return RedirectResponse(f"/posts/{following}" if following else f"/posts/{pid}", status_code=303)

    def next_inbox(pid: int) -> int | None:
        """The To sort post after this one (newest saves first)."""
        ids = [p["id"] for p in D.list_posts(conn, None)]
        if pid in ids:
            i = ids.index(pid)
            rest = ids[i + 1:] + ids[:i]
        else:
            rest = ids
        return rest[0] if rest else None

    @app.post("/posts/{pid}/unmerge")
    def post_unmerge(pid: int):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            dupes.unmerge(conn, pid)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/duplicates", response_class=HTMLResponse)
    def duplicates_page(request: Request):
        with lock:
            groups = [{"reason": g["reason"], "posts": [D.get_post(conn, i) for i in g["ids"]],
                       "summaries": {i: get_card(conn, i)["summary"] for i in g["ids"]}}
                      for g in dupes.find_duplicates(conn)]
        return page(request, "duplicates.html", title="Duplicates", groups=groups)

    def _ids(form) -> list[int]:
        try:
            return sorted({int(x) for x in form.getlist("ids")})
        except ValueError:
            raise HTTPException(400, "Bad post id")

    @app.post("/duplicates/merge")
    async def duplicates_merge(request: Request):
        form = await request.form()
        ids = _ids(form)
        try:
            keep = int(form.get("keep", ""))
        except ValueError:
            raise HTTPException(400, "Pick the post to keep.")
        others = [i for i in ids if i != keep]
        if keep not in ids or not others:
            raise HTTPException(400, "Pick the post to keep and at least one to merge into it.")
        with lock:
            try:
                for o in others:
                    dupes.merge(conn, keep=keep, other=o)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, "/duplicates"), status_code=303)

    @app.post("/duplicates/dismiss")
    async def duplicates_dismiss(request: Request):
        ids = _ids(await request.form())
        with lock:
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    dupes.dismiss(conn, a, b)
        return RedirectResponse(back(request, "/duplicates"), status_code=303)

    @app.get("/thumbs/{name}")
    def thumbs(name: str):
        code = name.removesuffix(".webp")
        url = thumb_url(code) if name.endswith(".webp") else ""
        if not url:
            raise HTTPException(404, "No thumbnail")
        return FileResponse(Path(stages.thumbs_dir) / f"{code}.webp", media_type="image/webp")

    @app.post("/posts/{pid}/card")
    async def post_card(request: Request, pid: int):
        form = await request.form()
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            card = get_card(conn, pid)
            fields = dict(card["fields"])
            for k, v in form.items():
                if k.startswith("f_"):
                    fields[k[2:]] = str(v).strip()
            mine = {k: "you" for k, v in fields.items() if v and str(card["fields"].get(k) or "") != v}
            save_card(conn, pid, summary=form.get("summary"), notes=form.get("notes"), tags=form.get("tags"),
                      fields=fields, sources=mine)
            recheck(pid)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.post("/posts/{pid}/boxes")
    def post_boxes(request: Request, pid: int, collection_id: int = Form(...), action: str = Form("add")):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            box_or_404(collection_id)
            try:
                if action == "add":
                    D.add_to_box(conn, pid, collection_id)
                elif action == "remove":
                    D.remove_from_box(conn, pid, collection_id)
                else:
                    raise ValueError("Unknown action")
            except ValueError as e:
                raise HTTPException(400, str(e))
            recheck(pid)
        return RedirectResponse(back(request, f"/posts/{pid}"), status_code=303)

    @app.post("/posts/{pid}/geocode")
    def post_geocode(pid: int):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            fields = dict(get_card(conn, pid)["fields"])
        try:
            hit = geo.geocode(fields)
        except OSError as e:
            raise HTTPException(502, f"Could not reach OpenStreetMap: {e}")
        if hit is None:
            raise HTTPException(404, "OpenStreetMap found no match. Add an address or city and try again.")
        fields["lat"], fields["lon"] = hit
        with lock:
            save_card(conn, pid, fields=fields, sources={"lat": "lookup", "lon": "lookup"})
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.post("/posts/{pid}/check-place")
    def post_check_place(pid: int):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            PC.ensure_table(conn)
            with conn:  # forget the last result so the place is looked up again
                conn.execute("DELETE FROM place_checks WHERE post_id = ?", (pid,))
        PC.check_post(conn, pid, lock=lock)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/collections/{cid}/reading", response_class=HTMLResponse)
    def reading_list(request: Request, cid: int, group: str = "", value: str = ""):
        with lock:
            c = box_or_404(cid)
            crumbs = D.ancestors(conn, cid)
            posts = D.posts_in_boxes(conn, D.descendant_ids(conn, cid))
            groups = {f: groups_from_posts(posts, f) for f in TYPES["resources"].group_by}
            if group and value:
                posts = [p for p in posts if in_group(p, group, value)]
            items = []
            for p in posts:
                f = json.loads(p["card_fields"] or "{}")
                link = f.get("url", "")
                if urlsplit(link).scheme not in ("http", "https"):
                    link = ""
                items.append({"post": p, "f": f, "link": link})
        return page(request, "reading.html", title=c["name"], collection=c, crumbs=crumbs, items=items,
                    groups=groups, group=group, value=value, statuses=RESOURCE_STATUSES)

    @app.post("/posts/{pid}/status")
    def post_status(request: Request, pid: int, status: str = Form(...)):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            allowed = {s for t in post_types(pid) for s in STATUSES.get(t, ())}
            if not allowed:
                raise HTTPException(400, "Put this post in a box with a type first: statuses depend on the type.")
            if status not in allowed:
                raise HTTPException(400, f"Unknown status: {status}")
            fields = dict(get_card(conn, pid)["fields"])
            fields["status"] = status
            save_card(conn, pid, fields=fields, sources={"status": "you"})
        return RedirectResponse(back(request, f"/posts/{pid}"), status_code=303)

    @app.post("/posts/{pid}/products/{idx}/status")
    def product_status(request: Request, pid: int, idx: int, status: str = Form(...)):
        from . import products as PR
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            try:
                PR.set_status(conn, pid, idx, status)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, f"/posts/{pid}"), status_code=303)

    @app.post("/posts/{pid}/products/{idx}")
    def product_edit(pid: int, idx: int, name: str = Form(""), brand: str = Form(""), price: str = Form(""),
                     shop: str = Form(""), action: str = Form("save")):
        from . import products as PR
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            if action == "remove":
                PR.remove(conn, pid, idx)
            else:
                PR.edit(conn, pid, idx, name=name, brand=brand, price=price, shop=shop)
            from . import checks as CK
            CK.run_checks(conn, pid)
        return RedirectResponse(f"/posts/{pid}#products", status_code=303)

    # --- using the saves ---------------------------------------------------------------------------------------
    @app.get("/still-want", response_class=HTMLResponse)
    def still_want(request: Request):
        from . import rediscover as RD
        with lock:
            ids = RD.stale(conn)
            posts = [dict(D.get_post(conn, i)) | {"card": get_card(conn, i)} for i in ids]
            left = len(RD.stale(conn, n=100000))
        return page(request, "still_want.html", title="Still want it?", posts=posts, left=left)

    @app.post("/still-want/{pid}/{what}")
    def still_want_answer(request: Request, pid: int, what: str):
        from . import rediscover as RD
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            try:
                RD.mark(conn, pid, {"keep": "kept", "letgo": "let_go"}.get(what, what))
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, "/still-want"), status_code=303)

    @app.post("/posts/{pid}/let-go")
    def post_let_go(pid: int):
        from . import rediscover as RD
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            RD.mark(conn, pid, "let_go")
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.post("/posts/{pid}/bring-back")
    def post_bring_back(pid: int):
        from . import rediscover as RD
        with lock:
            RD.bring_back(conn, pid)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/stats", response_class=HTMLResponse)
    def stats_page(request: Request):
        from . import rediscover as RD
        with lock:
            st = RD.stats(conn)
        return page(request, "stats.html", title="Stats", st=st)

    @app.get("/spot-check", response_class=HTMLResponse)
    def spot_check(request: Request):
        from . import rediscover as RD
        with lock:
            sample = RD.spot_sample(conn)
            for x in sample:
                p_ = D.get_post(conn, x["id"])
                x.update(author=p_["author"], shortcode=p_["shortcode"], url=p_["url"],
                         summary=get_card(conn, x["id"])["summary"])
            score = RD.spot_score(conn)
        return page(request, "spot_check.html", title="Spot check", sample=sample, score=score)

    @app.post("/spot-check/{pid}/{verdict}")
    def spot_check_answer(request: Request, pid: int, verdict: str, kind: str = Form("none")):
        from . import rediscover as RD
        with lock:
            try:
                RD.spot_verdict(conn, pid, verdict, kind)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(back(request, "/spot-check"), status_code=303)

    @app.post("/search/ask")
    def search_ask(question: str = Form(...)):
        from . import extract as X
        from . import finder as FD
        from . import rediscover as RD
        if not question.strip():
            return RedirectResponse("/search", status_code=303)
        with lock:
            opts = FD.options(conn)
        try:
            params = RD.ask(conn, question, opts)
        except X.ExtractError as e:
            raise HTTPException(502, str(e))
        return RedirectResponse("/search?" + urlencode({**params, "message": f"Asked: {question.strip()[:120]}"}),
                                status_code=303)

    @app.post("/posts/{pid}/reread")
    def post_reread(pid: int, hint: str = Form("")):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "Another post is being read right now. Wait for it to finish, then try again.")
        try:
            res = PL.understand_post(conn, pid, stages, lock=lock, hint=hint.strip()[:300])
        finally:
            busy.release()
        msg = "Read again" + (" with your hint." if hint.strip() else ".") if res.get("ok") else f"Couldn't read it: {res.get('error')}"
        return RedirectResponse(f"/posts/{pid}?message={quote(msg)}", status_code=303)

    @app.post("/posts/{pid}/look-up")
    def post_look_up(pid: int):
        from . import catalogue as CT
        from . import settings as ST
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            with conn:
                conn.execute("DELETE FROM catalogue_tries WHERE post_id = ?", (pid,))  # you asked: look again
        st = ST.load(config.data_dir())
        try:
            res = CT.look_up_post(conn, pid, lock=lock, tmdb_key=ST.tmdb_key(config.data_dir()),
                                  region=str(st.get("tmdb_region") or "IT"))
        except Exception as e:  # noqa: BLE001 - offline
            raise HTTPException(502, f"The catalogue couldn't be reached: {e}")
        msg = {"filled": "Found it", "choose": "More than one match: pick one above",
               "none": "No clear match in the catalogue", "": "Nothing to look up"}[res]
        return RedirectResponse(f"/posts/{pid}?message={quote(msg)}", status_code=303)

    @app.post("/posts/{pid}/fetch-link")
    def post_fetch_link(pid: int):
        with lock:
            if D.get_post(conn, pid) is None:
                raise HTTPException(404, "No such post")
            url = get_card(conn, pid)["fields"].get("url", "")
        if not url:
            raise HTTPException(400, "Add the resource's link (Url) first.")
        try:
            info = linkinfo.link_info(url)
        except ValueError as e:
            raise HTTPException(400, str(e))
        with lock:
            card = get_card(conn, pid)
            fields = dict(card["fields"])
            got = {}
            if not fields.get("title") and info["title"]:
                fields["title"] = info["title"]
                got["title"] = "lookup"
            save_card(conn, pid, fields=fields, sources=got,
                      summary=card["summary"] or info["description"] or None)
        return RedirectResponse(f"/posts/{pid}", status_code=303)

    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, q: str = "", type: str = "", box: str = "", city: str = "", status: str = "",
                    year: str = "", letgo: str = "", message: str = ""):
        from . import finder as FD
        params = FD.clean({"q": q, "type": type, "box": box, "city": city, "status": status, "year": year,
                           "letgo": letgo})
        with lock:
            results, total = FD.find(conn, params)
            opts = FD.options(conn)
        title = f"Search: {q}" if q else "Search"
        return page(request, "list.html", title=title, posts=results, q=q, picture_form=True, filters=params,
                    filter_options=opts, total=total, saved_searches=FD.saved(config.data_dir()),
                    search_qs=urlencode(params), message=message)

    @app.post("/search/save")
    def search_save(name: str = Form(""), q: str = Form(""), type: str = Form(""), box: str = Form(""),
                    city: str = Form(""), status: str = Form(""), year: str = Form(""), letgo: str = Form("")):
        from . import finder as FD
        params = {"q": q, "type": type, "box": box, "city": city, "status": status, "year": year, "letgo": letgo}
        try:
            FD.save_search(config.data_dir(), name, params)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return RedirectResponse("/search?" + urlencode({**FD.clean(params), "message": f"Saved as {name.strip()}."}),
                                status_code=303)

    @app.post("/search/forget")
    def search_forget(name: str = Form(...)):
        from . import finder as FD
        FD.forget_search(config.data_dir(), name)
        return RedirectResponse("/search", status_code=303)

    @app.post("/search/picture", response_class=HTMLResponse)
    def search_by_picture(request: Request, picture: UploadFile = File(...)):
        from . import vision as V
        title = "Looks like your picture"
        raw = picture.file.read(PICTURE_MAX_BYTES + 1)
        if len(raw) > PICTURE_MAX_BYTES:
            return page(request, "list.html", status=413, title=title, posts=[], picture_form=True,
                        error="That picture is too large (20 MB at most).")
        try:
            import numpy  # noqa: F401
            import fastembed  # noqa: F401
        except ImportError:
            return page(request, "list.html", status=501, title=title, posts=[], picture_form=True,
                        error='Picture search needs the vision extra: py -m pip install -e ".[vision]"')
        try:
            from PIL import Image
            import io
            im = Image.open(io.BytesIO(raw))
            im.load()
            im = im.convert("RGB")
        except Exception:
            return page(request, "list.html", status=400, title=title, posts=[], picture_form=True,
                        error="That file isn't a picture the sorter can read (try a JPEG or PNG).")
        try:
            V.refresh(conn, config.data_dir(), lock=lock)
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "query.png"
                im.save(f)
                hits = V.search_picture(conn, f, lock=lock)
        except Exception as e:
            return page(request, "list.html", status=500, title=title, posts=[], picture_form=True,
                        error=f"Picture search failed: {e}")
        with lock:
            rows = {r["id"]: dict(r) for r in conn.execute(
                "SELECT p.id, p.shortcode, p.url, p.author, p.saved_at, c.summary FROM posts p "
                "LEFT JOIN cards c ON c.post_id = p.id")}
        return page(request, "list.html", title=title, posts=[rows[pid] for pid, _ in hits if pid in rows],
                    picture_form=True)

    def site_root() -> Path:
        return config.site_dir()

    def build_site():
        from .publish.site import write_site
        from .vision import refresh
        refresh(conn, config.data_dir(), lock=lock)
        with lock:
            return write_site(conn, config.data_dir(), site_root())

    @app.get("/dashboard")
    def dashboard_bare():
        return RedirectResponse("/dashboard/", status_code=307)

    @app.get("/dashboard/{path:path}")
    def dashboard(path: str = ""):
        root = site_root().resolve()
        if not (root / "index.html").exists():
            try:
                build_site()
            except ValueError as e:
                raise HTTPException(500, str(e))
        target = (root / (path or "index.html")).resolve()
        if target.is_dir():
            target = target / "index.html"
        if not target.is_relative_to(root) or not target.is_file() or target.name == "_headers":
            raise HTTPException(404, "Not found")
        return FileResponse(target, headers={"Cache-Control": "no-cache", "X-Robots-Tag": "noindex"})

    @app.post("/publish", response_class=HTMLResponse)
    def publish(request: Request):
        from .publish import deploy as DP
        if not publishing.acquire(blocking=False):
            return page(request, "publish_result.html", status=409, error=BUSY_PUBLISHING)
        try:
            res = DP.publish(conn, config.data_dir(), site_root(), lock=lock)
        except ValueError as e:
            return page(request, "publish_result.html", status=400, error=str(e))
        except RuntimeError as e:
            return page(request, "publish_result.html", status=502, error=str(e))
        finally:
            publishing.release()
        return page(request, "publish_result.html", summary=res.summary, url=res.url, note=res.note)

    @app.post("/publish/build")
    def publish_build():
        if not publishing.acquire(blocking=False):
            raise HTTPException(409, BUSY_PUBLISHING)
        try:
            build_site()
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            publishing.release()
        return RedirectResponse("/dashboard/", status_code=303)

    @app.post("/import", response_class=HTMLResponse)
    def do_import(request: Request, export: UploadFile = File(...)):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "export.zip"
            written = 0
            with open(p, "wb") as f:
                while chunk := export.file.read(1 << 20):
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        return page(request, "import_result.html", status=413,
                                    error="That file is too large. Request an export of saved items only.")
                    f.write(chunk)
            try:
                data = read_export(p)
            except ValueError as e:
                return page(request, "import_result.html", status=400, error=str(e))
        with lock:
            from .backup import backup_conn
            backup_conn(conn, "import")
            summary = import_export(conn, data)
            set_up = apply_setup(conn, load_setup(), summary.new_collection_ids)
            set_up += create_missing(conn, load_setup())
        started = runner.start() if auto_understand else False
        return page(request, "import_result.html", summary=summary, skipped=data.skipped, started=started,
                    set_up=set_up)

    return app
