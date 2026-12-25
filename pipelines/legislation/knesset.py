"""What happened to the committee's bills in the Knesset: status, documents and plenum votes,
from the Knesset OData V4 service (V4 is the one with plenum votes).

Private bills are linked by their פ/ number (already done in build_db.py). Government drafts and
"other" items are linked here automatically, and only when the link is unambiguous:
  1. by number, when the item cites its bill: (ה"ח הממשלה מס' 1785) / (ה"ח הכנסת מס' 1202). A booklet
     holds several bills, so the title must also agree, with the same amendment number if both give one;
  2. otherwise, for a government draft (טיוטת חוק ...), by title: the same law and subtitle, the same
     amendment number if both give one, a Hebrew year equal to the draft's or one later, exactly one
     such government bill in the 25th-26th Knesset, and no other draft pointing at it. A draft with a
     generic title (e.g. "חוק התכנון והבנייה (תיקון מס')") is linked only if that law had a single
     government bill in those Knessets.
Anything else stays unlinked; nobody is asked to check it.
"""
import collections, json, re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import requests

V4 = 'https://knesset.gov.il/OdataV4/ParliamentInfo/'
KNESSETS = (25, 26)
GOV_SUBTYPE = 53
BILL_PAGE = 'https://main.knesset.gov.il/Activity/Legislation/Laws/Pages/LawBill.aspx?t=lawsuggestionssearch&lawitemid={}'
SERIES = {'הממשלה': 'הצעות חוק הממשלה', 'הכנסת': 'הצעות חוק הכנסת', 'הוועדות': 'הצעות חוק הוועדות'}
DOC_ORDER = ['הצעת חוק לדיון מוקדם', 'הצעת חוק לקריאה הראשונה', 'הצעת חוק לקריאה השנייה והשלישית', 'חוק - פרסום ברשומות', 'חוק - נוסח לא רשמי']
GEMATRIA = dict(zip('אבגדהוזחטיכלמנסעפצקרשת', [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400]))
UA = {'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0'}


def get(path, **params):
    """All rows of one query; the server pages at 100."""
    rows, url, params = [], V4 + path, {'$' + k: v for k, v in params.items()}
    while url:
        for attempt in range(4):
            try:
                r = requests.get(url, params=params, headers=UA, timeout=120)
                r.raise_for_status()
                break
            except requests.RequestException:
                if attempt == 3:
                    raise
        j = r.json()
        rows += j['value']
        url, params = j.get('@odata.nextLink'), None
    return rows


def chunks(xs, n):
    xs = sorted(xs)
    return [xs[i:i + n] for i in range(0, len(xs), n)]


def in_batches(path, field, ids, select=None, n=40, threads=6):
    def one(part):
        kw = {'filter': f"{field} in ({','.join(map(str, part))})"}
        if select:
            kw['select'] = select
        return get(path, **kw)
    with ThreadPoolExecutor(threads) as pool:
        return [r for part in pool.map(one, chunks(ids, n)) for r in part]


def all_bills():
    """Every bill of the 25th and 26th Knesset, read in parallel by $skip."""
    sel = 'Id,KnessetNum,Name,SubTypeID,SubTypeDesc,PrivateNumber,Number,StatusID,PublicationSeriesFirstCallDesc,PublicationDate'
    flt = ' or '.join(f'KnessetNum eq {k}' for k in KNESSETS)
    total = requests.get(V4 + 'KNS_Bill', params={'$filter': flt, '$count': 'true', '$top': 0}, headers=UA, timeout=120).json()['@odata.count']
    with ThreadPoolExecutor(6) as pool:
        parts = pool.map(lambda s: requests.get(V4 + 'KNS_Bill', headers=UA, timeout=120, params={
            '$filter': flt, '$select': sel, '$orderby': 'Id', '$skip': s, '$top': 100}).json()['value'], range(0, total, 100))
        rows = {r['Id']: r for p in parts for r in p}
    if len(rows) < total:
        raise RuntimeError(f'Knesset bills: {len(rows)} of {total} read')
    return list(rows.values())


# ------------------------------------------------------------------ linking

def heb_year(t):
    m = re.search(r'התש([א-ת]*)["״\']?([א-ת])\b', t)
    return m and sum(GEMATRIA.get(c, 0) for c in m[1] + m[2])


def amendment(t):
    """The amendment number: "(תיקון מס' 5)" for a law, "(מס' 31)" for an ordinance; not the ה"ח booklet number."""
    m = re.search(r"מס' ?(\d+)", re.sub(r'\((?:ה"ח|פ/).*$', '', t.replace('״', '"').replace('׳', "'")))
    return m and m[1]


def law_key(t):
    """The title without its stage word, year, amendment number and the bill reference after it."""
    t = re.sub(r'\s+', ' ', t.replace('״', '"').replace('׳', "'").replace('–', '-'))
    t = re.sub(r'^(?:החלת דין רציפות על |חזרת הממשלה מחזרתה מ|טיוטת |הצעת |תזכיר )+', '', t)
    t = re.sub(r'\((?:ה"ח|פ/).*$', '', t)
    t = re.sub(r',? ?התש\S*.*$', '', t)
    t = re.sub(r"מס' ?(\d+|\.\.\.|…)?", '', t)
    return re.sub(r'[^א-ת0-9]', '', t)


def generic(t):
    """True when the title ends in a bare amendment, "(תיקון)" or "(תיקון מס' 5)", with no subject of its own."""
    t = re.sub(r'\((?:ה"ח|פ/).*$', '', t.replace('״', '"').replace('׳', "'"))
    return bool(re.search(r"\(תיקון(?: מס' ?[^)]*)?\)\s*$", re.sub(r',? ?התש\S*.*$', '', t).strip()))


REF = re.compile(r'ה"ח (הממשלה|הכנסת|הוועדות) מס\'? ?(\d+)')


def cited(items):
    """Bills cited by booklet number, from any Knesset (continuity reaches back to the previous one)."""
    nums = {int(m[2]) for _, _, t in items for m in REF.finditer(t.replace('״', '"'))}
    return in_batches('KNS_Bill', 'Number', nums, 'Id,KnessetNum,Name,SubTypeID,SubTypeDesc,PrivateNumber,Number,StatusID,'
                      'PublicationSeriesFirstCallDesc,PublicationDate') if nums else []


def link(items, bills):
    """items: [(bill_id, kind, title)] not yet linked. Returns {bill_id: (knesset_bill_id, how)}."""
    by_series = {}
    for b in {b['Id']: b for b in bills}.values():
        s = re.match(r'(הצעות חוק [א-ת]+) - (\d+)', b['PublicationSeriesFirstCallDesc'] or '')
        if s:
            by_series.setdefault((s[1], int(s[2])), []).append(b)
    gov = [b for b in bills if b['SubTypeID'] == GOV_SUBTYPE]
    keyed = collections.defaultdict(list)
    for b in gov:
        keyed[law_key(b['Name'])].append(b)
    gov_keys = [law_key(b['Name']) for b in gov]
    out, claims = {}, collections.defaultdict(list)
    for bid, kind, title in items:
        ref = REF.search(title.replace('״', '"'))
        if ref:
            # a booklet number covers several bills, so the title must agree too
            k, am = law_key(title), amendment(title)
            hit = [b for b in by_series.get((SERIES[ref[1]], int(ref[2])), [])
                   if SequenceMatcher(None, k, law_key(b['Name'])).ratio() >= .85
                   and not (am and amendment(b['Name']) and am != amendment(b['Name']))]
            if len(hit) == 1:
                out[bid] = (hit[0]['Id'], 'מספר ה"ח')
            continue
        if not title.startswith('טיוטת'):
            continue
        k, y, am = law_key(title), heb_year(title), amendment(title)
        cands = [b for b in gov if (SequenceMatcher(None, k, law_key(b['Name'])).ratio() >= .97 if len(k) > 25 else k == law_key(b['Name']))
                 and (not y or not heb_year(b['Name']) or 0 <= heb_year(b['Name']) - y <= 1)
                 and not (am and amendment(b['Name']) and am != amendment(b['Name']))]
        if len(cands) != 1:
            continue
        if generic(title) and sum(g.startswith(re.sub('תיקון$', '', k)) for g in gov_keys) > 1:
            continue                                            # a law amended often: the one bill found may be another amendment
        claims[cands[0]['Id']].append(bid)
    for kid, bids in claims.items():
        if len(bids) == 1:
            out[bids[0]] = (kid, 'שם החוק')
    return out


# ------------------------------------------------------------------ details

def details(kids, cache_json, refresh):
    """Status, merges, documents and plenum votes of the given Knesset bill ids."""
    kids = sorted(set(kids))
    status = {s['Id']: s['Desc'] for s in cache_json('knesset_status.json', lambda: get('KNS_Status', select='Id,Desc'), refresh)}
    unions = in_batches('KNS_BillUnion', 'UnionBillID', kids, 'MainBillID,UnionBillID')
    docs = in_batches('KNS_DocumentBill', 'BillID', kids, 'BillID,GroupTypeDesc,FilePath,LastUpdatedDate', n=25)
    votes = in_batches('KNS_PlenumVote', 'ItemID', kids)
    old = cache_json('knesset_vote_results.json', dict, False)          # published votes do not change: kept between runs
    new = [v['Id'] for v in votes if str(v['Id']) not in old]
    for r in in_batches('KNS_PlenumVoteResult', 'VoteID', new, 'MkId,VoteID,ResultDesc,FirstName,LastName', n=8):
        old.setdefault(str(r['VoteID']), []).append([r['MkId'], r['ResultDesc'], f"{r['FirstName']} {r['LastName']}".strip()])
    for v in new:
        old.setdefault(str(v), [])
    return status, unions, docs, votes, old


SCHEMA = """
CREATE TABLE knesset(bill_id INT PRIMARY KEY REFERENCES bills, knesset_bill_id INT, how TEXT, name TEXT, knesset_num INT,
  status TEXT, series TEXT, published TEXT, merged_into INT, merged_into_name TEXT, merged_into_status TEXT, url TEXT);
CREATE TABLE knesset_docs(knesset_bill_id INT, kind TEXT, url TEXT, updated TEXT);
CREATE TABLE plenum_votes(vote_id INT PRIMARY KEY, knesset_bill_id INT, time TEXT, title TEXT, subject TEXT, for_option TEXT,
  method TEXT, yes INT, no INT, abstain INT);
CREATE TABLE plenum_vote_mks(vote_id INT, mk_id INT, mk_name TEXT, result TEXT, PRIMARY KEY(vote_id, mk_id));
"""


def add(db, cache_json, refresh, problem):
    """Fill the knesset tables of a freshly built database."""
    db.executescript(SCHEMA)
    bills = cache_json('knesset_bills.json', all_bills, refresh)
    by_id = {b['Id']: b for b in bills}
    linked = {bid: (kid, 'מספר פ/') for bid, kid in db.execute('SELECT bill_id, knesset_bill_id FROM bills WHERE knesset_bill_id NOT NULL')}
    todo = db.execute("""SELECT bill_id, kind, title FROM bills WHERE knesset_bill_id IS NULL AND (title LIKE 'טיוטת%' OR title LIKE '%ה"ח %')
                         AND (EXISTS (SELECT 1 FROM agenda_items a WHERE a.bill_id=bills.bill_id)
                              OR EXISTS (SELECT 1 FROM decisions d WHERE d.bill_id=bills.bill_id))""").fetchall()
    extra = cited(todo)
    by_id.update({b['Id']: b for b in extra})
    linked.update(link(todo, bills + extra))
    for bid, (kid, how) in linked.items():
        if kid not in by_id:
            problem('KNESSET BILL NOT IN K25-26 DATA', bid, kid)
    kids = {kid for kid, _ in linked.values()}
    status, unions, docs, votes, results = details(kids, cache_json, refresh)
    main = {u['UnionBillID']: u['MainBillID'] for u in unions if u['MainBillID'] != u['UnionBillID']}
    extra = [m for m in set(main.values()) if m not in by_id]
    for b in in_batches('KNS_Bill', 'Id', extra, 'Id,Name,StatusID') if extra else []:
        by_id[b['Id']] = b
    for bid, (kid, how) in linked.items():
        b, m = by_id.get(kid, {}), by_id.get(main.get(kid), {})
        s = re.match(r'(הצעות חוק [א-ת]+ - \d+)', b.get('PublicationSeriesFirstCallDesc') or '')
        db.execute('INSERT INTO knesset VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', (
            bid, kid, how, b.get('Name'), b.get('KnessetNum'), status.get(b.get('StatusID')), s and s[1].replace('הצעות חוק', 'ה"ח'),
            (b.get('PublicationDate') or '')[:10] or None, m.get('Id'), m.get('Name'), status.get(m.get('StatusID')), BILL_PAGE.format(kid)))
    db.executemany('INSERT INTO knesset_docs VALUES(?,?,?,?)',
                   [(d['BillID'], d['GroupTypeDesc'], d['FilePath'].replace('\\', '/'), d['LastUpdatedDate'][:10]) for d in docs])
    for v in votes:
        rs = results.get(str(v['Id']), [])
        n = collections.Counter(r[1] for r in rs)
        db.execute('INSERT OR REPLACE INTO plenum_votes VALUES(?,?,?,?,?,?,?,?,?,?)', (
            v['Id'], v['ItemID'], v['VoteDateTime'][:16].replace('T', ' '), v['VoteTitle'], (v['VoteSubject'] or '').strip() or None,
            v['ForOptionDesc'], v['VoteMethodDesc'], n['בעד'] if rs else None, n['נגד'] if rs else None, n['נמנע'] if rs else None))
        db.executemany('INSERT OR REPLACE INTO plenum_vote_mks VALUES(?,?,?,?)', [(v['Id'], r[0], r[2], r[1]) for r in rs])
    return results


def save_results(cache_dir, results):
    (cache_dir / 'knesset_vote_results.json').write_text(json.dumps(results, ensure_ascii=False), encoding='utf-8')
