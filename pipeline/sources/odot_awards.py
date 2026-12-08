"""ODOT construction lettings: upcoming bids, every bidder, and awards (statewide).

Each letting has a folder https://www.odot.org/contracts/<YYYY>/<YYMMDD>01/ with
  letting-spreadsheet.csv  projects advertised for that letting (weeks before bid day)
  lowbid.pdf               preliminary bid opening report: engineer's estimate, every
                           bidder and amount, non-bidding planholders, design firm
  award.pdf                notice of contract award: prime contractor + amount
One record per contract ID moves through stage "advertised" -> "bid" -> "awarded".
Locations come from ODOT's ProjectConstruction GIS layer (joined on J/P number),
falling back to the county centre.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import date, timedelta

import pdfplumber

from ..arcgis import query_all
from ..common import REF_DIR, Project, get, money, parse_date, tidy

ROOT = "https://www.odot.org/contracts"
GIS = ["https://services6.arcgis.com/RBtoEUQ2lmN0K3GY/arcgis/rest/services/ProjectConstruction/FeatureServer/0",
       "https://services6.arcgis.com/RBtoEUQ2lmN0K3GY/arcgis/rest/services/Active_Projects/FeatureServer/0"]
CACHE = os.path.join(REF_DIR, "odot_lettings.json")


def _pdf_text(content: bytes) -> str:
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return "\n".join((pg.extract_text() or "") for pg in pdf.pages)


def _fetch(url, kind):
    try:
        r = get(url, retries=1, timeout=40)
    except Exception:  # noqa
        return None
    if r.status_code != 200:
        return None
    if kind == "pdf" and b"%PDF" not in r.content[:1024]:
        return None
    if kind == "csv" and (b"<html" in r.content[:500].lower() or not r.content.strip()):
        return None
    return r


# ------------------------------------------------------------------ letting discovery
def discover(since: date, until: date, log=print):
    """Letting folder codes in [since, until]. Uses the year folder listing when ODOT
    allows it, otherwise probes each weekday (cached so daily runs stay cheap)."""
    known = set(json.load(open(CACHE))) if os.path.exists(CACHE) else set()
    found = set()
    for y in range(since.year, until.year + 1):
        r = _fetch(f"{ROOT}/{y}/", "html")
        if r is not None:
            found |= set(re.findall(r"_d\('(\d{8})'", r.text))
    listed_years = {2000 + int(c[:2]) for c in found}
    scan_from = max(since, date.today() - timedelta(days=60)) if known else since
    d = scan_from
    while d <= until:
        code = d.strftime("%y%m%d") + "01"
        if d.year not in listed_years and code not in known and d.weekday() < 5:
            r = _fetch(f"{ROOT}/{d.year}/{code}/letting-spreadsheet.csv", "csv") or \
                _fetch(f"{ROOT}/{d.year}/{code}/award.pdf", "pdf")
            if r is not None:
                found.add(code)
        d += timedelta(days=1)
    codes = sorted(c for c in (found | known) if since.strftime("%y%m%d") <= c[:6] <= until.strftime("%y%m%d"))
    os.makedirs(REF_DIR, exist_ok=True)
    json.dump(sorted(found | known), open(CACHE, "w"))
    log(f"  odot lettings in window: {len(codes)} ({', '.join(codes[-6:])})")
    return codes


# ------------------------------------------------------------------ parsers
def _split_desc(raw):
    lines = [tidy(x) for x in re.split(r"<br>|\n", raw or "") if tidy(x)]
    lines = [l for l in lines if not l.upper().startswith("PROJECT LENGTH")]
    lines = [tidy(re.sub(r"(?i)there will be a (mandatory )?pre-?bid (meeting|conference)[^.]*\.?", "", l)) for l in lines]
    lines = [l for l in lines if l]
    work = lines[0] if lines else ""
    where = " ".join(lines[1:])
    near = re.search(r"\b(?:NEAR|IN|CITY OF)\s+(?:THE CITY OF\s+|THE TOWN OF\s+)?(?!DISTRICT)([A-Z][A-Z .']+?)(?:\.|,|$| AND )",
                     where.upper())
    segs = [x.strip() for x in where.split(":")] if ":" in where else []
    if segs and segs[0].upper().startswith("OTA ACCESS") and len(segs) > 2:
        segs = segs[1:]  # turnpike jobs: "OTA ACCESS: JOHN KILPATRICK TURNPIKE (I-344): ..."
    route = segs[0].title() if segs else ""
    name = f"{work.capitalize()} – {route}" if route else work.capitalize()
    return name[:110], work.title(), " ".join(lines), (near.group(1).strip().title() if near else "")


def parse_spreadsheet(text):
    """No header. Columns: flag, call order, calendar days, AD, contract id, ?, J/P, project no, counties, description."""
    out = []
    for row in csv.reader(io.StringIO(text.lstrip("﻿"))):
        if len(row) < 10 or not re.fullmatch(r"\d{5,7}", row[4].strip()):
            continue
        out.append({"contract_id": row[4].strip(), "call_order": row[1].strip(), "days": row[2].strip(),
                    "jp": row[6].strip(), "project_no": row[7].strip(),
                    "counties": [c.strip().title() for c in re.split(r"/|,", row[8]) if c.strip()],
                    "desc": row[9]})
    return out


_BID_SPLIT = re.compile(r"(?=Call Order:\s*\d+\s+Calendar Days)")


def parse_lowbid(text):
    out = {}
    for b in _BID_SPLIT.split(text):
        cid = re.search(r"Contract ID:\s*(\d+)", b)
        if not cid:
            continue
        g = lambda rx: (re.search(rx, b) or [None, ""])[1]  # noqa: E731
        bidders = []
        low = re.search(r"Low Bid Amount:\s*\$([\d,]+\.\d\d)\s+[\d.]+\s+([^\n]+)", b)
        if low:
            bidders.append({"name": tidy(low.group(2)), "amount": money(low.group(1))})
        other = re.search(r"Other Bid Amounts:(.*?)(?:Non-Bidding Planholders|=====PAGE|$)", b, re.S)
        if other:
            for m in re.finditer(r"\$([\d,]+\.\d\d)\s+[\d.]+\s+([^\n]+)", other.group(1)):
                bidders.append({"name": tidy(m.group(2)), "amount": money(m.group(1))})
        plan = re.search(r"Non-Bidding Planholders\s*\n(.*?)(?:=====PAGE|Oklahoma Department of Transportation|$)", b, re.S)
        planholders = [tidy(x) for x in (plan.group(1).split("\n") if plan else []) if tidy(x) and "No Bidder" not in x]
        cty = g(r"Counties:\s*([^\n]+)")
        out[cid.group(1)] = {
            "estimate": money(g(r"Engineer's Estimate:\s*\$([\d,]+\.\d\d)")),
            "bidders": bidders, "planholders": planholders[:40],
            "designer": tidy(g(r"Designed by:\s*([^\n]+)")),
            "jp": g(r"J/P No\.?:\s*([\w()\-]+)"),
            "project_no": g(r"Project No\.?:\s*(\S+)"),
            "counties": [c.strip().title() for c in cty.split(",") if c.strip()],
            "desc_raw": (re.search(r"Contract Description:\s*(.+?)\n\s*PROJECT LENGTH", b, re.S) or [None, ""])[1],
            "bid_date": parse_date(g(r"Bid Opening Report - ([A-Za-z]+ \d{1,2}, \d{4})")),
        }
    return out


_AWD_SPLIT = re.compile(r"(?=Awarded:\s*Call Order:)")
_HDR = re.compile(r"Letting Date\s*-\s*(\d\d/\d\d/\d\d)\s*Award Date\s*-\s*(\d\d/\d\d/\d\d)")


def parse_award(text):
    out = {}
    hdrs = [(m.start(), m.group(2)) for m in _HDR.finditer(text)]
    pos = 0
    for b in _AWD_SPLIT.split(text):
        here, pos = pos, pos + len(b)
        cid = re.search(r"Contract ID:\s*(\d+)", b)
        amt = re.search(r"Contract Amt:\s*\$([\d,]+\.\d\d)\s*Contractor:\s*([^\n]+)\n\s*([^\n]*)", b)
        if not (cid and amt):
            continue
        awd = ""
        for hp, a in hdrs:
            if hp <= here:
                awd = a
        ccity = tidy(amt.group(3))
        cty = (re.search(r"Counties:\s*(.+?)\n\s*Contract Description", b, re.S) or [None, ""])[1]
        out[cid.group(1)] = {
            "amount": money(amt.group(1)), "contractor": tidy(amt.group(2)),
            "contractor_city": ccity.title().replace(", Ok", ", OK") if re.search(r",\s*[A-Za-z]{2}$", ccity) else "",
            "award_date": parse_date(awd),
            "jp": (re.search(r"J/P No\.?:\s*([\w()\-]+)", b) or [None, ""])[1],
            "counties": [c.strip().title() for c in tidy(cty).split(",") if c.strip()],
            "desc_raw": (re.search(r"Contract Description:\s*(.+?)\n\s*(?:PROJECT LENGTH|Contract Amt)", b, re.S) or [None, ""])[1]}
    totals = [money(t) for t in re.findall(r"Total of Awarded Contracts:\s*\$([\d,]+\.\d\d)", text)]
    return out, (sum(totals) if totals else None)


# ------------------------------------------------------------------ locations
def jp_locations(log=print):
    locs = {}
    for url in GIS:
        try:
            for a in query_all(url, out_sr=4326):
                jp = a.get("JPN") or a.get("C_JOB_PIECE")
                if jp and a.get("_lat"):
                    locs[str(int(jp))] = (round(a["_lat"], 5), round(a["_lon"], 5))
        except Exception as e:  # noqa
            log(f"  odot gis {url.split('/')[-3]} failed: {e}")
    log(f"  odot gis locations: {len(locs)}")
    return locs


def _jp_key(jp):
    m = re.match(r"(\d+)\((\d+)\)", jp or "")
    return f"{int(m.group(1))}{m.group(2)}" if m else ""


# ------------------------------------------------------------------ main
def fetch(since: date, until: date | None = None, log=print):
    until = until or (date.today() + timedelta(days=75))  # include advertised, not-yet-bid lettings
    codes = discover(since, until, log)
    locs = jp_locations(log)
    merged: dict[str, dict] = {}  # contract id -> pieces, since an award PDF can cover an earlier letting
    for code in codes:
        y = 2000 + int(code[:2])
        let = date(y, int(code[2:4]), int(code[4:6])).isoformat()
        folder = f"{ROOT}/{y}/{code}"
        rs = _fetch(f"{folder}/letting-spreadsheet.csv", "csv")
        sheet = {r["contract_id"]: r for r in parse_spreadsheet(rs.content.decode("utf-8-sig", "replace"))} if rs else {}
        rb = _fetch(f"{folder}/lowbid.pdf", "pdf")
        bids = parse_lowbid(_pdf_text(rb.content)) if rb else {}
        ra = _fetch(f"{folder}/award.pdf", "pdf")
        awards, total = parse_award(_pdf_text(ra.content)) if ra else ({}, None)
        msg = f"  odot {code}: {len(sheet)} advertised, {len(bids)} bid, {len(awards)} awarded"
        if total is not None:
            got = sum(a["amount"] or 0 for a in awards.values())
            msg += f" (PDF total ${total:,.2f}" + (")" if abs(got - total) < 1 else f", parsed ${got:,.2f} MISMATCH)")
        log(msg)
        for cid in set(sheet) | set(bids) | set(awards):
            m = merged.setdefault(cid, {"s": {}, "b": {}, "a": {}, "let": let, "folder": folder})
            if cid in sheet:
                m["s"], m["let"], m["folder"] = sheet[cid], let, folder
            if cid in bids:
                m["b"] = bids[cid]
                m["bfolder"] = folder
            if cid in awards:
                m["a"] = awards[cid]
                m["afolder"] = folder
    projects = []
    for cid, m in sorted(merged.items()):
        s, b, a, let, folder = m["s"], m["b"], m["a"], m["let"], m["folder"]
        if True:
            raw = s.get("desc") or b.get("desc_raw") or a.get("desc_raw") or ""
            name, work, desc, city = _split_desc(raw)
            jp = s.get("jp") or b.get("jp") or a.get("jp")
            counties = s.get("counties") or b.get("counties") or a.get("counties") or []
            low = (b.get("bidders") or [{}])[0]
            if a:
                stage, d, value, gc = "awarded", a.get("award_date") or let, a["amount"], a["contractor"]
            elif b:
                stage, d, value, gc = "bid", b.get("bid_date") or let, low.get("amount"), low.get("name", "")
            else:
                stage, d, value, gc = "advertised", let, None, ""
            ll = locs.get(_jp_key(jp))
            p = Project(
                source="odot_award", source_id=cid, name=name or f"ODOT contract {cid}", description=desc,
                category="Public works & roads", work_type=work, stage=stage, date=d, value=value,
                city=city, county=", ".join(counties),
                lat=ll[0] if ll else None, lon=ll[1] if ll else None, geo_quality="exact" if ll else "",
                owner="Oklahoma Department of Transportation", contractor=gc,
                contractor_city=a.get("contractor_city", ""),
                bidders=b.get("bidders", []),
                links=[{"label": "ODOT letting folder", "url": folder + "/"}],
                extra={"jp": jp, "project_no": s.get("project_no") or b.get("project_no", ""), "letting_date": let,
                       "engineer_estimate": b.get("estimate"), "designer": b.get("designer"),
                       "planholders": "; ".join(b.get("planholders", [])), "calendar_days": s.get("days", "")},
            )
            if a:
                p.links.append({"label": "Award notice (PDF)", "url": m["afolder"] + "/award.pdf"})
            if b:
                p.links.append({"label": "Bid opening report (PDF)", "url": m["bfolder"] + "/lowbid.pdf"})
            projects.append(p)
    return projects
