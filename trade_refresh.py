#!/usr/bin/env python3
"""
trade_refresh.py
================
Weekly refresh of madadim.net/trade (Israel Import Map).

  1. ../trade/israel-import-map/auto_downloader.py - fetches every CBS monthly
     import file newer than the latest month in the AWS lobbybot DB
     (monthly_imports) and upserts it.
  2. ../trade/israel-import-map/export_static.py - translates a batch of missing
     Hebrew HS names, then writes trade/data/*.json (last 36 months).
  3. If anything under trade/data/ changed, commits just those files and
     pushes to main (GitHub Pages deploys from main). Other uncommitted work in
     this repo is left alone.

The React app itself (trade/index.html, trade/assets/) is NOT rebuilt here;
after UI changes run ../trade/israel-import-map/publish_site.py by hand.

Exit codes (Task Scheduler "Last Run Result"):
  0 = OK (with or without new data)    1 = download/export failed
  2 = git commit/push failed

Usage:
    python trade_refresh.py             # full run
    python trade_refresh.py --no-push   # commit locally, don't push
    python trade_refresh.py --no-git    # refresh files only
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
# The import-map app is its own repo (github.com/aritheman88/Lobby99-trade).
# TRADE_APP_DIR = its israel-import-map folder; default: a "trade" checkout
# next to this repo.
APP = Path(os.environ.get("TRADE_APP_DIR") or REPO.parent / "trade" / "israel-import-map")
DATA = "trade/data"
PY = sys.executable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
CHILD_ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def run(cmd, cwd):
    print(f"\n$ {' '.join(map(str, cmd))}", flush=True)
    p = subprocess.run(cmd, cwd=cwd, env=CHILD_ENV, text=True, encoding="utf-8",
                       errors="replace", capture_output=True)
    lines = [l for l in (p.stdout or "").splitlines() if not l.startswith("Reading file:")]
    print("\n".join(lines))
    if p.stderr:
        print(p.stderr, file=sys.stderr)
    return p.returncode, p.stdout or ""


def git(*args):
    return subprocess.run(["git", *args], cwd=REPO, text=True, capture_output=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--no-git", action="store_true")
    args = ap.parse_args()

    rc, out = run([PY, "-u", "auto_downloader.py"], APP)
    if rc:
        print("auto_downloader.py failed")
        return 1
    new = next((l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("NEW_MONTHS:")), "")

    rc, _ = run([PY, "-u", "export_static.py"], APP)
    if rc:
        print("export_static.py failed")
        return 1
    if args.no_git:
        return 0

    git("add", "-A", "--", DATA)
    if not git("diff", "--cached", "--quiet", "--", DATA).returncode:
        print("\nNo data changes; nothing to commit.")
        return 0
    msg = f"trade: weekly data refresh ({'new months: ' + new if new else 'names/no new month'})"
    c = git("commit", "-m", msg, "--", DATA)
    print(c.stdout, c.stderr)
    if c.returncode:
        return 2
    if args.no_push:
        return 0
    p = git("push", "origin", "main")
    print(p.stdout, p.stderr)
    return 2 if p.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
