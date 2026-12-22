"""Parity check for the ump suite's templates (key_moments_build._ump_templates).

For every in-progress game on the live sheet, walk its real plays in order: with only the plays before play k known, build the
"Now Batting" placeholder and the template for play k's real result, add play k's real pitch / swing / diff, and compare the rebuilt
row with the row the normal build makes once play k is on the sheet. Any field that differs is a place the ump suite's animation
could differ from the real one. Run from the repo root:  python tools/ump_parity_test.py [--game CODE] [--show N]
"""
from __future__ import annotations

import argparse
import copy
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import key_moments_build as k  # noqa: E402
import utils  # noqa: E402

IGNORE = {"timestamp"}   # a template has no sheet timestamp yet


def merge(placeholder: dict, tpl: dict, result: str, pitch, swing, diff, throw=None, steal=None) -> dict:
    row = dict(placeholder)
    row.update(tpl["common"])
    row.update(tpl["t"][result])
    for key in tpl["drop"]:
        row.pop(key, None)
    row["pitch"], row["swing"], row["diff"] = pitch, swing, diff
    row["throw_num"], row["steal_num"] = throw, steal
    return row


def walk(ref, game, plays, lineup_rows, archive=False):
    """The normal build's per-game loop (defense, base occupants), returning the moments and the last replay state."""
    is_final = False
    rows, occupants, key = [], {}, None
    last_state = None
    for state in k.replay_game(plays, game):
        last_state = state
        play = state["play"]
        defense = k._defense_alignment_for_play(ref, play, state["half"], is_final, None, None, lineup_rows)
        half_key = (state["inning"], state["half"])
        if half_key != key:
            occupants, key = {}, half_key
        on_base = {}
        for base, ident in occupants.items():
            entry = k._defense_entry(ref, ident.get("id"), ident.get("name"))
            if entry:
                on_base[base] = entry
        moment = k.build_moment(ref, state, game, k.moment_tags(state), defense, on_base)
        rows.append(moment)
        occupants = k._advance_base_occupants(occupants, moment)
    return rows, last_state


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default=None)
    ap.add_argument("--show", type=int, default=12, help="how many example mismatches to print")
    args = ap.parse_args()

    ref = k.load_reference(k.MLN_SHEET_ID)
    games = utils.read_mln_games_from_sheet(k.MLN_SHEET_ID)
    plays = utils.read_mln_plays_from_sheet(k.MLN_SHEET_ID, tab="Plays (Raw)")
    lineups: dict[str, list] = {}
    for row in utils.read_lineups_from_sheet(k.MLN_SHEET_ID):
        lineups.setdefault(row["game_id_short"], []).append(row)
    by_game: dict[str, list] = {}
    for p in plays:
        pitch, swing = p.get("pitch"), p.get("swing")
        p["pitch"] = int(pitch) if pitch is not None else None
        p["swing"] = int(swing) if swing is not None else None
        p["diff"] = utils.circular_diff(p["pitch"], p["swing"]) if p["pitch"] is not None and p["swing"] is not None else None
        by_game.setdefault(p["game_code"], []).append(p)

    diffs: Counter = Counter()
    examples: list[str] = []
    checked = missing = pitcher_moved = 0
    for g in games:
        code = g.get("game_code")
        if code not in by_game or utils.game_is_final(g) or (args.game and code != args.game):
            continue
        lineup_rows = lineups.get(g.get("game_id_short"), [])
        game_plays = sorted(by_game[code], key=lambda p: p["play_num"])
        real_rows, _ = walk(ref, g, copy.deepcopy(game_plays), lineup_rows)
        for n in range(len(game_plays)):
            before = copy.deepcopy(game_plays[:n])
            real = real_rows[n]
            if n == 0:
                continue   # the game-start placeholder is built from the schedule, not a last play
            prev = real_rows[n - 1]
            g_now = dict(g, away_score=prev["away_score"], home_score=prev["home_score"])   # the Games tab as it stood after the previous play
            rows, state = walk(ref, g_now, before, lineup_rows)
            ph = k._next_batter_moment(ref, before, state, rows[-1], lineup_rows, rows)
            if ph is None or ph.get("batter_id") != real["batter_id"]:
                missing += 1
                examples.append(f"{code} #{n}: placeholder {'missing' if ph is None else 'has batter ' + str(ph.get('batter_name'))} but the real batter was {real['batter_name']} ({real['result']})")
                continue
            if ph.get("pitcher_id") != real["pitcher_id"]:
                pitcher_moved += 1   # today's Lineups tab already shows a later pitcher than the one who threw this pitch: not comparable
                continue
            tpl = k._ump_templates(ref, g_now, before, ph, lineup_rows, rows)
            if not tpl or real["result"] not in tpl["t"]:
                missing += 1
                examples.append(f"{code} #{n}: no template for {real['result']} ({real.get('obc_before')}, {real.get('outs_before')} out)")
                continue
            built = merge(ph, tpl, real["result"], real["pitch"], real["swing"], real["diff"], real.get("throw_num"), real.get("steal_num"))
            checked += 1
            for key in sorted(set(real) | set(built)):
                if key in IGNORE:
                    continue
                if real.get(key) != built.get(key):
                    diffs[key] += 1
                    if len(examples) < args.show * 4:
                        examples.append(f"{code} #{n} {real['result']} {key}: real={real.get(key)!r} template={built.get(key)!r}" if key != "defense" else f"{code} #{n} defense only-real={ {a: b for a, b in real['defense'].items() if built['defense'].get(a) != b} } only-template={ {a: b for a, b in built['defense'].items() if real['defense'].get(a) != b} }")
    print(f"checked {checked} plays, {missing} with no usable placeholder/template, {pitcher_moved} skipped (pitcher changed since)")
    print("fields that differ (count):", dict(diffs) or "none")
    for line in examples[: args.show * 4]:
        print(" ", line[:260])


if __name__ == "__main__":
    main()
