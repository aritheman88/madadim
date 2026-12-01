"""Weekly job (Task Scheduler "\\madadim\\madadim maya refresh", via run_weekly.ps1).

1. run.py for all companies (MAYA snapshots are archived as they change)
2. publish.py -> <repo>/maya
3. commit + push only maya/, the snapshot archive and source_conflicts.txt
   (anything else uncommitted in the repo is left alone)

Exit codes: 0 OK, 1 fetch failed for most companies (nothing published), 2 git failed.
"""
import datetime as dt
import subprocess
import sys

import publish
import run
from common import ROOT

REPO = ROOT.parents[1]          # madadim repo root (this folder is pipelines/maya)


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    print(f"$ git {' '.join(args[:3])}... -> {r.returncode} {r.stdout.strip()[-300:]} {r.stderr.strip()[-300:]}")
    return r


def commit_push(cwd, paths, msg):
    git(cwd, "add", "--", *paths)
    if git(cwd, "diff", "--cached", "--quiet", "--", *paths).returncode == 0:
        print(f"no changes in {paths}")
        return True
    if git(cwd, "commit", "-m", msg, "--", *paths).returncode != 0:
        return False
    return git(cwd, "push").returncode == 0


def main():
    today = dt.date.today().isoformat()
    n = len(run.load_companies())
    failed = run.main()
    if len(failed) > n / 2:
        print(f"{len(failed)}/{n} companies failed - MAYA unreachable? not publishing")
        return 1
    publish.main()
    ok = commit_push(REPO, ["maya", "pipelines/maya/data/snapshots",
                            "pipelines/maya/source_conflicts.txt"],
                     f"maya: weekly data refresh {today}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
