"""City of Norman monthly permit reports (residential and non-residential).

Norman posts a "Permitting Statistics <year>" page with monthly PDF reports that list
every permit: number, date issued, address, square feet, zoning, ward, contractor,
tenant and valuation.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
from datetime import date
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import pdfplumber
from bs4 import BeautifulSoup

from ..common import _STRONG, Project, get, money, parse_date, tidy

PAGE = "https://www.normanok.gov/permitting-statistics-{y}"


def report_links(years, log=print):
    links = []
    for y in years:
        try:
            r = get(PAGE.format(y=y), retries=2)
        except Exception as e:  # noqa
            log(f"  norman {y}: {e}")
            continue
        if r.status_code != 200:
            log(f"  norman {y}: HTTP {r.status_code}")
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for row in soup.find_all("tr"):
            month = tidy(row.find(["td", "th"]).get_text(" ")) if row.find(["td", "th"]) else ""
            for a in row.find_all("a", href=True):
                kind = tidy(a.get_text(" "))
                if re.search(r"residential", kind, re.I):
                    url = urljoin(r.url, a["href"])
                    doc = parse_qs(urlparse(url).query).get("document")
                    if doc:  # "archival-document?document=<real pdf url>" wrapper
                        url = unquote(doc[0])
                    links.append({"year": y, "month": month, "kind": "non-residential" if re.search("non|commercial", kind + url, re.I) else "residential",
                                  "url": url, "ym": _ym(month, y)})
    links.sort(key=lambda l: l["ym"])
    return links


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def _ym(label, y):
    m = next((i + 1 for i, n in enumerate(MONTHS) if n in label.lower()), 0)
    yy = re.search(r"(20\d\d)", label)
    return f"{yy.group(1) if yy else y}-{m:02d}"


def _pdf(url):
    content = get(url, timeout=120).content
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
        tables = [t for p in pdf.pages for t in (p.extract_tables() or [])]
    return text, tables


_BUILDER = re.compile(r"\b(homes?|builders?|construction|development|llc|inc|l\.?p\.?|company|co\.|corp)\b", re.I)


def parse_tables(tables, kind, url, month_label):
    out, cat, header = [], "", None
    for t in tables:  # continuation pages have no header row: keep the last one
        for row in t:
            if header is not None and len(row) > len(header):  # a split, empty column shifted this page
                row = [c for c in row if c is not None]
                if len(row) < len(header):
                    row = [""] * (len(header) - len(row)) + row
            cells = [tidy(c) if c is not None else "" for c in row]
            if cells and cells[0] == "Category" and "Permit" in cells[1:3]:
                header = cells
                continue
            if header is None:
                continue
            if len(cells) < len(header):
                cells += [""] * (len(header) - len(cells))
            rec = dict(zip(header, cells))
            if rec.get("Category") and not re.search(r"permit activity|^total", rec["Category"], re.I):
                cat = rec["Category"]
            num = rec.get("Permit", "")
            if not re.match(r"^PR[A-Z]+\d{6,}$", num):
                continue
            contractor, tenant = rec.get("Contractor", ""), rec.get("Tenant", "")
            contractor = re.sub(r"\s*\(CONTRACTOR PORTAL\)", "", contractor, flags=re.I)
            name = tenant if tenant and tenant.upper() != "N/A" else f"{cat.split(',')[-1].strip()} \u2013 {rec.get('Address', '').title()}"
            p = Project(
                source="city:Norman", source_id=num, name=name.title() if name.isupper() else name,
                description=f"{cat}; {rec.get('Subdivision', '')}".strip("; "), work_type=cat, stage="issued",
                date=parse_date(rec.get("Date Issued")), value=money(rec.get("Valuation")),
                address=rec.get("Address", "").title(), city="Norman", county="Cleveland",
                contractor=contractor, owner=tenant if tenant.upper() not in ("", "N/A") else "",
                links=[{"label": f"Norman {month_label} {kind} permit report (PDF)", "url": url}],
                extra={"sq_ft": rec.get("Sq Ft", ""), "zoning": rec.get("Zoning", ""), "subdivision": rec.get("Subdivision", ""),
                       "ward": rec.get("Ward", "")},
            )
            c = cat.lower()
            if c.startswith("multi-family"):
                p.category = "Multifamily & subdivisions"
            elif c.startswith("residential"):
                new = "new" in c and "accessory" not in c
                p.category = "Multifamily & subdivisions" if new and _BUILDER.search(contractor or "") else "Single-family residential"
            else:  # non-residential: commercial unless the name says energy or public works
                p.category = next((c for rx, c in _STRONG if rx.search(f"{p.name} {contractor}")), "Commercial building")
            out.append(p)
    return out


def fetch(since: date, log=print):
    years = sorted({since.year, date.today().year})
    links = [l for l in report_links(years, log) if l["ym"] >= since.strftime("%Y-%m")]
    out = []
    for l in links:
        try:
            _, tables = _pdf(l["url"])
            got = parse_tables(tables, l["kind"], l["url"], l["month"])
            log(f"  norman {l['month']} {l['kind']}: {len(got)}")
            out.extend(got)
        except Exception as e:  # noqa
            log(f"  norman {l['month']} {l['kind']} failed: {e}")
    return out


if __name__ == "__main__":  # discovery dump: python -m pipeline.sources.norman probe_out
    out = sys.argv[1] if len(sys.argv) > 1 else "probe_out"
    os.makedirs(out, exist_ok=True)
    yrs = [date.today().year, date.today().year - 1]
    links = report_links(yrs)
    json.dump(links, open(os.path.join(out, "norman_links.json"), "w"), indent=1)
    print(len(links), "links")
    for kind in ("non-residential", "residential"):
        for l in [x for x in links if x["kind"] == kind][-2:]:
            try:
                text, tables = _pdf(l["url"])
                tag = f"norman_{kind}_{l['year']}_{re.sub('[^A-Za-z]', '', l['month'])}"
                open(os.path.join(out, tag + ".txt"), "w").write(text[:60000])
                json.dump(tables[:6], open(os.path.join(out, tag + "_tables.json"), "w"), indent=1)
                print(tag, len(text), len(tables))
            except Exception as e:  # noqa
                print("fail", l, e)
