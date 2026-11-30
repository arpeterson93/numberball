"""Custom notification layouts (per subscription), the Python half. docs/js/push_format.js is the same renderer for the live preview in
Settings > Notifications; tools/push_format_parity_test.py checks the two give identical text. Change both together.

A layout is  {"l": [[component, ...], ...], plus the options below}
  l   lines, each a list of component ids; the first line that has any text becomes the title (iOS shows it bold), the rest the body.
      An "or" in a line splits it into alternatives: the first alternative with any text is shown, the rest only when it is empty
      (["scoring", "or", "diff"] = who scored, else the pitch / swing / diff). A line without "or" works exactly as before.
Option (anything missing or unknown falls back to the default, see DEFAULTS):
  pv  whose side WPA and win probability are from: "hit" (the team batting) or "feat" (the team of the player the play is credited to)
Components: batter = the batter's name (the runner's, on a steal), batter_last the last name only; pitcher / pitcher_last the same for "vs Pitcher"
(the catcher, on a steal); bases = diamonds, bases_words = "Runner on 1st"; wp = win probability after the play, wp_change = before -> after;
result = the short code (1B); result_full = the full label (Single). (tags = the one-line title from title(); who scored is always last names.)
Older saves had the options bs nb np wm (bases / name / win probability wording), "b" (bases and outs together) and "r" with a combined "result";
upgrade() turns those into the current form: an option value becomes the matching component.
"""
from __future__ import annotations

import re

COMPONENTS = ["score", "inning", "batter", "batter_last", "result", "result_full", "pitcher", "pitcher_last", "scoring", "bases", "bases_words", "outs",
              "wpa", "lev", "wp", "wp_change", "diff", "diff_short", "tags", "or"]
OR = "or"   # not a component: it splits a line into alternatives, and the first alternative that has any text is the one shown
MAX_LINES = 5

DEFAULTS = {"pv": "hit"}
CHOICES = {"pv": ("hit", "feat")}
# an old option value -> the component it became: (option, value, component it applied to, the new component)
SWAPS = (("bs", "words", "bases", "bases_words"), ("nb", "last", "batter", "batter_last"),
         ("np", "last", "pitcher", "pitcher_last"), ("wm", "change", "wp", "wp_change"))

# The title of an alert (the "tags" component) says what happened; see title() for the order. The first rule that fits the play wins.
# Situation tags (HIGH LEVERAGE, BIG WPA) only fill in when nothing more specific applies. The game_winning tag is never used: it is only
# set once a game is decided, so a live alert never has it except on a walk-off, which has its own title.
# What a scoring play is called after a prefix (WALK-OFF / GO-AHEAD / GAME-TYING). A result missing here gets "<prefix> RUN" instead.
SCORE_PHRASE = {
    "1B": "SINGLE", "1BWH": "SINGLE", "1BWH2": "SINGLE", "IF1B": "SINGLE", "B1B": "SINGLE", "2B": "DOUBLE", "2BWH": "DOUBLE", "3B": "TRIPLE",
    "SacF": "SAC FLY", "DSacF": "SAC FLY", "BB": "WALK", "IBB": "WALK", "AutoBB": "WALK",
    "GO": "RBI GROUNDOUT", "GORA": "RBI GROUNDOUT", "FO": "RBI FLYOUT", "DFO": "RBI FLYOUT",
    "FC": "RBI FIELDER'S CHOICE", "FC3rd": "RBI FIELDER'S CHOICE", "FCH": "RBI FIELDER'S CHOICE", "BFC": "RBI FIELDER'S CHOICE",
    "DP": "RBI DOUBLE PLAY", "DP21": "RBI DOUBLE PLAY", "DP31": "RBI DOUBLE PLAY", "DPRun": "RBI DOUBLE PLAY", "DPH1": "RBI DOUBLE PLAY",
    "LODP": "RBI DOUBLE PLAY", "cAuto": "STOLEN BASE",
}
# With no prefix a hit is an "RBI SINGLE", a scoring walk a "WALK-IN RUN"; the phrases that already say RBI are kept as they are
BARE_PHRASE = {"SINGLE", "DOUBLE", "TRIPLE"}
LAST_INNING = 6   # MLN games are six innings; the home team batting in the last inning or later is playing for the win
STEAL_TITLE = {"SB3": "STEAL OF THIRD", "SB4": "STEAL OF HOME"}   # any other stolen base is STOLEN BASE
BASE_NAME = ("3RD", "2ND", "1ST")   # the obc string is 3rd, 2nd, 1st
# plain outs that can be named in a situation title: result -> (short, long)
OUT_WORD = {"K": ("K", "STRIKEOUT"), "GO": ("GROUNDOUT", "GROUNDOUT"), "FO": ("FLYOUT", "FLYOUT"), "DFO": ("FLYOUT", "FLYOUT"), "PO": ("POPOUT", "POPOUT")}

CLASSIC = {"l": [["score", "inning"], ["batter"], ["pitcher"], ["scoring", "or", "diff_short"], ["result", "bases", "outs"]]}   # line 4: who scored, else P · S · D
SPOTLIGHT = {"l": [["tags"], ["score", "inning"], ["batter_last", "pitcher_last"], ["scoring", "or", "diff_short"], ["result_full", "bases", "outs"]]}   # the default for key moments (the Spotlight preset in push_format.js)


def upgrade(fmt: dict) -> dict:
    """An older save: "b" (bases and outs style in one) becomes bs + os, and "r" (result wording, with a combined "result" component that
    was the name plus the result) becomes the separate batter and result / result_full components."""
    out = {k: v for k, v in fmt.items() if k not in ("r", "b")}
    if "r" in fmt:
        res = "result_full" if fmt.get("r") == "label" else "result"
        lines = []
        for line in fmt.get("l") or []:
            new = []
            for cid in line if isinstance(line, list) else []:
                new += ["batter", res] if cid == "result" else [cid]
            lines.append(new)
        out["l"] = lines
    if "b" in fmt and "bs" not in out:
        out["bs"] = fmt["b"]   # an old "emoji" is no longer a choice, so it matches no swap below
    for opt, value, old, new in SWAPS:   # an old option value becomes the matching component
        if out.get(opt) == value:
            out["l"] = [[new if cid == old else cid for cid in line] if isinstance(line, list) else line for line in (out.get("l") or [])]
    for opt, *_ in SWAPS:
        out.pop(opt, None)
    return out


def normalize(fmt: dict) -> dict:
    """The layout with every option present and valid, keys in a fixed order (the editor compares these to find the active preset)."""
    fmt = upgrade(fmt)
    out = {"l": [line if isinstance(line, list) else [] for line in (fmt.get("l") or [])][:MAX_LINES]}
    for key, default in DEFAULTS.items():
        out[key] = fmt.get(key) if fmt.get(key) in CHOICES[key] else default
    return out


def _tenths(x: float) -> str:
    """One decimal place, rounded half away from zero by integer arithmetic so the JS port matches exactly."""
    n = int(abs(x) * 10 + 0.5)
    return f"{'-' if x < 0 and n else ''}{n // 10}.{n % 10}"


def _signed_pct(x: float) -> str:
    n = int(abs(x * 100) * 10 + 0.5)
    sign = "-" if x < 0 and n else "+"
    return f"{sign}{n // 10}.{n % 10}%"


def _pct(x: float) -> int:
    return int(min(1.0, max(0.0, x)) * 100 + 0.5)


def _bases(m: dict, style: str) -> str:
    obc = m.get("obc_after") or "000"        # 3rd 2nd 1st, '001' = runner on 1st
    if style == "words":
        on = [name for name, i in (("1st", 2), ("2nd", 1), ("3rd", 0)) if obc[i] == "1"]
        if not on:
            return "Bases empty"
        if len(on) == 3:
            return "Bases loaded"
        return ("Runner on " if len(on) == 1 else "Runners on ") + (on[0] if len(on) == 1 else f"{on[0]} and {on[1]}")
    return " ".join("◆" if obc[i] == "1" else "◇" for i in (0, 1, 2))


def _outs(m: dict) -> str:
    n = m.get("outs_after")
    if n is None:
        return ""
    return f"{n} out" + ("" if n == 1 else "s")


def _name(m: dict, key: str, style: str) -> str:
    """A player's name from the row's <key>_name, or <key>_last for the last-name style (full when the row has no last name)."""
    full = m.get(key + "_name") or ""
    return (m.get(key + "_last") or full) if style == "last" else full


def _people(m: dict, style: str) -> tuple[str, str]:
    """(batter or runner, "vs pitcher" or "vs catcher") with both names in one style, "full" or "last"."""
    if m["result"][:2] in ("SB", "CS"):
        ckey = "featured" if m.get("featured_side") == "fielding" else "counterpart"
        return (_name(m, "runner" if m.get("runner_name") else "batter", style),
                f"vs {_name(m, ckey, style)}" if m.get(ckey + "_name") else "")
    return (_name(m, "batter" if m.get("batter_name") else "featured", style),
            f"vs {_name(m, 'pitcher', style)}" if m.get("pitcher_name") else "")


def _homer(m: dict, count: bool = True) -> str:
    if m.get("obc_before") == "111":
        return "GRAND SLAM"
    return {1: "SOLO HOMER", 2: "2-RUN HOMER", 3: "3-RUN HOMER"}.get(m.get("runs"), "HOME RUN") if count else "HOME RUN"


def _prefixed(prefix: str, m: dict, count: bool = True) -> str:
    """WALK-OFF / GO-AHEAD / GAME-TYING plus what the play was; a result with no phrase gets "GO-AHEAD RUN" (a walk-off just "WALK-OFF")."""
    result = m.get("result")
    what = _homer(m, count) if result == "HR" else SCORE_PHRASE.get(result)
    if what:
        return f"{prefix} {what.removeprefix('RBI ')}"   # the prefix already says a run scored, and iOS cuts a title at about 23 characters
    return prefix if prefix == "WALK-OFF" else f"{prefix} RUN"


def _runner_of_note(m: dict) -> tuple[str, str] | None:
    """The run that matters, for a batting team that is tied or trailing after the play: (WINNING RUN / GO-AHEAD RUN / TYING RUN, where) with
    where = "3RD" / "2ND" / "1ST" for a runner on base or "PLATE" for the batter to come. d is the runs needed to tie, r the runners on base,
    counted from the front: the d-th is the tying run, the (d+1)-th the go-ahead run (the winning run for the home team in the last inning).
    On an inning-ending out the runners left on base (obc_before) are the ones that matter, and "at the plate" does not apply."""
    home, away = m.get("home_score"), m.get("away_score")
    if home is None or away is None:
        return None
    bottom = m.get("half") == "bottom"
    d = (away - home) if bottom else (home - away)   # runs the batting team needs to tie (negative: it leads)
    if d < 0:
        return None
    ending = m.get("outs_after") == 3
    obc = (m.get("obc_before") if ending else m.get("obc_after")) or "000"
    runners = [i for i in (0, 1, 2) if obc[i] == "1"]
    r = len(runners)
    last = bottom and (m.get("inning") or 0) >= LAST_INNING
    go = "WINNING RUN" if last else "GO-AHEAD RUN"
    if r >= d + 1:
        return go, BASE_NAME[runners[d]]
    if last and r == d:
        return (go, "PLATE") if not ending else (("TYING RUN", BASE_NAME[runners[d - 1]]) if d > 0 else None)
    if d > 0 and r == d:
        return "TYING RUN", BASE_NAME[runners[d - 1]]
    if d > 0 and r == d - 1:
        return "TYING RUN", "PLATE"
    return None


def mark_situation_repeats(game_rows: list[dict]) -> None:
    """Sets situation_repeat on each play of one game, in play order: true when the run of note (tying / go-ahead / winning run, and where) is
    the same as the one the last alert in this half inning already announced, so the alert should not say it a second time. A stake that
    no alert announced (the play before was not a key moment, or its title said something else) is not a repeat. The play that ends the
    inning is never a repeat (a stranded runner is news)."""
    announced, half = None, None
    for m in game_rows:
        if (m.get("inning"), m.get("half")) != half:
            announced, half = None, (m.get("inning"), m.get("half"))
        note = None if m.get("outs_after") == 3 else _runner_of_note(m)
        m["situation_repeat"] = bool(note and note == announced)
        if note and title(m) == _situation_title(m):
            announced = note
        elif note != announced:
            announced = None


def _held_out_title(m: dict) -> str:
    """What replaces a repeated situation title on an out: STRIKEOUT, RUNNER HELD / GROUNDOUT, RUNNERS HELD, or just the out with nobody on."""
    out = OUT_WORD[m["result"]]
    n = (m.get("obc_before") or "000").count("1")
    return out[1] if n == 0 else f"{out[0]}, RUNNER{'S' if n > 1 else ''} HELD"


def _situation_title(m: dict) -> str:
    """TYING RUN ON 3RD / GO-AHEAD RUN ON 1ST / WINNING RUN AT PLATE, or TYING RUN STRANDED when the inning ends with it on base."""
    note = _runner_of_note(m)
    if not note:
        return ""
    kind, where = note
    ending = m.get("outs_after") == 3
    if where == "PLATE":
        return "" if ending else f"{kind} AT PLATE"
    return f"{kind} STRANDED" if ending else f"{kind} ON {where}"   # iOS cuts a title at about 23 characters, so no base once stranded


def title(m: dict) -> str:
    """The alert's headline, "" when nothing applies. What happened comes first and the situation tags (HIGH LEVERAGE, BIG WPA) only fill in
    when nothing more specific does; the first rule that fits wins:
    walk-off, triple play, NOBLETIGER, grand slam, 0 diff, 500 diff, lead change (GO-AHEAD / GAME-TYING + the play, else LEAD CHANGE / TIED UP),
    bases-loaded strikeout (key moments only), bases loaded, double play, steal, a scoring play (home runs by run count, RBI hits, RUN SCORES),
    then for a play tagged high leverage or big WPA: a leadoff double or triple, the runner of note (TYING RUN ON 3RD, WINNING RUN AT THE
    PLATE, see _runner_of_note), an out with a runner in scoring position (K W/RISP, or STRIKEOUT STRANDS 3 when it ends the inning;
    only when the batting team leads or no run of note applies), HIGH LEVERAGE and BIG WPA."""
    tags = set(m.get("tags") or [])
    result = str(m.get("result") or "")
    scored = (m.get("runs") or 0) > 0 or "run_scored" in tags
    if "walk_off" in tags:
        return _prefixed("WALK-OFF", m, False)   # the run count is left off: WALK-OFF 3-RUN HOMER is long for a title
    if "triple_play" in tags:
        return "TRIPLE PLAY"
    if "noble_tiger" in tags:
        return "NOBLETIGER"
    if result == "HR" and m.get("obc_before") == "111":
        return "GRAND SLAM"
    if "zero_diff" in tags:
        return "0 DIFF"
    if "five_hundred_diff" in tags:
        return "500 DIFF"
    if "lead_change" in tags:
        tie = m.get("home_score") == m.get("away_score")   # the score after the play: level means the batting team tied it
        if scored:
            return _prefixed("GAME-TYING" if tie else "GO-AHEAD", m)
        return "TIED UP" if tie else "LEAD CHANGE"
    if result == "K" and m.get("obc_before") == "111" and m.get("is_key_moment"):
        return "BASES-LOADED K"
    if "bases_loaded" in tags:
        return "BASES LOADED"
    if "double_play" in tags:
        return "DOUBLE PLAY"
    if result[:2] == "SB" and "steal" in tags:
        return STEAL_TITLE.get(result, "STOLEN BASE")
    if result[:2] == "CS" and "steal" in tags:
        return "CAUGHT STEALING"
    if "steal" in tags:
        return "STEAL"
    if scored:
        if result == "HR":
            return _homer(m)
        what = SCORE_PHRASE.get(result)
        if not what:
            return "RUN SCORES"
        return "RBI " + what if what in BARE_PHRASE else "WALK-IN RUN" if what == "WALK" else what
    hl, wpa = "high_leverage" in tags, "wpa" in tags
    if hl or wpa:
        if m.get("is_half_inning_start") and result in ("2B", "2BWH", "3B"):   # the first batter of the half inning
            return "LEADOFF " + SCORE_PHRASE[result]
        if result in OUT_WORD:
            risp = (m.get("obc_before") or "000")[:2] != "00"   # a runner on 2nd or 3rd
            if m.get("outs_after") == 3:
                game_over = bool(m.get("batting_is_home")) and (m.get("inning") or 0) >= LAST_INNING and (m.get("home_score") or 0) <= (m.get("away_score") or 0)
                if risp and not game_over:
                    return f"{OUT_WORD[result][1]} STRANDS {(m.get('obc_before') or '').count('1')}"   # the inning ends with them on base
            elif risp and m.get("obc_after") == m.get("obc_before"):
                return f"{OUT_WORD[result][0]} W/RISP"   # the runners did not move, so the change is the out, not the situation
        situation = _situation_title(m)   # the tying / go-ahead / winning run: on base, at the plate, or stranded
        if situation and m.get("situation_repeat"):   # the same run of note as the play before: say what happened instead
            if result in OUT_WORD and m.get("obc_after") == m.get("obc_before"):
                return _held_out_title(m)
            situation = ""
        if situation:
            return situation
        if result in OUT_WORD and m.get("outs_after") == 3:
            return "INNING-ENDING " + OUT_WORD[result][1]
        if result in OUT_WORD and (m.get("obc_before") or "000")[:2] != "00":
            return f"{OUT_WORD[result][0]} W/RISP"
    if hl:
        return "HIGH LEVERAGE"
    if wpa:
        return "BIG WPA"
    return ""


def parts(m: dict, labels: dict, short: dict, f: dict) -> dict[str, str]:
    full, last = _people(m, "full"), _people(m, "last")
    names = m.get("scoring_names") or []   # last names only, so a big inning stays short
    scoring = "" if not names else (f"{names[0]} scores" if len(names) == 1 else f"{', '.join(names)} score")
    pitch, swing, diff = m.get("pitch"), m.get("swing"), m.get("diff")
    lev = m.get("leverage_after")   # leverage of the situation the play leaves behind
    if f["pv"] == "feat":
        abbr, wpa, after = m.get("featured_team_abbr"), m.get("featured_wpa"), m.get("featured_wp_after")
        before = None if after is None or wpa is None else after - wpa
    else:
        abbr, wpa, after, before = m.get("off_team_abbr"), m.get("wpa"), m.get("win_prob_after"), m.get("win_prob_before")
    wp = "" if after is None or not abbr else f"{abbr} WP {_pct(after)}%"
    wp_change = "" if after is None or not abbr else (f"{abbr} WP {_pct(before)}% → {_pct(after)}%" if before is not None else wp)
    return {
        "score": f'{m["away_team_abbr"]} {m["away_score"]} - {m["home_team_abbr"]} {m["home_score"]}',
        "inning": f'{"▲" if m["half"] == "top" else "▼"} {m["inning"]}',
        "batter": full[0],
        "batter_last": last[0],
        "result": (short or {}).get(m["result"], m["result"]),
        "result_full": (labels or {}).get(m["result"], m["result"]),
        "pitcher": full[1],
        "pitcher_last": last[1],
        "scoring": scoring,
        "bases": "" if m.get("outs_after") == 3 else _bases(m, "glyph"),   # the third out clears the bases: an empty diamond says nothing
        "bases_words": "" if m.get("outs_after") == 3 else _bases(m, "words"),
        "outs": _outs(m),
        "wpa": "" if wpa is None else f"WPA {_signed_pct(wpa)}",
        "lev": "" if lev is None else f"LI {_tenths(lev)}",
        "wp": wp,
        "wp_change": wp_change,
        "diff": (f"Pitch {pitch} · Swing {swing} · Diff {diff}" if pitch and swing and diff is not None
                 else f'Throw {m["throw_num"]} · Steal {m["steal_num"]} · Diff {diff}' if m.get("throw_num") and m.get("steal_num") and diff is not None else ""),   # a steal's diff is the throw against the steal roll
        "diff_short": (f"P {pitch} · S {swing} · D {diff}" if pitch and swing and diff is not None
                       else f'T {m["throw_num"]} · S {m["steal_num"]} · D {diff}' if m.get("throw_num") and m.get("steal_num") and diff is not None else ""),
        "tags": title(m),
    }


_ALIASES = (("GRAND SLAM", "HOME RUN"), ("HOMER", "HOME RUN"), ("SAC", "SACRIFICE"), ("K", "STRIKEOUT"))


def _words(text: str) -> set[str]:
    text = re.sub(r"\([^)]*\)", " ", text.upper())   # "Double Play (Run Scores)" is a double play
    for short, full in _ALIASES:
        text = re.sub(r"\b" + short + r"\b", full, text)
    return set(re.findall(r"[A-Z0-9]+", text))


def title_says_result(title: str, label: str) -> bool:
    """Whether the title already tells what the result label does (STOLEN BASE and Stolen Base, RBI SINGLE and Single, K W/RISP and
    Strikeout), so a layout that shows the title can leave the result out. A label that adds something (Infield Single under RBI SINGLE,
    Groundout, Runner Advances under RBI GROUNDOUT) is not covered: every word of the label must be in the title."""
    return bool(title and label and _words(label) <= _words(title))


def _sep(prev: str, cur: str) -> str:
    if prev == "score" and cur == "inning":
        return " "
    if prev in ("batter", "batter_last") and cur in ("result", "result_full", "pitcher", "pitcher_last"):
        return " "
    return " · "


def render(m: dict, fmt: dict, labels: dict, short: dict) -> tuple[str, str] | None:
    """(title, body) for this play in the subscriber's layout, or None when nothing is left to show (the caller then uses the default)."""
    f = normalize(fmt)
    p = parts(m, labels, short, f)
    if p["tags"] and any("tags" in line for line in f["l"]) and title_says_result(p["tags"], p["result_full"]):
        p["result"] = p["result_full"] = ""   # the layout shows the title and the title already says the result
    lines = []
    for line in f["l"]:
        groups: list[list] = [[]]   # an "or" splits the line into alternatives
        for cid in line:
            if cid == OR:
                groups.append([])
            else:
                groups[-1].append(cid)
        for group in groups:   # the first alternative with any text is the line; later ones are only a fallback
            out, prev = "", ""
            for cid in group:
                text = p.get(cid, "") if isinstance(cid, str) else ""
                if not text:
                    continue
                out += (_sep(prev, cid) if out else "") + text
                prev = cid
            if out:
                lines.append(out)
                break
    if not lines:
        return None
    return lines[0], "\n".join(lines[1:])
