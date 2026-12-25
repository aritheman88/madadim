"""Ministerial Committee for Legislation: every agenda item and its decision.

agenda PDFs (gov.il)       -> items, sponsor as printed, bill number
decision pages (gov.il)    -> support / oppose / approve + conditions
Knesset OData              -> official title and full sponsor list of private bills
Knesset OData V4 (knesset.py) -> Knesset status, documents and plenum votes

    python build_db.py [--since 2025-02-01] [--refresh] [--site FILE] [--upload]

Reads public sites only and sends nothing. Rebuilds legislation.sqlite, .xlsx
and .csv from scratch. Downloads are kept in cache/; the two gov.il feeds are
re-read with --refresh (new agendas/decisions). --site also writes the JSON behind
madadim.net/legislation; refresh_all.py runs that weekly. Scanned agendas are read with
the local Tesseract and marked in the output.
"""
import argparse, collections, csv, difflib, functools, hashlib, html, io, json, os, re, sqlite3, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import fitz, requests
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).resolve().parent
CACHE = HERE / 'cache'


def beside(path):
    """A folder of a neighbouring checkout, looked for in every folder above this one."""
    return next((p / path for p in HERE.parents if (p / path).exists()), HERE / path)


sys.path.insert(0, str(Path(os.environ['LOBBYBOT_DIR']) / 'pmo' if os.environ.get('LOBBYBOT_DIR') else beside('lobbybot/pmo')))
import gov_il_common as gov
import knesset
import tazkirim

TESSERACT = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
TESSDATA = beside('conflicts_of_interest/tessdata')          # heb.traineddata (tessdata_best)
PMO = "e744bba9-d17e-429f-abc3-50f7a8a55667"
ODATA = "https://knesset.gov.il/Odata/ParliamentInfo.svc/"
UA = {'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0',
      'referer': 'https://www.gov.il/'}
AGENDA_TITLE = re.compile(r'^(?:סדרי? ה?יום\b.*ועדו?ת ה?שרים|(?:סדרי? ה?יום\b.*)?ועדת ה?שרים לעניי?ני חקיקה)')
NO_DECISION = 'לא נמצאה החלטה שפורסמה'
MONTHS = dict(zip('ינואר פברואר מרץ אפריל מאי יוני יולי אוגוסט ספטמבר אוקטובר נובמבר דצמבר'.split(), range(1, 13)))
PRIVATE, GOVERNMENT, OTHER = 'פרטית', 'ממשלתית', 'אחר / שלב מתקדם בכנסת'
problems = []
REFRESH = False                                             # set by --refresh


def problem(*parts):
    problems.append(' '.join(str(p) for p in parts))


def norm(s):
    s = gov.normalize_text(s or '').replace('״', '"').replace('׳', "'")
    return re.sub(r'\s+', ' ', s).strip()


def key(s):
    return re.sub(r'[^0-9א-ת]', '', norm(s))


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def cached(name, make, refresh=False):
    f = CACHE / name
    if refresh or not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        data = make()
        f.write_bytes(data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode())
    return f.read_bytes()


def cached_json(name, make, refresh=False):
    return json.loads(cached(name, make, refresh))


def download(url):
    r = requests.get(url, timeout=60, headers=UA)
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------- agenda PDFs

def is_scan(page):
    """A full-page image: any text layer is the scanner's own poor OCR."""
    area = page.rect.width * page.rect.height
    return any(fitz.Rect(i['bbox']).get_area() > .8 * area for i in page.get_image_info())


def glyphs(page, scan, cache_name, prepare=False):
    """[(y, x0, x1, text)] in points: characters, or whole words when OCRed."""
    if not scan:
        return [(ch['origin'][1], ch['bbox'][0], ch['bbox'][2], ch['c'])
                for b in page.get_text('rawdict')['blocks'] for l in b.get('lines', [])
                for s in l['spans'] for ch in s['chars'] if ch['c'].strip()]

    def ocr(png=None):
        png = png or page.get_pixmap(dpi=300).tobytes('png')
        return subprocess.run([TESSERACT, 'stdin', 'stdout', '--tessdata-dir', str(TESSDATA), '-l', 'heb', '--psm', '6',
                               '--dpi', '300', '-c', 'tessedit_create_tsv=1'], input=png, capture_output=True, check=True,
                              timeout=120, env={**os.environ, 'OMP_THREAD_LIMIT': '1'}).stdout
    if prepare:                                             # render here, OCR in the caller's thread pool
        png = None if (CACHE / cache_name).exists() else page.get_pixmap(dpi=300).tobytes('png')
        return lambda: cached(cache_name, lambda: ocr(png)) and None
    out, k = [], 72 / 300
    for r in csv.DictReader(io.StringIO(cached(cache_name, ocr).decode('utf-8')), delimiter='\t', quoting=csv.QUOTE_NONE):
        if r['level'] == '5' and (r['text'] or '').strip():
            x, w, y, h = (int(r[c]) * k for c in ('left', 'width', 'top', 'height'))
            out.append((y + h / 2, x, x + w, r['text'].strip()))
    return out


def join(chars, scan):
    out, prev = '', None
    for x0, x1, c in sorted(chars, key=lambda c: -c[1]):
        if prev is not None and prev - x1 > (0 if scan else 1.2):
            out += ' '
        out += c
        prev = x0
    return out if scan else re.sub(r'\d[\d./:,]*\d', lambda m: m.group()[::-1], out)


def page_rows(page, scan, cache_name):
    rows = []
    for y, x0, x1, c in sorted(glyphs(page, scan, cache_name)):
        if not 45 < y < 785 or (not scan and not 60 < y < 780):
            continue
        if rows and abs(rows[-1][0] - y) < (6 if scan else 4):
            rows[-1][1].append((x0, x1, c))
        else:
            rows.append((y, [(x0, x1, c)]))
    return [r[1] for r in rows]


NUMERALS = ([''] + list('אבגדהוזחט'), [''] + list('יכלמנסעפצ'))


def numeral(n):
    return {15: 'טו', 16: 'טז'}.get(n) or NUMERALS[1][n // 10] + NUMERALS[0][n % 10]


def parse_agenda(data, name):
    """(items, scanned?) of one agenda PDF."""
    doc = fitz.open(stream=data, filetype='pdf')
    scan = is_scan(doc[0])
    items, right, last = [], None, 0                        # last = number of the last lettered item
    for pno, page in enumerate(doc):
        rows = page_rows(page, scan, f'ocr/{name}_p{pno + 1}.tsv')
        whole = [join(r, scan) for r in rows]
        found, before = 0, items and (items[-1], {**items[-1], 'lines': list(items[-1]['lines'])})
        for cs, line in zip(rows, whole):
            if right is None:
                if re.search(r'וש.{0,3} .*מספר|מספר ?נספ', line):       # header row sets the columns
                    chars = sorted(cs, key=lambda c: -c[1])
                    if scan:
                        right = next((c[1] for c in chars if 'וש' in c[2]), chars[0][1])
                    else:
                        right = chars[0][1] - (0 if chars[0][2] != '#' else 30)
                        if chars[0][2] == '#':
                            right = next(c[1] for c in chars if c[2] == 'נ')
                continue
            if re.match(r'^[-–—_ .\d]{8,}$', line) or 'יורשו להשתתף' in line:
                break                                   # footer
            letter = join([c for c in cs if c[0] >= right + 2], scan)
            subj = join([c for c in cs if right - 177 <= c[0] < right + 2], scan)
            app = join([c for c in cs if right - 242 <= c[0] < right - 177], scan)
            minister = join([c for c in cs if c[0] < right - 242], scan)
            m = re.match(r"^['\"]?([א-ת]{1,3})\s?(?:[.,:]|$)", letter)
            number = last + 1 if m and m[1] == numeral(last + 1) else None
            if number and not scan and not re.match(r'(?:הצע[תה]|טיוטת|תזכיר|הרשאות|החלת|חזרת|אשרור|תיקון|תקנות|צו|בקשת|הסמכת) ?', subj):
                problem('NOT AN ITEM HEADING', name, 'p.', pno + 1, m[1], '|', subj)
                number = None
            if m and not number and not scan and items and re.match(r'(?:הצעת|טיוטת) חוק', subj):
                problem('LETTER OUT OF ORDER', name, 'p.', pno + 1, m[1], 'after', last, '|', subj)
            if items and not scan and not items[0]['letter']:
                number = None                           # a one-item agenda has no letters
            if scan:                                    # the letters are often misread, the opening word rarely
                begins = re.match(r'.{0,3}(?:ה?צעת|ט[יל]וטת|תזכיר|הרשאות|החלת|אשרור) ?[א-ת]', subj)
                begins = begins and (not items or re.search(r'\d|דיון', items[-1]['lines'][-1]) or letter)
                last += bool(begins)
            else:
                begins, last = number, number or last
            if begins or not items:
                items.append({'letter': m[1] if m else None, 'at': pno + 1, 'lines': [], 'appendix': '', 'minister': ''})
                found += 1
            elif not scan and re.match(r'הצעת חוק(?! זו)', subj) and re.search(r'פ/ ?\d+\)', ' '.join(items[-1]['lines'][-2:])):
                items.append({**items[-1], 'lines': [], 'appendix': '', 'minister': '', 'joint': True})     # two bills under one letter
            it = items[-1]
            it['lines'].append(subj)
            it['appendix'] = (it['appendix'] + ' ' + app).strip()
            it['minister'] = (it['minister'] + ' ' + minister).strip()
        if right and pno and not found:
            tail = before[0]['lines'][len(before[1]['lines']):]     # past the item table: drop what was appended,
            before[0].update(before[1])                     # except the end of an item cut by the page break
            if 'התש' not in ''.join(before[1]['lines'][-4:]) and not scan:
                for line in tail[:8]:
                    before[0]['lines'].append(line)
                    if 'התש' in line:
                        break
            break
    items = [finish_item(i, scan) for i in items if key(' '.join(i['lines']))]
    if len(items) > 1 and not scan:
        for n, it in enumerate((i for i in items if not i.get('joint')), 1):
            if it['letter'] != numeral(n):
                problem('LETTER', name, 'item', n, 'has', it['letter'], 'expected', numeral(n), '|', it['title'][:50])
    return items, scan


def pdf_date(data, labelled, name):
    """Meeting date printed on the first page; the file label is sometimes wrong."""
    page = fitz.open(stream=data, filetype='pdf')[0]
    if not is_scan(page):
        for row in page_rows(page, False, ''):
            m = re.search(r'(\d{1,2}) ב([א-ת]+) (\d{4})', join(row, False))
            if m and m[2] in MONTHS:
                day = date(int(m[3]), MONTHS[m[2]], int(m[1])).isoformat()
                if day != labelled:
                    problem('DATE', name, 'file label', labelled, 'page says', day)
                return day
    return labelled


def finish_item(it, scan):
    text = norm(' '.join(it.pop('lines')))
    if re.search(r'\)[^()]*\(', text) and text.find(')') < (text.find('(') % 9999):
        text = text.translate(str.maketrans('()', ')('))        # mirrored brackets
    text = re.sub(r'(?<=[א-ת])- (?=[\dא-ת])', '-', text)         # wrapped after a hyphen
    m = re.search(r"\(?(?:עמ|מע)['\"]? ?(\d+)(?: ?[–-] ?(\d+))?", text)
    it['pages'] = '-'.join(x for x in m.groups() if x) if m else None
    m = re.search(r'[-–] ?(המשך ה?דיון|המשך הדל|דיון נוסף|דיון חוזר)', text)
    it['discussion'] = m[1].replace('הדל', 'הדיון') if m else None
    text = re.split(r"\((?:עמ|מע)['\"י]? ?\d|[-–] ?המשך ה?דיון|[-–] ?דיון נוסף|\(חומר יופץ", text)[0].strip()
    nums = re.findall(r'פ ?/ ?(\d{1,4})\b' if not scan else r'(?<![א-ת])פ ?[/\\|()]{1,3} ?(\d{1,4})\b', text)
    it['p_number'] = int(nums[0]) if nums else None
    if len(set(nums)) > 1:
        problem('SEVERAL P NUMBERS', nums, text)
    text = re.split(r'\(? ?פ ?/ ?\d', text)[0].strip(' (')if nums else text
    title, sep, sponsor = text.partition(' של חה"כ ')
    if nums and not sep and not scan:                       # 'של' without חה"כ
        m = re.match(r'(.*התשפ"\S+) של (.+)$', text)
        if m:
            title, sep, sponsor = m[1], ' ', m[2]
    if scan and not sep:                                    # חה"כ misread as חהייכ, תהיכ, nה11כ ...
        m = re.search(r'[ |\\]של[ |\\]+\S?[חתהn][החת]\S{0,4}[כב]\S? ', text)
        if m:
            title, sep, sponsor = text[:m.start()], ' ', text[m.end():]
    it['numbers'] = [int(n) for n in re.findall(r'\d{2,4}', sponsor)] if scan else []
    it['title'] = norm(re.sub(r'(התש\S+? ?[-–] ?20\d\d)\)? ?(?:[-–] ?)?(?:\((?:נוסח|חומר|תזכיר|כפוף)|טיו|א\. |ה?ערה|ה: |נוסח).*', r'\1', title))
    it['sponsor'] = norm(sponsor) if sep else ''
    it['minister'] = norm(it['minister'].replace('השר המגיש', ''))
    it['appendix'] = norm(it['appendix'])
    return it


def transcribed(name, items):
    """Replace the OCR reading of a scan with its hand-checked list in
    scanned_agendas.json: bill numbers in agenda order, [number, discussion]
    where OCR skipped the item, or a title for items without a number."""
    checked = json.loads((HERE / 'scanned_agendas.json').read_text(encoding='utf-8'))
    listed, printed = checked.get(name), checked['_printed_titles']     # titles the Knesset has since renamed
    if not listed:
        problem('SCAN NOT TRANSCRIBED - OCR ONLY', name)
        return items
    want = []
    for e in listed:
        p = e[0] if isinstance(e, list) else e if isinstance(e, int) else None
        want.append([key(e['title'])] if p is None else [b['key'] for b in private_bills_of(25)[p]])
    score = [[max(similar(key(i['title']), w) for w in ws) for i in items] for ws in want]
    best = [[(0, None)] * (len(items) + 1) for _ in range(len(want) + 1)]       # order-preserving alignment
    for a in range(len(want) - 1, -1, -1):
        for b in range(len(items) - 1, -1, -1):
            best[a][b] = max((best[a + 1][b + 1][0] + score[a][b] + .01, 'both'), (best[a + 1][b][0], 'skip'), (best[a][b + 1][0], 'extra'))
    pairs, a, b = {}, 0, 0
    while a < len(want) and b < len(items):
        step = best[a][b][1]
        if step == 'both':
            pairs[a] = b
        a, b = a + (step != 'extra'), b + (step != 'skip')
    out, used = [], set(pairs.values())
    for n, e in enumerate(listed, 1):
        fixed = isinstance(e, list)
        p = e[0] if fixed else e if isinstance(e, int) else None
        ocr = items[pairs[n - 1]] if n - 1 in pairs and not fixed else {}
        sim = score[n - 1][pairs[n - 1]] if ocr else 0
        read = [w for w in re.findall(r'[א-ת]{3,}', ocr.get('sponsor', '')) if not similar(w, 'ואחרים') > .7]
        if p and read and str(p) not in checked['_lead_sponsors'] and max([similar(w, x) for w in read for b in private_bills_of(25)[p] for s in b['sponsors'] for x in s.split()] or [0]) < .75:
            problem('SCAN SPONSOR DIFFERS', name, n, p, ocr['sponsor'][:50], '|', private_bills_of(25)[p][0]['sponsors'][:4], '|', ocr['title'][:70])
        if sim < .8 and not fixed and str(p) not in printed:
            problem('TRANSCRIPTION WEAKLY CONFIRMED', name, n, p, round(sim, 2), '| ocr', ocr.get('title', '')[:90], '|', ocr.get('sponsor', '')[:40],
                    '| knesset', p and [(b['title'][:80], b['sponsors'][:2]) for b in private_bills_of(25)[p]][:2])
        out.append({'letter': numeral(n) if len(listed) > 1 else None, 'at': ocr.get('at'), 'p_number': p, 'numbers': [], 'sponsor': '',
                    'title': e['title'] if p is None else '', 'printed': printed.get(str(p)), 'minister': (p is None and e['minister']) or '',
                    'appendix': '' if p else ocr.get('appendix', ''), 'pages': ocr.get('pages'),
                    'discussion': e[1] if fixed else ocr.get('discussion')})
    for j, i in enumerate(items):
        if j not in used:
            problem('OCR ITEM NOT TRANSCRIBED', name, i['title'][:80])
    return out


# ------------------------------------------------------------------ knesset

def odata(path, **params):
    rows, url, params = [], ODATA + path, {'$format': 'json', **{'$' + k: v for k, v in params.items()}}
    while url:                                              # the server returns 100 rows at a time
        r = requests.get(url, params=params, timeout=90)
        r.raise_for_status()
        rows += r.json()['value']
        url = None if '$top' in params else r.json().get('odata.nextLink')
        if url and not url.startswith('http'):
            url = ODATA + url
        params = {} if url and 'format=' in url else {'$format': 'json'}
    return rows


def knesset_on(day, _cache=[]):
    if not _cache:
        _cache.extend(cached_json('knesset_dates.json', lambda: odata('KNS_KnessetDates()', orderby='PlenumStart desc'), REFRESH))
    return max(r['KnessetNum'] for r in _cache if r['PlenumStart'] and r['PlenumStart'][:10] <= day)


def private_bills(kn, refresh=False):
    """{p number: {id, title, sponsors}} for a whole Knesset."""
    def fetch():
        top = odata('KNS_Bill()', filter=f'KnessetNum eq {kn} and PrivateNumber ne null', orderby='PrivateNumber desc', top=1)[0]['PrivateNumber']

        def block(a):
            return odata('KNS_Bill()', filter=f'KnessetNum eq {kn} and PrivateNumber ge {a} and PrivateNumber lt {a + 60}',
                         expand='KNS_BillInitiators/KNS_Person',
                         select='BillID,Name,PrivateNumber,KNS_BillInitiators/IsInitiator,KNS_BillInitiators/Ordinal,'
                                'KNS_BillInitiators/KNS_Person/FirstName,KNS_BillInitiators/KNS_Person/LastName')
        with ThreadPoolExecutor(6) as pool:
            return [b for part in pool.map(block, range(0, top + 1, 60)) for b in part]
    out = collections.defaultdict(list)                     # a split bill has several rows with one number
    for b in cached_json(f'knesset{kn}_private_bills.json', fetch, refresh):
        # IsInitiator false = joined later as a supporter, not a sponsor
        people = sorted((i for i in b['KNS_BillInitiators'] if i['IsInitiator']), key=lambda i: i['Ordinal'] or 0)
        out[b['PrivateNumber']].append({
            'id': b['BillID'], 'title': norm(b['Name']), 'key': key(b['Name']), 'p': b['PrivateNumber'],
            'sponsors': [norm(f"{i['KNS_Person']['FirstName']} {i['KNS_Person']['LastName']}") for i in people]})
    return dict(out)


def grams(k):
    return {k[i:i + 3] for i in range(len(k) - 2)}


@functools.lru_cache(None)
def gram_index(kn):
    index = collections.defaultdict(list)
    for rows in private_bills_of(kn).values():
        for b in rows:
            for g in grams(b['key']):
                index[g].append(b)
    return index


@functools.lru_cache(None)
def private_bills_of(kn):
    return private_bills(kn, REFRESH and kn == knesset_on(date.today().isoformat()))     # a past Knesset gets no new bills



def closest(k, kn, n=8):
    """[(similarity, bill)] of the nearest titles."""
    votes, by_id, index = collections.Counter(), {}, gram_index(kn)
    for g in grams(k):
        if len(index[g]) < 2500:                            # skip ubiquitous fragments
            for b in index[g]:
                votes[b['id']] += 1 / len(index[g])
                by_id[b['id']] = b
    return sorted(((similar(k, by_id[i]['key']), by_id[i]) for i, _ in votes.most_common(40)), key=lambda x: -x[0])[:n]


def identify(it, kn, scan, name):
    """The Knesset bill of an agenda item, or None. Number, title and sponsor
    must agree; in scans a misread number is repaired from title + sponsor."""
    bills, k = private_bills_of(kn), key(re.sub(r'\((?:ה"ח|הצ"ח).*', '', it['title']))
    words = {w for w in re.findall(r'[א-ת]{3,}', it['sponsor']) if w not in ('ואחרים', 'אחרים')}

    def sponsor_ok(b):
        return any(w in words or w[:1] == 'ו' and w[1:] in words or 'ו' + w in words for s in b['sponsors'] for w in s.split() if len(w) > 2)
    if scan and it['p_number'] and not it['title']:         # hand-checked number
        return 1, min(bills[it['p_number']], key=lambda b: ('מתוך' in b['title'] or 'שפוצל' in b['title'], -b['id']))
    for p in dict.fromkeys([it['p_number']] + it['numbers']):
        rows = sorted(((similar(k, b['key']), b) for b in bills.get(p, [])), key=lambda x: -x[0])
        if rows and (rows[0][0] > .8 or not scan and not words and rows[0][0] > .3 or rows[0][0] > (.6 if scan else .3) and sponsor_ok(rows[0][1])):
            if rows[0][0] < .8:
                problem('TITLE DIFFERS', name, p, round(rows[0][0], 2), '|', it['title'][:80], '|', rows[0][1]['title'][:80])
            return rows[0]
    if not (it['p_number'] or it['numbers'] or it['sponsor'] or scan and 'צעת' in it['title'][:8]
            or it['title'].startswith('הצעת') and not it['minister']):
        return None
    near = closest(k, kn)
    good = [(r, b) for r, b in near if r > .8 and sponsor_ok(b)] or [(r, b) for r, b in near if r > .93]
    unique = len(good) == 1 or len(good) > 1 and good[0][0] - good[1][0] > .04
    problem('NUMBER REPAIRED' if unique else 'NUMBER UNRESOLVED', name, 'p.', it['at'], 'printed', it['p_number'], it['numbers'],
            '->', good[0][1]['p'] if unique else None, '|', it['title'][:80], '|', it['sponsor'][:40], '|',
            [(round(r, 2), b['p'], b['sponsors'][0] if b['sponsors'] else '') for r, b in near[:3]])
    return good[0] if unique else None


# ---------------------------------------------------------------- decisions

OPERATIVE = re.compile(r'מ ?ח ?ל ?י ?ט ?י ?ם ?:?')


def operative(text):
    return OPERATIVE.split(text, maxsplit=1)[-1].strip()


def classify(text):
    """(decision, conditional) from the operative part of a decision."""
    body = operative(text)
    for group in ((('להתנגד', 'התנגדות'), ('לתמוך', 'תמיכה'), ('לאשרר', 'אשרור'), (r'לאשר\b', 'אישור'), ('לדחות', 'דחייה')),
                  ((r'להעביר את הצעת.*(?:להחלטת|להכרעת)', 'הועבר להכרעת הקואליציה'), ('לא לקבוע עמדה', 'ללא עמדה'),
                   ('להרשות', 'אישור'), ('דין רציפות', 'אישור דין רציפות'))):
        found = [(m.start(), label) for pat, label in group for m in [re.search(pat, body)] if m]
        if found:
            return min(found)[1], int(bool(re.search(r'כפוף ל|בתנאי|ככל ש|ללא הסכמת|תוחזר לדיון', body)))
    return 'אחר - לבדיקה', 0


def committee_decisions(feed, since):
    seen = {}
    for i in feed:
        desc = norm(i['description'])
        m = re.search(r'(?:חק ?/ ?|מספר? )(\d+) של ועדת השרים לענייני חקיקה מיום (\d\d?)\.(\d\d?)\.(\d{4})', desc)
        if not m:
            if 'ועדת השרים לענייני חקיקה מיום' in desc:
                problem('DECISION NOT PARSED', i['url'], desc[:120])
            continue
        t = norm(i['title'])
        p = re.search(r'פ ?/ ?(\d+)', t) or re.search(r'של חה"כ.*\(\D{0,3}(\d{2,4})\D?\)', t)
        g = re.search(r'ומספרה הוא (\d+)', desc)
        d = {'number': 'חק/' + m[1], 'date': f'{m[4]}-{int(m[3]):02}-{int(m[2]):02}', 'title': t,
             'p': int(p[1]) if p else None, 'page': i['url'].rsplit('/', 1)[-1], 'gov': g and g[1]}
        if d['date'] < since:
            continue
        if (d['number'], d['date']) in seen:
            problem('DUPLICATE DECISION', d['number'], d['page'], t, '|', seen[d['number'], d['date']]['page'], seen[d['number'], d['date']]['title'])
            continue
        seen[d['number'], d['date']] = d
    return list(seen.values())


def amendment(title):
    m = re.search(r"תיקון מס' ?(\d+)", title)
    return m and m[1]


GEMATRIA = dict(zip('אבגדהוזחטיכלמנסעפצקרשת', [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400]))


def heb_year(title):
    m = re.search(r'התש([א-ת]*)["״\']?([א-ת])\b', title)
    return m and sum(GEMATRIA.get(c, 0) for c in m[1] + m[2])


def same_draft(a, b):
    """Non-private items: same title, with the Hebrew year allowed to differ by one (it differs between
    listings). Two years apart is a new draft with a generic title, e.g. מיסוי מקרקעין (תיקון) 2025 and 2026."""
    if amendment(a) and amendment(b) and amendment(a) != amendment(b):
        return False
    ya, yb = heb_year(a), heb_year(b)
    if ya and yb and abs(ya - yb) > 1:
        return False
    ka, kb = (key(re.sub(r',? ?התש[^ ]*|- אשרור.*|של חה"כ.*|\((?:ה"ח|פ/).*|- דיון.*', '', t)) for t in (a, b))
    return similar(ka, kb) > .95 or min(len(ka), len(kb)) > 45 and (ka.startswith(kb) or kb.startswith(ka))


def decision_text(d):
    raw = cached(f"decisions/{d['page']}.html", lambda: gov.fetch_content_page_html(d['page']).encode()).decode()
    return norm(html.unescape(re.sub('<[^>]+>', ' ', raw)))


# ------------------------------------------------------------------- output

SCHEMA = """
CREATE TABLE meetings(page TEXT PRIMARY KEY, meeting_date TEXT, published TEXT, page_url TEXT, pdf_url TEXT, scanned INT);
CREATE TABLE bills(bill_id INTEGER PRIMARY KEY, kind TEXT, title TEXT, knesset_num INT, p_number INT,
  submitted_by TEXT, knesset_bill_id INT, UNIQUE(knesset_num, p_number));
CREATE TABLE sponsors(bill_id INT REFERENCES bills, ordinal INT, name TEXT, PRIMARY KEY(bill_id, ordinal));
CREATE TABLE decisions(number TEXT, committee_date TEXT, title TEXT, bill_id INT REFERENCES bills,
  decision TEXT, conditional INT, text TEXT, gov_decision TEXT, url TEXT, PRIMARY KEY(number, committee_date));
CREATE TABLE agenda_items(page TEXT REFERENCES meetings, item INT, letter TEXT, bill_id INT REFERENCES bills,
  discussion TEXT, appendix TEXT, pdf_pages TEXT, sponsor_as_printed TEXT, title_as_read TEXT, PRIMARY KEY(page, item, bill_id));
CREATE TABLE tazkirim(activity_id TEXT PRIMARY KEY, file_number TEXT, doc_type TEXT, title TEXT, ministry TEXT, published TEXT,
  comments_until TEXT, comments INT, short_notice INT, short_reason TEXT, topics TEXT, summary TEXT, gazette TEXT, gazette_url TEXT,
  url TEXT, draft_url TEXT, bill_id INT REFERENCES bills, link TEXT);
CREATE INDEX tazkirim_bill ON tazkirim(bill_id);
CREATE VIEW combined AS                                     -- one row per bill, whichever source it came from
  SELECT b.bill_id, b.kind, b.title, b.p_number, b.knesset_num, COALESCE(b.submitted_by, t.ministry) submitted_by,
    t.published memo_published, t.comments_until, t.comments, t.short_notice, t.topics,
    a.first_meeting, a.last_meeting, a.meetings, d.decision, d.conditional, d.committee_date decision_date, d.text decision_text,
    (SELECT COUNT(*) FROM decisions x WHERE x.bill_id=b.bill_id) decisions, t.gazette, t.gazette_url, t.summary,
    t.title memo_title, t.url memo_url, t.draft_url, d.url decision_url, a.pdf_url agenda_url
  FROM bills b
  LEFT JOIN tazkirim t USING(bill_id)
  LEFT JOIN (SELECT bill_id, MIN(meeting_date) first_meeting, MAX(meeting_date) last_meeting, COUNT(DISTINCT meeting_date) meetings, pdf_url
             FROM agenda_items JOIN meetings USING(page) GROUP BY bill_id) a USING(bill_id)
  LEFT JOIN decisions d ON d.rowid=(SELECT rowid FROM decisions x WHERE x.bill_id=b.bill_id ORDER BY committee_date DESC, number DESC LIMIT 1)
  WHERE b.title NOT LIKE 'הרשאות לפי%'
  ORDER BY MAX(COALESCE(t.published,''), COALESCE(a.last_meeting,''), COALESCE(d.committee_date,'')) DESC, b.bill_id;
CREATE VIEW results AS
  SELECT m.meeting_date, a.item, b.kind, b.title, b.p_number, b.submitted_by, a.discussion,
    d.decision, d.conditional, d.text decision_text, d.number decision_number, d.url decision_url, m.pdf_url,
    m.scanned, b.bill_id, m.page
  FROM agenda_items a JOIN meetings m USING(page) JOIN bills b USING(bill_id)
  LEFT JOIN decisions d ON d.bill_id=b.bill_id AND d.committee_date=m.meeting_date
  ORDER BY m.meeting_date DESC, m.page, a.item;
"""


def published(i):
    m = re.search(r'"title": "(\d\d)\.(\d\d)\.(\d{4})"', json.dumps(i['tags'], ensure_ascii=False))
    return f'{m[3]}-{m[2]}-{m[1]}' if m else ''


def load_agendas(feed, since):
    """[(page, published, meeting date, pdf url, items, scan)], one per agenda file."""
    def one(i):
        page = i['url'].rsplit('/', 1)[-1]
        listing = CACHE / f'agendas/{page}.json'
        before = listing.read_bytes() if listing.exists() else None
        recent = REFRESH and (date.today() - date.fromisoformat(published(i))).days < 60
        files = cached_json(f'agendas/{page}.json', lambda: gov.content_page_files(gov.fetch_content_page(page)), recent)
        if before and before != listing.read_bytes():       # the agenda was replaced or another was added
            for old in [*CACHE.glob(f'agendas/{page}_[0-9]*.pdf'), *CACHE.glob(f'ocr/{page}_[0-9]*')]:
                old.unlink()
        out = []
        for n, f in enumerate(files):
            name = norm(f['displayName'])
            if not re.search(r'סדר יום', name):
                continue                                    # an appendix
            m = re.search(r'(\d\d?)\.(\d\d?)\.(\d{2,4})', name)
            day = date(int(m[3][-2:]) + 2000, int(m[2]), int(m[1])).isoformat()
            pub = published(i)
            if day < pub[:4]:                               # "04.01.25" typed in January 2026
                problem('DATE TYPO', page, name)
                day = pub[:4] + day[4:]
            pid = page + (f'#{n + 1}' if n else '')
            data = cached(f'agendas/{page}_{n}.pdf', lambda: download(f['url']))
            out.append((pid, pub, day, f['url'], data, f'{page}_{n}'))
        if not out:
            problem('NO AGENDA FILE', page, [f['displayName'] for f in files])
        return out
    pages = [i for i in feed if AGENDA_TITLE.search(norm(i['title'])) and published(i) >= '2025-01-15']
    with ThreadPoolExecutor(6) as pool:
        got = [a for part in pool.map(one, pages) for a in part if a[2] >= since]
    # PyMuPDF is not thread-safe: render in this thread, run only Tesseract in parallel
    with ThreadPoolExecutor(10) as pool:
        jobs = []
        for *_, data, name in got:
            doc = fitz.open(stream=data, filetype='pdf')
            if is_scan(doc[0]):
                jobs += [pool.submit(glyphs(doc[p], True, f'ocr/{name}_p{p + 1}.tsv', prepare=True)) for p in range(min(9, len(doc)))]
        for j in jobs:
            j.result()
    return [(a[0], a[1], pdf_date(a[4], a[2], a[5]), a[3], *parse_agenda(a[4], a[5])) for a in got]


def main(since, refresh, site_file=None):
    global REFRESH
    REFRESH = refresh
    with ThreadPoolExecutor(5) as pool:
        laws = [pool.submit(cached_json, f'tazkirim_{n}.json', functools.partial(tazkirim.fetch, t, since), refresh)
                for n, t in (('memoranda', tazkirim.MEMO), ('secondary', tazkirim.SECONDARY))]
        a = pool.submit(cached_json, 'feed_publications.json', lambda: gov._scrape_feed_api(PMO, 'publications', 1500), refresh)
        b = pool.submit(cached_json, 'feed_policies.json', lambda: gov._scrape_feed_api(PMO, 'policies', 3000), refresh)
        agendas = load_agendas(a.result(), since)
        for name, feed in (('publications', a.result()), ('policies', b.result())):
            if min(filter(None, map(published, feed))) > since:
                raise RuntimeError(f'The {name} feed no longer reaches back to {since}: raise its limit in main()')
        decs = committee_decisions(b.result(), since)
    with ThreadPoolExecutor(6) as pool:
        texts = dict(zip((d['page'] for d in decs), pool.map(decision_text, decs)))

    tmp = HERE / 'legislation.tmp.sqlite'
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    leads = json.loads((HERE / 'scanned_agendas.json').read_text(encoding='utf-8'))['_lead_sponsors']     # missing from the Knesset list
    drafts = []                                             # (bill_id, title) of non-private items

    def private(kn, b, title, sponsor=''):
        p = b['p']
        row = db.execute('SELECT bill_id FROM bills WHERE knesset_num=? AND p_number=?', (kn, p)).fetchone()
        if row:
            return row[0]
        names = list(b['sponsors'])
        for nth, extra in enumerate(re.split(r', ?| ו(?=[א-ת]{2,} )', re.sub(r' ?ו?אחרים.*$', '', sponsor))):
            words = {x for n in names for w in n.split() for x in (w, w.lstrip('ו'), re.sub('^ו', '', w))}
            if extra and not words & set(extra.replace('(', '').split()):
                problem('SPONSOR ONLY IN AGENDA', p, extra, names)
                names.insert(0 if nth == 0 else len(names), extra)
        bid = db.execute('INSERT INTO bills(kind,title,knesset_num,p_number,submitted_by,knesset_bill_id) VALUES(?,?,?,?,?,?)',
                         (PRIVATE, title, kn, p, ', '.join(names), b['id'])).lastrowid
        db.executemany('INSERT INTO sponsors VALUES(?,?,?)', [(bid, i, x) for i, x in enumerate(names, 1)])
        return bid

    for page, pub, day, url, items, scan in sorted(agendas, key=lambda a: (a[2], a[0])):
        if scan:
            items = transcribed(page, items)
        if not items:
            problem('NO ITEMS', page)
        db.execute('INSERT INTO meetings VALUES(?,?,?,?,?,?)', (page, day, pub, 'https://www.gov.il/he/pages/' + page.split('#')[0], url, int(scan)))
        kn = knesset_on(day)
        n = 0
        for it in items:
            n += not it.get('joint')
            hit = identify(it, kn, scan, page)
            if hit:
                bid = private(kn, hit[1], it.get('printed') or (hit[1]['title'] if scan and hit[0] > .6 else it['title']), leads.get(str(hit[1]['p']), '') if scan else it['sponsor'])
            else:
                bid = next((b for b, t in drafts if same_draft(t, it['title'])), None)
                if not bid:
                    kind = GOVERNMENT if it['minister'] or it['title'].startswith('טיוטת') else OTHER
                    bid = db.execute('INSERT INTO bills(kind,title,knesset_num,submitted_by) VALUES(?,?,?,?)',
                                     (kind, it['title'], kn, it['minister'] or it['sponsor'] or None)).lastrowid
                    drafts.append((bid, it['title']))
            db.execute('INSERT INTO agenda_items VALUES(?,?,?,?,?,?,?,?,?)',
                       (page, n, it['letter'], bid, it['discussion'], it['appendix'] or None, it['pages'],
                        it['sponsor'] or it['minister'] or None, it['title']))
    for d in decs:
        label, cond = classify(texts[d['page']])
        by = re.search(r'של חה"כ ([^(]+)', d['title'])
        if by and not d['p']:                               # number only in the body
            p = re.search(r'\(פ ?/ ?(\d+)\)', operative(texts[d['page']]))
            d['p'] = p and int(p[1])
        if d['p']:
            row = db.execute('SELECT bill_id FROM bills WHERE knesset_num=? AND p_number=?', (knesset_on(d['date']), d['p'])).fetchone()
            bid = row and row[0]
        else:
            bid = next((b for b, t in drafts if same_draft(t, d['title'])), None)
        if not bid and not d['p']:                          # a private bill at a later stage, cited without its number
            bid = next((b for b, t in db.execute('SELECT bill_id, title_as_read FROM agenda_items JOIN meetings USING(page) WHERE meeting_date=?',
                                                 (d['date'],)) if t and same_draft(t, d['title'])), None)
        if not bid and not d['title'].startswith('הרשאות'):  # decided, but on no agenda we have
            kn, of_mk = knesset_on(d['date']), re.search(r'של (חה"כ.*?)(?: ?\(פ/.*|\).*)?$', d['title'])
            title = re.sub(r'^\d+\(חק/\d+\)\.. ', '', re.sub(r' (?:\(?של חה"כ|\((?:פ/|נוסח מעודכן)|- דיון נוסף).*', '', d['title']))
            known = d['p'] and private_bills_of(kn).get(d['p'])
            if known:
                bid = private(kn, max(known, key=lambda b: similar(key(title), b['key'])), title)
            else:
                bid = next((b for b, t in drafts if same_draft(t, title)), None) or db.execute(
                    'INSERT INTO bills(kind,title,knesset_num,p_number,submitted_by) VALUES(?,?,?,?,?)',
                    (PRIVATE if of_mk else GOVERNMENT if title.startswith('טיוטת') else OTHER, title, kn, d['p'], of_mk and of_mk[1])).lastrowid
                if of_mk:
                    problem('PRIVATE BILL NOT IN KNESSET DATA', d['number'], d['date'], d['title'])
                else:
                    drafts.append((bid, title))
        if by and bid:                                      # the Knesset list omits some lead sponsors
            lead = re.split(r', ?| ו(?=[א-ת\'"]{2,} )| ואחרים| - ', by[1].strip())[0]
            names = [x for x, in db.execute('SELECT name FROM sponsors WHERE bill_id=? ORDER BY ordinal', (bid,))]
            if names and not set(re.findall(r'[א-ת]{3,}', by[1])) & {w for n in names for w in re.findall(r'[א-ת]{3,}', n)}:
                problem('SPONSOR ONLY IN DECISION', d['number'], lead, names)
                db.execute('INSERT INTO sponsors SELECT bill_id, MIN(ordinal)-1, ? FROM sponsors WHERE bill_id=?', (lead, bid))
                db.execute('UPDATE bills SET submitted_by=? WHERE bill_id=?', (', '.join([lead] + names), bid))
        db.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?)',
                   (d['number'], d['date'], d['title'], bid, label, cond, operative(texts[d['page']]),
                    d['gov'], f"https://www.gov.il/he/pages/{d['page']}"))
    add_tazkirim(db, [tazkirim.row(x) for f in laws for x in f.result()], since)
    vote_results = knesset.add(db, cached_json, refresh, problem)
    add_site_ids(db)
    db.commit()
    check_not_smaller(db)
    export(db)
    if site_file:
        write_site(db, Path(site_file), since)
    db.close()
    os.replace(tmp, HERE / 'legislation.sqlite')
    knesset.save_results(CACHE, vote_results)
    (CACHE / 'problems.txt').write_text('\n'.join(problems), encoding='utf-8')
    for p in problems:                                      # what a person should look at
        if p.startswith(('SCAN NOT TRANSCRIBED', 'MEMO LINK TO CHECK', 'PRIVATE BILL NOT', 'NO ITEMS', 'NO AGENDA FILE', 'DECISION NOT PARSED', 'MEMO CLAIMED')):
            print('REVIEW', p[:300])
    print(len(agendas), 'agendas,', len(decs), 'decisions,', len(problems), 'notes in cache/problems.txt')


def upload():
    """The chat's copy of the database: the /laws chat's bucket, object legislation.sqlite (see chat/deploy.sh)."""
    acct = subprocess.run(['aws', 'sts', 'get-caller-identity', '--query', 'Account', '--output', 'text'],
                          capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(['aws', 's3', 'cp', str(HERE / 'legislation.sqlite'), f's3://madadim-laws-data-{acct}-eu-central-1/legislation.sqlite',
                    '--only-show-errors', '--region', 'eu-central-1'], check=True)
    print('uploaded legislation.sqlite for the chat')


def check_not_smaller(db):
    """Everything here only accumulates, so a clear drop means a source answered partially."""
    old = HERE / 'legislation.sqlite'
    if not old.exists():
        return
    prev = sqlite3.connect(old)
    for t in ('meetings', 'agenda_items', 'decisions', 'tazkirim', 'knesset', 'plenum_votes'):
        if not prev.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone():
            continue                                        # a table the last build did not have yet
        a, b = (x.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for x in (prev, db))
        if b < a * .98:
            prev.close()
            raise RuntimeError(f'{t}: {b} rows, {a} last time. Nothing was written.')
    prev.close()


def site_id(p_number, knesset_num, memo_url, title):
    """A stable id for links to a bill on the site: bill_id is renumbered by every build."""
    if p_number:
        return f"p{knesset_num}-{p_number}"
    return (memo_url and memo_url.rsplit('/', 1)[-1]) or 't' + hashlib.sha1(title.encode()).hexdigest()[:10]


def add_site_ids(db):
    db.execute('CREATE TABLE site_ids(bill_id INT PRIMARY KEY REFERENCES bills, site_id TEXT UNIQUE)')
    db.executemany('INSERT INTO site_ids VALUES(?,?)', [(r[0], site_id(*r[1:])) for r in db.execute(
        'SELECT bill_id, p_number, knesset_num, memo_url, title FROM combined')])


def write_site(db, path, since):
    """The data file of madadim.net/legislation. Empty fields are left out."""
    db.row_factory = sqlite3.Row
    slim = lambda d: {k: v for k, v in d.items() if v not in (None, '', 0, [])}
    meetings, decisions = collections.defaultdict(list), collections.defaultdict(list)
    for r in db.execute('SELECT DISTINCT bill_id, meeting_date, discussion, pdf_url, scanned FROM agenda_items JOIN meetings USING(page) ORDER BY meeting_date, page, item'):
        meetings[r['bill_id']].append(slim({'d': r['meeting_date'], 'disc': r['discussion'], 'pdf': r['pdf_url'], 'scan': r['scanned']}))
    for r in db.execute('SELECT * FROM decisions WHERE bill_id NOT NULL ORDER BY committee_date, number'):
        decisions[r['bill_id']].append(slim({'d': r['committee_date'], 'r': r['decision'], 'c': r['conditional'], 'x': r['text'], 'n': r['number'], 'u': r['url']}))
    kx = knesset_site(db, slim)
    bills = []
    for r in db.execute('SELECT * FROM combined'):
        uid = site_id(r['p_number'], r['knesset_num'], r['memo_url'], r['title'])
        bills.append(slim({'id': uid, 'k': r['kind'], 't': r['title'], 'p': r['p_number'], 'kn': r['knesset_num'], 'by': r['submitted_by'],
                           'mp': r['memo_published'], 'cu': r['comments_until'], 'cm': r['comments'], 'sn': r['short_notice'], 'tp': r['topics'],
                           'm': meetings[r['bill_id']], 'dec': decisions[r['bill_id']], 'g': r['gazette'], 'gu': r['gazette_url'], 's': r['summary'],
                           'mt': r['memo_title'], 'mu': r['memo_url'], 'du': r['draft_url'], 'kx': kx.get(r['bill_id'])}))
    if len({b['id'] for b in bills}) != len(bills):
        raise RuntimeError('site ids are not unique')
    regs = [slim({'id': r['activity_id'], 't': r['title'], 'by': r['ministry'], 'mp': r['published'], 'cu': r['comments_until'], 'cm': r['comments'],
                  'sn': r['short_notice'], 'sr': r['short_reason'], 'tp': r['topics'], 'g': r['gazette'], 'gu': r['gazette_url'], 's': r['summary'],
                  'mu': r['url'], 'du': r['draft_url']})
            for r in db.execute('SELECT * FROM tazkirim WHERE doc_type=? ORDER BY published DESC, activity_id', (tazkirim.SECONDARY,))]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'generated': date.today().isoformat(), 'since': {'from': since},
                                'lastAgenda': {'date': db.execute('SELECT MAX(meeting_date) FROM meetings').fetchone()[0]},
                                'bills': bills, 'regs': regs}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    # how each MK voted, loaded by the page only when a vote is opened
    code = {'בעד': 'y', 'נגד': 'n', 'נמנע': 'a', 'נוכח': 'p'}
    mks, votes = {}, collections.defaultdict(list)
    for r in db.execute('SELECT vote_id, mk_id, mk_name, result FROM plenum_vote_mks ORDER BY vote_id, mk_name'):
        mks[r['mk_id']] = r['mk_name']
        votes[r['vote_id']].append([r['mk_id'], code.get(r['result'], r['result'])])
    path.with_name(path.stem + '_votes.json').write_text(json.dumps({'mk': mks, 'v': votes}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    db.row_factory = None


def knesset_site(db, slim):
    """{bill_id: what happened in the Knesset} for the site file."""
    order = {k: i for i, k in enumerate(knesset.DOC_ORDER)}
    docs, votes = collections.defaultdict(list), collections.defaultdict(list)
    for r in db.execute('SELECT * FROM knesset_docs ORDER BY updated, url'):
        docs[r['knesset_bill_id']].append([r['kind'], r['url']])
    for r in db.execute('SELECT * FROM plenum_votes ORDER BY time, vote_id'):
        v = slim({'id': r['vote_id'], 'd': r['time'], 'o': r['for_option'], 's': r['subject'], 'm': r['method']})
        if r['yes'] is not None:                            # counts are kept even when 0; none = a show of hands, no breakdown
            v.update(y=r['yes'], n=r['no'], a=r['abstain'])
        votes[r['knesset_bill_id']].append(v)
    out = {}
    for r in db.execute('SELECT * FROM knesset'):
        k = r['knesset_bill_id']
        out[r['bill_id']] = slim({'u': r['url'], 'st': r['status'], 'n': r['name'], 'kn': r['knesset_num'], 'ser': r['series'], 'how': r['how'],
                                  'mg': r['merged_into_name'], 'mgs': r['merged_into_status'],
                                  'docs': sorted(docs[k], key=lambda d: order.get(d[0], len(order))), 'v': votes[k]})
    return out


def add_tazkirim(db, rows, since):
    """Store every memorandum and draft regulation; link memoranda to committee drafts, and give
    the rest a bill row of their own."""
    memos = [r for r in rows if r['doc_type'] == tazkirim.MEMO]
    checked = {l['draft']: l['memo'] for l in json.loads((HERE / 'memo_links.json').read_text(encoding='utf-8'))}
    linked, missing = {}, set(checked)                      # activity_id -> (bill_id, how)
    for bid, title, first in db.execute("""SELECT bill_id, title, MIN(day) FROM bills JOIN (SELECT bill_id, meeting_date day FROM agenda_items
            JOIN meetings USING(page) UNION ALL SELECT bill_id, committee_date FROM decisions WHERE bill_id NOT NULL) USING(bill_id)
            WHERE kind<>? AND title NOT LIKE 'הרשאות%' GROUP BY bill_id ORDER BY 3""", (PRIVATE,)).fetchall():
        found = tazkirim.candidates(title, first, memos)
        same = [m for verdict, _, m in found if verdict == 'same']
        memo, how = checked.get(title), 'נבדק ידנית'
        missing.discard(title)
        if not memo and len(same) == 1:
            memo, how = same[0]['activity_id'], 'אוטומטי'
        if not memo:
            if found and title not in checked:              # null in memo_links.json: read, no match
                problem('MEMO LINK TO CHECK', first, title, '|', [(m['activity_id'], m['published'], m['title'][:120]) for _, _, m in found[:4]])
        elif memo in linked:
            problem('MEMO CLAIMED TWICE', memo, title, '| bill', linked[memo])
        else:
            linked[memo] = bid, how
    for t in missing:
        problem('CHECKED LINK NOT USED', t)
    for r in rows:
        bid, how = linked.get(r['activity_id'], (None, None))
        if r['doc_type'] == tazkirim.MEMO and not bid:
            bid = db.execute('INSERT INTO bills(kind,title,submitted_by) VALUES(?,?,?)', (GOVERNMENT, r['title'], r['ministry'])).lastrowid
        r = {**r, 'bill_id': bid, 'link': how}
        db.execute(f"INSERT INTO tazkirim({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))


HEADERS = ['תאריך ישיבה', 'סעיף', 'סוג', 'שם החוק', "מס' פ/", 'הוגש על ידי', 'סוג דיון', 'החלטת הוועדה בישיבה', 'בתנאים?',
           'נוסח ההחלטה', "מס' החלטה", 'החלטות בישיבות אחרות', 'קישור להחלטה', 'סדר היום (PDF)', 'סדר יום סרוק (OCR)']


def export(db):
    rows = []
    for r in db.execute('SELECT * FROM results').fetchall():
        others = db.execute('SELECT committee_date, decision, number FROM decisions WHERE bill_id=? AND committee_date<>? ORDER BY 1', (r[14], r[0])).fetchall()
        rows.append([r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7] or NO_DECISION, ('כן' if r[8] else 'לא') if r[7] else None,
                     r[9], r[10], '; '.join(f'{x[0]}: {x[1]} ({x[2]})' for x in others) or None, r[11], r[12], 'כן' if r[13] else None])
    write_csv('legislation.csv', HEADERS, rows)
    wb = Workbook()
    combined = db.execute("""SELECT kind, title, p_number, submitted_by, memo_published, comments_until, comments, first_meeting, last_meeting, meetings,
        COALESCE(decision, CASE WHEN first_meeting IS NULL THEN 'לא נמצא בסדרי היום' ELSE ? END), CASE conditional WHEN 1 THEN 'כן' WHEN 0 THEN 'לא' END,
        decision_date, decisions, gazette, topics, decision_text, summary, memo_url, draft_url, agenda_url, decision_url, gazette_url,
        k.status, k.url FROM combined LEFT JOIN knesset k USING(bill_id)""", (NO_DECISION,)).fetchall()
    heads = ['סוג', 'שם החוק', "מס' פ/", 'הוגש על ידי', 'פרסום התזכיר', 'הערות הציבור עד', "מס' הערות", 'ישיבת ועדה ראשונה', 'ישיבת ועדה אחרונה',
             "מס' ישיבות", 'החלטה אחרונה', 'בתנאים?', 'תאריך ההחלטה', "מס' החלטות", 'רשומות (לפי אתר תזכירים)', 'נושאים', 'נוסח ההחלטה', 'תקציר התזכיר',
             'קישור לתזכיר', 'נוסח התזכיר', 'סדר היום (PDF)', 'קישור להחלטה', 'קישור לרשומות', 'סטטוס בכנסת', 'קישור לאתר הכנסת']
    write_csv('legislation_combined.csv', heads, combined)
    sheet(wb.active, 'מאגר משולב', heads, combined, (12, 55, 9, 34, 12, 12, 9, 12, 12, 9, 22, 9, 12, 9, 16, 22, 50, 60, 30, 30, 30, 30, 30, 26, 30),
          dates=(4, 5, 7, 8, 12), links=(18, 19, 20, 21, 22, 24), color=10)
    sheet(wb.create_sheet(), 'סעיפי סדר היום', HEADERS, rows, (12, 7, 12, 55, 9, 38, 13, 22, 9, 70, 11, 30, 40, 40, 10), dates=(0,), links=(12, 13), color=7)
    extra = db.execute("""SELECT committee_date, number, title, decision, CASE conditional WHEN 1 THEN 'כן' ELSE 'לא' END, text, url FROM decisions d
        WHERE NOT EXISTS (SELECT 1 FROM results r WHERE r.bill_id=d.bill_id AND r.meeting_date=d.committee_date) ORDER BY 1 DESC, 2""").fetchall()
    sheet(wb.create_sheet(), 'החלטות ללא סעיף בסדר יום', ['תאריך ישיבה', "מס' החלטה", 'נושא', 'החלטה', 'בתנאים?', 'נוסח ההחלטה', 'קישור'],
          extra, (12, 11, 60, 16, 9, 80, 40), dates=(0,), links=(6,), color=3)
    regs = db.execute("""SELECT title, ministry, published, comments_until, comments, CASE short_notice WHEN 1 THEN 'כן' ELSE 'לא' END, short_reason, gazette,
        topics, summary, url, draft_url, gazette_url FROM tazkirim WHERE doc_type=? ORDER BY published DESC, activity_id""", (tazkirim.SECONDARY,)).fetchall()
    heads = ['שם', 'משרד', 'תאריך פרסום', 'הערות הציבור עד', "מס' הערות", 'הפצה מקוצרת?', 'סיבת הקיצור', 'רשומות', 'נושאים', 'תקציר',
             'קישור', 'נוסח הטיוטה', 'קישור לרשומות']
    write_csv('secondary_legislation.csv', heads, regs)
    sheet(wb.create_sheet(), 'חקיקת משנה', heads, regs, (60, 24, 12, 12, 9, 10, 24, 16, 24, 70, 30, 30, 30), dates=(2, 3), links=(10, 11, 12), color=5)
    wb.save(HERE / 'legislation.xlsx')


def write_csv(name, headers, rows):
    with open(HERE / name, 'w', encoding='utf-8-sig', newline='') as f:
        csv.writer(f).writerows([headers, *rows])


def sheet(ws, title, headers, rows, widths, dates, links, color):
    fills = {k: PatternFill('solid', fgColor=c) for k, c in
             {'תמיכה': 'D9EAD3', 'אישור': 'D9EAD3', 'אשרור': 'D9EAD3', 'התנגדות': 'F4CCCC', 'דחייה': 'FFF2CC'}.items()}
    wrap = Alignment(wrap_text=True, vertical='top', readingOrder=2)
    ws.title, ws.sheet_view.rightToLeft = title, True
    ws.append(headers)
    for r in rows:
        r = [re.sub(r'[\x00-\x08\x0b-\x1f]', ' ', x)[:32000] if isinstance(x, str) else x for x in r]
        for c in dates:
            r[c] = r[c] and date.fromisoformat(r[c])
        ws.append(r)
        cells = ws[ws.max_row]
        for c in cells:
            c.alignment = wrap
        for c in dates:
            cells[c].number_format = 'dd/mm/yyyy'
        for c in links:
            if cells[c].value:
                cells[c].hyperlink, cells[c].font = cells[c].value, Font(color='0563C1', underline='single')
        if r[color] in fills:
            cells[color].fill = fills[r[color]]
    for c, w in zip(ws[1], widths):
        ws.column_dimensions[c.column_letter].width = w
        c.font, c.alignment = Font(bold=True), wrap
    ws.freeze_panes, ws.auto_filter.ref = 'A2', ws.dimensions


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--since', default='2025-02-01')
    ap.add_argument('--refresh', action='store_true')
    ap.add_argument('--site', metavar='FILE')
    ap.add_argument('--upload', action='store_true', help='copy legislation.sqlite to S3 for the site chat (chat/app.py)')
    a = ap.parse_args()
    main(a.since, a.refresh, a.site)
    if a.upload:
        upload()
