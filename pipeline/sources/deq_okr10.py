"""Oklahoma DEQ construction stormwater authorizations (OKR10).

Every construction site in Oklahoma disturbing >= 1 acre (or part of a larger
plan of development) must file a Notice of Intent with DEQ, so this is the
closest thing to a statewide feed of real construction projects. Each record
carries the site name, the operator/permittee (usually the GC or developer),
county, coordinates and SIC code.

Two inputs:
  * active authorizations - live ArcGIS web map, falling back to the CSV
    DEQ posts on its construction-stormwater page
  * pending NOIs - filed but not yet authorized: the earliest possible signal
"""
from __future__ import annotations

import csv
import io
import re
from urllib.parse import urljoin

from ..arcgis import pick, query_all, webmap_layers
from ..common import Project, classify, get, money, parse_date, tidy

PAGE = "https://oklahoma.gov/deq/divisions/water-quality/wastewater-stormwater/stormwater/construction-stormwater.html"
WEBMAP = "01c0cd1b3252412d881c2fe772924dcc"


def _csv_links():
    html = get(PAGE).text
    links = {}
    for href in re.findall(r'href="([^"]+\.csv)"', html, re.I):
        url = urljoin(PAGE, href)
        kind = "pending" if "pending" in href.lower() else "active"
        links.setdefault(kind, url)
    return links


def _row_to_project(a: dict, pending: bool) -> Project | None:
    name = tidy(pick(a, "FacilityName", "Facility_Name", "Facility", "SiteName", "Site_Name", "ProjectName", "Name"))
    permit = tidy(pick(a, "PermitNumber", "Permit_Number", "Permit_No", "PermitNo", "AuthorizationNumber",
                       "Authorization", "Permit", "NPDES_ID", "ID"))
    if not name and not permit:
        return None
    permittee = tidy(pick(a, "PermitteeName", "Permittee_Name", "Permittee", "Operator", "OperatorName",
                          "Owner", "OwnerName", "Company"))
    sic = tidy(pick(a, "SIC", "SICCode", "SIC_Code", "SIC Code"))
    sic_desc = tidy(pick(a, "SICDescription", "SIC_Description", "SIC_Desc", "SIC Description"))
    lat = money(pick(a, "Latitude", "Lat", "_lat", "Y"))
    lon = money(pick(a, "Longitude", "Long", "Lon", "_lon", "X"))
    if lon and lon > 0:
        lon = -lon
    acres = money(pick(a, "DisturbedAcres", "Disturbed_Acres", "Acres", "TotalAcres", "Area"))
    eff = parse_date(pick(a, "EffectiveDate", "Effective_Date", "Effective", "IssueDate", "AuthorizationDate",
                          "ReceivedDate", "Received_Date", "DateReceived", "SubmittedDate"))
    exp = parse_date(pick(a, "ExpirationDate", "Expiration_Date", "Expiration", "ExpireDate"))
    p = Project(
        source="deq_okr10_pending" if pending else "deq_okr10",
        source_id=permit or f"{name}|{permittee}",
        name=name or permit,
        description=tidy(pick(a, "ProjectDescription", "Description", "Purpose")),
        work_type=" ".join(x for x in (sic, sic_desc) if x),
        stage="pending" if pending else "active",
        date=eff,
        end_date=exp,
        acres=acres,
        address=tidy(pick(a, "Address", "FacilityAddress", "Facility_Address", "SiteAddress", "Location", "Street")),
        city=tidy(pick(a, "City", "FacilityCity", "Facility_City", "SiteCity")).title(),
        county=tidy(pick(a, "County", "CountyName", "County_Name")).title().replace(" County", ""),
        zip=tidy(pick(a, "Zip", "ZipCode", "Zip_Code", "PostalCode"))[:5],
        lat=lat, lon=lon, geo_quality="exact" if lat and lon else "",
        owner=permittee,
        contractor=permittee,
        extra={"sic": sic, "sensitive_waters": tidy(pick(a, "SensitiveWaters", "Sensitive_Waters", "Sensitive Waters"))},
    )
    p.category = classify(p.name, p.description, sic, sic_desc, p.source)
    p.links.append({"label": "DEQ construction stormwater", "url": PAGE})
    return p


def fetch(log=print):
    out, seen = [], set()
    # 1) live ArcGIS web map (most current)
    try:
        for lyr in webmap_layers(WEBMAP):
            n = 0
            for a in query_all(lyr["url"]):
                p = _row_to_project(a, pending="pending" in lyr["title"].lower())
                if p and p.uid not in seen:
                    seen.add(p.uid)
                    out.append(p)
                    n += 1
            log(f"  deq webmap layer '{lyr['title']}': {n}")
    except Exception as e:  # noqa
        log(f"  deq webmap failed: {e}")
    # 2) CSVs on DEQ page (always read pending; read active only if map gave nothing)
    try:
        links = _csv_links()
        log(f"  deq csv links: {links}")
        for kind, url in links.items():
            if kind == "active" and any(p.source == "deq_okr10" for p in out):
                continue
            text = get(url).content.decode("utf-8-sig", errors="replace")
            n = 0
            for row in csv.DictReader(io.StringIO(text)):
                p = _row_to_project(row, pending=(kind == "pending"))
                if p and p.uid not in seen:
                    seen.add(p.uid)
                    p.links.append({"label": "DEQ list (CSV)", "url": url})
                    out.append(p)
                    n += 1
            log(f"  deq csv {kind}: {n}")
    except Exception as e:  # noqa
        log(f"  deq csv failed: {e}")
    return out
