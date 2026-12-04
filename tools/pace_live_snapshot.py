"""A snapshot of the games in progress on the live MLN Gameday site, for the Session Pace Checkpoints artifact's live dots.

  python -I tools/pace_live_snapshot.py            # prints the snapshot JSON
  python -I tools/pace_live_snapshot.py out.json   # writes it
  python -I tools/pace_live_snapshot.py --page tools/pace_checkpoints/session_pace_checkpoints.html   # refreshes the page's embedded snapshot

Reads https://mlngameday.com/data/meta.json (per-session game states) and plays_<session>.json (play timestamps, Central time). The session start
is the earliest play timestamp of the session less startLag from docs/data/pace_checkpoints.json (the baseline counts from the first ping).
The site page (docs/tools/pace/index.html) reads the same data live and needs none of this. Progress is outs recorded: (inning - 1) * 6 + (3 in the bottom) + outs_after.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://mlngameday.com/data/"


def get(name: str):
    with urllib.request.urlopen(BASE + name, timeout=30) as r:
        return json.load(r)


def central_to_utc(naive: str) -> datetime:
    """A play timestamp (Central, no zone) as UTC. US daylight time runs the second Sunday of March to the first Sunday of November."""
    t = datetime.fromisoformat(naive)
    y = t.year
    mar = datetime(y, 3, 1) + timedelta(days=(6 - datetime(y, 3, 1).weekday()) % 7 + 7)   # second Sunday, 2 AM
    nov = datetime(y, 11, 1) + timedelta(days=(6 - datetime(y, 11, 1).weekday()) % 7)      # first Sunday, 2 AM
    dst = mar.replace(hour=2) <= t < nov.replace(hour=2)
    return (t + timedelta(hours=5 if dst else 6)).replace(tzinfo=timezone.utc)


def main() -> int:
    meta = get("meta.json")
    session = max(int(s) for s in meta["games"])   # the newest session in the live data
    games = [g for g in meta["games"][str(session)] if g.get("game_code")]
    plays = get(f"plays_{session:02d}.json")
    # the baseline's clock starts at a session's first ping; plays only have results, so back off the median first-ping-to-first-result gap
    lag = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "data", "pace_checkpoints.json"))).get("startLag", 0)
    start = min(central_to_utc(p["timestamp"]) for p in plays if p.get("timestamp")) - timedelta(hours=lag)
    out = {"asOf": meta["built_at"], "season": meta["season"], "session": session, "sessionStart": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "games": []}
    for g in games:
        h = g.get("inning") or 1
        o = (h - 1) * 6 + (3 if g.get("half") == "bottom" else 0) + (g.get("outs_after") or 0)
        out["games"].append({"id": g["game_code"], "away": g["away_team_abbr"], "home": g["home_team_abbr"], "o": o, "inning": h, "half": g.get("half"),
                             "outs": g.get("outs_after"), "awayScore": g.get("away_score"), "homeScore": g.get("home_score"), "final": bool(g.get("is_game_final"))})
    text = json.dumps(out, indent=1)
    if len(sys.argv) > 2 and sys.argv[1] == "--page":   # swap the snapshot embedded in the artifact page
        path = sys.argv[2]
        page = open(path, encoding="utf-8").read()
        line = "const LIVE = " + json.dumps(out, separators=(",", ":")).replace("<", "\\u003c") + ";"
        new, n = re.subn(r"^const LIVE = .*;$", lambda m: line, page, count=1, flags=re.M)
        if not n:
            print("no 'const LIVE = ...;' line in", path)
            return 1
        open(path, "w", encoding="utf-8").write(new)
        print(f"S{session:02d} snapshot as of {out['asOf']}: {len(out['games'])} games written to {path}")
    elif len(sys.argv) > 1:
        open(sys.argv[1], "w", encoding="utf-8").write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
