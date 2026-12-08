"""Assemble the map page and its data into site/ for publishing as a Claude artifact.

The artifact host serves .json but not .geojson, so base layers are renamed.
"""
import os
import shutil

ROOT = os.path.join(os.path.dirname(__file__), "..")
SITE = os.path.join(ROOT, "site")


def main():
    shutil.rmtree(SITE, ignore_errors=True)
    os.makedirs(os.path.join(SITE, "data", "basemap"))
    shutil.copy(os.path.join(ROOT, "web", "index.html"), SITE)
    shutil.copytree(os.path.join(ROOT, "web", "vendor"), os.path.join(SITE, "vendor"),
                    ignore=shutil.ignore_patterns("*.txt"))
    for f in ("projects.json", "meta.json"):
        shutil.copy(os.path.join(ROOT, "data", f), os.path.join(SITE, "data", f))
    bm = os.path.join(ROOT, "data", "basemap")
    for f in os.listdir(bm):
        if f.endswith(".geojson"):
            shutil.copy(os.path.join(bm, f), os.path.join(SITE, "data", "basemap", f[:-8] + ".json"))
    for dp, _, fs in os.walk(SITE):
        for f in fs:
            print(os.path.relpath(os.path.join(dp, f), SITE))


if __name__ == "__main__":
    main()
