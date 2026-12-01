#!/usr/bin/env python3
"""FOMO Filter builder: fetches Santa Cruz County events from Good Times
(goodtimes.sc) and writes the website into ./site (index.html + events.json).

Run by GitHub Actions every morning. To try it locally:
    python3 build.py && open site/index.html   (needs a local web server, see README)

Uses only the Python standard library.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.request
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- settings --
TOWNS = [
    "Santa Cruz", "Scotts Valley", "Soquel", "Capitola",
    "Davenport", "Aptos", "Watsonville",
    # Nearby towns that also show up in the feeds. Uncomment to include:
    # "Felton", "Ben Lomond", "Boulder Creek", "La Selva Beach", "Corralitos",
]
DAYS_AHEAD = 90  # how far ahead the daily job fetches; the page filters by date

# Good Times (goodtimes.sc) calendar runs on CitySpark.
CITYSPARK_SLUG = "GoodTimesSantaCruz"
CITYSPARK_PPID = 9083
CITYSPARK_LAT, CITYSPARK_LNG, CITYSPARK_MILES = 36.9741171, -122.0307963, 20

TZ = ZoneInfo("America/Los_Angeles")
HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

TOWN_SET = {t.lower() for t in TOWNS}


def log(msg: str) -> None:
    print(msg, flush=True)


def http_post_json(url: str, body: dict, timeout: int = 30):
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"User-Agent": UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def town_ok(city: str | None) -> bool:
    return bool(city) and city.strip().lower() in TOWN_SET


def iso_utc(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------- Good Times --
def parse_utc(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)


# Names of feeds CitySpark imports from; they are not the event's host.
AGGREGATORS = {"eventbrite", "bandsintown", "visit san jose", "ticketmaster", "meetup",
               "allevents", "facebook", "songkick", "do408", "dosantacruz"}


def cityspark_host(e: dict) -> str:
    # Link type 1 is the calendar the event was imported from (usually the
    # organizer, e.g. "Kuumbwa Jazz"); type 0 is the event's own web page.
    for link in e.get("Links") or []:
        name = (link.get("name") or "").strip()
        if (link.get("type") == 1 and name and name.lower() not in AGGREGATORS
                and name.lower() != (e.get("Name") or "").strip().lower()):
            return name
    m = re.match(r"\s*(.{3,60}?)\s+presents\b", (e.get("Name") or "") + " " + (e.get("Description") or ""), re.I)
    return m.group(1).strip() if m else ""


def fetch_goodtimes(start: dt.datetime, end: dt.datetime) -> list[dict]:
    url = f"https://portal.cityspark.com/api/events/GetEvents/{CITYSPARK_SLUG}"
    out, skip = [], 0
    while skip < 5000:
        body = {"ppid": CITYSPARK_PPID, "start": start.strftime("%Y-%m-%dT00:00"),
                "end": end.strftime("%Y-%m-%dT23:59"), "labels": [], "lat": CITYSPARK_LAT,
                "lng": CITYSPARK_LNG, "distance": CITYSPARK_MILES, "defFilter": "all",
                "skip": skip, "tps": "0"}
        batch = http_post_json(url, body).get("Value") or []
        if not batch:
            break
        skip += len(batch)
        for e in batch:
            city = (e.get("CityState") or "").split(",")[0]
            if not town_ok(city):
                continue
            all_day = bool(e.get("AllDay")) or not e.get("HasTime", True)
            s, en = parse_utc(e.get("StartUTC")), parse_utc(e.get("EndUTC"))
            if all_day or not s:
                day = (e.get("Date") or e.get("DateStart") or "")[:10]
                s_local, e_local = day, None
            else:
                s_local, e_local = iso_utc(s), (iso_utc(en) if en and en > s else None)
            addr = ", ".join(x for x in [e.get("Address"), e.get("CityState")] if x)
            if e.get("Zip"):
                addr += " " + e["Zip"]
            time_key = (e.get("DateStart") or "")[:13]
            slug = re.sub(r"\W+", "-", (e.get("Name") or "").lower())
            link = f"https://www.goodtimes.sc/events-calendar/#/details/{slug}/{e['PId']}/{time_key}"
            out.append({
                "id": f"gt-{e['PId']}-{time_key}",
                "name": (e.get("Name") or "").strip(),
                "allDay": all_day or not s, "start": s_local, "end": e_local,
                "venue": (e.get("Venue") or "").strip(), "address": addr, "town": city,
                "host": cityspark_host(e),
                "description": (e.get("Summary") or e.get("Description") or "").strip(),
                "links": [{"label": "Good Times", "url": link}] + [
                    {"label": "Eventbrite" if "eventbrite." in l["url"] else "Event site", "url": l["url"]}
                    for l in (e.get("Links") or [])[:1] if (l.get("url") or "").startswith("http")],
                "sources": ["Good Times"],
            })
    log(f"  Good Times: {len(out)} events in your towns")
    return out


# ------------------------------------------------------------------ merge --
def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())[:32]


def local_day(ev: dict) -> str:
    if ev["allDay"]:
        return ev["start"][:10]
    return parse_utc(ev["start"]).astimezone(TZ).strftime("%Y-%m-%d")


def merge(events: list[dict]) -> list[dict]:
    by_key: dict[str, dict] = {}
    for ev in events:
        key = norm(ev["name"]) + local_day(ev)
        cur = by_key.get(key)
        if not cur:
            by_key[key] = ev
            continue
        for link in ev["links"]:
            if link["url"] not in {l["url"] for l in cur["links"]}:
                cur["links"].append(link)
        cur["sources"] = sorted(set(cur["sources"]) | set(ev["sources"]))
        for f in ("host", "end", "address", "venue", "description"):
            if not cur.get(f) and ev.get(f):
                cur[f] = ev[f]
    return sorted(by_key.values(), key=lambda e: (local_day(e), not e["allDay"], e["start"], e["name"].lower()))


# ------------------------------------------------------------------- main --
def main() -> None:
    now = dt.datetime.now(TZ)
    start = dt.datetime.combine(now.date(), dt.time(0, 0), TZ)
    end = start + dt.timedelta(days=DAYS_AHEAD, hours=23, minutes=59)
    log(f"Fetching events {start:%b %-d} to {end:%b %-d, %Y} in: {', '.join(TOWNS)}")

    events, warnings, counts = [], [], {}
    for name, fn in (("Good Times", lambda: fetch_goodtimes(start, end)),):
        try:
            found = fn()
            counts[name] = len(found)
            events += found
            if not found:
                warnings.append(f"{name} returned no events on the last update. "
                                "The site may be blocking the updater or have changed.")
        except Exception as ex:  # one broken source should not stop the rest
            counts[name] = 0
            warnings.append(f"{name} failed on the last update: {ex}")
            log(f"  {name} FAILED: {ex}")

    events = merge(events)
    for e in events:  # keep the download small
        if len(e["description"]) > 400:
            e["description"] = e["description"][:397].rstrip() + "…"
    log(f"Total: {len(events)} events after removing duplicates")

    out = os.path.join(HERE, "site")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "events.json"), "w", encoding="utf-8") as f:
        json.dump({"events": events, "warnings": warnings, "counts": counts,
                   "generated": iso_utc(now), "towns": TOWNS}, f, ensure_ascii=False,
                  separators=(",", ":"))
    with open(os.path.join(HERE, "page.html"), encoding="utf-8") as src, \
            open(os.path.join(out, "index.html"), "w", encoding="utf-8") as dst:
        dst.write(src.read())
    vendor = os.path.join(HERE, "vendor")
    for name in os.listdir(vendor):  # browser libraries the page loads (Claude SDK)
        with open(os.path.join(vendor, name), "rb") as src, open(os.path.join(out, name), "wb") as dst:
            dst.write(src.read())
    log(f"Wrote {out}/index.html and events.json")
    if not events:
        sys.exit("No events from any source; not publishing an empty page.")


if __name__ == "__main__":
    main()
