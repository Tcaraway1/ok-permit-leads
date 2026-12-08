"""Street-address geocoding through the U.S. Census Bureau batch geocoder (free, no key).

Only records whose pin is a city/county centre and that have a street address are sent.
Results are cached in data/ref/geocode_cache.json so each address is looked up once.
"""
from __future__ import annotations

import csv
import io
import json
import os

from .common import REF_DIR, _session

URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
CACHE = os.path.join(REF_DIR, "geocode_cache.json")


def _key(d):
    return f"{d['address']}|{d['city']}|{d.get('zip', '')}".upper()


def geocode(records: list[dict], log=print, limit=8000):
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    todo, seen = [], set()
    for d in records:
        if d.get("geo_quality") in ("exact", "address") or not d.get("address") or not d.get("city"):
            continue
        k = _key(d)
        if k not in cache and k not in seen:
            seen.add(k)
            todo.append(d)
    todo = todo[:limit]
    for i in range(0, len(todo), 1000):
        chunk = todo[i:i + 1000]
        buf = io.StringIO()
        w = csv.writer(buf)
        for n, d in enumerate(chunk):
            w.writerow([n, d["address"], d["city"], "OK", d.get("zip", "")])
        try:
            r = _session.post(URL, files={"addressFile": ("a.csv", buf.getvalue(), "text/csv")},
                              data={"benchmark": "Public_AR_Current"}, timeout=600)
            for row in csv.reader(io.StringIO(r.text)):
                if len(row) >= 6 and row[2] == "Match" and row[5]:
                    lon, lat = map(float, row[5].split(","))
                    cache[_key(chunk[int(row[0])])] = [round(lat, 6), round(lon, 6)]
                elif row and row[0].isdigit():
                    cache[_key(chunk[int(row[0])])] = None
        except Exception as e:  # noqa
            log(f"  geocoder batch failed: {e}")
            break
    os.makedirs(REF_DIR, exist_ok=True)
    json.dump(cache, open(CACHE, "w"))
    n = 0
    for d in records:
        hit = cache.get(_key(d)) if d.get("address") and d.get("geo_quality") not in ("exact", "address") else None
        if hit:
            d["lat"], d["lon"], d["geo_quality"] = hit[0], hit[1], "address"
            n += 1
    log(f"  geocoded {len(todo)} new addresses; {n} records pinned to their street address")
