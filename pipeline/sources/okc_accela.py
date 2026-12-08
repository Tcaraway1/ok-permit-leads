"""Oklahoma City permits from the city's public Accela Citizen Access search.

Runs the same "Search Permits" a person runs on aca-prod.accela.com/OKC (permit type +
date range) and reads the results grid: date, permit number, type, project name,
status, address, and the link to the permit's detail page.

Detail pages (applicant, licensed contractor, job value) sit behind a bot check for
automated clients, so they are NOT fetched here; the map links each permit to its
detail page for the person to open. Nothing here tries to get around that check: if
the search itself is ever challenged, the run logs it and skips OKC.
"""
from __future__ import annotations

import os
import re
import time
from datetime import date, timedelta
from html import unescape
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..common import Project, _session, classify, parse_date, tidy

BASE = "https://aca-prod.accela.com/OKC/"
SEARCH = BASE + "Cap/CapHome.aspx?module=Permits&TabName=Permits"
P = "ctl00$PlaceHolderMain$generalSearchForm$"
GRID = "ctl00$PlaceHolderMain$dgvPermitList$gdvPermitList"

# Permit types worth pulling for a commercial lines producer -> our category hint
TYPES = {
    "Building - Commercial": "Commercial building",
    "Building - Residential": "Single-family residential",   # homebuilders; subdivisions re-classified below
    "Building - Demolish-Remove": "Other",
    "Building Move": "Other",
    "Pool - Commercial": "Commercial building",
    "Elevator - Install": "Commercial building",
    "Fire Suppression": "Commercial building",
    "Sign Permit": "Commercial building",
}


class Challenged(RuntimeError):
    pass


def _form(html):
    soup = BeautifulSoup(html, "html.parser")
    if soup.find(string=re.compile("Just a moment|Enable JavaScript and cookies", re.I)):
        raise Challenged("OKC search answered with a bot check")
    data = {}
    for inp in soup.select("form input"):
        n = inp.get("name")
        if not n or inp.get("type") in ("submit", "button", "image", "checkbox", "radio"):
            continue
        data[n] = inp.get("value", "")
    for sel in soup.select("form select"):
        n = sel.get("name")
        if n:
            opt = sel.find("option", selected=True) or sel.find("option")
            data[n] = opt.get("value", "") if opt else ""
    return soup, data


def _type_values(soup):
    sel = soup.find("select", attrs={"name": P + "ddlGSPermitType"})
    return {tidy(o.text): o.get("value", "") for o in sel.find_all("option")} if sel else {}


def _rows(soup):
    out = []
    table = soup.find("table", id=re.compile("gdvPermitList$"))
    if not table:
        return out
    heads = [tidy(th.get_text(" ")) for th in table.find_all("th")]
    for tr in table.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 4 or tr.find("th"):
            continue
        cells = [tidy(td.get_text(" ")) for td in tds]
        link = tr.find("a", href=re.compile("CapDetail", re.I))
        rec = dict(zip(heads[-len(cells):], cells)) if heads else {}
        rec["_detail"] = urljoin(BASE + "Cap/", unescape(link["href"])) if link else ""
        out.append(rec)
    return out


def _next_target(soup):
    a = soup.find("a", string=re.compile(r"^\s*Next\s*>?\s*$"))
    m = re.search(r"__doPostBack\('([^']+)'", a.get("href", "")) if a else None
    return m.group(1) if m else None


def _post(url, data):
    r = _session.post(url, data=data, timeout=60, headers={"Referer": SEARCH})
    r.raise_for_status()
    return r.text


def search(type_name, start: date, end: date, max_pages=60, log=print, debug_dir=None):
    r = _session.get(SEARCH, timeout=60)
    r.raise_for_status()
    soup, data = _form(r.text)
    values = _type_values(soup)
    if type_name not in values:
        log(f"  okc: type '{type_name}' not offered")
        return []
    data.update({P + "ddlGSPermitType": values[type_name],
                 P + "txtGSStartDate": start.strftime("%m/%d/%Y"),
                 P + "txtGSEndDate": end.strftime("%m/%d/%Y"),
                 "__EVENTTARGET": "ctl00$PlaceHolderMain$btnNewSearch", "__EVENTARGUMENT": ""})
    html = _post(SEARCH, data)
    rows, page = [], 1
    while True:
        soup, data = _form(html)
        if debug_dir and page == 1:
            open(os.path.join(debug_dir, f"okc_{re.sub('[^A-Za-z]', '', type_name)}.html"), "w").write(html)
        got = _rows(soup)
        rows.extend(got)
        nxt = _next_target(soup)
        if not got or not nxt or page >= max_pages:
            break
        data.update({"__EVENTTARGET": nxt, "__EVENTARGUMENT": ""})
        time.sleep(1.0)  # be polite: one page a second
        html = _post(SEARCH, data)
        page += 1
    m = re.search(r"([\d,]+\+?)\s*Record results", soup.get_text(" "))
    log(f"  okc {type_name}: {len(rows)} rows over {page} page(s)" + (f" (site says {m.group(1)})" if m else ""))
    return rows


def _pick(rec, *keys):
    for k in keys:
        for h, v in rec.items():
            if h.lower().startswith(k.lower()) and v:
                return v
    return ""


def fetch(since: date, log=print, debug_dir=None, types=None):
    # keep each search to ~30 days so it stays well under the grid's practical size
    start = max(since, date.today() - timedelta(days=int(os.environ.get("OKC_DAYS", "120"))))
    out, seen = [], set()
    for t in (types or TYPES):
        d0 = start
        while d0 <= date.today():
            d1 = min(d0 + timedelta(days=29), date.today())
            try:
                rows = search(t, d0, d1, log=log, debug_dir=debug_dir)
            except Challenged as e:
                log(f"  okc stopped: {e}")
                return out
            for rec in rows:
                num = _pick(rec, "Number", "Record Number", "Permit Number")
                if not num or num in seen:
                    continue
                seen.add(num)
                name = _pick(rec, "Application Name", "Project Name", "Description")
                addr = _pick(rec, "Address")
                typ = _pick(rec, "Type", "Record Type") or t
                zipc = (re.search(r"\b(7\d{4})\b", addr) or [None, ""])[1]
                street = re.split(r",\s*OKLAHOMA CITY", addr, flags=re.I)[0].title() if addr else ""
                p = Project(
                    source="city:Oklahoma City", source_id=num, name=name or street or num,
                    description=name, work_type=typ, stage="issued" if re.search(r"issued|finaled|complete", _pick(rec, "Status"), re.I) else "applied",
                    date=parse_date(_pick(rec, "Date")), address=street, city="Oklahoma City", county="Oklahoma", zip=zipc,
                    links=[{"label": "OKC permit record (applicant, contractor, job value)", "url": rec["_detail"]}] if rec.get("_detail") else
                          [{"label": "OKC permit search", "url": SEARCH}],
                    extra={"status": _pick(rec, "Status"), "okc_type": typ},
                )
                hint = TYPES.get(t, "Other")
                p.category = classify(p.name, "", "", typ, p.source)
                if p.category == "Other":
                    p.category = hint
                if t == "Building - Residential" and p.category == "Single-family residential":
                    p.category = "Single-family residential"
                out.append(p)
            d0 = d1 + timedelta(days=1)
    return out


if __name__ == "__main__":  # quick test: python -m pipeline.sources.okc_accela probe_out
    import sys
    dd = sys.argv[1] if len(sys.argv) > 1 else None
    if dd:
        os.makedirs(dd, exist_ok=True)
    os.environ.setdefault("OKC_DAYS", "14")
    got = fetch(date.today() - timedelta(days=14), debug_dir=dd, types=["Building - Commercial"])
    print(len(got))
    for p in got[:8]:
        print(p.to_dict())
