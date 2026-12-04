"""The claude.ai artifact copy of the session pace page: docs/tools/pace/index.html with its data embedded, since an artifact can't fetch
from mlngameday.com. The page reads window.PACE_EMBED in place of its fetches, drops the link back to the site and stops refreshing.

  python -I tools/pace_artifact.py [--baseline FILE] [--out FILE]

The baseline is --baseline (a pace_checkpoints.json from tools/pace_checkpoints.py), else the live site's /data/pace_checkpoints.json.
The live games are the newest session in the live site's meta.json, with that session's plays, slimmed to what the page reads.
Writes tools/pace_checkpoints/session_pace_checkpoints.html (default); publish that file to the artifact to refresh it.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://mlngameday.com/data/"
GAME_KEYS = ("game_code", "away_team_abbr", "home_team_abbr", "away_score", "home_score", "inning", "half", "outs_after", "is_game_final")
PLAY_KEYS = ("play_num", "game_code", "timestamp", "inning", "half", "outs_after", "result")


def get(name: str):
    with urllib.request.urlopen(SITE + name, timeout=60) as r:
        return json.load(r)


def main() -> int:
    argv = sys.argv[1:]
    out_path = argv[argv.index("--out") + 1] if "--out" in argv else os.path.join(ROOT, "tools", "pace_checkpoints", "session_pace_checkpoints.html")
    if "--baseline" in argv:
        with open(argv[argv.index("--baseline") + 1], encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = get("pace_checkpoints.json")
    meta = get("meta.json")
    session = max(int(s) for s in meta["games"])
    plays = get(f"plays_{session:02d}.json")
    live = {"meta": {"built_at": meta["built_at"], "season": meta["season"],
                     "teams": {a: {"primary_hex": t.get("primary_hex")} for a, t in (meta.get("teams") or {}).items()},
                     "games": {str(session): [{k: g.get(k) for k in GAME_KEYS} for g in meta["games"][str(session)]]}},
            "plays": [{k: p.get(k) for k in PLAY_KEYS} for p in plays]}
    embed = json.dumps({"data": data, "live": live}, separators=(",", ":")).replace("<", "\\u003c")

    with open(os.path.join(ROOT, "docs", "tools", "pace", "index.html"), encoding="utf-8") as f:
        page = f.read()
    head = re.search(r"<head>(.*?)</head>", page, re.S).group(1)
    body = re.search(r"<body>(.*?)</body>", page, re.S).group(1)
    head = re.sub(r'\s*<meta charset[^>]*>|\s*<meta name="viewport"[^>]*>|\s*<link rel="(icon|apple-touch-icon)"[^>]*>|\s*<!--[^>]*-->|\s*<script src="[^"]*theme\.js"></script>', "", head)
    title = re.search(r"<title>.*?</title>", head).group(0)
    head = head.replace(title, "").strip()
    n = body.count("<script>\n(async")
    assert n == 1, "the page's main script moved"
    body = body.replace("<script>\n(async", f"<script>window.PACE_EMBED = {embed};</script>\n<script>\n(async", 1)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("<title>Session Pace Checkpoints</title>\n" + head + "\n" + body.strip() + "\n")
    games = [g for g in live["meta"]["games"][str(session)] if not g.get("is_game_final")]
    print(f"artifact page: {data['n']}-game baseline, S{meta['season']} session {session} ({len(games)} in progress) as of {meta['built_at']} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
