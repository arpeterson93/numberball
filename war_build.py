"""Bake WAR from MLN Reference into docs/data/war.json (static, so the site needs no cross-origin fetch).

Sources (public):
  https://www.mln-reference.com/mln-data.js   seasons 1-12, per-player-season rows with war + waa
  https://www.mln-reference.com/api/live      the live season, war already on the site's scale

MLN Reference ships a 50/50 hitter/pitcher replacement split in the data file and applies 84/16 in the
browser (SPLIT_F = 0.84), so historical rows are adjusted here the same way:
  hitter  war' = war + 0.68 * (war - waa)
  pitcher war' = war - 0.68 * (war - waa)
Catcher defense is not included (same as the site's player pages).

Output: {"updated": str, "seasons": {"12": {"h": {pid: [war, pa, tm]}, "p": {pid: [war, outs, bf, tm, gs, gr, startOuts, reliefOuts]}}}}
A player who both hits and pitches has an entry in each. The last four pitcher fields (starts, relief games,
outs as a starter, outs in relief) come from docs/data/career/p/*.json when career_build has run, else are 0.
Relief eligible (used by the team promo pages) = gr >= 3 and gs <= gr; backtested against S1-12 Reliever of the Year.
"""
import json
import os
import re
import sys
import urllib.request

OUT = os.path.join("docs", "data", "war.json")
BASE = "https://www.mln-reference.com"
SPLIT_SHIFT = 0.68


def _get(path):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "mln-gameday-build"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read().decode("utf-8")


def _parse_data_js(txt):
    m = re.match(r'\s*window\.MLN_DATA\s*=\s*JSON\.parse\((".*")\);?\s*$', txt, re.S)
    if not m:
        raise ValueError("unexpected mln-data.js shape")
    return json.loads(json.loads(m.group(1)))


def _roles():
    """(pid, season) -> [gs, gr, startOuts, reliefOuts] from the per-game pitching rows (regular season)."""
    import glob
    roles = {}
    for f in glob.glob(os.path.join("docs", "data", "career", "p", "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except Exception:
            continue
        pid = str(d.get("id"))
        for r in d.get("pit", []):
            if r.get("s") is None or r.get("pst"):
                continue
            a = roles.setdefault((pid, str(r["s"])), [0, 0, 0, 0])
            if r.get("gs"):
                a[0] += 1
                a[2] += r.get("outs", 0)
            else:
                a[1] += 1
                a[3] += r.get("outs", 0)
    return roles


def main():
    data = _parse_data_js(_get("/mln-data.js"))
    reg = data["scopes"]["regular"]
    seasons = {}
    for r in reg["hittersSeason"]:
        w = r["war"] + SPLIT_SHIFT * (r["war"] - r["waa"])
        seasons.setdefault(str(r["season"]), {"h": {}, "p": {}})["h"][str(r["id"])] = [round(w, 3), r["pa"], r.get("tm") or ""]
    for r in reg["pitchersSeason"]:
        w = r["war"] - SPLIT_SHIFT * (r["war"] - r["waa"])
        seasons.setdefault(str(r["season"]), {"h": {}, "p": {}})["p"][str(r["id"])] = [round(w, 3), r["ip"], r["bf"], r.get("tm") or ""]
    live = json.loads(_get("/api/live"))
    ls = str(live["season"])
    cur = {"h": {}, "p": {}}
    tm = live["players"].get("tm", {})
    for pid, r in live["players"]["hit"].items():
        cur["h"][pid] = [round(r["war"], 3), r["PA"], live["players"].get("tmH", {}).get(pid) or tm.get(pid, "")]
    for pid, r in live["players"]["pit"].items():
        cur["p"][pid] = [round(r["war"], 3), r["outs"], r["BF"], live["players"].get("tmP", {}).get(pid) or tm.get(pid, "")]
    seasons[ls] = cur
    roles = _roles()
    for sn, v in seasons.items():
        for pid, row in v["p"].items():
            row.extend(roles.get((pid, sn), [0, 0, 0, 0]))
    out = {"updated": live.get("updated", ""), "seasons": seasons}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    print("war.json:", {s: (len(v["h"]), len(v["p"])) for s, v in sorted(seasons.items(), key=lambda kv: int(kv[0]))})


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep CI green; the page degrades to WPA if war.json is missing
        print("war_build failed:", e, file=sys.stderr)
        sys.exit(0 if os.environ.get("GITHUB_ACTIONS") else 1)
