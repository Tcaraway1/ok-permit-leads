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

from ..common import Project, classify, get, money, parse_date, tidy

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
