"""Probe candidate Oklahoma data sources from a machine with open internet.

Reads config/probe_urls.txt (one URL per line, optional "name | url"),
fetches each, and writes probe_out/<name>.txt plus probe_out/index.json
so the results can be inspected and turned into connectors.
"""
import json
import os
import re
import sys
import time

import requests

UA = "Mozilla/5.0 (compatible; ok-permit-leads/1.0; +https://github.com/)"
OUT = "probe_out"
MAX = 300_000


def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:80]


def main(path="config/probe_urls.txt"):
    os.makedirs(OUT, exist_ok=True)
    index = []
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " | " in line:
            name, url = [x.strip() for x in line.split(" | ", 1)]
        else:
            name, url = slug(line), line
        rec = {"name": name, "url": url}
        t0 = time.time()
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=45, allow_redirects=True)
            rec.update(status=r.status_code, final_url=r.url, ctype=r.headers.get("content-type", ""),
                       bytes=len(r.content), secs=round(time.time() - t0, 1))
            body = r.content
            if "pdf" in rec["ctype"] or url.lower().endswith(".pdf"):
                try:
                    import io
                    import pdfplumber
                    with pdfplumber.open(io.BytesIO(body)) as pdf:
                        rec["pages"] = len(pdf.pages)
                        text = "\n\n=====PAGE=====\n\n".join((p.extract_text() or "") for p in pdf.pages[:6])
                    body = text.encode("utf-8")
                except Exception as e:  # noqa
                    body = f"PDF parse failed: {e}".encode()
            with open(os.path.join(OUT, slug(name) + ".txt"), "wb") as f:
                f.write(body[:MAX])
        except Exception as e:  # noqa
            rec.update(error=str(e)[:300], secs=round(time.time() - t0, 1))
        print(json.dumps(rec))
        index.append(rec)
    json.dump(index, open(os.path.join(OUT, "index.json"), "w"), indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:])
