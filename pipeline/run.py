"""Pull every source, merge with history, score leads, roll up contractors.

  python -m pipeline.run                 # default: 18-month look-back for new pulls
  python -m pipeline.run --since 2025-01-01

Outputs (data/):
  projects.json     one record per project/permit (the map reads this)
  contractors.json  one record per company across all sources
  meta.json         run time, per-source counts and errors
  new_leads.csv     projects first seen in the last 7 days, best first
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import traceback
from collections import defaultdict
from datetime import date, timedelta

import yaml

from .common import Project, fill_geo, norm_company, score
from .geocode import geocode
from .sources import city_feeds, deq_okr10, norman, odot_awards, okc_accela

ROOT = os.path.join(os.path.dirname(__file__), "..")
DATA = os.path.join(ROOT, "data")


def load_json(path, default):
    try:
        return json.load(open(path))
    except Exception:  # noqa
        return default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=(date.today() - timedelta(days=548)).isoformat())
    ap.add_argument("--only", default="", help="comma list: deq,odot,city")
    args = ap.parse_args()
    since = date.fromisoformat(args.since)
    only = set(filter(None, args.only.split(",")))
    cfg = load_json(os.path.join(ROOT, "config", "sources.json"), None) or \
        yaml.safe_load(open(os.path.join(ROOT, "config", "sources.yml"))) or {}

    today = date.today().isoformat()
    meta = {"run_at": today, "since": since.isoformat(), "sources": {}}
    fresh: list[Project] = []

    def run(key, label, fn):
        if only and key not in only:
            return
        logs = []
        try:
            got = fn(lambda m: (print(m), logs.append(m)))
            fresh.extend(got)
            meta["sources"][label] = {"count": len(got), "ok": True, "log": logs[-15:]}
        except Exception as e:  # noqa
            traceback.print_exc()
            meta["sources"][label] = {"count": 0, "ok": False, "error": str(e)[:400], "log": logs[-15:]}

    run("deq", "DEQ construction stormwater (OKR10)", lambda log: deq_okr10.fetch(log=log))
    run("odot", "ODOT contract awards", lambda log: odot_awards.fetch(since, log=log))
    # city searches are incremental once a city is in the history (first run looks back further)
    hist_sources = {d.get("source") for d in load_json(os.path.join(DATA, "projects.json"), [])}
    os.environ.setdefault("OKC_DAYS", "12" if "city:Oklahoma City" in hist_sources else "90")
    run("okc", "Oklahoma City permits (Accela search)", lambda log: okc_accela.fetch(since, log=log))
    nsince = since if "city:Norman" not in hist_sources else date.today() - timedelta(days=70)
    run("norman", "Norman monthly permit reports", lambda log: norman.fetch(nsince, log=log))
    run("city", "Other city permit feeds", lambda log: city_feeds.fetch(cfg.get("city_feeds"), since.isoformat(), log=log))

    # ---- merge with history (keeps first_seen; keeps records that dropped off a live list) ----
    hist = {p["id"]: p for p in load_json(os.path.join(DATA, "projects.json"), [])}
    pulled_sources = {p.source for p in fresh}
    known_sources = {d["source"] for d in hist.values()}
    # street-level pins for anything with an address but no coordinates
    views = [p.to_dict() for p in fresh]
    try:
        geocode(views, log=print)
    except Exception as e:  # noqa
        print(f"  geocoding skipped: {e}")
    for p, v in zip(fresh, views):
        if v.get("geo_quality") == "address":
            p.lat, p.lon, p.geo_quality = v["lat"], v["lon"], "address"
    for p in fresh:
        fill_geo(p)
        d = p.to_dict()
        old = hist.get(d["id"])
        if old:
            d["first_seen"] = old.get("first_seen", today)
        elif p.source not in known_sources:  # a source's first load: date records by their own date
            d["first_seen"] = min(d["date"], today) if d.get("date") else today
        else:
            d["first_seen"] = today
        d["last_seen"] = today
        hist[d["id"]] = d
    for d in hist.values():  # anything a refreshed source no longer lists is closed/terminated
        if d["source"].startswith("deq") and d["source"] in pulled_sources and d["last_seen"] != today and d["stage"] in ("active", "pending"):
            d["stage"] = "closed"
    projects = sorted(hist.values(), key=lambda d: (d.get("date") or "", d["id"]), reverse=True)
    for d in projects:
        d.update(score(d))

    # ---- contractor roll-up ----
    roll = defaultdict(lambda: {"names": set(), "projects": [], "value": 0.0, "roles": set(), "sources": set(),
                                "counties": set(), "categories": defaultdict(int), "cities": set(),
                                "first": "9999", "last": "0000", "wins": 0, "bids": 0})

    def add(name, role, d, amount=None):
        key = norm_company(name)
        if not key or len(key) < 3:
            return
        r = roll[key]
        r["names"].add(name.strip())
        r["roles"].add(role)
        r["sources"].add(d["source"].split(":")[0])
        r["projects"].append(d["id"])
        for c in (d.get("county") or "").split(","):
            if c.strip():
                r["counties"].add(c.strip())
        if d.get("contractor_city") and role == "Prime/GC":
            r["cities"].add(d["contractor_city"])
        r["categories"][d["category"]] += 1
        if d.get("date"):
            r["first"], r["last"] = min(r["first"], d["date"]), max(r["last"], d["date"])
        if role == "Prime/GC":
            r["value"] += d.get("value") or 0
            r["wins"] += 1
        if role == "Bidder":
            r["bids"] += 1

    for d in projects:
        owner_is_gc = norm_company(d.get("owner")) == norm_company(d.get("contractor"))
        if d.get("contractor"):
            role = "Site operator" if d["source"].startswith("deq") else "Prime/GC"
            add(d["contractor"], role, d)
        if d.get("owner") and not owner_is_gc and not d["source"].startswith("odot"):
            add(d["owner"], "Owner/Developer", d)
        for s in d.get("subs") or []:
            add(s["name"], "Subcontractor", d)
        for b in d.get("bidders") or []:
            if norm_company(b["name"]) != norm_company(d.get("contractor")):
                add(b["name"], "Bidder", d, b.get("amount"))
    contractors = []
    for key, r in roll.items():
        best = max(r["names"], key=len)
        contractors.append({
            "key": key, "name": best, "aka": sorted(r["names"] - {best})[:5],
            "roles": sorted(r["roles"]), "sources": sorted(r["sources"]), "project_ids": r["projects"][:400],
            "n": len(r["projects"]), "wins": r["wins"], "bids": r["bids"], "value": round(r["value"], 2),
            "counties": sorted(r["counties"]), "cities": sorted(r["cities"]),
            "top_category": max(r["categories"], key=r["categories"].get),
            "first": r["first"] if r["first"] != "9999" else "", "last": r["last"] if r["last"] != "0000" else "",
        })
    contractors.sort(key=lambda c: (c["value"], c["n"]), reverse=True)

    os.makedirs(DATA, exist_ok=True)
    meta["totals"] = {"projects": len(projects), "contractors": len(contractors),
                      "new_7d": sum(1 for d in projects if d["first_seen"] >= (date.today() - timedelta(days=7)).isoformat())}
    with open(os.path.join(DATA, "projects.json"), "w") as f:
        f.write("[\n" + ",\n".join(json.dumps(d, separators=(",", ":"), default=str) for d in projects) + "\n]\n")
    with open(os.path.join(DATA, "contractors.json"), "w") as f:
        f.write("[\n" + ",\n".join(json.dumps(c, separators=(",", ":")) for c in contractors) + "\n]\n")
    json.dump(meta, open(os.path.join(DATA, "meta.json"), "w"), indent=1)

    week = (date.today() - timedelta(days=7)).isoformat()
    new = sorted((d for d in projects if d["first_seen"] >= week), key=lambda d: -d["score"])
    cols = ["score", "category", "name", "contractor", "owner", "value", "acres", "date", "stage", "city", "county",
            "address", "source", "source_id"]
    with open(os.path.join(DATA, "new_leads.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(new)
    print(json.dumps(meta["totals"]), {k: v["count"] for k, v in meta["sources"].items()})


if __name__ == "__main__":
    main()
