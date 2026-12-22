"""Flag 311 SR types that look raccoon-relevant but aren't mapped to a category.

The City renames SR types without notice (most waste/wildlife types changed in
2025–26). When that happens the index silently loses or gains signal. This
script scans the two most recent years, lists SR types whose names look like
they belong in the index but match no category in build.CATEGORIES (and aren't
deliberately excluded), and checks that every category still has recent rows.

Prints GitHub Actions `::warning::` annotations so problems show up on the run
summary without blocking a deploy. Pass --strict to exit 1 instead (local use).

    uv run python scripts/check_taxonomy.py
"""
from __future__ import annotations

import re
import sys

import duckdb

import build

# SR type names that *look* relevant. Deliberately broad; false positives go in
# REVIEWED below.
CANDIDATE = re.compile(
    r"wildlife|raccoon|skunk|dumping|not picked up|missed|"
    r"bin\b.*\bdamaged|overflow",
    re.I,
)

# Candidates a human has looked at and decided to leave out of the index.
# Each is a regex on the lower-cased SR type.
REVIEWED = [
    r"^services - wildlife education$",
    r"^river and ravine dumping$",           # new 2025; no pre-2025 equivalent in baseline
    r"^illegal snow dumping",                # snow clearing bylaw
    r"^park (garbage|recycling|organic) bin damaged$",  # park asset, not residential bin
    r"^res / organic bin / replace damaged$",           # replacement request, not damage report
    r"^residential: garbage bin: missing$",
    r"^catch basin .*overflowing$",          # storm sewer, not garbage
    r"^maintenance hole - overflowing$",     # sewer
    r"^park (recycling|organic) bin overflowing$",  # new 2025–26, tiny, no baseline equivalent
    r"^multi-residential organic bin damaged$",     # ~1 row/yr
]

STALE_WEEKS = 8  # a category with no rows in this many recent weeks is suspicious


def categorize(sr_type: str) -> str | None:
    t = sr_type.lower()
    for cat, patterns in build.CATEGORIES.items():
        if any(re.search(p, t) for p in patterns):
            excl = build.EXCLUDES.get(cat, [])
            if any(re.search(p, t) for p in excl):
                return "excluded"
            return cat
    return None


def warn(msg: str) -> None:
    print(f"::warning title=311 taxonomy::{msg}")


def main() -> int:
    strict = "--strict" in sys.argv
    years = build.YEARS[-2:]
    con = duckdb.connect()
    union = " UNION ALL ".join(
        f"""SELECT {y} AS y, "Service Request Type" AS t,
                   TRY_CAST("Creation Date" AS TIMESTAMP) AS created_at
            FROM read_csv('{build.UNPACK / f"SR{y}.csv"}',
              header=true, delim=',', quote='"', escape='"',
              ignore_errors=true, null_padding=true, strict_mode=false,
              sample_size=-1)"""
        for y in years
    )
    rows = con.execute(
        f"SELECT t, COUNT(*) AS n, MAX(created_at) FROM ({union}) "
        "WHERE t IS NOT NULL GROUP BY t ORDER BY n DESC"
    ).fetchall()

    problems = 0
    unmapped = []
    for sr_type, n, _last in rows:
        if not CANDIDATE.search(sr_type):
            continue
        if categorize(sr_type) is not None:
            continue
        if any(re.search(p, sr_type.lower()) for p in REVIEWED):
            continue
        unmapped.append((sr_type, n))

    for sr_type, n in unmapped:
        warn(
            f"Unmapped SR type in {years[0]}–{years[-1]}: '{sr_type}' ({n:,} rows). "
            "Add it to a category in build.CATEGORIES, or to REVIEWED in "
            "check_taxonomy.py if it doesn't belong."
        )
        problems += 1

    # Every category should still be receiving rows. A category going quiet
    # usually means the City renamed its SR types.
    counts = con.execute(
        f"""
        WITH latest AS (SELECT MAX(created_at) AS m FROM ({union}))
        SELECT t, COUNT(*) FROM ({union}), latest
        WHERE created_at >= m - INTERVAL {STALE_WEEKS * 7} DAY
        GROUP BY t
        """
    ).fetchall()
    recent: dict[str, int] = {}
    for sr_type, n in counts:
        cat = categorize(sr_type)
        if cat and cat != "excluded":
            recent[cat] = recent.get(cat, 0) + n
    for cat in build.CATEGORIES:
        if recent.get(cat, 0) == 0:
            warn(
                f"Category '{cat}' has no rows in the last {STALE_WEEKS} weeks of data — "
                "were its SR types renamed?"
            )
            problems += 1

    print(
        f"Taxonomy check ({years[0]}–{years[-1]}): {len(unmapped)} unmapped candidate "
        f"type(s); recent rows per category: "
        + ", ".join(f"{c}={recent.get(c, 0):,}" for c in build.CATEGORIES)
    )
    return 1 if (strict and problems) else 0


if __name__ == "__main__":
    sys.exit(main())
