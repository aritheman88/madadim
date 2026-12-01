"""Copy the built site (data/site) into <madadim repo>/maya, which GitHub Pages
serves at madadim.net/maya. weekly.py commits and pushes.

    python run.py && python publish.py
"""
import shutil

from common import ROOT, SITE

DEST = ROOT.parents[1] / "maya"      # this folder is <repo>/pipelines/maya


def main():
    if not (SITE / "index.html").exists():
        raise SystemExit("data/site is empty - run run.py first")
    if DEST.exists():
        shutil.rmtree(DEST)
    shutil.copytree(SITE, DEST)
    n = sum(1 for _ in DEST.rglob("*.json"))
    print(f"published {n} JSON files + index.html -> {DEST}")


if __name__ == "__main__":
    main()
