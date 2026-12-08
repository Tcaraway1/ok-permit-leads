"""Shared schema, HTTP, name cleanup, classification and lead scoring."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import time
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

import requests

UA = "Mozilla/5.0 (compatible; ok-permit-leads/1.0)"
REF_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "ref")

_session = requests.Session()
_session.headers["User-Agent"] = UA


def get(url, retries=3, **kw):
    kw.setdefault("timeout", 60)
    last = None
    for i in range(retries):
        try:
            r = _session.get(url, **kw)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"{r.status_code}")
            return r
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise last


# --------------------------------------------------------------------------
# Record schema: one row per project/permit, whatever the source.
# --------------------------------------------------------------------------
@dataclass
class Project:
    source: str                 # deq_okr10 | deq_okr10_pending | odot_award | city:<name> | ...
    source_id: str              # permit / contract number in the source system
    name: str                   # project / facility name
    description: str = ""
    category: str = ""          # see CATEGORIES
    work_type: str = ""         # source's own type text (SIC desc, permit type...)
    stage: str = ""             # pending | active | awarded | issued | closed
    date: str = ""              # main date (YYYY-MM-DD): issued / effective / awarded
    end_date: str = ""          # expiration / completion if known
    value: float | None = None  # $ (contract amount / permit valuation)
    acres: float | None = None
    address: str = ""
    city: str = ""
    county: str = ""
    zip: str = ""
    lat: float | None = None
    lon: float | None = None
    geo_quality: str = ""       # exact | address | city | county
    owner: str = ""             # owner / permittee
    contractor: str = ""        # GC / prime / operator
    contractor_city: str = ""
    subs: list = field(default_factory=list)      # [{"name","trade"}]
    bidders: list = field(default_factory=list)   # [{"name","amount"}]
    links: list = field(default_factory=list)     # [{"label","url"}]
    extra: dict = field(default_factory=dict)

    @property
    def uid(self):
        return hashlib.sha1(f"{self.source}|{self.source_id}".encode()).hexdigest()[:12]

    def to_dict(self):
        d = asdict(self)
        d["id"] = self.uid
        return d


CATEGORIES = [
    "Commercial building",
    "Multifamily & subdivisions",
    "Public works & roads",
    "Energy & industrial",
    "Single-family residential",
    "Other",
]
PRIORITY = {  # producer's chosen focus gets the most weight
    "Commercial building": 1.0,
    "Multifamily & subdivisions": 1.0,
    "Public works & roads": 1.0,
    "Energy & industrial": 0.6,
    "Single-family residential": 0.3,
    "Other": 0.4,
}

# SIC codes used on DEQ stormwater NOIs
SIC_CATEGORY = {
    "1521": "Single-family residential",
    "1522": "Multifamily & subdivisions",
    "1531": "Multifamily & subdivisions",   # operative builders / developers
    "1541": "Energy & industrial",
    "1542": "Commercial building",
    "1611": "Public works & roads",
    "1622": "Public works & roads",
    "1623": "Public works & roads",
    "1629": "Energy & industrial",
    "1623A": "Public works & roads",
    "1794": "Other",
    "1795": "Other",
    "6552": "Multifamily & subdivisions",   # land subdividers & developers
}

# Names that settle the category whatever SIC code the filer picked
STRONG = [
    (r"\b(odot|j/?p\s*\d{4,}|highway|interstate|turnpike|bridge|water treatment|wastewater|lift station|sewer|"
     r"water ?line|waterline|runway|taxiway|airport|levee|dam\b|reservoir|bike (and|&) ped)", "Public works & roads"),
    (r"\b(wind (farm|project|energy|facility)|wind\b|solar|substation|transmission line|pipeline|compressor station|"
     r"battery (energy )?storage|bess\b|data center|gas plant|refinery|power plant|generating station)", "Energy & industrial"),
]
# Used only when there is no usable SIC code
WEAK = [
    (r"\b(street|road|avenue|widen|resurfac|paving|drainage|storm ?sewer|detention|culvert|intersection|signal|trail)\b",
     "Public works & roads"),
    (r"\b(plant|manufactur|industrial|warehouse|distribution center|quarry|mine|factory|processing)\b", "Energy & industrial"),
    (r"\b(apartments?|multi-?family|townhomes?|duplex|addition|subdivision|estates|phase \w+|ph\.? ?\d|villas|lofts|"
     r"senior living|residences|housing|reserve|crossing|village|meadows|hills)\b", "Multifamily & subdivisions"),
    (r"\b(school|elementary|university|college|hospital|clinic|medical|church|hotel|inn|suites|retail|store|"
     r"walmart|dollar general|restaurant|bank|office|shopping|center|plaza|car wash|storage|gym|stadium|arena|"
     r"library|fire station|police|jail|courthouse|ymca|tenant finish|remodel|commercial|building|facility|shop|"
     r"dealership|quiktrip|casey'?s|oncue|love'?s|starbucks|chick-fil-a|mcdonald|sonic|whataburger)\b",
     "Commercial building"),
]
_STRONG = [(re.compile(p, re.I), c) for p, c in STRONG]
_WEAK = [(re.compile(p, re.I), c) for p, c in WEAK]
_SUBDIV = re.compile(r"\b(section|sec\.?|phase|ph\.?|addition|add'?n|subdivision|estates|ranch|farms?|village|crossing|"
                     r"reserve|hills|meadows|park|landing|pointe?|creek|trails?|ridge|woods|place|commons|lots?)\b", re.I)


def classify(name="", description="", sic="", work_type="", source=""):
    sic = (sic or "").strip()[:4]
    if source.startswith("odot"):
        return "Public works & roads"
    text = f"{name} {description}"
    for rx, cat in _STRONG:
        if rx.search(text):
            return cat
    if sic in SIC_CATEGORY:
        cat = SIC_CATEGORY[sic]
        # a 1+ acre single-family site named like a development is a subdivision, not one house
        if cat == "Single-family residential" and _SUBDIV.search(name):
            return "Multifamily & subdivisions"
        return cat
    text = f"{text} {work_type}"
    for rx, cat in _WEAK:
        if rx.search(text):
            return cat
    if re.search(r"single.?family|residen|new home|sfr\b", text, re.I):
        return "Single-family residential"
    return "Other"


# --------------------------------------------------------------------------
# Company name normalization for contractor roll-ups
# --------------------------------------------------------------------------
_SUFFIX = re.compile(
    r"\b(l\.?l\.?c|inc|incorporated|co|company|corp|corporation|ltd|l\.?p|llp|pllc|plc|the|dba|of oklahoma|ok)\b\.?",
    re.I)


def norm_company(name: str) -> str:
    if not name:
        return ""
    s = name.upper().replace("&", " AND ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = _SUFFIX.sub(" ", s)
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def tidy(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def parse_date(s) -> str:
    if s in (None, ""):
        return ""
    if isinstance(s, (int, float)):  # epoch ms from ArcGIS
        try:
            return datetime.utcfromtimestamp(s / 1000).date().isoformat()
        except Exception:  # noqa
            return ""
    s = str(s).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    first = s.split()[0] if s.split() else s
    for cand in (s, first):
        for fmt in ("%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%d-%b-%y", "%d-%b-%Y", "%b %d, %Y", "%B %d, %Y", "%Y%m%d"):
            try:
                return datetime.strptime(cand, fmt).date().isoformat()
            except Exception:  # noqa
                continue
    return ""


def money(s):
    if s in (None, ""):
        return None
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(s)) or "nan") if re.search(r"\d", str(s)) else None
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Reference geography: Census gazetteer centroids for OK counties & places
# --------------------------------------------------------------------------
GAZ_COUNTY = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_counties_national.zip"
GAZ_PLACE = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_place_40.zip"


def _gaz(url, cache):
    path = os.path.join(REF_DIR, cache)
    if os.path.exists(path):
        return json.load(open(path))
    os.makedirs(REF_DIR, exist_ok=True)
    z = zipfile.ZipFile(io.BytesIO(get(url).content))
    txt = z.read(z.namelist()[0]).decode("latin-1")
    rows = list(csv.DictReader(io.StringIO(txt), delimiter="\t"))
    out = {}
    for r in rows:
        r = {k.strip(): (v or "").strip() for k, v in r.items()}
        if r.get("USPS") != "OK":
            continue
        nm = r["NAME"]
        key = re.sub(r"\s+(county|city|town|cdp)$", "", nm, flags=re.I).upper()
        out[key] = [float(r["INTPTLAT"]), float(r["INTPTLONG"])]
    json.dump(out, open(path, "w"))
    return out


_COUNTIES = _PLACES = None


def county_centroid(county):
    global _COUNTIES
    if _COUNTIES is None:
        _COUNTIES = _gaz(GAZ_COUNTY, "ok_counties.json")
    return _COUNTIES.get(re.sub(r"\s+county$", "", tidy(county), flags=re.I).upper())


def place_centroid(city):
    global _PLACES
    if _PLACES is None:
        _PLACES = _gaz(GAZ_PLACE, "ok_places.json")
    return _PLACES.get(tidy(city).upper())


def ok_counties():
    county_centroid("Tulsa")
    return sorted(k.title() for k in _COUNTIES)


def fill_geo(p: Project):
    """Fall back from exact coords -> city centroid -> county centroid."""
    if p.lat and p.lon and 33.5 < p.lat < 37.1 and -103.1 < p.lon < -94.3:
        p.geo_quality = p.geo_quality or "exact"
        return p
    p.lat = p.lon = None
    c = place_centroid(p.city) if p.city else None
    if c:
        p.lat, p.lon, p.geo_quality = c[0], c[1], "city"
        return p
    first_county = (p.county or "").split(",")[0]
    c = county_centroid(first_county) if first_county else None
    if c:
        p.lat, p.lon, p.geo_quality = c[0], c[1], "county"
    return p


# --------------------------------------------------------------------------
# Lead score: 0-100, transparent parts so the producer can see why
# --------------------------------------------------------------------------
def score(p: dict, today: date | None = None) -> dict:
    today = today or date.today()
    parts = {}
    parts["focus"] = round(30 * PRIORITY.get(p.get("category"), 0.4))
    v = p.get("value")
    if v:
        parts["size"] = round(min(30, max(0, (math.log10(max(v, 1)) - 4.5) * 12)))  # $30k->0, $10M->30
    elif p.get("acres"):
        parts["size"] = round(min(25, 5 + p["acres"] * 0.5))
    else:
        parts["size"] = 8
    d = p.get("date")
    if d:
        age = (today - date.fromisoformat(d)).days
        parts["fresh"] = round(max(0, 25 - age / 14))  # loses ~1 pt every two weeks
    else:
        parts["fresh"] = 5
    parts["stage"] = {"advertised": 15, "pending": 15, "bid": 14, "awarded": 12, "issued": 10, "active": 6}.get(p.get("stage"), 2)
    total = min(100, sum(parts.values()))
    return {"score": total, "score_parts": parts}
