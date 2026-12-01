"""Compose debt metrics from balance-sheet line items.

Filers split borrowings very differently (bonds vs bank loans, secured vs unsecured, current
portions, totals vs parts), and some tag the same amount twice (Nissan Medical 2025: current
loans 140M tagged both as LoansReceived and ShorttermBorrowings). Rules, per filing and date:

- bonds  = BondsIssued if tagged, else current + non-current bonds and debentures
- loans  = current + non-current loans. Per side, the sum of DISTINCT values among the total-type
           tags; the secured/unsecured bank-loan breakdown is used only when no total-type tag exists
           (it is usually a component of them).
- financial_debt = bonds + loans (leases excluded; shown separately)
- net_debt = financial_debt - cash
CorporateLoans is excluded: in IFRS it is loans *given* (an asset).
"""

# short name -> IFRS tag (shared by iXBRL and SEC IFRS filers)
IFRS_PARTS = {
    "bnd": "BondsIssued",
    "bnd_c": "CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued",
    "bnd_nc": "NoncurrentPortionOfNoncurrentBondsIssued",
    "notes_c": "CurrentNotesAndDebenturesIssuedAndCurrentPortionOfNoncurrentNotesAndDebenturesIssued",
    "notes_nc": "NoncurrentPortionOfNoncurrentNotesAndDebenturesIssued",
    "borr": "Borrowings",
    "borr_c": "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
    "loans": "LoansReceived",
    "loans_c": "CurrentLoansReceivedAndCurrentPortionOfNoncurrentLoansReceived",
    "loans_nc": "NoncurrentPortionOfNoncurrentLoansReceived",
    "st_borr": "ShorttermBorrowings",
    "lt_cur": "CurrentPortionOfLongtermBorrowings",
    "lt_borr": "LongtermBorrowings",
    "oth_c": "OtherCurrentBorrowingsAndCurrentPortionOfOtherNoncurrentBorrowings",
    "oth": "OtherBorrowings",
    "bank_sec_c": "CurrentSecuredBankLoansReceivedAndCurrentPortionOfNoncurrentSecuredBankLoansReceived",
    "bank_uns_c": "CurrentUnsecuredBankLoansReceivedAndCurrentPortionOfNoncurrentUnsecuredBankLoansReceived",
    "bank_sec_nc": "NoncurrentPortionOfNoncurrentSecuredBankLoansReceived",
    "bank_sec": "SecuredBankLoansReceived",
    "bank_uns": "UnsecuredBankLoansReceived",
    "lease": "LeaseLiabilities",
    "lease_c": "CurrentLeaseLiabilities",
    "lease_nc": "NoncurrentLeaseLiabilities",
    "cash": "CashAndCashEquivalents",
}

# US-GAAP tags (SEC 10-K/10-Q filers). Filers use very different tag families, so gaap_series()
# picks ONE family per company (the one present at its latest year-end) and applies it to every date.
GAAP_PARTS = {
    "ltd": "LongTermDebt",                       # incl. current portion
    "ltd_c": "LongTermDebtCurrent",
    "ltd_nc": "LongTermDebtNoncurrent",
    "debt_c": "DebtCurrent",                     # current LTD + short-term borrowings
    "senior": "SeniorNotes",                     # Teva: total senior notes incl. current
    "notes_loans": "LongTermNotesAndLoans",
    "conv_nc": "ConvertibleLongTermNotesPayable",
    "conv_nc2": "ConvertibleNotesPayableNoncurrent",
    "conv_c": "ConvertibleNotesPayableCurrent",
    "st_borr": "ShortTermBorrowings",
    "st_bank": "ShortTermBankLoansAndNotesPayable",
    "st_other": "OtherShortTermBorrowings",
    "op_lease": "OperatingLeaseLiability",
    "fin_lease": "FinanceLeaseLiability",
    "cash": "CashAndCashEquivalentsAtCarryingValue",
}
# family name -> (parts that must be present, function giving long-term debt incl. current portion)
GAAP_FAMILIES = [
    ("ltd", ["ltd"], lambda g: g("ltd")),
    ("ltd_split", ["ltd_nc"], lambda g: g("ltd_nc") + (g("ltd_c") if g("ltd_c") is not None else (g("debt_c") or 0))),
    ("senior", ["senior"], lambda g: g("senior")),
    ("notes_loans", ["notes_loans"], lambda g: g("notes_loans") + (g("ltd_c") or 0)),
    ("convertible", ["conv_nc"], lambda g: g("conv_nc") + (g("conv_c") or 0)),
    ("convertible2", ["conv_nc2"], lambda g: g("conv_nc2") + (g("conv_c") or 0)),
]


def _distinct_sum(vals):
    vals = [v for v in vals if v is not None]
    seen = []
    for v in vals:
        if not any(abs(v - s) <= 0.001 * max(abs(v), 1) for s in seen):
            seen.append(v)
    return sum(seen) if seen else None


def _add(*xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) if xs else None


def compose_ifrs(p):
    """p: {short name: value} for one filing and date -> {metric: value}."""
    g = p.get
    bonds = g("bnd") if g("bnd") is not None else _add(g("bnd_c"), g("bnd_nc"), g("notes_c"), g("notes_nc"))
    if g("borr") is not None:                    # a filer-supplied total of all borrowings
        debt = g("borr")
        loans = debt - bonds if bonds is not None and debt >= bonds else None
    else:
        if g("loans") is not None:
            loans = g("loans")
        else:
            cur = _distinct_sum([g("borr_c"), g("loans_c"), g("st_borr"), g("lt_cur"), g("oth_c")])
            if cur is None:
                cur = _add(g("bank_sec_c"), g("bank_uns_c"))
            nc = _distinct_sum([g("lt_borr"), g("loans_nc"), g("oth")])
            if nc is None:
                nc = _add(g("bank_sec_nc"), g("bank_sec"), g("bank_uns"))
            loans = _add(cur, nc)
        debt = _add(bonds, loans)
    lease = g("lease") if g("lease") is not None else _add(g("lease_c"), g("lease_nc"))
    out = {"bonds": bonds, "loans": loans, "financial_debt": debt, "lease_liabilities": lease, "cash": g("cash")}
    if debt is not None and g("cash") is not None:
        out["net_debt"] = debt - g("cash")
    return {k: v for k, v in out.items() if v is not None}


def _short_term(g, family):
    st = next((g(k) for k in ("st_borr", "st_bank", "st_other") if g(k) is not None), None)
    if st is None and family in ("ltd", "senior", "notes_loans") and g("debt_c") is not None and g("ltd_c") is not None:
        st = g("debt_c") - g("ltd_c")
    return st or 0


def gaap_series(by_end, fy_end):
    """by_end: {end: {part: value}}; fy_end: latest fiscal year-end date with data.
    Returns {end: {metric: value}}."""
    latest = by_end.get(fy_end, {})
    fam = next((f for f in GAAP_FAMILIES if all(latest.get(k) is not None for k in f[1])), None)
    out = {}
    for end, p in by_end.items():
        g = p.get
        m = {}
        if fam and all(g(k) is not None for k in fam[1]):
            m["financial_debt"] = fam[2](g) + _short_term(g, fam[0])
        lease = _add(g("op_lease"), g("fin_lease"))
        if lease is not None:
            m["lease_liabilities"] = lease
        if g("cash") is not None:
            m["cash"] = g("cash")
            if "financial_debt" in m:
                m["net_debt"] = m["financial_debt"] - g("cash")
        if m:
            out[end] = m
    return out
