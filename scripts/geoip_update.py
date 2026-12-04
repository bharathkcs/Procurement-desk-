"""`make geoip-update`: download a local GeoIP city database (spec 22.5).

- With MAXMIND_LICENSE_KEY: MaxMind GeoLite2-City (free licence).
- Otherwise: DB-IP "IP to City Lite" (free, CC BY 4.0, attribution required).
Writes data/geoip/GeoLite2-City.mmdb (or GEOIP_DB_PATH). Lookups never leave the server."""
from __future__ import annotations

import datetime as dt
import gzip
import io
import os
import sys
import tarfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
out = ROOT / os.getenv("GEOIP_DB_PATH", "data/geoip/GeoLite2-City.mmdb")
out.parent.mkdir(parents=True, exist_ok=True)
key = os.getenv("MAXMIND_LICENSE_KEY")
try:
    if key:
        r = httpx.get("https://download.maxmind.com/app/geoip_download",
                      params={"edition_id": "GeoLite2-City", "license_key": key, "suffix": "tar.gz"}, timeout=120, follow_redirects=True)
        r.raise_for_status()
        with tarfile.open(fileobj=io.BytesIO(r.content)) as t:
            m = next(x for x in t.getmembers() if x.name.endswith(".mmdb"))
            out.write_bytes(t.extractfile(m).read())
    else:
        month = dt.date.today().strftime("%Y-%m")
        r = httpx.get(f"https://download.db-ip.com/free/dbip-city-lite-{month}.mmdb.gz", timeout=120, follow_redirects=True)
        r.raise_for_status()
        out.write_bytes(gzip.decompress(r.content))
        print("Using DB-IP Lite: show 'IP Geolocation by DB-IP' (https://db-ip.com) where locations are displayed.")
except Exception as e:
    sys.exit(f"GeoIP download failed: {e}")
print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
