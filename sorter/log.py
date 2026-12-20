"""A log file on the PC (data folder/logs/sorter.log) so a failure can be looked at afterwards.

It holds post shortcodes and error messages, never captions, transcripts or your login.
"""
import logging
import logging.handlers
from pathlib import Path

from . import config

LOG = logging.getLogger("sorter")


def log_path() -> Path:
    return config.data_dir() / "logs" / "sorter.log"


def setup() -> Path:
    path = log_path()
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in LOG.handlers):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            h = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            LOG.addHandler(h)
            LOG.setLevel(logging.INFO)
            LOG.propagate = False
        except OSError:
            pass  # a log is a help, never a reason not to start
    return path
