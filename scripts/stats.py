"""Build data/stats/: numbers for every anime season since 1963, for the Season Stats site.

For each season (TV and ONA series from Japan, the same shows the schedule covers):
- AniList: format, episodes, episode length, genres, main studio, source material, AniList score, and whether
  it's a sequel (it has a prequel).
- MyAnimeList (needs the MAL_CLIENT_ID secret): the MAL score, from MAL's season list.
- MAL-Dubs (github.com/MAL-Dubs/MAL-Dubs): whether it has an English dub. Only the count per season and a
  yes/no per show are saved here; the list itself isn't copied.

Writes:
- data/stats/index.json: one small summary per season (counts, averages, top studios, genres and sources).
- data/stats/<key>.json: that season's shows (most popular first), for the season pages and for comparing your
  own list. No air dates or times: those stay on the schedule.

Recent seasons (the last two years) are rebuilt every run, since scores and dubs still change. Older seasons
are built once, then refreshed when they're more than 120 days old, a few at a time within the time limit.

Usage: python scripts/stats.py [minutes]   (stops starting new seasons after this many minutes; default 15)
Uses only the Python standard library.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT_DIR = os.path.join(DATA, "stats")
INDEX = os.path.join(OUT_DIR, "index.json")
ANILIST = "https://graphql.anilist.co"
MAL_SEASON = "https://api.myanimelist.net/v2/anime/season/{year}/{season}?limit=500&fields=mean,media_type&nsfw=true"
DUBS = "https://raw.githubusercontent.com/MAL-Dubs/MAL-Dubs/main/data/dubInfo.json"
UA = {"User-Agent": "anime-schedule-site (github.com/EonicMystic)", "Accept": "application/json"}
SEASONS = ["winter", "spring", "summer", "fall"]
RECENT = 8           # seasons (two years) rebuilt every run
REFRESH_DAYS = 120   # older seasons are rebuilt after this long
GAP = 2.2            # seconds between AniList requests (it allows about 30 a minute when busy)

QUERY = """
query ($season: MediaSeason, $year: Int, $page: Int) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(season: $season, seasonYear: $year, type: ANIME, format_in: [TV, ONA],
          countryOfOrigin: "JP", isAdult: false, sort: POPULARITY_DESC) {
      id idMal format episodes duration averageScore popularity genres source
      title { english romaji }
      studios(isMain: true) { nodes { name } }
      relations { edges { relationType node { type } } }
    }
  }
}"""


def request(url, data=None, headers=None, tries=6):
    """JSON over HTTP with retries for rate limits, server errors and timeouts. None on 404."""
    h = dict(UA, **(headers or {}))
    if data is not None:
        h["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=45) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            wait = int(e.headers.get("Retry-After", "0") or 0) if e.code == 429 else 0
            print(f"    {urllib.parse.urlparse(url).netloc} answered {e.code}, retrying")
            time.sleep(max(wait + 1, 5 * (attempt + 1)))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            print(f"    {urllib.parse.urlparse(url).netloc} unreachable ({e}), retrying")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"{url} kept failing")


def key_of(season, year):
    return f"{year}-{season}"


def label_of(season, year):
    return f"{season.capitalize()} {year}"


def order_of(key):
    y, s = key.split("-")
    return int(y) * 4 + SEASONS.index(s)


def all_keys():
    """Every season from Winter 1963 to the schedule's next season."""
    with open(os.path.join(DATA, "index.json"), encoding="utf-8") as f:
        idx = json.load(f)
    last = max(order_of(idx[k]["key"]) for k in ("previous", "current", "next") if idx.get(k))
    first = order_of("1963-winter")
    return [f"{o // 4}-{SEASONS[o % 4]}" for o in range(first, last + 1)]


def load_dubs():
    try:
        d = request(DUBS)
        return set(d.get("dubbed", [])), set(d.get("incomplete", []))
    except Exception as e:
        print(f"  MAL-Dubs unavailable ({e}); dub counts kept from last time")
        return None


def mal_scores(season, year):
    cid = os.environ.get("MAL_CLIENT_ID")
    if not cid:
        return {}
    scores, url = {}, MAL_SEASON.format(year=year, season=season)
    while url:
        d = request(url, headers={"X-MAL-CLIENT-ID": cid})
        if not d:
            break
        for row in d.get("data", []):
            n = row.get("node", {})
            if n.get("mean"):
                scores[n["id"]] = round(n["mean"], 2)
        url = (d.get("paging") or {}).get("next")
        time.sleep(0.5)
    return scores


def build(key, dubs, old_rows):
    year, season = key.split("-")
    year = int(year)
    shows, page = [], 1
    while True:
        d = request(ANILIST, {"query": QUERY, "variables": {"season": season.upper(), "year": year, "page": page}})
        time.sleep(GAP)
        p = d["data"]["Page"]
        shows += p["media"]
        if not p["pageInfo"]["hasNextPage"] or page >= 12:
            break
        page += 1
    mal = mal_scores(season, year)
    old_dub = {r[1]: r[11] for r in old_rows if r[1]}
    rows = []
    for m in shows:
        mid = m.get("idMal")
        if dubs is not None and mid:
            dub = 1 if mid in dubs[0] and mid not in dubs[1] else 2 if mid in dubs[1] else 0
        else:
            dub = old_dub.get(mid, 0)
        studio = m["studios"]["nodes"][0]["name"] if m.get("studios") and m["studios"]["nodes"] else None
        seq = any(e["relationType"] == "PREQUEL" and e["node"]["type"] == "ANIME" for e in (m.get("relations") or {}).get("edges", []))
        # [AniList id, MAL id, title, format, sequel, MAL score, AniList score, studio, source, episodes, minutes,
        #  dub (0 no, 1 yes, 2 coming out), genres, AniList popularity (people with it on their list)]
        # Rows stay in popularity order, most popular first, so "the top 50" is the first 50 rows.
        rows.append([m["id"], mid, (m["title"]["english"] or m["title"]["romaji"]), "T" if m["format"] == "TV" else "O",
                     1 if seq else 0, mal.get(mid), m.get("averageScore"), studio, m.get("source"), m.get("episodes"),
                     m.get("duration"), dub, m.get("genres") or [], m.get("popularity") or 0])
    return rows


def summary(key, rows, at):
    year, season = key.split("-")
    count = lambda vals: dict(sorted(((v, vals.count(v)) for v in set(vals) if v), key=lambda kv: -kv[1]))
    mal = [r[5] for r in rows if r[5]]
    al = [r[6] for r in rows if r[6]]
    eps = [r[9] for r in rows if r[9]]
    mins = [r[10] for r in rows if r[10]]
    return {
        "k": key, "l": label_of(season, int(year)), "o": order_of(key), "at": at,
        "n": len(rows), "tv": sum(r[3] == "T" for r in rows), "ona": sum(r[3] == "O" for r in rows),
        "seq": sum(r[4] for r in rows), "dub": sum(r[11] == 1 for r in rows), "dubP": sum(r[11] == 2 for r in rows),
        "mal": round(sum(mal) / len(mal), 2) if mal else None, "malN": len(mal),
        "al": round(sum(al) / len(al), 1) if al else None,
        "eps": round(sum(eps) / len(eps), 1) if eps else None, "len": round(sum(mins) / len(mins)) if mins else None,
        "st": dict(list(count([r[7] for r in rows]).items())[:12]),
        "g": count([g for r in rows for g in r[12]]),
        "src": count([r[8] for r in rows]),
    }


def main():
    budget = float(sys.argv[1]) if len(sys.argv) > 1 else 15
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    try:
        with open(INDEX, encoding="utf-8") as f:
            index = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        index = {"seasons": {}}
    keys = all_keys()
    now = datetime.now(timezone.utc)
    stale = lambda k: k not in index["seasons"] or (now - datetime.fromisoformat(index["seasons"][k]["at"])).days >= REFRESH_DAYS
    # Recent seasons first (always), then never-built ones newest first, then old ones due a refresh.
    todo = keys[-RECENT:][::-1] + [k for k in keys[:-RECENT][::-1] if k not in index["seasons"]] + \
           [k for k in keys[:-RECENT][::-1] if k in index["seasons"] and stale(k)]
    dubs = load_dubs()
    if not os.environ.get("MAL_CLIENT_ID"):
        print("  No MAL_CLIENT_ID: MAL scores will be missing")
    done = 0
    for key in todo:
        if (time.time() - t0) / 60 > budget:
            print(f"Time's up after {done} seasons; the next run carries on.")
            break
        path = os.path.join(OUT_DIR, f"{key}.json")
        try:
            with open(path, encoding="utf-8") as f:
                old_rows = json.load(f).get("shows", [])
        except (FileNotFoundError, json.JSONDecodeError):
            old_rows = []
        try:
            rows = build(key, dubs, old_rows)
        except Exception as e:
            print(f"  {key}: failed ({e}), skipping for now")
            continue
        at = now.isoformat(timespec="seconds")
        year, season = key.split("-")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"k": key, "l": label_of(season, int(year)), "at": at, "shows": rows}, f, ensure_ascii=False, separators=(",", ":"))
        index["seasons"][key] = summary(key, rows, at)
        done += 1
        print(f"  {key}: {len(rows)} shows")
        # Save as we go, so a stopped run keeps what it built.
        if done % 10 == 0:
            write_index(index)
    write_index(index)
    print(f"Built {done} seasons; {len(index['seasons'])} of {len(keys)} have stats.")


def write_index(index):
    index["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    index["seasons"] = dict(sorted(index["seasons"].items(), key=lambda kv: kv[1]["o"]))
    with open(INDEX, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
