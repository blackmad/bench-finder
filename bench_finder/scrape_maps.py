"""Scrape benches off other people's maps into snapshots for ``import_listings``.

- ``de-buurt``: the BuurtBankjes map (de-buurt.nl), benches that residents put out for
  their neighbours, all over the Netherlands. The page carries every marker inline.
- ``google-list``: the shared Google Maps list "Public benches - Amsterdam". Mostly
  dropped pins. Who added each pin is left out of the snapshot.

zonopjebakkes.nl is left out on purpose: its benches are OpenStreetMap's and the BGT's
(same coordinates), which ``import_osm`` and ``import_bgt`` already read at the source.

    uv run python -m bench_finder.scrape_maps de-buurt      # data/listings/de-buurt_DATE.json
    uv run python -m bench_finder.scrape_maps google-list
"""

from __future__ import annotations

import argparse
import html
import json
import re
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from bench_finder.models.enums import DataSource


if TYPE_CHECKING:
    from collections.abc import Callable


OUT = Path("data/listings")
UA = {"User-Agent": "Mozilla/5.0 (compatible; bench-finder)"}
DE_BUURT_URL = "https://de-buurt.nl/en/buurtbankjes/"
GOOGLE_LIST_ID = "NlfMhA0vWo83EVn_dQ_hqc1adIDjcA"
GOOGLE_LIST_URL = f"https://www.google.com/maps/placelists/list/{GOOGLE_LIST_ID}"
GOOGLE_PAGE = 500  # the most entries one request returns


def _get(url: str) -> str:
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=UA), timeout=60
    ) as r:
        return r.read().decode()


def parse_de_buurt(page: str) -> list[dict]:
    """Every marker on the BuurtBankjes page; exact repeats become one listing."""
    out: dict[str, dict] = {}
    for attr in re.findall(r'data-map-markers="([^"]*)"', page):
        for m in json.loads(html.unescape(attr)):
            if not m.get("lat") or not m.get("lng"):
                continue
            lat, lng = float(m["lat"]), float(m["lng"])
            # the map gives markers no id: the address and position stand in
            ext = f"{m['info_address']}@{lat},{lng}"
            out.setdefault(
                ext,
                {
                    "external_id": ext,
                    "lat": lat,
                    "lng": lng,
                    "url": m.get("info_link") or None,
                    "name": m["info_title"] or None,
                    "raw": {k: v for k, v in m.items() if v},
                },
            )
    return list(out.values())


def google_list_api(list_id: str) -> str:
    return (
        "https://www.google.com/maps/preview/entitylist/getlist?authuser=0&hl=en&gl=nl"
        f"&pb=!1m4!1s{list_id}!2e1!3m1!1e1!2e2!3e2!4i{GOOGLE_PAGE}"
    )


def parse_google_list(body: str) -> list[dict]:
    """The entries of a shared list, without the people who added them."""
    data = json.loads(body.removeprefix(")]}'"))[0]
    entries = data[8]
    if len(entries) != data[12]:
        raise ValueError(f"list has {data[12]} entries, got {len(entries)}")
    out: dict[str, dict] = {}
    for e in entries:
        place = e[1]
        _, _, lat, lng = place[5]
        ids = place[6] if len(place) > 6 else None
        ext = ":".join(ids) if ids else f"{lat},{lng}"
        out.setdefault(
            ext,
            {
                "external_id": ext,
                "lat": lat,
                "lng": lng,
                "url": f"https://www.google.com/maps/search/?api=1&query={lat},{lng}",
                "name": e[2] or None,
                "raw": {
                    "name": e[2],
                    "note": e[3],
                    "address": place[4],
                    "place_ids": ids,
                    "added_at": datetime.fromtimestamp(e[9][0], UTC).isoformat(),
                },
            },
        )
    return list(out.values())


MAPS: dict[str, tuple[DataSource, str, str, Callable[[str], list[dict]]]] = {
    # name: source, the map's address, what to fetch, parser
    "de-buurt": (DataSource.DE_BUURT, DE_BUURT_URL, DE_BUURT_URL, parse_de_buurt),
    "google-list": (
        DataSource.GOOGLE_LIST,
        GOOGLE_LIST_URL,
        google_list_api(GOOGLE_LIST_ID),
        parse_google_list,
    ),
}


def scrape(name: str) -> dict:
    source, source_url, fetch_url, parse = MAPS[name]
    listings = parse(_get(fetch_url))
    if not listings:
        raise RuntimeError(f"{name}: no benches found; the page may have changed")
    return {
        "source": source.value,
        "source_url": source_url,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "listings": listings,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("map", choices=sorted(MAPS))
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    snap = scrape(a.map)
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f"{a.map}_{snap['retrieved_at'][:10]}.json"
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1))
    print(f"{len(snap['listings'])} listings -> {path}")


if __name__ == "__main__":
    main()
