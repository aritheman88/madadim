"""Bill memoranda (תזכירי חוק) and draft secondary legislation from tazkirim.gov.il,
and their links to the government drafts discussed by the ministerial committee."""
import difflib, html, re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import get_tazkirim as site                                 # lobbybot/pmo; only its read functions are used

MEMO, SECONDARY = 'חקיקה ראשית', 'חקיקת משנה'


def fetch(type_name, since):
    """Every raw item of one type published since a date. The site's paging repeats some items
    and drops others, so months that come out short are read again until its own count is met."""
    tid = next(t[0] for t in site.LAW_TYPES if t[1] == type_name)
    items = {}

    def pages(start):
        first = site.fetch_page(tid, start, 1)
        with ThreadPoolExecutor(4) as pool:
            rest = pool.map(lambda n: site.fetch_page(tid, start, n), range(2, (first['pager'].get('of') or 1) + 1))
            for page in [first, *rest]:
                for x in page['laws']:
                    if x['DocumentReadableType'] != type_name:
                        raise RuntimeError(f"Asked for {type_name}, got {x['DocumentReadableType']}")
                    items[x['Id']] = x
        return first['counters'][tid]
    expected = pages(date.fromisoformat(since))
    today = date.today()
    months = [date(y, m, 1) for y in range(int(since[:4]), today.year + 1) for m in range(1, 13)
              if since < date(y, m, 1).isoformat() <= today.isoformat()]
    for start in reversed(months):                          # newest first: those lists are short
        if len(items) >= expected:
            break
        have = sum(iso(x['PublicationDate']) >= start.isoformat() for x in items.values())
        if have < site.fetch_page(tid, start, 1)['counters'][tid]:
            pages(start)
    if len(items) < expected:
        raise RuntimeError(f'{type_name}: got {len(items)} items, the site reports {expected}')
    return list(items.values())


def iso(d):
    return datetime.strptime(d.split()[0], '%d/%m/%Y').date().isoformat()


def text(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', s or ''))).strip()


def row(x):
    return {'activity_id': x['Id'], 'file_number': x.get('mLawId'), 'doc_type': x['DocumentReadableType'], 'title': text(x['Title']),
            'ministry': ', '.join(a['Name'] for a in x.get('PublisherAccounts') or []), 'published': iso(x['PublicationDate']),
            'comments_until': iso(x['LastCommentDate']) if x.get('LastCommentDate') else None, 'comments': x.get('CommentsCount') or 0,
            'short_notice': int(bool(x.get('isShortTimeDistribution'))), 'short_reason': x.get('reasonsForShortingTheDeadline') or None,
            'topics': ', '.join(x.get('Classifications') or []), 'summary': text(x.get('DocumentBrief')),
            'gazette': f"{x['gazetteShortName']} {x['magazineNumber']}" if x.get('gazetteShortName') else None,
            'gazette_url': x.get('gazetteUrl') or None, 'url': f"{site.SITE}/s/legislativeworkactivity/{x['Id']}",
            'draft_url': x.get('publicDownloadUrl') or None}


# -------------------------------------------------- memorandum <-> committee draft

def parts(title):
    """(law name, amendment number, bracketed subject, chapter of an omnibus bill), letters only."""
    t = re.sub(r'\s+', ' ', re.sub(r'[–־]', '-', title))
    m = re.search(r'פרק[ _]*[\'׳"]*[_ ]*:[ _]*(.+)$', t)
    chapter = letters(m[1]) if m else ''
    t = re.sub(r'^(?:(?:טיוטת|תזכיר|הצעת) )+', '', t[:m.start()] if m else t)
    t = re.sub(r',? ?\(?ה?תש["״\']?[א-ת]{1,3}["״\'][א-ת] ?-? ?(?:20\d\d)?.*$|,? ?\(?ה?תשפ["״\']?[א-ת]?["״\']?[א-ת]? ?-.*$', '', t)
    n = re.search(r"\((?:תיקון )?(?:מס['׳]?|מספר) ?(\d+)", t)
    name, _, subject = t.partition('(')
    subject = re.sub(r"(?:תיקון )?(?:מס['׳]?|מספר)(?= |\)|\.|_|$)[ ._…\d]*", ' ', subject)
    return letters(re.sub(r'^חוק (?=לתיקון|להפ|למנ)', '', name)), n and n[1], letters(re.sub(r'\bתיקון\b|\bוהוראת שעה\b|\bהוראת שעה\b', ' ', subject)), chapter


def letters(s):
    return re.sub(r'[^0-9א-ת]', '', s).replace('יי', 'י').replace('וו', 'ו')


def ratio(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else float(a == b)


def compare(draft, memo):
    """'same', 'maybe' or None for two titles."""
    (n1, a1, s1, c1), (n2, a2, s2, c2) = parts(draft), parts(memo)
    if bool(c1) != bool(c2) or ratio(n1, n2) < .9:
        return None
    if c1:
        return 'same' if ratio(c1, c2) > .85 else None
    if a1 and a2 and a1 != a2:
        return None if ratio(s1, s2) < .8 else 'maybe'
    if s1 and s2:
        return 'same' if ratio(s1, s2) > .85 else 'maybe'
    return 'same' if a1 and a1 == a2 or not s1 and not s2 and 'תיקון' not in draft + memo else 'maybe'


def days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def candidates(title, first_date, memos):
    """[(verdict, days from memorandum to first committee date, memo)] in a plausible time order."""
    out = []
    for m in memos:
        gap = days(m['published'], first_date)
        verdict = -21 <= gap <= 540 and compare(title, m['title'])
        if verdict:
            out.append((verdict, gap, m))
    return sorted(out, key=lambda c: (c[0] != 'same', abs(c[1])))
