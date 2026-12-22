"""Fetch Toronto Open Data sources for raccoonindex.

Downloads the 311 Customer-Initiated yearly ZIPs, the Animal Services CSV, and
the 311 SR code reference. Idempotent: skips files already on disk, except
311 yearly ZIPs, which are re-downloaded when CKAN reports a newer version.

The 311 yearly resource list is discovered via the CKAN API, because the City
publishes each new year as a *new* resource (new ID) around January 8. A
hardcoded list silently freezes the index at the end of the last listed year.
"""
import datetime
import json
import os
import re
from pathlib import Path
import requests

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"
# Written on each successful CKAN lookup; build.py surfaces it as "data as of".
SR_META = RAW / "sr_source_meta.json"

# 311 Service Requests — Customer Initiated (yearly ZIPs, FSA + ward geography)
SR_DS = "2e54bc0e-4399-4076-b717-351df5918ae7"  # parent dataset UUID
SR_PACKAGE = "311-service-requests-customer-initiated"
CKAN_API = "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/package_show"
CKAN_BASE = f"https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/{SR_DS}/resource"
# Earliest year we pull. 2015–2018 use the old 44-ward model and only feed EDA.
SR_MIN_YEAR = 2015
# Fallback only — used if the CKAN API is unreachable. Not the source of truth.
SR_YEARS_FALLBACK = {
    2026: "99b7f283-7345-4f5a-a126-d078ed4f3419",
    2025: "f3db05ab-2588-4159-89f7-56c74d1d8201",
    2024: "f46b640d-d465-4f8b-9db5-5000a08295cd",
    2023: "079766f3-815d-4257-8731-5ff6b0c84c13",
    2022: "f00a3313-f074-463e-89a7-26563084fbef",
    2021: "95145825-04b4-40d8-b883-9d114b5853c4",
    2020: "04169bcc-860f-465d-b562-caab023b6f3c",
    2019: "120c0545-0a03-4ab0-ab08-f149d4ca61fc",
    2018: "5cce361d-35af-4251-802e-1b1ea1306a07",
    2017: "0b45485e-690d-425b-a69b-8b8c4f039f2b",
    2016: "4c6f5bed-5e7f-41c9-95c0-7181e048cdcf",
    2015: "e33b6300-8899-4f73-8ed0-febe10cbce92",
}

# 311 SR type classification codes (XLS, despite the .xlsx URL)
SR_CODES_URL = f"{CKAN_BASE}/23b4e01c-37a6-46be-999b-e5f317dcdd8c/download/sr_type_classification_codes.xlsx"

# Toronto Animal Services — Service Requests & Complaints (since 2023, CSV)
ANIMAL_DS = "694b6a00-7850-4d2b-a2f4-0d6ab93f8883"
ANIMAL_URL = (
    f"https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/{ANIMAL_DS}/resource/"
    "432cc813-6339-4b37-bb6c-a6b199e05289/download/"
    "service-requests-and-complaints-since-2023.csv"
)

# City Wards (25-ward model, 2018, WGS84)
WARDS_URL = (
    "https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/"
    "5e7a8234-f805-43ac-820f-03d7c360b588/resource/"
    "737b29e0-8329-4260-b6af-21555ab24f28/download/city-wards-data-4326.geojson"
)

# Ravine & Natural Feature Protection area (zipped shapefile, WGS84).
# Used by ravine_analysis.py to compute per-ward ravine adjacency.
RAVINE_URL = (
    "https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/"
    "204a7e54-8963-4e35-992e-5f21544ef595/resource/"
    "bb81bb0f-f88a-4f3e-bca7-a328154ba31b/download/"
    "ravine-natural-feature-protection-area-wgs84.zip"
)

# Ward Profiles (25-ward model) — XLSX of 2011/2016/2021 census data per ward.
# Used by build.py for per-capita normalization.
WARD_PROFILES_URL = (
    "https://ckan0.cf.opendata.inter.prod-toronto.ca/dataset/"
    "6678e1a6-d25f-4dff-b2b7-aa8f042bc2eb/resource/"
    "16a31e1d-b4d9-4cf0-b5b3-2e3937cb4121/download/"
    "2023-wardprofiles-2011-2021-censusdata_rev0719.xlsx"
)


def discover_sr_resources() -> dict[int, dict]:
    """Year → {"url", "last_modified"} for each yearly 311 ZIP listed in CKAN."""
    try:
        r = requests.get(CKAN_API, params={"id": SR_PACKAGE}, timeout=60)
        r.raise_for_status()
        result = r.json()["result"]
        resources = result["resources"]
    except (requests.exceptions.RequestException, KeyError, ValueError) as e:
        print(f"CKAN package_show failed ({e}); using fallback resource list")
        return {
            y: {"url": f"{CKAN_BASE}/{rid}/download/sr{y}.zip", "last_modified": None}
            for y, rid in SR_YEARS_FALLBACK.items()
        }
    found: dict[int, dict] = {}
    for res in resources:
        if (res.get("format") or "").upper() != "ZIP":
            continue
        m = re.search(r"\b(20\d\d)\b", res.get("name") or "")
        if not m or int(m.group(1)) < SR_MIN_YEAR:
            continue
        found[int(m.group(1))] = {
            "url": res["url"],
            "last_modified": res.get("last_modified"),
        }
    if not found:
        raise RuntimeError("CKAN listed no yearly 311 ZIP resources — schema changed?")
    SR_META.write_text(json.dumps({
        "last_refreshed": result.get("last_refreshed")
            or found[max(found)]["last_modified"],
        "refresh_rate": result.get("refresh_rate"),
    }, indent=2))
    return dict(sorted(found.items(), reverse=True))


def _is_stale(out: Path, last_modified: str | None) -> bool:
    """True if CKAN's last_modified (UTC) is newer than the local file's mtime."""
    if not last_modified:
        return False
    try:
        remote = datetime.datetime.fromisoformat(last_modified).replace(
            tzinfo=datetime.timezone.utc
        )
    except ValueError:
        return False
    local = datetime.datetime.fromtimestamp(out.stat().st_mtime, datetime.timezone.utc)
    return remote > local


def download(name: str, url: str, last_modified: str | None = None) -> None:
    out = RAW / name
    if out.exists():
        if not _is_stale(out, last_modified):
            print(f"skip {name} ({out.stat().st_size / 1e6:.1f} MB)")
            return
        print(f"stale {name} — CKAN updated {last_modified}")
    print(f"download -> {name}")
    tmp = out.with_suffix(out.suffix + ".part")
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
    os.replace(tmp, out)
    print(f"  done: {out.stat().st_size / 1e6:.1f} MB")


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)

    download("sr_type_codes.xls", SR_CODES_URL)
    download("animal_services_since_2023.csv", ANIMAL_URL)
    download("city-wards-4326.geojson", WARDS_URL)
    download("ravine-protection-area.zip", RAVINE_URL)
    download("ward-profiles-2021.xlsx", WARD_PROFILES_URL)

    sr = discover_sr_resources()
    print(f"311 yearly resources: {min(sr)}–{max(sr)} ({len(sr)} files)")
    for year, res in sr.items():
        download(f"sr{year}.zip", res["url"], res["last_modified"])


if __name__ == "__main__":
    main()
