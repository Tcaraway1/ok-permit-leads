"""ODOT construction contract awards (statewide road, bridge and city-street work).

ODOT posts a "Notice of Contract Award" PDF for each letting at
  https://www.odot.org/contracts/<YYYY>/<YYMMDD>NN/award.pdf
Lettings fall on Thursdays (sometimes more than one per month), so we walk the
Thursdays in the look-back window and try suffixes 01-03. Each award block has
the contract ID, counties, description, amount and the prime contractor.
"""
from __future__ import annotations

import io
import re
from datetime import date, timedelta

import pdfplumber

from ..common import Project, get, money, parse_date, tidy

BASE = "https://www.odot.org/contracts/{y}/{code}/{doc}"


def letting_codes(since: date, until: date):
    d = since + timedelta(days=(3 - since.weekday()) % 7)  # first Thursday
    while d <= until:
        for n in ("01", "02", "03"):
            yield d, d.strftime("%y%m%d") + n
        d += timedelta(days=7)


def _pdf_text(content: bytes) -> str:
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return "\n".join((pg.extract_text() or "") for pg in pdf.pages)


_BLOCK_SPLIT = re.compile(r"(?=Oklahoma Department of Transportation\s*\n\s*Notice of Contract Award)")


def parse_award_pdf(text: str, url: str):
    projects = []
    for block in _BLOCK_SPLIT.split(text):
        amt = re.search(r"Contract Amt:\s*\$([\d,]+\.\d\d)", block)
        if not amt:
            continue
        g = lambda rx, flags=0: (re.search(rx, block, flags) or [None, ""])[1]  # noqa: E731
        contractor_line = g(r"Contractor:\s*([^\n]+)")
        # contractor's city/state sits on the next line, e.g. "SAPULPA, OK"
        cm = re.search(r"Contractor:[^\n]*\n\s*([A-Za-z .'-]+,\s*[A-Z]{2})\b", block)
        contract_id = g(r"Contract ID:\s*(\d{6,9})") or g(r"(\d{6,9})\s*Call Order") or g(r"Call Order:\s*\d+\s*Contract ID:\s*(\d+)")
        desc = g(r"Contract Description:\s*(.+?)(?:\n\s*(?:PROJECT LENGTH|Contract Amt)|$)", re.S)
        counties = g(r"Counties:\s*([^\n]+)")
        jp = g(r"J/P No\.?:\s*([\w()\-]+)")
        proj_no = g(r"Project No\.?:\s*([^\n]+?)(?:\s{2,}|\n|$)")
        let = parse_date(g(r"Letting Date\s*-\s*(\d\d/\d\d/\d\d)"))
        awd = parse_date(g(r"Award Date\s*-\s*(\d\d/\d\d/\d\d)"))
        length = g(r"PROJECT LENGTH\s*=\s*([\d.]+)")
        desc = tidy(desc)
        name = desc.split(":")[0][:90] if desc else f"ODOT contract {contract_id}"
        city_m = re.search(r"\b(?:IN|CITY OF)\s+(?:THE CITY OF\s+)?([A-Z][A-Z .]+?)(?:\.|,|$)", desc)
        p = Project(
            source="odot_award",
            source_id=contract_id or f"{let}|{amt.group(1)}|{contractor_line}",
            name=name.title(),
            description=desc,
            category="Public works & roads",
            work_type="ODOT construction contract",
            stage="awarded",
            date=awd or let,
            value=money(amt.group(1)),
            city=(city_m.group(1).strip().title() if city_m else ""),
            county=", ".join(c.strip().title() for c in counties.split(",") if c.strip()),
            owner="Oklahoma Department of Transportation",
            contractor=tidy(re.sub(r"\s{2,}.*$", "", contractor_line)),
            contractor_city=tidy(cm.group(1)) if cm else "",
            links=[{"label": "ODOT award notice (PDF)", "url": url}],
            extra={"jp": jp, "project_no": tidy(proj_no), "letting_date": let, "length_mi": length},
        )
        projects.append(p)
    return projects


def parse_bid_report(text: str):
    """Bid opening report -> {contract_id: [{"name","amount"}]} (all bidders, incl. losers)."""
    out = {}
    for block in re.split(r"(?=Contract ID:)", text):
        cid = re.search(r"Contract ID:\s*(\d{6,9})", block) or re.search(r"(\d{6,9})\s*Contract ID:", block)
        if not cid:
            continue
        bidders = []
        for m in re.finditer(r"\$([\d,]+\.\d\d)\s+[\d.]+\s+([A-Z0-9&.,'/\- ]{3,})", block):
            bidders.append({"name": tidy(m.group(2)).rstrip(","), "amount": money(m.group(1))})
        if bidders:
            out[cid.group(1)] = bidders
    return out


def fetch(since: date, until: date | None = None, log=print):
    until = until or date.today()
    projects = []
    for d, code in letting_codes(since, until):
        url = BASE.format(y=d.year, code=code, doc="award.pdf")
        try:
            r = get(url, retries=1, timeout=30)
        except Exception:  # noqa
            continue
        if r.status_code != 200 or b"%PDF" not in r.content[:1024]:
            continue
        got = parse_award_pdf(_pdf_text(r.content), url)
        # attach all bidders from the bid opening report when ODOT posts one
        for doc in ("bidresults.pdf", "bidopening.pdf", "prelim.pdf"):
            try:
                rb = get(BASE.format(y=d.year, code=code, doc=doc), retries=1, timeout=30)
                if rb.status_code == 200 and b"%PDF" in rb.content[:1024]:
                    bids = parse_bid_report(_pdf_text(rb.content))
                    for p in got:
                        p.bidders = bids.get(p.source_id, [])
                    break
            except Exception:  # noqa
                pass
        log(f"  odot {code}: {len(got)} awards")
        projects.extend(got)
    return projects
