"""Configurable city/county permit feeds (ArcGIS layers, Socrata/CSV/JSON exports).

Each feed is declared in config/sources.yml with a field map, so adding a new
jurisdiction that publishes permits is a config change, not new code:

  - name: Norman
    type: arcgis            # arcgis | csv | json
    url: https://.../MapServer/3
    where: "ISSUED_DATE >= DATE '{since}'"   # optional; {since} = YYYY-MM-DD
    fields:
      source_id: PERMIT_NO
      name: PROJECT_NAME
      description: DESCRIPTION
      work_type: PERMIT_TYPE
      date: ISSUED_DATE
      value: VALUATION
      address: ADDRESS
      owner: OWNER_NAME
      contractor: CONTRACTOR_NAME
    subs:                   # optional trade-contractor columns -> trade label
      ELEC_CONTRACTOR: Electrical
    include: "(?i)commercial|multi|apartment"  # optional regex over work_type+description
"""
from __future__ import annotations

import csv
import io
import re

from ..arcgis import layer_urls, query_all
from ..common import Project, classify, get, money, parse_date, tidy


def _val(a, spec):
    if not spec:
        return ""
    if isinstance(spec, list):
        return " ".join(tidy(a.get(s, "")) for s in spec if a.get(s) not in (None, "")).strip()
    return a.get(spec, "")


def _rows(feed, since):
    t = feed.get("type", "arcgis")
    if t == "arcgis":
        where = feed.get("where", "1=1").format(since=since)
        for url in layer_urls(feed["url"]):
            yield from query_all(url, where=where)
    elif t == "csv":
        text = get(feed["url"]).content.decode("utf-8-sig", errors="replace")
        yield from csv.DictReader(io.StringIO(text))
    elif t == "json":
        js = get(feed["url"]).json()
        for key in (feed.get("records_key") or "").split("."):
            if key:
                js = js[key]
        yield from js


def fetch_feed(feed: dict, since: str, log=print):
    f = feed["fields"]
    inc = re.compile(feed["include"]) if feed.get("include") else None
    out = []
    for a in _rows(feed, since):
        d = parse_date(_val(a, f.get("date")))
        if d and d < since:
            continue
        p = Project(
            source=f"city:{feed['name']}",
            source_id=tidy(_val(a, f.get("source_id"))) or tidy(a.get("OBJECTID", "")),
            name=tidy(_val(a, f.get("name"))) or tidy(_val(a, f.get("address"))),
            description=tidy(_val(a, f.get("description"))),
            work_type=tidy(_val(a, f.get("work_type"))),
            stage=feed.get("stage", "issued"),
            date=d,
            value=money(_val(a, f.get("value"))),
            address=tidy(_val(a, f.get("address"))),
            city=tidy(_val(a, f.get("city"))) or feed.get("city", feed["name"]),
            county=tidy(_val(a, f.get("county"))) or feed.get("county", ""),
            zip=tidy(_val(a, f.get("zip")))[:5],
            lat=money(a.get("_lat") or _val(a, f.get("lat"))),
            lon=money(a.get("_lon") or _val(a, f.get("lon"))),
            owner=tidy(_val(a, f.get("owner"))),
            contractor=tidy(_val(a, f.get("contractor"))),
            links=[{"label": f"{feed['name']} permit data", "url": feed.get("portal", feed["url"])}],
        )
        for col, trade in (feed.get("subs") or {}).items():
            nm = tidy(a.get(col, ""))
            if nm:
                p.subs.append({"name": nm, "trade": trade})
        if inc and not inc.search(f"{p.work_type} {p.description} {p.name}"):
            continue
        p.category = classify(p.name, p.description, "", p.work_type, p.source)
        out.append(p)
    log(f"  {feed['name']}: {len(out)}")
    return out


def fetch(feeds: list, since: str, log=print):
    out = []
    for feed in feeds or []:
        if feed.get("disabled"):
            continue
        try:
            out.extend(fetch_feed(feed, since, log))
        except Exception as e:  # noqa
            log(f"  {feed.get('name')} failed: {e}")
    return out
