"""Read one Open Law Book page: anchors and references, the rendered document,
definitions, borrowed definitions, publication records, and a word coverage check.

The Open Law Book templates this module understands:

  {{ח:סעיף|N|heading|amendment}}   section N, anchor "סעיף N"
  {{ח:סעיף*|N|heading|amendment|עוגן=A}}  an item, anchor A (none without עוגן)
  {{ח:קטעK|A|heading|amendment}}   a part, chapter, sign or schedule heading, anchor A
  <tr id="A">                      an anchored table row
  {{ח:חתימות|date}}                the signatures at the end of the law
  {{ח:ת}}, {{ח:תת|(א)}}, ...       a sub-item with its label; סוג=הגדרה marks a definition
  {{ח:פנימי|A|text}}               a reference to anchor A of this law
  {{ח:חיצוני|LAW#A|text}}          a reference to another page, optionally to its anchor A
  {{ח:הערה|text}}                  an editorial note
  {{ח:תיבה|citation|label|url}}    a publication record in Reshumot
"""
import collections
import html
import re

ID_ATTR = re.compile(r"""\bid\s*=\s*(?:"([^"]+)"|'([^']+)')""")
WORD = re.compile(r"[\w֐-׿]+")
NAMED = re.compile(r"[\w֐-׿ ]+")
MARKER = re.compile(r"סעיף\*?|קטע\d|חתימות")
ITEM = re.compile(r"ת+")
QUOTED = re.compile(r"[”“\"„]([^”“\"„\n]{1,80}?)[”“\"„]")
DEF_ITEM = re.compile(r"\{\{ח:ת+(?:\|[^{}]*?)?\|\s*סוג\s*=\s*הגדרה\s*\}\}")
ITEM_START = re.compile(r"\{\{ח:ת+\s*[|}]")
BORROW = re.compile(r"כ(?:הגדרת|משמעות|מובנ)[\w֐-׿]*")
SHORT_NAME = re.compile(r"\((?:להלן|בחוק זה)\s*[–־-]\s*([^()]{1,80}?)\)")
YEAR = re.compile(r"[–־-]\s*((?:18|19|20)\d\d)\b")
HIDDEN = ("עוגן", "סוג", "id")  # named parameters that are markup, not text
PLACEHOLDER = re.compile(r"\x00(\d+)\x00")
BRACES = re.compile(r"\{\{|\}\}")
SPLIT_TOKENS = re.compile(r"\{\{|\[\[|\}\}|\]\]|\|")
INVISIBLE = {"התחלה", "סוף", "סוגר", "מפריד", "פתיח-התחלה", "מבוא", "מאגר", "מאגר2", "כותרת", "תיבה"}


# ---------------------------------------------------------------- template syntax

def _close(text, i):
    """End (index after the closing braces) of the template opening at text[i], or None."""
    depth = 1
    for m in BRACES.finditer(text, i + 2):
        depth += 1 if m.group() == "{{" else -1
        if not depth:
            return m.end()
    return None


def _split(inner):
    """Template name, positional params and named params of a template's inside.
    A pipe inside a nested template or a wiki link does not split."""
    parts, depth, start = [], 0, 0
    for m in SPLIT_TOKENS.finditer(inner):
        t = m.group()
        if t == "|":
            if depth == 0:
                parts.append(inner[start:m.start()])
                start = m.end()
        elif t in ("{{", "[["):
            depth += 1
        else:
            depth = max(depth - 1, 0)  # an unmatched "]]" or "}}" is text
    parts.append(inner[start:])
    pos, named = [], {}
    for p in parts[1:]:
        k, eq, v = p.partition("=")
        if eq and NAMED.fullmatch(k.strip()):
            named[k.strip()] = v.strip()
        else:
            pos.append(p.strip())
    return parts[0].strip(), pos, named


def templates(text):
    """Yield (name, positional params, named params) for every {{ח:...}} in order,
    nested ones included (each occurrence is parsed on its own); the name drops "ח:"."""
    i = 0
    while True:
        i = text.find("{{ח:", i)
        if i < 0:
            return
        j = _close(text, i)
        name, pos, named = _split(text[i + 2:j - 2] if j else text[i + 2:])
        yield name[2:].strip(), pos, named
        i += 4


def norm(anchor):
    """Anchor or title as the wiki compares it: entities decoded, direction marks
    dropped, underscores are spaces, whitespace collapsed."""
    s = re.sub("[\u200e\u200f\u202a-\u202e]", "", html.unescape(anchor))
    return re.sub(r"\s+", " ", s.replace("_", " ")).strip()


def base(anchor):
    """A reference to a subsection, "סעיף 5(ב)", points at section 5."""
    return norm(re.sub(r"\(.*$", "", anchor))


def match_key(term):
    """A defined term as borrowed definitions are matched: no leading ה, maqaf and
    hyphen as spaces, whitespace collapsed."""
    t = re.sub(r"[־-]", " ", html.unescape(term))
    t = re.sub(r"\s+", " ", t).strip()
    return t[1:] if t.startswith("ה") and len(t) > 1 else t


# ---------------------------------------------------------------- anchors and references

def parse(wikitext):
    """Anchors (in order, first occurrence) and references of one law."""
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)  # not on the page
    anchors, seen = [], set()
    internal, external = [], []
    site = "פתיח"

    def add(a):
        a = norm(a)
        if a and a not in seen:
            seen.add(a)
            anchors.append(a)
        return a

    for m in ID_ATTR.finditer(wikitext):
        add(m.group(1) or m.group(2))
    for name, pos, named in templates(wikitext):
        if name == "סעיף" and pos:
            site = add(f"סעיף {pos[0]}") or site
        elif name.startswith("קטע") and pos and pos[0]:
            site = add(pos[0]) or site
        if "עוגן" in named:
            a = add(named["עוגן"])
            if name == "סעיף*" and a:
                site = a
        if name == "פנימי" and pos:
            internal.append((site, pos[0]))
        elif name == "חיצוני" and pos:
            external.append((site, pos[0]))
    return anchors, internal, external


# ---------------------------------------------------------------- rendering

def _body(wikitext):
    """The law itself: from {{ח:התחלה}} to the first {{ח:סוף}} after it, without
    comments. Control characters \x00 to \x04 are dropped: they are the parser's
    own placeholders and sentinels."""
    text = re.sub(r"[\x00-\x04]", "", re.sub(r"<!--.*?-->", "", wikitext, flags=re.S))
    s = text.find("{{ח:התחלה}}")
    e = text.find("{{ח:סוף}}", max(s, 0))
    body = text[max(s, 0):e if e >= 0 else len(text)]
    # {{=}} is a literal "=", written as a template so it cannot split template
    # parameters; \x02 keeps it out of both parameter splitting and words.
    return body.replace("{{=}}", "\x02")


def _protect(s):
    """Replace each top-level template with a placeholder; returns (text, templates)."""
    out, temps, i = [], [], 0
    while True:
        k = s.find("{{", i)
        if k < 0:
            out.append(s[i:])
            return "".join(out), temps
        j = _close(s, k)
        if j is None:  # an unclosed "{{" is text; later templates still count
            out.append(s[i:k + 2])
            i = k + 2
            continue
        out.append(s[i:k] + f"\x00{len(temps)}\x00")
        temps.append(s[k:j])
        i = j


def _plain(s):
    """Text outside templates, markup removed. Table cells and rows become sentinels:
    \\x01 ends a cell, \\x03 starts a row, \\x04 ends one."""
    s = re.sub(r"<math\b[^>]*>(.*?)</math>", r" \1 ", s, flags=re.S)
    s = re.sub(r"<nowiki>(.*?)</nowiki>", r"\1", s, flags=re.S)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</t[dh]\s*>", "\x01", s, flags=re.I)
    s = re.sub(r"<tr\b[^>]*>", "\x03", s, flags=re.I)
    s = re.sub(r"</tr\s*>", "\x04", s, flags=re.I)
    s = re.sub(r"</?[a-zA-Z][^<>\n\x00]*>", " ", s)
    s = re.sub(r"\[\[(?:קטגוריה|קובץ|תמונה|category|file|image):[^\]]*\]\]", "", s, flags=re.I)
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://[^\s\]]*\s*([^\]]*)\]", r"\1", s)
    s = re.sub(r"https?://[^\s|\]<>\x00]+", "", s)
    s = re.sub(r"'{2,}", "", s)
    s = re.sub(r"__[A-Z]+__", "", s)
    s = re.sub(r"(?<=\n)[*#:;]+[ \t]*", "", s)
    return s


def _template(raw):
    """Plain text of one template."""
    name, pos, named = _split(raw[2:-2])
    if name.startswith("ח:"):
        short = name[2:].strip()
        if short in INVISIBLE:
            return ""
        if ITEM.fullmatch(short):
            return "\n" + " ".join(render(p) for p in pos) + " "
        if short in ("פנימי", "חיצוני"):
            shown = " ".join(p for p in pos[1:] if p) or (pos[0].partition("#")[0] if pos else "")
            return render(shown)
        if short == "הערה":
            return " [" + " ".join(render(p) for p in pos) + "] "
        visible = pos + [v for k, v in named.items() if k not in HIDDEN]
        return " " + " ".join(render(p) for p in visible) + " "
    if name == "ש":
        return "\n"
    if name in ("=", "!"):
        return {"=": "=", "!": "|"}[name]
    if name == "שבר":
        return " / ".join(render(p) for p in pos)
    visible = pos + [v for k, v in named.items() if k.isdigit() or k == "תוכן"]
    return " ".join(render(p) for p in visible)


def _expand(s, temps):
    return PLACEHOLDER.sub(lambda m: _template(temps[int(m.group(1))]), _plain(s))


def render(s):
    """Plain text of a wikitext fragment (sentinels included)."""
    prot, temps = _protect(s)
    return _expand(prot, temps)


def _tidy(s):
    """Final text: rows on their own line with cells joined by " | ", one item per line."""
    def row(m):
        cells = [re.sub(r"\s+", " ", c).strip() for c in m.group(1).split("\x01")]
        return "\n" + " | ".join(c for c in cells if c) + "\n"
    s = re.sub(r"\x03([^\x03\x04]*)\x04?", row, s)
    s = s.replace("\x01", " | ").replace("\x03", "\n").replace("\x04", "\n")
    s = html.unescape(s).replace("\xa0", " ").replace("\x02", "=")
    lines = (re.sub(r"[ \t‎‏]+", " ", ln).strip(" |") for ln in s.split("\n"))
    return "\n".join(ln for ln in lines if re.search(r"\w", ln))


def _line(s):
    return re.sub(r"\s+", " ", _tidy(s)).strip()


def title_of(wikitext, fallback):
    for name, pos, _ in templates(wikitext):
        if name == "כותרת" and pos:
            return _line(render(pos[0])) or fallback
    return fallback


def year_of(title):
    years = YEAR.findall(title)
    return int(years[-1]) if years else None


def _terms(item):
    """Terms a definition item defines: the quoted terms before its dash."""
    head = re.split(r"\s[–־-]\s", item, maxsplit=1)[0]
    terms = [t.strip() for t in QUOTED.findall(head) if t.strip()]
    if not terms:
        m = QUOTED.search(item)
        terms = [m.group(1).strip()] if m else []
    return terms


def document(wikitext):
    """The law as provisions in document order, with its definitions, borrowed
    definitions and publication records.

    provisions: dicts with kind (preamble, division, clause, row, signatures),
      anchor, number, heading, amendment, text
    definitions: (term, key, site)
    borrows: (site, key, term, cited page, cited anchor)
    publications: (citation, label, url)"""
    body = _body(wikitext)
    prot, temps = _protect(body)
    provs = [dict(kind="preamble", anchor="", number="", heading="", amendment="", cut=0, at=0)]

    # Cut the page at each section, item, heading, signature block and anchored row.
    for m in re.finditer(r"\x00(\d+)\x00|<tr\b[^>]*>", prot):
        if m.group(1) is None:
            ident = ID_ATTR.search(m.group(0))
            if ident:
                provs.append(dict(kind="row", anchor=norm(ident.group(1) or ident.group(2)),
                                  number="", heading="", amendment="", cut=m.start(), at=m.start()))
            continue
        name, pos, named = _split(temps[int(m.group(1))][2:-2])
        short = name[2:].strip() if name.startswith("ח:") else ""
        if not MARKER.fullmatch(short):
            continue
        shown = [_line(render(x)) for x in pos]
        old_number = _line(render(named.get("אחר", "")))
        extra = [_line(render(v)) for k, v in named.items() if k not in HIDDEN + ("אחר",)]
        amendment = " ".join(x for x in shown[2:] + extra if x)
        heading = shown[1] if len(shown) > 1 else ""
        number = " ".join(x for x in shown[:1] + [old_number] if x)
        if short == "סעיף":
            prov = dict(kind="clause", anchor=norm(f"סעיף {pos[0]}") if pos else "", number=number)
        elif short == "סעיף*":
            prov = dict(kind="clause", anchor=norm(named.get("עוגן", "")), number=number)
        elif short == "חתימות":
            prov = dict(kind="signatures", anchor="", number=old_number, lead=" ".join(shown) + "\n")
            heading = amendment = ""
        else:
            prov = dict(kind="division", anchor=norm(pos[0]) if pos else "", number=old_number)
        prov.update(heading=heading, amendment=amendment)
        prov.update(cut=m.start(), at=m.end())
        provs.append(prov)

    definitions, borrows, site = [], [], "פתיח"
    for p, nxt in zip(provs, provs[1:] + [dict(cut=len(prot))]):
        seg = prot[p.pop("at"):nxt["cut"]]
        site = p["anchor"] or site
        p["text"] = _tidy(p.pop("lead", "") + _expand(seg, temps))
        raw = PLACEHOLDER.sub(lambda m: temps[int(m.group(1))], seg)
        for m in DEF_ITEM.finditer(raw):
            following = ITEM_START.search(raw, m.end())
            eol = raw.find("\n", m.end())
            item_raw = raw[m.end():min(following.start() if following else len(raw), eol if eol >= 0 else len(raw))]
            terms = _terms(_line(render(item_raw)))
            definitions += [(t, match_key(t), site) for t in terms]
            b = BORROW.search(item_raw)
            if not b:
                continue
            k = item_raw.find("{{ח:", b.end())
            if k < 0 or k - b.end() > 30 or not item_raw.startswith("{{ח:חיצוני", k):
                continue
            _, pos, _ = _split(item_raw[k + 2:(_close(item_raw, k) or len(item_raw)) - 2])
            target = pos[0].strip() if pos else ""
            if not target or re.match(r"^(https?:|//)", target, re.I):
                continue
            law, _, anchor = target.partition("#")
            borrows += [(site, match_key(t), t, law, anchor) for t in terms]
        for m in SHORT_NAME.finditer(p["text"]):
            t = m.group(1).strip()
            quoted = QUOTED.findall(t)
            for term in quoted or [t.strip("”“\"„' ")]:
                if term:
                    definitions.append((term, match_key(term), site))
    for p in provs:
        del p["cut"]
    if not provs[0]["text"] and len(provs) > 1:
        provs.pop(0)
    publications = [(_line(render(pos[0])) if pos else "", _line(render(pos[1])) if len(pos) > 1 else "",
                     html.unescape(pos[2].replace("\x02", "=")).strip() if len(pos) > 2 else "")
                    for name, pos, _ in templates(body) if name == "תיבה"]
    return dict(provisions=provs, definitions=definitions, borrows=borrows, publications=publications)


# ---------------------------------------------------------------- coverage

def _visible(s):
    """The words a reader sees on the page, from the raw wikitext. This does not use
    the renderer: it removes what is never shown and keeps everything else. Templates
    sit inline in the text, except sub-items, notes and line breaks, which stand apart."""
    out, i = [], 0
    while True:
        k = s.find("{{", i)
        if k < 0:
            out.append(_visible_text(s[i:]))
            return "".join(out)
        j = _close(s, k)
        if j is None:  # an unclosed "{{" is text; later templates still count
            out.append(_visible_text(s[i:k + 2]))
            i = k + 2
            continue
        out.append(_visible_text(s[i:k]))
        name, pos, named = _split(s[k + 2:j - 2])
        short = name[2:].strip() if name.startswith("ח:") else ""
        if name.startswith("ח:"):
            if short in ("פנימי", "חיצוני") or re.fullmatch(r"קטע\d", short):
                pos = pos[1:]
            if short in ("מאגר", "מאגר2"):
                pos = []
            kept = [v for k2, v in named.items() if k2 not in ("עוגן", "סוג", "id")]
        else:
            kept = [v for k2, v in named.items() if k2.isdigit()]
        shown = " ".join(_visible(p) for p in pos + kept)
        apart = name == "ש" or (name.startswith("ח:") and short not in ("פנימי", "חיצוני"))
        out.append(f" {shown} " if apart else shown)
        i = j


def _visible_text(s):
    s = re.sub(r"</?[a-zA-Z][^<>\n\x00]*>", " ", s)
    s = re.sub(r"\[\[(?:קטגוריה|קובץ|תמונה|category|file|image):[^\]]*\]\]", " ", s, flags=re.I)
    s = re.sub(r"\[\[[^\]|]*\|", " ", s)
    s = re.sub(r"https?://[^\s|\]<>]+", " ", s)
    s = re.sub(r"'{2,}", "", s)
    return html.unescape(s)


def visible_words(wikitext):
    return collections.Counter(WORD.findall(_visible(_body(wikitext))))


def document_words(title, doc):
    fields = [title]
    for p in doc["provisions"]:
        fields += [p["number"], p["heading"], p["amendment"], p["text"]]
    for pub in doc["publications"]:
        fields += list(pub)
    return collections.Counter(WORD.findall("\n".join(fields)))


def lost_words(wikitext, title, doc):
    """Visible words of the page that the rendered document does not hold."""
    return visible_words(wikitext) - document_words(title, doc)
