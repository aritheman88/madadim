"""One normalization for the full-text index and for queries, so a search matches whatever spelling
the law uses: niqqud and cantillation dropped, gershayim/geresh and curly quotes as ASCII quotes,
maqaf and dashes as '-', runs of whitespace as one space. The page's JS mirrors this (normq)."""
import re

_NIQ = re.compile(r"[֑-ֽֿ-ׇ]")
_TR = str.maketrans({"״": '"', "׳": "'", "”": '"', "“": '"', "„": '"', "’": "'", "‘": "'",
                     "־": "-", "–": "-", "—": "-"})
_WS = re.compile(r"\s+")


def norm(s):
    return _WS.sub(" ", _NIQ.sub("", s).translate(_TR))
