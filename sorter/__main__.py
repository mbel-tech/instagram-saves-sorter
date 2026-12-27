import argparse

from . import config


def main(argv=None) -> None:
    from .log import setup as setup_log
    setup_log()
    config.load_mac_keys()
    ap = argparse.ArgumentParser(prog="py -m sorter", description="Private sorter for your Instagram saved posts.")
    sub = ap.add_subparsers(dest="cmd")
    u = sub.add_parser("understand", help="Download, transcribe and have Claude read saved posts, one at a time.")
    u.add_argument("--limit", type=int, default=None, help="Stop after this many posts (default: all of them).")
    u.add_argument("--box", type=int, help="Only posts in this box (its number is in the box's web address).")
    u.add_argument("--redo", action="store_true", help="Also read posts that were already understood.")
    pb = sub.add_parser("publish", help="Build the phone dashboard and upload it to Cloudflare Pages.")
    pb.add_argument("--build-only", action="store_true", help="Only build it (open /dashboard/ to preview).")
    tg = sub.add_parser("tag", help="Add tags to read posts that have none (a small text-only request each).")
    tg.add_argument("--limit", type=int, default=None, help="Stop after this many posts.")
    pc = sub.add_parser("check-places", help="Check place addresses (OpenStreetMap, then Claude web search).")
    sy = sub.add_parser("sync", help="Check Instagram for new saves now (read-only, slow), then read and publish them.")
    sy.add_argument("--resume", action="store_true", help="Clear a pause after you've fixed the login in your browser.")
    sy.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)  # run by Task Scheduler: log to a file
    co = sub.add_parser("collection", help="Tell the weekly check which box an Instagram collection is: paste its "
                                           "address from instagram.com (…/saved/<name>/<id>/). No request to Instagram.")
    co.add_argument("urls", nargs="+")
    sc = sub.add_parser("schedule", help="Turn the weekly check (Sundays) on or off (Windows Task Scheduler or macOS launchd).")
    sc.add_argument("state", choices=["on", "off"])
    tp = sub.add_parser("try-public", help="Test: open up to 20 random saves with no Instagram login and count what "
                                           "they give. Changes nothing in your library.")
    tp.add_argument("--posts", type=int, default=20, help="How many posts to try (20 at most).")
    sub.add_parser("backup", help="Make a copy of your library now (kept in the backups folder).")
    rs = sub.add_parser("restore", help="Put a backup back in place of your library (close the sorter first).")
    rs.add_argument("file", nargs="?", help="The backup file (see --list).")
    rs.add_argument("--list", action="store_true", help="Show the backups you have.")
    sh = sub.add_parser("shortcut", help="Make a desktop icon (and, if you like, start the sorter when you log in).")
    g = sh.add_mutually_exclusive_group()
    g.add_argument("--startup", action="store_true", help="Also start the sorter when you log in.")
    g.add_argument("--no-startup", action="store_true", help="Desktop icon only (removes the start-at-login one).")
    rc = sub.add_parser("recipes", help="Write every recipe as a .md file now (it also happens by itself).")
    rd = sub.add_parser("recipes-doc", help="The Recipes Google Doc: sign in and make it once, or update it now.")
    rd.add_argument("action", choices=["setup", "push"])
    ap.add_argument("--open", action="store_true", help="Open the sorter in your browser once it's running.")
    ap.add_argument("--wait-for-port", action="store_true", help=argparse.SUPPRESS)  # used by the Update button
    args = ap.parse_args(argv)
    from . import usage
    usage.enable(config.db_path())

    if args.cmd == "recipes":
        from . import db as D
        from . import recipes as RC
        done = RC.refresh_all(D.connect(config.db_path()))
        print(f"{done['written']} recipe files in {done['folder']} ({done['removed']} old ones removed).")
        return

    if args.cmd == "recipes-doc":
        from . import db as D
        from . import recipes as RC
        from . import recipes_doc as RD
        RC.refresh_all(D.connect(config.db_path()))  # the Doc is built from the files
        try:
            if args.action == "setup":
                url = RD.setup()
                print(f"Recipes Doc ready: {url}")
                print("Share it (Viewer is enough), then add it to the Claude project's Files.")
            else:
                print(f"Recipes Doc updated: {RD.push()} recipes. {RD.doc_url(config.data_dir())}")
        except RD.DocError as e:
            raise SystemExit(str(e))
        return

    if args.cmd == "backup":
        from .backup import make_backup
        if not config.db_path().exists():
            raise SystemExit("There is no library yet, so there is nothing to back up.")
        made = make_backup(config.db_path(), "by-hand")
        if made is None:
            raise SystemExit("The backup failed (is the disk full?).")
        print(f"Backed up to {made}")
        return

    if args.cmd == "restore":
        from . import backup as B
        if args.list or not args.file:
            found = B.list_backups(config.data_dir())
            if not found:
                print("No backups yet.")
            for f in found:
                print(f"  {f.name}  ({f.stat().st_size // 1024:,} KB)")
            if found and not args.file:
                print("Close the sorter, then run: py -m sorter restore <one of the names above>")
            return
        from pathlib import Path
        src = Path(args.file)
        if not src.is_file():
            src = B.backups_dir(config.data_dir()) / args.file
        try:
            safety = B.restore(config.db_path(), src)
        except (ValueError, RuntimeError) as e:
            raise SystemExit(str(e))
        print(f"Restored {src.name}. Your library as it was a moment ago is kept as {safety.name if safety else 'nothing (there was none)'}.")
        print("Start the sorter again with: py -m sorter")
        return

    if args.cmd == "shortcut":
        from . import shortcut as SH
        startup = args.startup
        if not args.startup and not args.no_startup:
            try:
                startup = input("Also start the sorter when you log in to this computer? [y/N] ").strip().lower() in ("y", "yes", "s", "si")
            except EOFError:
                startup = False
        try:
            for f in SH.make(startup):
                print(f"Made {f}")
        except RuntimeError as e:
            raise SystemExit(str(e))
        return

    if args.cmd == "tag":
        from . import db as D
        from . import tags as TG
        r = TG.tag_untagged(D.connect(config.db_path()), limit=args.limit)
        print(f"Tagged {r['tagged']} posts, {r['failed']} failed." + (f" Last error: {r['error']}" if r.get("error") else ""))
        return

    if args.cmd == "check-places":
        from . import db as D
        from . import placecheck as PC
        conn = D.connect(config.db_path())
        r = PC.check_unchecked(conn, on_post=lambda pid: print(f"checked post {pid}", flush=True))
        print(f"Checked {r['checked']} places." + (f" Stopped: {r['error']}" if r["error"] else ""))
        return

    if args.cmd == "schedule":
        from . import schedule as SC
        try:
            print(SC.install() if args.state == "on" else SC.remove())
        except RuntimeError as e:
            raise SystemExit(str(e))
        return

    if args.cmd == "collection":
        from . import config as _cfg, db as _db, sync as _sync
        conn = _db.connect(_cfg.db_path())
        for u in args.urls:
            print(_sync.teach(conn, _cfg.data_dir(), u))
        return

    if args.cmd == "try-public":
        from .public_test import main as try_public
        raise SystemExit(try_public(args.posts))

    if args.cmd == "sync":
        from .sync_cli import run
        raise SystemExit(run(resume=args.resume, scheduled=args.scheduled))

    if args.cmd == "publish":
        from . import db as D
        from .publish import deploy as DP
        from . import instances as INST
        older = INST.check(config.port()).is_older_sorter
        conn = D.connect(config.db_path())
        try:
            res = DP.publish(conn, config.data_dir(), config.site_dir(), build_only=args.build_only)
        except (RuntimeError, ValueError) as e:
            raise SystemExit(str(e))
        s = res.summary
        print(f"Dashboard: {s.posts} posts, {s.thumbs} thumbnails, {s.files} files.")
        print(res.url or res.note)
        if older:
            print(f"Warning: an older sorter is still open at http://127.0.0.1:{config.port()}. It can publish its "
                  "old phone files again by itself. Run `py -m sorter` to replace it with this version.")
        return

    if args.cmd == "understand":
        from . import db as D
        from .pipeline import Stages, run_batch
        conn = D.connect(config.db_path())
        import os
        from .runner import PAUSE_EVERY, PAUSE_MINUTES
        s = run_batch(conn, Stages(), limit=args.limit, box=args.box, redo=args.redo,
                      pause_every=int(os.environ.get("SORTER_BREAK_EVERY", PAUSE_EVERY)),
                      pause_s=float(os.environ.get("SORTER_BREAK_MINUTES", PAUSE_MINUTES)) * 60)
        print(f"Done: {s['done']} understood, {s['failed']} failed.")
        for e in s["errors"]:
            print("  " + e)
        return

    import uvicorn
    from .web import create_app
    url = f"http://127.0.0.1:{config.port()}"
    from . import instances as INST
    if args.wait_for_port:
        from .updater import wait_for_port
        print("Waiting for the old sorter to close ...")
        wait_for_port(config.port())
    found = INST.check(config.port())
    if found.kind == "same":
        if args.open or args.wait_for_port:  # the desktop icon while the sorter is already running: just show it
            import webbrowser
            webbrowser.open(url)
        print(f"The sorter is already running at {url}, with this same version. Nothing to restart.")
        return
    if found.is_older_sorter:
        if not INST.replace(config.port(), found):
            raise SystemExit(f"The older sorter at {url} is still running. Close its window (or restart the "
                             "computer), then run: py -m sorter")
        print("The older sorter closed. Starting the new one ...")
    elif found.kind == "other":
        raise SystemExit(f"Another program (not the sorter) is using {url}, so the sorter can't start. "
                         "Close that program, or set SORTER_PORT to another number.")
    if args.open or args.wait_for_port:
        import threading
        import webbrowser
        threading.Timer(2.0, lambda: webbrowser.open(url)).start()
    print(f"Instagram sorter is running at {url}  (library: {config.db_path()})")
    uvicorn.run(create_app(config.db_path()), host="127.0.0.1", port=config.port(), log_level="warning")


if __name__ == "__main__":
    main()
