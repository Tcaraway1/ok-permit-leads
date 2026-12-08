"""Build light GeoJSON base layers for the map (counties, cities, major roads).

The map page can't load web map tiles, so it draws Oklahoma from these files.
Source: U.S. Census Bureau cartographic boundary & TIGER files.
"""
import io
import json
import os
import zipfile

import requests
import shapefile  # pyshp
from shapely.geometry import mapping, shape

OUT = "data/basemap"
SRC = {
    "state": ("https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_state_500k.zip", 0.003, ["NAME", "STATEFP"]),
    "counties": ("https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_county_500k.zip", 0.004, ["NAME", "STATEFP"]),
    "places": ("https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_40_place_500k.zip", 0.0015, ["NAME", "LSAD"]),
    "roads": ("https://www2.census.gov/geo/tiger/TIGER2023/PRIMARYROADS/tl_2023_us_primaryroads.zip", 0.003, ["FULLNAME"]),
}
OK_BBOX = (-103.1, 33.6, -94.4, 37.05)


def load(url):
    z = zipfile.ZipFile(io.BytesIO(requests.get(url, timeout=300).content))
    base = [n[:-4] for n in z.namelist() if n.endswith(".shp")][0]
    return shapefile.Reader(shp=io.BytesIO(z.read(base + ".shp")), dbf=io.BytesIO(z.read(base + ".dbf")),
                            shx=io.BytesIO(z.read(base + ".shx")))


def main():
    os.makedirs(OUT, exist_ok=True)
    from shapely.geometry import box
    okbox = box(*OK_BBOX)
    state_shape = None
    for name, (url, tol, keep) in SRC.items():
        r = load(url)
        fields = [f[0] for f in r.fields[1:]]
        feats = []
        for sr in r.iterShapeRecords():
            rec = dict(zip(fields, sr.record))
            if "STATEFP" in rec and rec["STATEFP"] != "40":
                continue
            g = shape(sr.shape.__geo_interface__)
            if name == "state":
                state_shape = g
            if name == "roads":
                clip = state_shape if state_shape is not None else okbox
                if not g.intersects(clip):
                    continue
                g = g.intersection(clip)
            g = g.simplify(tol, preserve_topology=True)
            if g.is_empty:
                continue
            gj = json.loads(json.dumps(mapping(g)), parse_float=lambda x: round(float(x), 4))
            feats.append({"type": "Feature", "properties": {k: rec.get(k) for k in keep if k != "STATEFP"},
                          "geometry": gj})
        with open(os.path.join(OUT, f"{name}.geojson"), "w") as f:
            json.dump({"type": "FeatureCollection", "features": feats}, f, separators=(",", ":"))
        print(name, len(feats), os.path.getsize(os.path.join(OUT, f"{name}.geojson")))


if __name__ == "__main__":
    main()
