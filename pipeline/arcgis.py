"""Small ArcGIS REST helpers: resolve a web map's layers and page through a layer."""
from __future__ import annotations

from .common import get


def webmap_layers(item_id: str):
    data = get(f"https://www.arcgis.com/sharing/rest/content/items/{item_id}/data?f=json").json()
    out = []

    def walk(layers):
        for lyr in layers or []:
            if lyr.get("url"):
                out.append({"title": lyr.get("title", ""), "url": lyr["url"]})
            walk(lyr.get("layers"))

    walk(data.get("operationalLayers"))
    return out


def layer_urls(url: str):
    """A MapServer/FeatureServer root expands to its numbered layers."""
    url = url.rstrip("/")
    if url.split("/")[-1].isdigit():
        return [url]
    meta = get(url + "?f=json").json()
    return [f"{url}/{l['id']}" for l in meta.get("layers", [])]


def query_all(layer_url: str, where="1=1", page=1000, out_sr=4326, max_records=200_000):
    """Yield every feature's attributes with lat/lon added (point or centroid of extent)."""
    meta = get(layer_url + "?f=json").json()
    page = min(page, meta.get("maxRecordCount") or page)
    offset = 0
    oid = meta.get("objectIdField") or "OBJECTID"
    while offset < max_records:
        params = {"where": where, "outFields": "*", "f": "json", "outSR": out_sr, "returnGeometry": "true",
                  "resultOffset": offset, "resultRecordCount": page, "orderByFields": oid}
        js = get(layer_url + "/query", params=params).json()
        feats = js.get("features", [])
        if "error" in js:
            raise RuntimeError(js["error"])
        for f in feats:
            a = dict(f.get("attributes") or {})
            g = f.get("geometry") or {}
            if "x" in g and "y" in g:
                a["_lon"], a["_lat"] = g["x"], g["y"]
            elif g.get("rings"):
                pts = [p for ring in g["rings"] for p in ring]
                a["_lon"] = sum(p[0] for p in pts) / len(pts)
                a["_lat"] = sum(p[1] for p in pts) / len(pts)
            elif g.get("paths"):
                pts = [p for path in g["paths"] for p in path]
                a["_lon"], a["_lat"] = pts[len(pts) // 2]
            yield a
        if not feats or not (js.get("exceededTransferLimit") or len(feats) == page):
            break
        offset += len(feats)


def pick(attrs: dict, *names, default=""):
    """Case/underscore-insensitive field lookup; first non-empty match wins."""
    low = {k.lower().replace("_", "").replace(" ", ""): v for k, v in attrs.items()}
    for n in names:
        v = low.get(n.lower().replace("_", "").replace(" ", ""))
        if v not in (None, "", " "):
            return v
    return default
