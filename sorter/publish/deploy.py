"""Send the built dashboard to Cloudflare Pages with wrangler. Who may open it is decided by Cloudflare Access
(set up once, see README "Your phone dashboard"); this module only uploads files."""
import contextlib
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .site import SiteSummary, write_site
from .snapshot import load_settings

PROJECT = re.compile(r"^[a-z0-9][a-z0-9-]{0,57}$")  # Cloudflare Pages project names


@dataclass
class PublishResult:
    summary: SiteSummary
    url: str = ""
    note: str = ""


def deploy(site_dir: Path, project: str, *, runner=subprocess.run) -> str:
    """Upload site_dir to the Pages project. Returns the deployment address wrangler prints."""
    if not PROJECT.fullmatch(project or ""):
        raise ValueError(f"'{project}' is not a Cloudflare Pages project name (lowercase letters, digits, dashes).")
    npx = "npx.cmd" if sys.platform == "win32" else "npx"
    site_dir = Path(site_dir)
    # Run from the folder above the site and pass only its name: no odd characters from the full path reach
    # cmd.exe (npx.cmd on Windows), and wrangler doesn't pick up config files from the repo.
    argv = [npx, "--yes", "wrangler@4", "pages", "deploy", site_dir.name, "--project-name", project,
            "--branch", "main", "--commit-dirty=true"]
    try:
        r = runner(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                   cwd=str(site_dir.parent), stdin=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
    except FileNotFoundError as e:
        raise RuntimeError("Node.js is needed to publish: install it from nodejs.org, then try again.") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("The upload to Cloudflare took too long (15 minutes) and was stopped. "
                           "Check your internet connection and try again.") from e
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    if r.returncode != 0:
        tail = "\n".join(line for line in out.strip().splitlines()[-12:])
        raise RuntimeError(f"Cloudflare did not take the upload:\n{tail}")
    found = re.findall(r"https://[\w.-]+\.pages\.dev\S*", out)
    return found[-1].rstrip(".,") if found else f"https://{project}.pages.dev"


def publish(conn, data_dir: Path, site_dir: Path, *, build_only: bool = False, runner=subprocess.run,
            lock=None) -> PublishResult:
    """Build the site, and upload it when publish.json names a cloudflare_project. `lock` is held only while
    reading the library, not during the upload."""
    project = str(load_settings(data_dir).get("cloudflare_project") or "")
    tnote = ""
    if project and not build_only:  # the phone's taps first, so the new copy already shows them
        from .. import taps as TP
        t = TP.collect(conn, project, lock=lock, runner=runner)
        if t["applied"]:
            tnote = f" Took in {t['applied']} tap{'s' if t['applied'] != 1 else ''} from your phone."
        if t["error"]:
            tnote += f" Phone taps not collected: {t['error'][:200]}"
    from ..vision import refresh
    vnote = refresh(conn, data_dir, lock=lock)  # look-alikes (optional extra); short locks, not the whole time
    vnote = ((" " + vnote) if vnote.startswith("Look-alikes skipped") else "") + tnote
    from .. import db as D
    from .. import scrapbook as SB
    with lock or contextlib.nullcontext():
        summary = write_site(conn, data_dir, site_dir)
        waiting = D.get_state(conn, SB.WAITING) if project and not build_only else None
        if waiting:  # in this copy; what changes during the upload counts for the next one
            D.clear_state(conn, SB.WAITING)
    if build_only:
        return PublishResult(summary, note="Built only, not uploaded." + vnote)
    if not project:
        return PublishResult(summary, note='Built, but not online yet: set up Cloudflare once (README "Your phone '
                                           'dashboard") and add "cloudflare_project" to publish.json.' + vnote)
    try:
        deploy(site_dir, project, runner=runner)
    except Exception:
        if waiting:
            with lock or contextlib.nullcontext():
                D.set_state(conn, SB.WAITING, waiting["value"])
        raise
    with lock or contextlib.nullcontext():
        D.set_state(conn, "last_publish", f"https://{project}.pages.dev")
    return PublishResult(summary, url=f"https://{project}.pages.dev", note="Online. Your phone gets it next time "
                                                                           "you open the page." + vnote)
