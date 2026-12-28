"""Cache key for the WAR bake (war_build.py): changes only when another regular-season session has finished.

Prints (and, in GitHub Actions, writes to $GITHUB_OUTPUT as `key`) something like  war-s13-sess12  - the current season and
the last session in which every regular-season game is final. The workflow caches docs/data/war.json under that key, so
mln-reference.com is asked for WAR once per finished session instead of on every push and refresh; a manual run with
"refresh WAR" ticked adds the run id to the key to force a new pull.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sync_plays  # noqa: E402
import utils  # noqa: E402


def last_full_session(games: list[dict]) -> int:
    open_sessions, seen = set(), set()
    for g in games:
        if g.get("type") == "Post" or not g.get("away_team") or not g.get("home_team"):
            continue          # playoff games and empty placeholder rows
        s = g.get("session_number")
        if s is None:
            continue
        seen.add(s)
        if not utils.game_is_final(g):
            open_sessions.add(s)
    done = sorted(seen - open_sessions)
    return int(done[-1]) if done else 0


def main() -> None:
    games = utils.read_mln_games_from_sheet(sync_plays._MLN_SHEET_ID)
    season = sync_plays._CURRENT_MLN_SEASON
    key = f"war-s{season}-sess{last_full_session([g for g in games if g.get('season') in (None, season)])}"
    if os.environ.get("REFRESH_WAR") == "true":
        key += "-" + os.environ.get("GITHUB_RUN_ID", "manual")
    print(key)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"key={key}\n")


if __name__ == "__main__":
    main()
