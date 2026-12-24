"""Pitcher and Batter scouting - combined page with shared matchup setup."""
from __future__ import annotations
import pathlib
import sys
import time as _time
import streamlit as st
import numpy as np
import pandas as pd
import database as db
import manager_calc
import substitutions
import scouting_data
import glance
import glance_drag
import game_summary
import utils

# tools/ holds standalone CLI scripts, not an installed package - add it to
# sys.path the same way those scripts reach back to the repo root, so the
# pitch-likelihood model (fit once, offline, by
# tools/pitch_likelihood_calibrate.py) stays a single source of truth
# instead of being re-implemented here.
_TOOLS_DIR = str(pathlib.Path(__file__).resolve().parent.parent / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from pitch_likelihood_backtest import (
    Config, SIGNAL_BUILDERS, DEFAULT_WEIGHTS, _prepare_step, combine_signals, predict_combined, build_explain_export,
    recent_pitch_densities, COOLDOWN_LEAGUE_RATES, DELTA_COOLDOWN_LEAGUE_RATES, default_tables,
)

_dark_mode = st.context.theme.type == "dark"

# ── per-section timer (debug) ────────────────────────────────────────────────
# Add ?perf=1 to the page URL. Each _perf_mark("name") starts a section; the time
# until the next mark is charged to it, and the report at the bottom lists them.
# Server-side only: browser render time for big charts is not included. Marks inside
# an @st.fragment only update the report on the next full-page rerun.
_PERF_ON = str(st.query_params.get("perf", "")).lower() in ("1", "true", "on")
_perf_marks: list = []


def _perf_mark(name: str) -> None:
    if _PERF_ON:
        _perf_marks.append((name, _time.perf_counter()))


_perf_mark("Script start (imports, cached defs)")


def _perf_report() -> None:
    if not _PERF_ON or len(_perf_marks) < 2:
        return
    _perf_marks.append(("end", _time.perf_counter()))
    rows, by_tab, cur = [], {}, "Setup"
    for (nm, t0), (_, t1) in zip(_perf_marks, _perf_marks[1:]):
        if nm.startswith("Tab: "):
            cur = nm[5:]
        rows.append({"Section": nm, "Seconds": round(t1 - t0, 3)})
        by_tab[cur] = by_tab.get(cur, 0.0) + (t1 - t0)
    with st.expander("Perf: server time per section (this run)", expanded=True):
        st.caption(f"Total {_perf_marks[-1][1] - _perf_marks[0][1]:.2f}s. By tab: "
                   + ", ".join(f"{k} {v:.2f}s" for k, v in sorted(by_tab.items(), key=lambda kv: -kv[1])))
        st.dataframe(pd.DataFrame(rows).sort_values("Seconds", ascending=False).head(25),
                     hide_index=True, use_container_width=True)


@st.cache_data(show_spinner=False)
def _pitch_likelihood_prediction(df_hist: pd.DataFrame, sigma: float, pitch_width: int,
                                  cooldown_radius: float, leverage_width: float,
                                  min_effective_n: float, weights: dict,
                                  delta_cooldown_radius: float = 50.0,
                                  live_inning: int | None = None, live_half: str | None = None,
                                  live_outs: int | None = None, live_obc: str | None = None,
                                  live_away_score: int | None = None,
                                  live_home_score: int | None = None) -> dict | None:
    """Combined pitch-likelihood prediction as of the end of df_hist - a
    live/current-state read, not a backtest replay of a specific past pitch.

    live_inning/live_half/live_outs/live_obc/live_away_score/live_home_score:
    the CURRENTLY loaded matchup's own prospective pre-play game state (same
    session-state the Context Filters section's own live Leverage caption
    reads) - when given, a synthetic target_row is built from them and
    passed through, activating the leverage signal here too, the same way a
    real historical pitch's own row already does for the as-of-a-past-pitch
    view. When live_inning/live_half are None (no matchup loaded at all),
    target_row stays None and leverage simply sits out, same as before.

    Cached on df_hist's own content (plus the config), so this is a free
    cache hit whenever nothing about the pitcher's history, these settings,
    or the live game state has changed, and a correct cache MISS the moment
    load_pitcher_plays' own TTL expires and returns fresh rows - no separate
    invalidation logic needed. Returns None if there's not enough history
    yet (<2 pitches)."""
    cfg = Config(sigma=sigma, min_effective_n=min_effective_n, pitch_width=pitch_width,
                 cooldown_radius=cooldown_radius, leverage_width=leverage_width,
                 delta_cooldown_radius=delta_cooldown_radius, weights=weights)
    builders = list(SIGNAL_BUILDERS.values())
    target_row = None
    if live_inning is not None and live_half is not None:
        target_row = pd.Series({
            "inning": live_inning, "half": live_half, "outs": live_outs or 0,
            "obc": live_obc or "000", "away_score": live_away_score or 0,
            "home_score": live_home_score or 0,
        })
    state, baseline, signals = _prepare_step(df_hist, builders, cfg, target_row=target_row)
    if state is None or not signals:
        return None
    combined = predict_combined(df_hist, baseline, signals, state, cfg, target_row=target_row)
    return {
        "state": state,
        "baseline": baseline,
        "signals": [{"name": s.name, "n_eff": s.n_eff, "density": s.density} for s in signals],
        "combined": combined,
    }


@st.cache_data(show_spinner=False)
def _pitch_likelihood_explain(df_full: pd.DataFrame, pitcher: str, cur_id, sigma: float, pitch_width: int,
                               cooldown_radius: float, leverage_width: float, min_effective_n: float,
                               weights: dict, delta_cooldown_radius: float = 50.0) -> dict | None:
    """As-of-a-specific-past-pitch counterpart to _pitch_likelihood_prediction -
    reuses build_explain_export (the same export the Pitch Signal Autopsy
    artifact's data.json comes from) so this view and that artifact can never
    drift apart on what "frozen history" means. df_full is NOT pre-truncated -
    build_explain_export does its own df[df['id'] < cur_id] cut internally, so
    passing the full (season/team-filtered) history lets it find cur_id's row
    and freeze everything strictly before it.

    Unlike the live view (target_row=None), this ALSO activates the leverage
    signal - target_row supplies the real pre-play game state at that pitch,
    which the live "as of right now" view has no upcoming pitch to read it
    from - and the result carries the real actual/logloss/pit fields for
    grading, since the outcome is already known here.

    Returns None if cur_id has no matching pitch row, or if fewer than 2
    pitches preceded it (not enough history for build_state)."""
    cfg = Config(sigma=sigma, min_effective_n=min_effective_n, pitch_width=pitch_width,
                 cooldown_radius=cooldown_radius, leverage_width=leverage_width,
                 delta_cooldown_radius=delta_cooldown_radius, weights=weights)
    return build_explain_export(df_full, pitcher, cur_id, cfg, active_signals=None)


@st.cache_data(show_spinner=False)
def _recent_pitch_densities_cached(df_hist: pd.DataFrame, n: int, sigma: float, pitch_width: int,
                                    cooldown_radius: float, leverage_width: float, min_effective_n: float,
                                    weights: dict, delta_cooldown_radius: float = 50.0) -> list[dict]:
    """Cached wrapper around recent_pitch_densities - the expensive part
    (walking the last n pitches, each against nearly its full preceding
    history) of the Suggested-Swing Backtest below. df_hist is whatever this
    tab's own df_p currently resolves to (already truncated to before a
    loaded historical play, same as every other section on this tab, if one
    is loaded) - this function does its own last-n walk from there, same
    "pass the scope this tab is already using" convention as the live
    pitch-likelihood prediction above."""
    cfg = Config(sigma=sigma, min_effective_n=min_effective_n, pitch_width=pitch_width,
                 cooldown_radius=cooldown_radius, leverage_width=leverage_width,
                 delta_cooldown_radius=delta_cooldown_radius, weights=weights)
    return recent_pitch_densities(df_hist, cfg, n)


@st.cache_data(show_spinner=False)
def _dot_color_df_cached(df: pd.DataFrame, color_by: str | None) -> pd.DataFrame:
    """utils.add_dot_color_columns, cached on the history's own content (the
    leverage column is a per-row calc)."""
    return utils.add_dot_color_columns(df, color_by)


@st.cache_data(show_spinner=False)
def _cooldown_lag_profile_cached(df: pd.DataFrame, value_col: str) -> dict:
    """utils.cooldown_lag_profile, cached on the history's own content (the
    bootstrap band is the slow part)."""
    return utils.cooldown_lag_profile(df, value_col)


def _render_cooldown_lag_view(df: pd.DataFrame, value_col: str, domain: str, key_prefix: str,
                               is_mobile: bool) -> None:
    """Cooldown sections' "Distance by lag" view: per result category, the
    average circular distance from the trigger value at each of the next 15
    pitches (mean + bootstrap band, median, own-history null, league mean),
    plus an all-categories overlay. No bucket size - it doesn't use a radius."""
    st.caption(
        "Average circular distance (0-500) between the pitch that got the result and each of the "
        "next 15 pitches. Dotted line = what the same triggers would average if the following "
        "pitches were random draws from this pitcher's own history; below it means pulled toward "
        "the trigger, above it means pushed away. Shaded band = bootstrap 95% range for the mean.")
    profiles = _cooldown_lag_profile_cached(df, value_col) if not df.empty else {}
    if not profiles:
        st.caption("Not enough history to compute distance by lag.")
        return
    league = utils.cooldown_league_lag_profile(domain) or {}
    signed = domain == "delta"
    n_cols = 1 if is_mobile else 2
    cols = st.columns(n_cols)
    shown = [c for c in utils.SEQ_RESULT_CATEGORIES if c in profiles]
    # One zoomed y-window shared by every category chart (and the overlay).
    y_range = utils.cooldown_lag_y_range({c: profiles[c] for c in shown}, league)
    for i, cat in enumerate(shown):
        with cols[i % n_cols]:
            st.plotly_chart(
                utils.cooldown_lag_distance_chart(profiles[cat], title=cat, league=league.get(cat), signed=signed,
                                                  y_range=y_range),
                width="stretch", config={"displayModeBar": False}, key=f"{key_prefix}_{cat}",
            )
    st.markdown("**All Categories**")
    st.plotly_chart(
        utils.cooldown_lag_overlay_chart({c: profiles[c] for c in shown}, y_range=y_range),
        width="stretch", config={"displayModeBar": False}, key=f"{key_prefix}_overlay",
    )


_MLN_QS_SHEET_ID = "1NQ4l0EjwFYVdIjlYIkycYfuWw_jdZKiWsNURTcTy4AA"
_MLN_QS_SEASON   = 13

_MLN_QS_GAMES_COLS = {
    "game_code", "game_id_short", "league", "game_type", "season", "session_number",
    "away_team", "home_team",
    "away_score", "home_score", "win_team", "loss_team",
    "umpire",
    "winning_pitcher", "losing_pitcher", "save_pitcher",
    "hold_1", "hold_2",
    "player_of_game",
    "honorable_mention_1", "honorable_mention_2", "honorable_mention_3",
    "start_time", "end_time",
    "last_play", "last_inning", "last_result",
    "division", "archive_sheet_id",
    "sheet_url", "link",
}


def _qs_mln_games() -> tuple[int, list[str]]:
    games = utils.read_mln_games_from_sheet(_MLN_QS_SHEET_ID)
    if not games:
        return 0, ["No games found in the MLN Games tab."]
    abbrev_to_full = utils.read_mln_team_abbrev_lookup(_MLN_QS_SHEET_ID)
    for g in games:
        g["away_team"] = abbrev_to_full.get(g["away_team"], g["away_team"])
        g["home_team"] = abbrev_to_full.get(g["home_team"], g["home_team"])
        a_scr, h_scr = g.get("away_score"), g.get("home_score")
        if a_scr is not None and h_scr is not None:
            if a_scr > h_scr:
                g["win_team"], g["loss_team"] = g["away_team"], g["home_team"]
            elif h_scr > a_scr:
                g["win_team"], g["loss_team"] = g["home_team"], g["away_team"]
        g["archive_sheet_id"] = _MLN_QS_SHEET_ID
        g["game_type"] = "live"
    games = [{k: v for k, v in g.items() if k in _MLN_QS_GAMES_COLS} for g in games]
    try:
        n = db.bulk_upsert_games(games)
        return n, []
    except Exception as e:
        return 0, [str(e)]


def _qs_mln_plays() -> tuple[int, list[str]]:
    from concurrent.futures import ThreadPoolExecutor
    # These five reads are independent - fetch them concurrently instead of serially.
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_plays   = ex.submit(utils.read_mln_plays_from_sheet, _MLN_QS_SHEET_ID, tab="Plays (Raw)")
        f_games   = ex.submit(db.get_games)
        f_teams   = ex.submit(db.get_mln_teams_for_lookup)
        f_players = ex.submit(db.get_mln_players_for_lookup)
        f_have_pn = ex.submit(db.get_existing_play_nums, "MLN")
    plays        = f_plays.result()
    all_games    = f_games.result()
    mln_teams    = f_teams.result()
    mln_players  = f_players.result()
    # Incremental sync: upsert only plays whose play_num isn't already stored.
    # Membership (not a max) so gaps / out-of-order play numbers can't skip a new
    # play. A full re-upsert (for corrections to already-synced plays) is done
    # from the MLN buttons on the Sync Data tab, which upsert every play.
    existing_pns = f_have_pn.result()

    if not plays:
        return 0, ["No plays found in the MLN Plays (Raw) tab."]
    game_code_to_id = {str(g["game_code"]).strip(): g["id"] for g in all_games if g.get("game_code") and g.get("id")}
    mln_game_codes_in_db = sorted(
        str(g["game_code"]).strip() for g in all_games if g.get("league") == "MLN" and g.get("game_code")
    )
    play_game_codes = sorted({p["game_code"] for p in plays})
    if not mln_game_codes_in_db:
        return 0, [
            f"No MLN games found in database - sync MLN Games first. "
            f"Plays expect game codes like: {play_game_codes[:5]}"
        ]
    missing = sorted(set(play_game_codes) - set(mln_game_codes_in_db))
    diag = (
        [
            f"DB has {len(mln_game_codes_in_db)} MLN game(s) e.g. {mln_game_codes_in_db[:5]}",
            f"Plays expect {len(play_game_codes)} game(s) e.g. {play_game_codes[:5]}",
            f"{len(missing)} game code(s) missing from DB e.g. {missing[:5]}",
        ]
        if missing
        else []
    )

    team_id_to_full = {t["team_id"]: t["full_team"] for t in mln_teams if t.get("team_id") and t.get("full_team")}
    sid_to_name = {p["s_id"]: p["name"] for p in mln_players if p.get("s_id") and p.get("name")}

    plays_sorted = sorted(plays, key=lambda p: p["play_num"])
    seen_inn:     dict[str, set] = {}
    seen_pitcher: dict[str, set] = {}
    outs_tracker: dict[tuple, int] = {}
    errors: list[str] = []
    rows:   list[dict] = []

    for play in plays_sorted:
        gc = play["game_code"]
        season = _MLN_QS_SEASON or play.get("season") or (int(gc[:2]) if gc and len(gc) >= 2 and gc[:2].isdigit() else None)
        game_db_id = game_code_to_id.get(gc)
        if not game_db_id:
            errors.append(f"Play {play['play_num']}: game {gc} not found - sync MLN Games first.")
            continue

        def _sid(pid):
            return f"{season}_{pid}" if season and pid else None

        pitcher_sid = _sid(play.get("pitcher_id"))
        batter_sid  = _sid(play.get("batter_id"))
        catcher_sid = _sid(play.get("catcher_id"))
        runner_sid  = _sid(play.get("runner_id"))

        pitcher_name = sid_to_name.get(pitcher_sid, "") if pitcher_sid else ""
        batter_name  = sid_to_name.get(batter_sid,  "") if batter_sid  else ""
        catcher_name = sid_to_name.get(catcher_sid)     if catcher_sid else None
        runner_name  = sid_to_name.get(runner_sid)      if runner_sid  else None

        away_full = team_id_to_full.get(play.get("away") or "", play.get("away") or "")
        home_full = team_id_to_full.get(play.get("home") or "", play.get("home") or "")
        if play["half"] == "top":
            off_team, def_team = away_full, home_full
        else:
            off_team, def_team = home_full, away_full

        pitch, swing = play.get("pitch"), play.get("swing")
        diff = utils.circular_diff(int(pitch), int(swing)) if pitch is not None and swing is not None else None

        inn_key = (gc, play["inning"], play["half"])
        if inn_key not in outs_tracker:
            outs_tracker[inn_key] = 0
        outs = outs_tracker[inn_key]
        outs_tracker[inn_key] = min(3, outs + utils.outs_added(play.get("result") or ""))

        fp_inn_key = (play["inning"], play["half"])
        is_fp_inn = fp_inn_key not in seen_inn.setdefault(gc, set())
        is_fp_app = pitcher_name not in seen_pitcher.setdefault(gc, set())
        seen_inn[gc].add(fp_inn_key)
        if pitcher_name:
            seen_pitcher[gc].add(pitcher_name)

        rows.append({
            **{k: v for k, v in play.items()
               if k not in ("game_code", "away", "home") and not k.startswith("_")},
            "game_code":    gc,
            "season":       season,
            "game_type":    "live",
            "game_id":      game_db_id,
            "away":         play.get("away"),
            "home":         play.get("home"),
            "pitcher_name": pitcher_name,
            "batter_name":  batter_name,
            "catcher_name": catcher_name,
            "runner_name":  runner_name,
            "off_team":     off_team,
            "def_team":     def_team,
            "diff":         diff,
            "outs":         outs,
            "is_fp_inn":    is_fp_inn,
            "is_fp_app":    is_fp_app,
        })

    if not rows:
        return 0, diag + errors
    # Trackers (outs, first-pitch flags) were computed over every play above; now
    # keep only plays not already stored (genuinely new ones).
    rows = [r for r in rows if r["play_num"] not in existing_pns]
    if not rows:
        return 0, diag + errors
    rows = list({(r["play_num"], r.get("league", "MLN")): r for r in rows}.values())
    try:
        n = db.bulk_upsert_mln_plays(rows)
        return n, diag + errors
    except Exception as e:
        return 0, diag + errors + [str(e)]


# Detect narrow viewport (mobile) for responsive hint chart layout
_ua = st.context.headers.get("user-agent", "").lower()
_is_mobile = any(k in _ua for k in ("mobile", "android", "iphone", "ipad", "silk"))

def _run_mln_sync() -> None:
    with st.spinner("Syncing MLN Games then Plays..."):
        _qs_gn, _qs_gerrs = _qs_mln_games()
        _qs_pn, _qs_perrs = _qs_mln_plays()
    st.session_state["_sync_msg"] = f"MLN - Games: {_qs_gn} · Plays: {_qs_pn}"
    _qs_all_errs = _qs_gerrs + _qs_perrs
    if _qs_all_errs:
        st.session_state["_sync_errors"] = _qs_all_errs
    # Version-keyed invalidation: bump _data_v (threaded into every play/game
    # loader) instead of st.cache_data.clear(), which needlessly nuked the
    # players/teams/CSV caches that a plays sync never touches.
    st.session_state["_data_v"] = st.session_state.get("_data_v", 0) + 1
    st.session_state.pop("_auto_fetch_done", None)
    st.session_state.pop("pred_result_ranges", None)
    st.rerun()


_title_col, _qs_btn_col = st.columns([5, 1], vertical_alignment="bottom")
with _title_col:
    st.title("Scouting")
with _qs_btn_col:
    if st.button(
        "Sync MLN", key="qs_mln_all", use_container_width=True,
        help="Adds new MLN plays. For a full re-upsert (e.g. after correcting an "
             "already-synced play), use the MLN buttons on the Sync Data tab.",
    ):
        _run_mln_sync()

# Seed radio state once from DB-backed preference so index never fights the widget
if "scouting_view_radio" not in st.session_state:
    _stored = st.session_state.get("scouting_view", "complex")
    st.session_state["scouting_view_radio"] = "Complex" if _stored == "complex" else "Simple"

_view_sel = st.radio(
    "Scouting View", ["Complex", "Simple"],
    horizontal=True, key="scouting_view_radio",
)
_new_view = _view_sel.lower()
if _new_view != st.session_state.get("scouting_view", "complex"):
    st.session_state["scouting_view"] = _new_view
    _uid = st.session_state.get("user_id")
    if _uid:
        try:
            db.upsert_user_preferences(_uid, _new_view)
        except Exception:
            pass
_simple_mode = _new_view == "simple"

_perf_mark("MLN quick sync")
# ── MLN quick sync ───────────────────────────────────────────────────────────
if "_sync_msg" in st.session_state:
    st.success(st.session_state.pop("_sync_msg"))
if "_sync_errors" in st.session_state:
    _errs_disp = st.session_state.pop("_sync_errors")
    with st.expander(f"{len(_errs_disp)} issue(s)"):
        for _m in _errs_disp[:30]:
            st.caption(_m)

st.divider()

_perf_mark("Data loaders")
# ── data ─────────────────────────────────────────────────────────────────────

@st.cache_data(ttl=3600)
def _load_pitcher_plays(pitcher_name: str, leagues: tuple[str, ...], data_v: int = 0) -> pd.DataFrame:
    return scouting_data.load_pitcher_plays(pitcher_name, leagues, data_v)

@st.cache_data(ttl=3600)
def _load_pitcher_stoplights(pitcher_name: str, leagues: tuple[str, ...], data_v: int,
                             window_n: int, hz_bkt: int, dd_bkt: int, dd2_bkt: int, sig: tuple) -> dict:
    df = _load_pitcher_plays(pitcher_name, leagues, data_v)
    return utils.scouting_recency_states(df, "pitch", window_n, hz_bkt, dd_bkt, dd2_bkt)

@st.cache_data(ttl=3600)
def _load_pitcher_stoplight_detail(pitcher_name: str, leagues: tuple[str, ...], data_v: int,
                                   signal: str, window_n: int, hz_bkt: int, dd_bkt: int,
                                   dd2_bkt: int, sig: tuple) -> dict:
    df = _load_pitcher_plays(pitcher_name, leagues, data_v)
    return utils.scouting_recency_detail(df, "pitch", signal, window_n, hz_bkt, dd_bkt, dd2_bkt)

_OBP_STOPLIGHT_SIGNALS = ["OBP recent pitch", "OBP recent Δ", "OBP recent Δ²"]
_STOPLIGHT_ORDER = _OBP_STOPLIGHT_SIGNALS + [
                    "2-pitch seq", "3-pitch seq", "2-Δ seq", "3-Δ seq", "2-Δ² seq", "3-Δ² seq",
                    "Prior diff → Δ", "Prior result → Δ", "Result seq → Δ",
                    "Outs", "Base state", "1st pitch appearance", "1st pitch inning",
                    "Between-Game Δ", "Between-Inning Δ"]
_STOPLIGHT_DOT = {"green": "🟢", "yellow": "🟡", "red": "🔴", None: "⚪"}

def _obp_widths_dict(widths_key: tuple) -> dict:
    # widths_key = (hz_follow, dd, dd2) -> per-kind bucket width for obp_recency_*.
    return {"pitch": int(widths_key[0]), "delta": int(widths_key[1]), "delta2": int(widths_key[2])}

@st.cache_data(ttl=3600)
def _load_pitcher_obp_stoplights(pitcher_name: str, leagues: tuple[str, ...], data_v: int,
                                 window_n: int, ranges_key: tuple, rel_key: tuple,
                                 widths_key: tuple, sig: tuple) -> dict:
    df = _load_pitcher_plays(pitcher_name, leagues, data_v)
    return utils.obp_recency_states(df, "pitch", window_n, [list(r) for r in ranges_key],
                                    rel_key, _obp_widths_dict(widths_key))

@st.cache_data(ttl=3600)
def _load_pitcher_obp_stoplight_detail(pitcher_name: str, leagues: tuple[str, ...], data_v: int,
                                       signal: str, window_n: int, ranges_key: tuple,
                                       rel_key: tuple, widths_key: tuple, sig: tuple) -> dict:
    df = _load_pitcher_plays(pitcher_name, leagues, data_v)
    return utils.obp_recency_detail(df, "pitch", signal, window_n, [list(r) for r in ranges_key],
                                    rel_key, _obp_widths_dict(widths_key))

def _stoplight_inspector(pitcher_name, leagues, data_v, window_n, hz_bkt, dd_bkt, dd2_bkt,
                         ranges_key, rel_key, widths_key, states, order):
    """Debug/tuning view: per-indication summary, a per-pitch probability trend
    line, and the per-pitch drill-down table. Not an @st.fragment on purpose - a
    fragment nested inside st.tabs breaks tab hiding on rerun (dumps every tab's
    panel into one list); the selectbox triggers a normal rerun, kept cheap by the
    cached loaders."""
    def _votes_str(_st):
        _v = _st.get("votes") or {}
        return f"{_v.get('scouting', 0)} / {_v.get('neutral', 0)} / {_v.get('anti', 0)}"

    def _vs_base(_st):
        _r = _st.get("rel")
        return f"{(_r - 1) * 100:+.0f}%" if _r is not None else None
    _summary = [{
        "Signal": _s,
        "State": _STOPLIGHT_DOT.get(states.get(_s, {}).get("state")),
        "🟢 🟡 🔴": _votes_str(states.get(_s, {})),
        "Prob vs base": _vs_base(states.get(_s, {})),
        "n": states.get(_s, {}).get("n_scored", 0),
    } for _s in order]
    st.dataframe(pd.DataFrame(_summary), hide_index=True, use_container_width=True)

    _avail = [s for s in order if states.get(s, {}).get("n_scored", 0) > 0]
    if not _avail:
        st.caption("No scored events yet for any indication.")
        return
    _sel = st.selectbox("Indication", _avail, key="insp_signal_p")
    _is_obp = _sel in _OBP_STOPLIGHT_SIGNALS
    if _is_obp:
        _d = _load_pitcher_obp_stoplight_detail(pitcher_name, leagues, data_v, _sel,
                                                window_n, ranges_key, rel_key, widths_key,
                                                utils.scouting_cache_sig())
    else:
        _d = _load_pitcher_stoplight_detail(pitcher_name, leagues, data_v, _sel,
                                            window_n, hz_bkt, dd_bkt, dd2_bkt, utils.scouting_cache_sig())
    _rows = _d["rows"]
    if not _rows:
        st.caption("No scored pitches for this indication.")
        return

    _base = 100.0 / _d["k"] if _d["k"] else 0.0
    if _d["n_scored"] >= utils.MIN_SCORED:
        _v = _d["votes"]
        if _is_obp:
            _tail = (f"standard-width baseline {_base:.0f}% (k={_d['k']}); "
                     "edge-bucket points show their true base in hover/table")
        else:
            _tail = f"random baseline {_base:.0f}% (k={_d['k']})"
        st.caption(
            f"last {window_n}:  scouting {_v['scouting']} · neutral {_v['neutral']} · anti {_v['anti']}"
            f"  ->  {(_d['state'] or 'n/a').upper()}   ·   {_d['n_scored']} career events, "
            f"{_tail}"
        )
    else:
        st.caption(f"{_d['n_scored']} career events (< {utils.MIN_SCORED} needed for a light)")

    st.plotly_chart(utils.scouting_recency_linechart(_d),
                    use_container_width=True, config={"displayModeBar": False})

    _CLS_LABEL = {"scouting": "Scouting", "neutral": "Neutral", "anti": "Anti"}
    _CLS_BG = {"scouting": "rgba(46,125,50,0.35)", "neutral": "rgba(249,168,37,0.28)",
               "anti": "rgba(198,40,40,0.35)"}
    _has_p0 = bool(_rows) and ("p0" in _rows[0])
    _disp, _meta = [], []
    for _r in reversed(_rows):
        _row = {
            "Game": _r.get("game"),
            "Pitch": _r["pitch_val"],
            "Swing": _r.get("swing_val"),
            "Diff": _r.get("diff_val"),
            "Context": _r["ctx_label"],
            "Observed": _r["obs_label"],
            "Prob %": _r["p_obs"] * 100,
        }
        if _has_p0:
            _row["Base %"] = _r["p0"] * 100
            _row["Ratio"] = _r["p_obs"] / _r["p0"] if _r["p0"] else 0.0
        _row["Score"] = _r["score"]
        _row["Class"] = _CLS_LABEL.get(_r["cls"], _r["cls"])
        _disp.append(_row)
        _meta.append((_r["in_window"], _CLS_BG.get(_r["cls"])))
    _tdf = pd.DataFrame(_disp)

    def _highlight(_df):
        _styles = pd.DataFrame("", index=_df.index, columns=_df.columns)
        for _i, (_inw, _bg) in enumerate(_meta):
            if _inw and _bg:
                _styles.iloc[_i, :] = f"background-color: {_bg}"
        return _styles

    _fmt = {"Prob %": "{:.1f}", "Score": "{:.2f}"}
    if _has_p0:
        _fmt.update({"Base %": "{:.1f}", "Ratio": "{:.2f}x"})
    st.dataframe(
        _tdf.style.apply(_highlight, axis=None).format(_fmt),
        hide_index=True, use_container_width=True, height=320)

@st.cache_data(ttl=3600)
def _load_batter_plays(batter_name: str, leagues: tuple[str, ...], data_v: int = 0) -> pd.DataFrame:
    return scouting_data.load_batter_plays(batter_name, leagues, data_v)

@st.cache_data(ttl=3600)
def _load_catcher_plays(catcher_name: str, leagues: tuple[str, ...], data_v: int = 0) -> pd.DataFrame:
    return scouting_data.load_catcher_plays(catcher_name, leagues, data_v)

@st.cache_data(ttl=3600)
def _load_team_offense_plays(team_name: str, leagues: tuple[str, ...], data_v: int = 0) -> pd.DataFrame:
    raw = db.get_plays_for_team_offense(team_name, list(leagues) if leagues else None)
    return utils.enrich_df(utils.flatten_games(raw)) if raw else pd.DataFrame()

@st.cache_data(ttl=60)
def _load_sheet_lineups(sheet_url: str) -> dict:
    """Current lineups ({team: [{order, name, pos}]}) off the pulled-in game sheet; short TTL since subs change them."""
    return substitutions.fetch_sheet_context(sheet_url)["lineups"]

@st.cache_data(ttl=3600)
def _load_all_games(data_v: int = 0) -> list:
    return db.get_games()

@st.cache_data(ttl=3600)
def _load_scrimmage_plays() -> pd.DataFrame:
    raw = db.get_all_scrimmage_plays()
    return utils.enrich_df(utils.flatten_games(raw)) if raw else pd.DataFrame()

@st.cache_data(ttl=3600)
def _load_scrimmage_catcher_plays() -> pd.DataFrame:
    # enrich_df (behind _load_scrimmage_plays) drops Steal rows, so the Catcher
    # tab needs its own scrimmage load through enrich_catcher_df instead.
    raw = db.get_all_scrimmage_plays()
    return utils.enrich_catcher_df(utils.flatten_games(raw)) if raw else pd.DataFrame()

@st.cache_data(ttl=3600)
def _load_all_players() -> list:
    return scouting_data.load_all_players()

@st.cache_data(ttl=3600)
def _player_dir() -> dict:
    return scouting_data.player_dir()

@st.cache_data(ttl=3600)
def _load_all_teams_data() -> list:
    return db.get_all_teams()

@st.cache_data(ttl=3600)
def _load_run_lookup(_v: int = 3) -> dict:
    # (result, before_obc, outs) -> (runs, new_obc, nout_after)
    return utils.load_run_lookup_from_csv("import_BRC.csv")

def _load_pitcher_stats() -> pd.DataFrame:
    return scouting_data.load_pitcher_stats()

def _load_ma_percentiles() -> dict:
    return scouting_data.load_ma_percentiles()

@st.cache_data(ttl=60)
def _load_game_plays(game_id: int, data_v: int = 0) -> list[dict]:
    return db.get_plays_for_game(game_id)

_perf_mark("Selectors")
# ── selectors (shown before any data load) ───────────────────────────────────

with st.expander("Data Source & League", expanded=False):
    _source_label = st.radio(
        "Data source", ["Real Games", "Scrimmages", "All"],
        horizontal=True, key="scouting_source",
    )
    _source_key = {"Real Games": "real", "Scrimmages": "scrimmage", "All": "all"}[_source_label]

    _sel_leagues: list[str] = []
    if _source_key in ("real", "all"):
        _sel_leagues = st.multiselect(
            "League", ["RLN", "MLN"], default=["RLN", "MLN"], key="scouting_league",
        )
    else:
        _sel_leagues = []

_leagues_tuple: tuple[str, ...] = tuple(sorted(_sel_leagues))

_perf_mark("Metadata")
# ── lightweight metadata (always loaded) ─────────────────────────────────────

all_games_meta = _load_all_games(st.session_state.get("_data_v", 0))
_meta_seasons   = sorted({g["season"] for g in all_games_meta if g.get("season")}, reverse=True)
_meta_def_teams = sorted({t for g in all_games_meta for t in (g.get("home_team") or "", g.get("away_team") or "") if t})

# Scrimmage plays are a small table - still load in full when selected
_scrimmage_df: pd.DataFrame = pd.DataFrame()
if _source_key in ("scrimmage", "all"):
    _scrimmage_df = _load_scrimmage_plays()

_all_players      = _load_all_players()
# Sort by season ascending so later seasons overwrite earlier ones in the name dict
_players_by_season   = sorted(_all_players, key=lambda p: p.get("season") or 0)
_pbyn                = {p["name"]: p for p in _players_by_season if p.get("name")}
# Group by the shared player_id so a human appears once, under their most-recent
# name. name_to_pid maps any name (incl. old ones) -> the human's id.
_dir                 = _player_dir()
_name_to_pid         = _dir["name_to_pid"]
_pid_recent_name     = _dir["pid_to_name"]
_pid_recent_row      = _dir["pid_to_row"]
_names_no_pid        = {p["name"] for p in _all_players if p.get("name") and not p.get("player_id")}
_all_player_names    = sorted(set(_pid_recent_name.values()) | _names_no_pid)
# Season-aware lookups for historical play import
_p_by_sid = {p["s_id"]: p for p in _all_players if p.get("s_id")}
_p_by_pid = {str(pid): row for pid, row in _pid_recent_row.items()}

# Build abbrev -> full team name from DB; latest season overwrites earlier for same
# abbrev. team_name only holds the nickname (e.g. "Kitties") - name/full_team hold
# the full "City Nickname" form that plays.def_team/off_team actually store.
_teams_by_season     = sorted(_load_all_teams_data(), key=lambda t: t.get("season") or 0)
_abbrev_to_team_name = {
    t["abbrev"]: (t.get("name") or t.get("full_team") or t.get("team_name") or t["abbrev"])
    for t in _teams_by_season if t.get("abbrev")
}
_team_name_to_abbrev = {v: k for k, v in _abbrev_to_team_name.items()}
_all_teams           = sorted({
    _abbrev_to_team_name.get(p.get("team", ""), p.get("team", "?"))
    for p in _all_players if p.get("team")
})

@st.cache_data(ttl=3600)
def _load_team_hex() -> dict[str, str]:
    result: dict[str, str] = {}
    for t in db.get_all_teams():
        hex_c = t.get("primary_hex") or ""
        if not hex_c:
            continue
        if not hex_c.startswith("#"):
            hex_c = "#" + hex_c
        for key in ("full_team", "team_name"):
            n = t.get(key) or ""
            if n:
                result[n] = hex_c
    return result

_team_hex_map = _load_team_hex()

# ── shared helpers ────────────────────────────────────────────────────────────

def _players_for_team(team_display: str) -> list[str]:
    if team_display == "All":
        return _all_player_names
    abbrev = _team_name_to_abbrev.get(team_display, team_display)
    # One most-recent name per human whose current (most-recent) team is abbrev,
    # plus any legacy players without a player_id on that team.
    names = {_pid_recent_name[pid] for pid, row in _pid_recent_row.items()
             if row.get("team") == abbrev}
    names |= {p["name"] for p in _all_players
              if p.get("name") and not p.get("player_id") and p.get("team") == abbrev}
    return sorted(names)

def _stat(p: dict, key: str, default: int = 3) -> int:
    v = p.get(key)
    return int(v) if v is not None else default

def _hand(p: dict) -> str:
    h = str(p.get("hand", "R")).upper()
    return h if h in ("L", "R", "S") else "R"

_hand_opts   = ["R", "L", "S"]
_runner_opts = ["Empty"] + list(_all_player_names)
_pid_to_name = {str(pid): nm for pid, nm in _pid_recent_name.items()}

# ── session-state defaults ────────────────────────────────────────────────────

_DEFS = {
    "pred_calc_p_team":"All","pred_calc_p_name":"-- Manual --",
    "pred_calc_p_hand":"R","pred_calc_p_mov":3,"pred_calc_p_cmd":3,"pred_calc_p_vel":3,"pred_calc_p_awr":3,
    "pred_calc_b_team":"All","pred_calc_b_name":"-- Manual --",
    "pred_calc_b_hand":"R","pred_calc_b_con":3,"pred_calc_b_eye":3,"pred_calc_b_pow":3,"pred_calc_b_spd":3,
    "pred_calc_c_eye":3,
    "pred_calc_outs":0,"pred_calc_bunt":False,"pred_calc_hnr":False,"pred_calc_if_in":False,
    "pred_calc_1b":"Empty","pred_calc_2b":"Empty","pred_calc_3b":"Empty",
    "pred_calc_hist_obc":"000",
    "mgr_inning":1,"mgr_half":"Top","mgr_away_score":0,"mgr_home_score":0,
    "mgr_league":"MLN",
}
for _k, _v in _DEFS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v

# ── callbacks ─────────────────────────────────────────────────────────────────

def _on_p_team():
    st.session_state["pred_calc_p_name"] = "-- Manual --"
    for _k, _v in [("pred_calc_p_hand","R"),("pred_calc_p_mov",3),("pred_calc_p_cmd",3),
                   ("pred_calc_p_vel",3),("pred_calc_p_awr",3)]:
        st.session_state[_k] = _v

def _on_pitcher():
    n = st.session_state.get("pred_calc_p_name","-- Manual --")
    if n != "-- Manual --" and n in _pbyn:
        pp = _pbyn[n]
        st.session_state.update({
            "pred_calc_p_hand": _hand(pp),
            "pred_calc_p_mov": _stat(pp,"mov"), "pred_calc_p_cmd": _stat(pp,"cmd"),
            "pred_calc_p_vel": _stat(pp,"vel"), "pred_calc_p_awr": _stat(pp,"awr"),
        })

def _on_b_team():
    st.session_state["pred_calc_b_name"] = "-- Manual --"
    for _k, _v in [("pred_calc_b_hand","R"),("pred_calc_b_con",3),("pred_calc_b_eye",3),
                   ("pred_calc_b_pow",3),("pred_calc_b_spd",3)]:
        st.session_state[_k] = _v

def _on_batter():
    n = st.session_state.get("pred_calc_b_name","-- Manual --")
    if n != "-- Manual --" and n in _pbyn:
        bp = _pbyn[n]
        st.session_state.update({
            "pred_calc_b_hand": _hand(bp),
            "pred_calc_b_con": _stat(bp,"con"), "pred_calc_b_eye": _stat(bp,"eye"),
            "pred_calc_b_pow": _stat(bp,"pwr"), "pred_calc_b_spd": _stat(bp,"spd"),
        })

def _on_srch_pt():
    st.session_state["srch_pitcher"] = "All"

def _on_srch_bt():
    st.session_state["srch_batter"] = "All"

def _on_tab_p_team():
    st.session_state["tab_p_pitcher"] = "All"

def _on_tab_b_team():
    st.session_state["tab_b_batter"] = "All"

def _on_tab_c_team():
    st.session_state["tab_c_catcher"] = "All"

# ── import helper ─────────────────────────────────────────────────────────────

def _import_play(play_id: int, src_df: pd.DataFrame):
    row = src_df[src_df["id"] == play_id]
    if row.empty:
        return
    r = row.iloc[0]
    st.session_state["pred_calc_outs"] = int(r.get("outs", 0)) if pd.notna(r.get("outs")) else 0
    _half_raw = str(r.get("half", "top")).lower()
    st.session_state["mgr_half"]       = "Bottom" if _half_raw.startswith("b") else "Top"
    st.session_state["mgr_inning"]     = int(r.get("inning", 1)) if pd.notna(r.get("inning")) else 1
    st.session_state["mgr_away_score"] = int(r.get("away_score", 0)) if pd.notna(r.get("away_score")) else 0
    st.session_state["mgr_home_score"] = int(r.get("home_score", 0)) if pd.notna(r.get("home_score")) else 0
    # Store raw obc as fallback for when runner IDs can't be resolved to names
    _raw_obc = str(r.get("obc") or "000")
    st.session_state["pred_calc_hist_obc"] = _raw_obc

    # Season-aware player lookup: MLN uses s_id = "{season}_{raw_id}", RLN uses player_id directly
    _season   = r.get("season")
    _is_mln   = str(r.get("league") or "").upper() == "MLN"

    def _look(raw_id) -> dict:
        if not raw_id or str(raw_id).strip() in ("", "-"):
            return {}
        s = str(raw_id).strip()
        if _is_mln and _season:
            return _p_by_sid.get(f"{_season}_{s}", {})
        return _p_by_pid.get(s, {})

    def _resolve(raw_id, fallback_name: str) -> dict:
        """Look up by season-aware ID; fall back to current-season name lookup."""
        return _look(raw_id) or _pbyn.get(fallback_name, {})

    pp = _resolve(r.get("pitcher_id"),  r.get("pitcher_name",  ""))
    bp = _resolve(r.get("batter_id"),   r.get("batter_name",   ""))
    cp = _resolve(r.get("catcher_id"),  r.get("catcher_name",  ""))

    p_name = pp.get("name") or str(r.get("pitcher_name") or "")
    b_name = bp.get("name") or str(r.get("batter_name")  or "")

    p_tf = _abbrev_to_team_name.get(pp.get("team", ""), "All")
    b_tf = _abbrev_to_team_name.get(bp.get("team", ""), "All")

    # Baserunners - resolve by season-aware ID; obc is the fallback for the calc
    for _base, _field in [(1, "on_first"), (2, "on_second"), (3, "on_third")]:
        _rp   = _look(r.get(_field))
        _rname = _rp.get("name", "") if _rp else ""
        st.session_state[f"pred_calc_{_base}b"] = _rname if _rname in _runner_opts else "Empty"
        # Store season-correct runner speed so _calc_ranges uses the right season's stats
        _rspd_raw = _rp.get("spd") if _rp else None
        if _rspd_raw is not None:
            st.session_state[f"pred_calc_{_base}b_spd"] = int(_rspd_raw)
        else:
            st.session_state.pop(f"pred_calc_{_base}b_spd", None)

    if p_tf in _all_teams:
        st.session_state["pred_calc_p_team"] = p_tf
    st.session_state["pred_calc_p_name"] = p_name if p_name in _pbyn else "-- Manual --"
    st.session_state["pred_calc_p_hand"] = _hand(pp) if pp else "R"
    st.session_state["pred_calc_p_mov"]  = _stat(pp, "mov") if pp else 3
    st.session_state["pred_calc_p_cmd"]  = _stat(pp, "cmd") if pp else 3
    st.session_state["pred_calc_p_vel"]  = _stat(pp, "vel") if pp else 3
    st.session_state["pred_calc_p_awr"]  = _stat(pp, "awr") if pp else 3

    if b_tf in _all_teams:
        st.session_state["pred_calc_b_team"] = b_tf
    st.session_state["pred_calc_b_name"] = b_name if b_name in _pbyn else "-- Manual --"
    st.session_state["pred_calc_b_hand"] = _hand(bp) if bp else "R"
    st.session_state["pred_calc_b_con"]  = _stat(bp, "con") if bp else 3
    st.session_state["pred_calc_b_eye"]  = _stat(bp, "eye") if bp else 3
    st.session_state["pred_calc_b_pow"]  = _stat(bp, "pwr") if bp else 3
    st.session_state["pred_calc_b_spd"]  = _stat(bp, "spd") if bp else 3

    st.session_state["pred_calc_c_eye"] = _stat(cp, "eye") if cp else 3

    # Auto-populate tab data filters
    if p_tf in _all_teams:
        st.session_state["tab_p_team"] = p_tf
    st.session_state["tab_p_pitcher"] = p_name if p_name in _all_player_names else "All"
    if b_tf in _all_teams:
        st.session_state["tab_b_team"] = b_tf
    st.session_state["tab_b_batter"] = b_name if b_name in _all_player_names else "All"

_perf_mark("Prediction calculator inputs")
# ── compact calc inputs (Option D) ────────────────────────────────────────────

def _render_calc_inputs():
    # ── Pitcher ──────────────────────────────────────────────────────────
    st.markdown("**⚾ Pitcher**")
    _p_team_opts = ["All"] + _all_teams
    if st.session_state.get("pred_calc_p_team") not in _p_team_opts:
        st.session_state["pred_calc_p_team"] = "All"
    _rp = st.columns([1, 2])
    with _rp[0]:
        _p_team = st.selectbox("Team", _p_team_opts, key="pred_calc_p_team", on_change=_on_p_team)
    with _rp[1]:
        _p_name_opts = ["-- Manual --"] + _players_for_team(_p_team)
        if st.session_state.get("pred_calc_p_name") not in _p_name_opts:
            st.session_state["pred_calc_p_name"] = "-- Manual --"
        st.selectbox("Pitcher", _p_name_opts, key="pred_calc_p_name", on_change=_on_pitcher)
    if st.session_state.get("pred_calc_p_hand") not in _hand_opts:
        st.session_state["pred_calc_p_hand"] = "R"
    _pa, _pb, _pc = st.columns(3)
    with _pa:
        st.selectbox("Hand", _hand_opts, key="pred_calc_p_hand")
    with _pb:
        st.number_input("MOV", min_value=1, max_value=5, key="pred_calc_p_mov")
    with _pc:
        st.number_input("CMD", min_value=1, max_value=5, key="pred_calc_p_cmd")
    _pd, _pe, _ = st.columns(3)
    with _pd:
        st.number_input("VEL", min_value=1, max_value=5, key="pred_calc_p_vel")
    with _pe:
        st.number_input("AWR", min_value=1, max_value=5, key="pred_calc_p_awr")

    st.divider()

    # ── Batter ───────────────────────────────────────────────────────────
    st.markdown("**🦇 Batter**")
    _b_team_opts = ["All"] + _all_teams
    if st.session_state.get("pred_calc_b_team") not in _b_team_opts:
        st.session_state["pred_calc_b_team"] = "All"
    _rb = st.columns([1, 2])
    with _rb[0]:
        _b_team = st.selectbox("Team ", _b_team_opts, key="pred_calc_b_team", on_change=_on_b_team)
    with _rb[1]:
        _b_name_opts = ["-- Manual --"] + _players_for_team(_b_team)
        if st.session_state.get("pred_calc_b_name") not in _b_name_opts:
            st.session_state["pred_calc_b_name"] = "-- Manual --"
        st.selectbox("Batter", _b_name_opts, key="pred_calc_b_name", on_change=_on_batter)
    if st.session_state.get("pred_calc_b_hand") not in _hand_opts:
        st.session_state["pred_calc_b_hand"] = "R"
    _ba, _bb, _bc = st.columns(3)
    with _ba:
        st.selectbox("Hand ", _hand_opts, key="pred_calc_b_hand")
    with _bb:
        st.number_input("CON", min_value=1, max_value=5, key="pred_calc_b_con")
    with _bc:
        st.number_input("EYE", min_value=1, max_value=5, key="pred_calc_b_eye")
    _bd, _be, _ = st.columns(3)
    with _bd:
        st.number_input("POW", min_value=1, max_value=5, key="pred_calc_b_pow")
    with _be:
        st.number_input("SPD", min_value=1, max_value=5, key="pred_calc_b_spd")

    st.divider()

    # ── Situation ────────────────────────────────────────────────────────
    col_s1, col_s2, col_s3, col_s4 = st.columns(4)
    with col_s1:
        if st.session_state.get("pred_calc_outs") not in [0, 1, 2]:
            st.session_state["pred_calc_outs"] = 0
        st.radio("Outs", [0, 1, 2], horizontal=True, key="pred_calc_outs")
    with col_s2:
        st.checkbox("Bunting?", key="pred_calc_bunt")
    with col_s3:
        _hnr_obc = (
            ("1" if st.session_state.get("pred_calc_3b", "Empty") != "Empty" else "0")
            + ("1" if st.session_state.get("pred_calc_2b", "Empty") != "Empty" else "0")
            + ("1" if st.session_state.get("pred_calc_1b", "Empty") != "Empty" else "0")
        )
        if _hnr_obc == "000":
            _hnr_obc = st.session_state.get("pred_calc_hist_obc", "000") or "000"
        _hnr_valid = (
            st.session_state.get("pred_calc_outs", 0) < 2
            and _hnr_obc in {"001", "010", "011", "101"}
        )
        if not _hnr_valid:
            st.session_state["pred_calc_hnr"] = False
        st.checkbox("Hit & Run?", key="pred_calc_hnr", disabled=not _hnr_valid,
                    help="Only valid with 0-1 outs and runner on 1B, 2B, 1B+2B, or 1B+3B")
    with col_s4:
        _has_3b = (
            st.session_state.get("pred_calc_3b", "Empty") != "Empty"
            or st.session_state.get("pred_calc_hist_obc", "000")[0] == "1"
        )
        _if_in_valid = _has_3b and st.session_state.get("pred_calc_outs", 0) < 2
        if not _if_in_valid:
            st.session_state["pred_calc_if_in"] = False
        st.checkbox("Infield In?", key="pred_calc_if_in", disabled=not _if_in_valid,
                    help="Only valid with runner on 3rd and fewer than 2 outs")
    col_c1, _col_c2, _col_c3 = st.columns(3)
    with col_c1:
        st.number_input("Catcher EYE", min_value=1, max_value=5, key="pred_calc_c_eye")

    # ── Baserunners ──────────────────────────────────────────────────────
    st.markdown("**Baserunners**")
    col_1b, col_2b, col_3b = st.columns(3)
    with col_1b:
        if st.session_state.get("pred_calc_1b") not in _runner_opts:
            st.session_state["pred_calc_1b"] = "Empty"
        _r1 = st.selectbox("1B", _runner_opts, key="pred_calc_1b")
        if _r1 != "Empty" and _r1 in _pbyn:
            st.caption(f"SPD: {_stat(_pbyn[_r1],'spd')}")
    with col_2b:
        if st.session_state.get("pred_calc_2b") not in _runner_opts:
            st.session_state["pred_calc_2b"] = "Empty"
        _r2 = st.selectbox("2B", _runner_opts, key="pred_calc_2b")
        if _r2 != "Empty" and _r2 in _pbyn:
            st.caption(f"SPD: {_stat(_pbyn[_r2],'spd')}")
    with col_3b:
        if st.session_state.get("pred_calc_3b") not in _runner_opts:
            st.session_state["pred_calc_3b"] = "Empty"
        _r3 = st.selectbox("3B", _runner_opts, key="pred_calc_3b")
        if _r3 != "Empty" and _r3 in _pbyn:
            st.caption(f"SPD: {_stat(_pbyn[_r3],'spd')}")

def _calc_ranges(bunt: bool | None = None, hit_and_run: bool | None = None, infield_in: bool | None = None) -> list:
    _r1n = st.session_state.get("pred_calc_1b", "Empty")
    _r2n = st.session_state.get("pred_calc_2b", "Empty")
    _r3n = st.session_state.get("pred_calc_3b", "Empty")
    # Build OBC from named runners, fall back to historical OBC
    _named_obc = (
        ("1" if _r3n != "Empty" else "0")
        + ("1" if _r2n != "Empty" else "0")
        + ("1" if _r1n != "Empty" else "0")
    )
    _hist_obc = st.session_state.get("pred_calc_hist_obc", "000") or "000"
    # Per-bit merge: keep named "1" where resolved; fill unresolved "0" from hist
    _obc = "".join(n if n == "1" else h for n, h in zip(_named_obc, _hist_obc))
    # Runner speeds: named runner -> pbyn lookup; unnamed hist_obc runner -> stored fetch speed
    def _runner_spd(name: str, spd_key: str, obc_bit: bool) -> int | None:
        if not obc_bit:
            return None
        if name != "Empty":
            return _stat(_pbyn.get(name, {}), "spd") if name in _pbyn else None
        return st.session_state.get(spd_key)  # hist_obc runner: speed stored at fetch time
    _r1_spd = _runner_spd(_r1n, "pred_calc_1b_spd", _obc[2] == "1")
    _r2_spd = _runner_spd(_r2n, "pred_calc_2b_spd", _obc[1] == "1")
    _r3_spd = _runner_spd(_r3n, "pred_calc_3b_spd", _obc[0] == "1")
    return utils.compute_at_bat_ranges(
        pitcher_hand=st.session_state.get("pred_calc_p_hand","R"),
        pitcher_mov=int(st.session_state.get("pred_calc_p_mov",3)),
        pitcher_cmd=int(st.session_state.get("pred_calc_p_cmd",3)),
        pitcher_vel=int(st.session_state.get("pred_calc_p_vel",3)),
        pitcher_awr=int(st.session_state.get("pred_calc_p_awr",3)),
        batter_hand=st.session_state.get("pred_calc_b_hand","R"),
        batter_con=int(st.session_state.get("pred_calc_b_con",3)),
        batter_eye=int(st.session_state.get("pred_calc_b_eye",3)),
        batter_pow=int(st.session_state.get("pred_calc_b_pow",3)),
        batter_spd=int(st.session_state.get("pred_calc_b_spd",3)),
        bunt=bunt if bunt is not None else bool(st.session_state.get("pred_calc_bunt", False)),
        hit_and_run=hit_and_run if hit_and_run is not None else bool(st.session_state.get("pred_calc_hnr", False)),
        infield_in=infield_in if infield_in is not None else bool(st.session_state.get("pred_calc_if_in", False)),
        outs=int(st.session_state.get("pred_calc_outs",0)),
        runners_on=_obc != "000",
        obc=_obc,
        runner_1b_spd=_r1_spd,
        runner_2b_spd=_r2_spd,
        runner_3b_spd=_r3_spd,
    )

# ── play picker helper ────────────────────────────────────────────────────────

def _play_picker(src_df: pd.DataFrame, season_key: str, game_key: str, play_key: str):
    """Render season/game/play selectors and return the selected play ID (or None)."""
    if src_df.empty:
        st.caption("No plays available for current filter.")
        return None
    col_hs, col_hg, col_hp = st.columns([1, 2, 3])
    with col_hs:
        _h_seasons = sorted(src_df["season"].dropna().unique(), reverse=True)
        _h_season  = st.selectbox("Season", _h_seasons, key=season_key)
    _df_hs = src_df[src_df["season"] == _h_season]
    with col_hg:
        _h_games = sorted(_df_hs["game_code"].dropna().unique())
        _h_game  = st.selectbox("Game", _h_games, format_func=lambda x: f"Game {x}", key=game_key)
    _df_hg = _df_hs[_df_hs["game_code"] == _h_game].sort_values("id")
    with col_hp:
        _h_po = _df_hg[["id","inning","half","outs","obc","pitcher_name","batter_name","pitch","swing","result"]].copy()
        _h_po["label"] = _h_po.apply(
            lambda r: (
                f"{'▲' if str(r['half']).lower().startswith('t') else '▼'}{int(r['inning'])}"
                f"  {r.get('result','')}  {r['batter_name']} vs {r['pitcher_name']}"
            ), axis=1, result_type="reduce",
        )
        _h_ids  = _h_po["id"].tolist()
        _h_play = st.selectbox(
            "Play", [None] + _h_ids,
            format_func=lambda x: "-- None --" if x is None
                else _h_po.loc[_h_po["id"] == x, "label"].iloc[0],
            key=play_key,
        )
    return _h_play

# ── stat display helper (read-only attrs block) ───────────────────────────────

def _player_attrs_md(p: dict, side: str) -> str:
    if not p:
        return ""
    if side == "pitcher":
        h = _hand(p)
        return (f"Hand **{h}** · MOV **{_stat(p,'mov')}** · CMD **{_stat(p,'cmd')}** · "
                f"VEL **{_stat(p,'vel')}** · AWR **{_stat(p,'awr')}**")
    else:
        h = _hand(p)
        return (f"Hand **{h}** · CON **{_stat(p,'con')}** · EYE **{_stat(p,'eye')}** · "
                f"PWR **{_stat(p,'pwr')}** · SPD **{_stat(p,'spd')}**")

_perf_mark("Matchup source (search + picks)")
# ── matchup source ────────────────────────────────────────────────────────────

# Read mode from session state so data logic runs before the expander renders
pred_mode = st.session_state.get("pred_mode", "Fetch Live Matchup")
sheet_urls: list[str] = []
_sheet_label_map: dict[str, str] = {}

result_ranges = None
hist_id       = st.session_state.get("pred_hist_loaded_id") if pred_mode == "Historical / Manual" else None
matchup_label = ""
_sp = _sb = ""

# Extra innings have no real limit - regulation length (utils.game_innings)
# only matters for win-probability "remaining half innings" math (see
# utils.remaining_half_innings, which already handles innings beyond
# regulation on its own). This is just st.number_input's required upper
# bound, generous enough that no real game will ever actually hit it.
_mgr_max_inning = 99

if pred_mode == "Historical / Manual":
    _calc_r       = _calc_ranges(bunt=False)
    result_ranges = [(r["result"], r["low"], r["high"]) for r in _calc_r]
    _calc_b       = _calc_ranges(bunt=True)
    st.session_state["pred_bunt_ranges"] = [(r["result"], r["low"], r["high"]) for r in _calc_b]
    _pn = st.session_state.get("pred_calc_p_name", "")
    _bn = st.session_state.get("pred_calc_b_name", "")
    matchup_label = " vs ".join(p for p in [_pn, _bn] if p and p != "-- Manual --")

elif pred_mode == "Fetch Live Matchup":
    # Only games still in progress (no winning pitcher recorded yet) stay in the dropdown.
    _open_games = [g for g in all_games_meta if g.get("sheet_url") and not g.get("winning_pitcher")]
    sheet_urls = list(dict.fromkeys(g["sheet_url"] for g in _open_games))
    _sheet_label_map = {}
    for _g in _open_games:
        _url = _g["sheet_url"]
        if _url in _sheet_label_map:
            continue
        _away = _team_name_to_abbrev.get(_g.get("away_team", ""), _g.get("away_team", "?"))
        _home = _team_name_to_abbrev.get(_g.get("home_team", ""), _g.get("home_team", "?"))
        _sheet_label_map[_url] = f"{_away} @ {_home}"

    # A restored last-sheet preference (or a prior selection) may point at a
    # game that has since finished and dropped out of the open-games list -
    # clear it so the fallback below (or the selectbox itself) can pick a
    # valid default instead of Streamlit erroring on an out-of-options value.
    if sheet_urls and st.session_state.get("pred_sheet_sel") not in sheet_urls:
        st.session_state.pop("pred_sheet_sel", None)

    # Auto-select Portland Pioneers sheet on first visit
    if "pred_sheet_sel" not in st.session_state and sheet_urls:
        _pioneer_url = next(
            (g["sheet_url"] for g in _open_games
             if _team_name_to_abbrev.get(g.get("home_team", ""), "") == "POR"),
            sheet_urls[0],
        )
        st.session_state["pred_sheet_sel"] = _pioneer_url

    def _run_fetch(url: str) -> None:
        _fr, _fbr, _fb, _fp, _stype, _sif_in = utils.parse_result_ranges_from_sheet(url)
        st.session_state["pred_result_ranges"]    = _fr
        st.session_state["pred_bunt_ranges"]      = _fbr
        st.session_state["pred_sheet_batter"]     = _fb
        st.session_state["pred_sheet_pitcher"]    = _fp
        st.session_state["pred_sheet_swing_type"] = _stype
        st.session_state["pred_sheet_if_in"]      = _sif_in
        _nl = {n.lower(): n for n in _all_player_names}
        _fpc = _nl.get((_fp or "").lower(), "")
        if _fpc:
            _pp = _pbyn.get(_fpc, {})
            _ptf = _abbrev_to_team_name.get(_pp.get("team", ""), "All")
            st.session_state["tab_p_pitcher"]      = _fpc
            st.session_state["pred_calc_p_name"]   = _fpc if _fpc in _pbyn else "-- Manual --"
            if _ptf in _all_teams:
                st.session_state["pred_calc_p_team"] = _ptf
            if _fpc in _pbyn:
                st.session_state["pred_calc_p_hand"] = _hand(_pp)
                st.session_state["pred_calc_p_mov"]  = _stat(_pp, "mov")
                st.session_state["pred_calc_p_cmd"]  = _stat(_pp, "cmd")
                st.session_state["pred_calc_p_vel"]  = _stat(_pp, "vel")
                st.session_state["pred_calc_p_awr"]  = _stat(_pp, "awr")
        _fbc = _nl.get((_fb or "").lower(), "")
        if _fbc:
            _bp = _pbyn.get(_fbc, {})
            _btf = _abbrev_to_team_name.get(_bp.get("team", ""), "All")
            st.session_state["tab_b_batter"]       = _fbc
            st.session_state["pred_calc_b_name"]   = _fbc if _fbc in _pbyn else "-- Manual --"
            if _btf in _all_teams:
                st.session_state["pred_calc_b_team"] = _btf
            if _fbc in _pbyn:
                st.session_state["pred_calc_b_hand"] = _hand(_bp)
                st.session_state["pred_calc_b_con"]  = _stat(_bp, "con")
                st.session_state["pred_calc_b_eye"]  = _stat(_bp, "eye")
                st.session_state["pred_calc_b_pow"]  = _stat(_bp, "pwr")
                st.session_state["pred_calc_b_spd"]  = _stat(_bp, "spd")
        _gp = utils.parse_gameplay_from_sheet(url)
        st.session_state["steal_runner_data"] = _gp["steal_runners"]
        st.session_state["mgr_sheet_outs"]    = _gp["outs"]
        st.session_state["mgr_sheet_obc"]     = _gp["obc"]
        _mg = next((g for g in all_games_meta if g.get("sheet_url") == url), None)
        if _mg:
            st.session_state["game_tab_game_id"] = _mg["id"]
            st.session_state["game_tab_sel"]     = _mg["id"]
            _fl = _mg.get("league", "MLN")
            st.session_state["mgr_league"] = _fl
            # Resolve runner identities from sheet player IDs -> look up speed
            _season_mg  = _mg.get("season")
            _is_mln_mg  = _fl.upper() == "MLN"
            _runner_ids = _gp.get("runner_ids", {})
            for _base_ltr, _base_key in [("1", "1B"), ("2", "2B"), ("3", "3B")]:
                _rid = _runner_ids.get(_base_key)
                _rp_sheet: dict = {}
                if _rid:
                    if _is_mln_mg and _season_mg:
                        _rp_sheet = _p_by_sid.get(f"{_season_mg}_{_rid}", {})
                    if not _rp_sheet:
                        _rp_sheet = _p_by_pid.get(str(_rid), {})
                _rname = _rp_sheet.get("name", "") if _rp_sheet else ""
                _rspd  = _rp_sheet.get("spd")      if _rp_sheet else None
                st.session_state[f"pred_calc_{_base_ltr}b"] = _rname if _rname in _runner_opts else "Empty"
                if _rspd is not None:
                    st.session_state[f"pred_calc_{_base_ltr}b_spd"] = int(_rspd)
                else:
                    st.session_state.pop(f"pred_calc_{_base_ltr}b_spd", None)

            # Resolve the current catcher/batter (Gameplay BE17/BE18) the same way,
            # and drive the Catcher/Batter tabs' own Data Filters dropdowns from them -
            # more reliable than the name-matched _fp/_fb above since it's id-based.
            def _resolve_sheet_player_name(_raw_id):
                if not _raw_id:
                    return ""
                _sheet: dict = {}
                if _is_mln_mg and _season_mg:
                    _sheet = _p_by_sid.get(f"{_season_mg}_{_raw_id}", {})
                if not _sheet:
                    _sheet = _p_by_pid.get(str(_raw_id), {})
                return _sheet.get("name", "") if _sheet else ""

            _gp_catcher_name = _resolve_sheet_player_name(_gp.get("catcher_id"))
            if _gp_catcher_name in _all_player_names:
                st.session_state["tab_c_catcher"] = _gp_catcher_name
            _gp_batter_name = _resolve_sheet_player_name(_gp.get("batter_id"))
            if _gp_batter_name in _all_player_names:
                st.session_state["tab_b_batter"] = _gp_batter_name

            st.session_state["mgr_away_score"] = int(_mg["away_score"]) if _mg.get("away_score") is not None else 0
            st.session_state["mgr_home_score"] = int(_mg["home_score"]) if _mg.get("home_score") is not None else 0
            _gplays = _load_game_plays(_mg["id"], st.session_state.get("_data_v", 0))
            if _gplays:
                _lp = sorted(_gplays, key=lambda p: p.get("play_num") or p.get("id") or 0)[-1]
                _li, _lh = int(_lp.get("inning") or 1), str(_lp.get("half") or "top").lower()
                _lo = int(_lp.get("outs") or 0)
                _eo = utils.outs_added(str(_lp.get("result") or ""))
                if _lo + _eo >= 3:
                    if _lh == "top":
                        st.session_state["mgr_inning"] = _li
                        st.session_state["mgr_half"]   = "Bottom"
                    else:
                        # No cap - extra innings have no real limit; only WP's
                        # "remaining half innings" math cares about regulation
                        # length, and that's handled separately (see
                        # utils.remaining_half_innings).
                        st.session_state["mgr_inning"] = _li + 1
                        st.session_state["mgr_half"]   = "Top"
                else:
                    st.session_state["mgr_inning"] = _li
                    st.session_state["mgr_half"]   = "Top" if _lh == "top" else "Bottom"
        st.session_state.pop("mgr_steal_runner", None)

        # Fetch HnR / InfIn / HnR+InfIn scenario sheets in parallel
        # Match the fetched URL against teams.ballpark_url for the current season
        # Strip /edit?... suffix so the base spreadsheet URL matches teams.ballpark_url
        _base_url = url.split("/edit")[0] if "/edit" in url else url
        _stadium_sheets = db.get_stadium_sheets(_base_url, _MLN_QS_SEASON)
        st.session_state["_dbg_base_url"]       = _base_url
        st.session_state["_dbg_stadium_sheets"] = _stadium_sheets
        _scenario_urls = {
            k: _stadium_sheets[k]
            for k in ("sheet_hnr", "sheet_ifinfield", "sheet_hnr_ifin")
            if _stadium_sheets.get(k)
        }
        if _scenario_urls:
            _scenario_ranges = utils.fetch_scenario_ranges(_scenario_urls)
            st.session_state["pred_hnr_ranges"]       = _scenario_ranges.get("sheet_hnr")
            st.session_state["pred_ifinfield_ranges"] = _scenario_ranges.get("sheet_ifinfield")
            st.session_state["pred_hnr_ifin_ranges"]  = _scenario_ranges.get("sheet_hnr_ifin")
            st.session_state["_dbg_scenario_errors"]  = _scenario_ranges.get("_errors", {})
        else:
            for _k in ("pred_hnr_ranges", "pred_ifinfield_ranges", "pred_hnr_ifin_ranges"):
                st.session_state.pop(_k, None)

        # Sandbox: a free-form scenario sheet (same Gameday+Gameplay template)
        # a manager can hand-edit to model something the fixed strategies
        # don't cover (pinch-run, pinch-hit, etc.). Pull its own inputs too -
        # the Manager tab only shows it once those inputs actually diverge
        # from the live matchup (see manager_calc.compare_sandbox_inputs).
        _sandbox_url = _stadium_sheets.get("sheet_sandbox")
        _sandbox_keys = ("pred_sandbox_ranges", "pred_sandbox_pitcher", "pred_sandbox_batter",
                         "pred_sandbox_catcher", "pred_sandbox_swing_type", "pred_sandbox_infield_in",
                         "pred_sandbox_obc", "pred_sandbox_steal_runners")
        if _sandbox_url:
            _sb_season = _mg.get("season") if _mg else None
            _sb_is_mln = str(_mg.get("league", "MLN")).upper() == "MLN" if _mg else False
            try:
                _sb_ranges, _, _sb_batter, _sb_pitcher, _sb_swing_type, _sb_infield_in = \
                    utils.parse_result_ranges_from_sheet(_sandbox_url)
                st.session_state["pred_sandbox_ranges"]     = _sb_ranges
                st.session_state["pred_sandbox_pitcher"]    = _nl.get((_sb_pitcher or "").lower())
                st.session_state["pred_sandbox_batter"]     = _nl.get((_sb_batter or "").lower())
                st.session_state["pred_sandbox_swing_type"] = _sb_swing_type
                st.session_state["pred_sandbox_infield_in"] = _sb_infield_in
            except Exception:
                for _k in _sandbox_keys:
                    st.session_state.pop(_k, None)
            try:
                _sb_gp = utils.parse_gameplay_from_sheet(_sandbox_url)
                st.session_state["pred_sandbox_obc"] = _sb_gp.get("obc") or "000"
                _sb_catcher_id = _sb_gp.get("catcher_id")
                _sb_catcher_row = {}
                if _sb_catcher_id:
                    if _sb_is_mln and _sb_season:
                        _sb_catcher_row = _p_by_sid.get(f"{_sb_season}_{_sb_catcher_id}", {})
                    if not _sb_catcher_row:
                        _sb_catcher_row = _p_by_pid.get(str(_sb_catcher_id), {})
                st.session_state["pred_sandbox_catcher"] = _sb_catcher_row.get("name")
                st.session_state["pred_sandbox_steal_runners"] = _sb_gp.get("steal_runners") or []
            except Exception:
                st.session_state.pop("pred_sandbox_obc", None)
                st.session_state.pop("pred_sandbox_catcher", None)
                st.session_state.pop("pred_sandbox_steal_runners", None)
        else:
            for _k in _sandbox_keys:
                st.session_state.pop(_k, None)

    # Auto-fetch saved/default sheet on first page load
    _auto_url = st.session_state.get("pred_sheet_sel") or (sheet_urls[0] if sheet_urls else None)
    if "pred_result_ranges" not in st.session_state and "_auto_fetch_done" not in st.session_state and _auto_url:
        _auto_fetch_err = None
        try:
            _run_fetch(_auto_url)
        except Exception as _e:
            _auto_fetch_err = _e
        st.session_state["_auto_fetch_done"] = True
        if _auto_fetch_err:
            st.warning(f"Auto-fetch failed: {_auto_fetch_err}")
        else:
            st.rerun()

    result_ranges = st.session_state.get("pred_result_ranges")
    _sp = st.session_state.get("pred_sheet_pitcher", "")
    _sb = st.session_state.get("pred_sheet_batter", "")
    _sheet_swing_type = st.session_state.get("pred_sheet_swing_type", "Normal Swing")
    _sheet_if_in      = st.session_state.get("pred_sheet_if_in", False)
    matchup_label = " vs ".join(filter(None, [_sp, _sb]))
    _badge_parts = []
    if _sheet_swing_type and _sheet_swing_type != "Normal Swing":
        _badge_parts.append(_sheet_swing_type)
    if _sheet_if_in:
        _badge_parts.append("Infield In")
    if _badge_parts:
        matchup_label += f"  [{' | '.join(_badge_parts)}]"

_has_ranges = bool(result_ranges)

with st.expander("Matchup Setup", expanded=not _has_ranges):
    st.radio("Source", ["Fetch Live Matchup", "Historical / Manual"],
             horizontal=True, key="pred_mode")

    if pred_mode == "Historical / Manual":
        with st.expander("Import from History", expanded=True):
            # ── Search Filters ────────────────────────────────────────────────────
            st.markdown("**Search Filters**")
            _sc1, _sc2 = st.columns(2)
            with _sc1:
                srch_seasons = st.multiselect("Season", _meta_seasons, default=_meta_seasons, key="srch_seasons")

            _sc3, _sc4, _sc5, _sc6 = st.columns(4)
            with _sc3:
                srch_pt = st.selectbox("Pitcher Team", ["All"] + _all_teams, key="srch_pt", on_change=_on_srch_pt)
            with _sc4:
                srch_pitcher = st.selectbox("Pitcher", ["All"] + _players_for_team(srch_pt), key="srch_pitcher")
            with _sc5:
                srch_bt = st.selectbox("Batter Team", ["All"] + _all_teams, key="srch_bt", on_change=_on_srch_bt)
            with _sc6:
                srch_batter = st.selectbox("Batter", ["All"] + _players_for_team(srch_bt), key="srch_batter")

            # Load plays on demand - require pitcher or batter selection
            _dv = st.session_state.get("_data_v", 0)
            if srch_pitcher != "All":
                _srch_raw = _load_pitcher_plays(srch_pitcher, _leagues_tuple, _dv)
            elif srch_batter != "All":
                _srch_raw = _load_batter_plays(srch_batter, _leagues_tuple, _dv)
            else:
                _srch_raw = pd.DataFrame()

            df_srch = _srch_raw.copy()
            if not df_srch.empty:
                if srch_seasons:
                    df_srch = df_srch[df_srch["season"].isin(srch_seasons)]
                if srch_pt != "All":
                    df_srch = df_srch[df_srch["def_team"] == srch_pt]
                if srch_pitcher != "All":
                    df_srch = df_srch[df_srch["pitcher_name"] == srch_pitcher]
                if srch_bt != "All":
                    df_srch = df_srch[df_srch["off_team"] == srch_bt]
                if srch_batter != "All":
                    df_srch = df_srch[df_srch["batter_name"] == srch_batter]

            if _srch_raw.empty and srch_pitcher == "All" and srch_batter == "All":
                st.caption("Select a pitcher or batter above to browse plays.")

            st.divider()

            # ── Play picker ───────────────────────────────────────────────────────
            _h_play = _play_picker(df_srch, "pred_hist_season", "pred_hist_game", "pred_hist_play")
            col_hi, col_hinfo = st.columns([1, 5])
            with col_hi:
                if _h_play is not None and st.button("Import Play", type="primary",
                                                      use_container_width=True, key="pred_hist_import"):
                    _import_play(int(_h_play), df_srch)
                    st.session_state["pred_hist_loaded_id"] = int(_h_play)
                    _imp_row = df_srch[df_srch["id"] == int(_h_play)]
                    if not _imp_row.empty:
                        st.session_state["pred_hist_play_data"] = _imp_row.iloc[0].to_dict()
                    st.rerun()
            with col_hinfo:
                if _h_play is not None:
                    _hpr = df_srch[df_srch["id"] == _h_play]
                    if not _hpr.empty:
                        _hr = _hpr.iloc[0]
                        if pd.notna(_hr.get("pitch")) and pd.notna(_hr.get("swing")):
                            _hd = utils.circular_diff(int(_hr["pitch"]), int(_hr["swing"]))
                            st.caption(
                                f"P:{int(_hr['pitch'])}  S:{int(_hr['swing'])}  "
                                f"Diff:{_hd}  → **{_hr.get('result','')}**"
                            )
            if hist_id and result_ranges:
                _hpr2 = st.session_state.get("pred_hist_play_data", {})
                if _hpr2.get("id") == hist_id:
                    if pd.notna(_hpr2.get("pitch")) and pd.notna(_hpr2.get("swing")):
                        _had2    = utils.circular_diff(int(_hpr2["pitch"]), int(_hpr2["swing"]))
                        _calc_r2 = _calc_ranges()
                        _hmatch  = next((r for r in _calc_r2 if r["low"] <= _had2 <= r["high"]), None)
                        _hexp    = _hmatch["result"] if _hmatch else "?"
                        _hicon   = "✓" if _hexp == _hpr2.get("result","") else "≠"
                        st.caption(
                            f"Loaded play #{hist_id} · Diff **{_had2}** → "
                            f"calc expects **{_hexp}** {_hicon} actual **{_hpr2.get('result','')}**"
                        )

        with st.expander("Range Calculator", expanded=True):
            _render_calc_inputs()
            st.divider()
            _gsi1, _gsi2, _gsi3, _gsi4 = st.columns(4)
            with _gsi1:
                st.number_input("Inning", 1, _mgr_max_inning, step=1, key="mgr_inning")
            with _gsi2:
                st.selectbox("Half", ["Top", "Bottom"], key="mgr_half")
            with _gsi3:
                st.number_input("Away Score", 0, 99, step=1, key="mgr_away_score")
            with _gsi4:
                st.number_input("Home Score", 0, 99, step=1, key="mgr_home_score")

    elif pred_mode == "Fetch Live Matchup":
        with st.expander("Live Matchup", expanded=not _has_ranges):
            col_sh, col_btn = st.columns([3, 1])
            with col_sh:
                if sheet_urls:
                    pred_sheet_url = st.selectbox(
                        "Session sheet", sheet_urls, key="pred_sheet_sel",
                        format_func=lambda url: _sheet_label_map.get(url, url),
                    )
                else:
                    st.caption("No sheets linked to any games.")
                    pred_sheet_url = None
            with col_btn:
                st.write("")
                if sheet_urls and st.button("Fetch Matchup", type="secondary", key="pull_ranges"):
                    try:
                        _run_fetch(pred_sheet_url)
                        _uid = st.session_state.get("user_id")
                        if _uid and pred_sheet_url:
                            try:
                                db.upsert_last_sheet_url(_uid, pred_sheet_url)
                            except Exception:
                                pass
                        _bunt_msg  = " + bunt ranges" if st.session_state.get("pred_bunt_ranges") else ""
                        _runners   = st.session_state.get("steal_runner_data", [])
                        _steal_msg = f" + {len(_runners)} runner(s)" if _runners else ""
                        _outs      = st.session_state.get("mgr_sheet_outs")
                        _state_msg = (f" + game state ({_outs} outs, "
                                      f"{utils.obc_display(st.session_state.get('mgr_sheet_obc','000'))})"
                                      if _outs is not None else "")
                        _nr = st.session_state.get("pred_result_ranges", [])
                        st.toast(f"Loaded {len(_nr)} ranges{_bunt_msg}{_steal_msg}{_state_msg}.")
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))

            if _sp or _sb:
                _col_sp, _col_sb = st.columns(2)
                with _col_sp:
                    if _sp:
                        _sp_rec = _pbyn.get(_sp, {})
                        st.markdown(f"**{_sp}** (P)")
                        st.caption(_player_attrs_md(_sp_rec, "pitcher"))
                with _col_sb:
                    if _sb:
                        _sb_rec = _pbyn.get(_sb, {})
                        st.markdown(f"**{_sb}** (B)")
                        st.caption(_player_attrs_md(_sb_rec, "batter"))

            if result_ranges:
                st.divider()
                _gsi1, _gsi2, _gsi3, _gsi4 = st.columns(4)
                with _gsi1:
                    st.number_input("Inning", 1, _mgr_max_inning, step=1, key="mgr_inning")
                with _gsi2:
                    st.selectbox("Half", ["Top", "Bottom"], key="mgr_half")
                with _gsi3:
                    st.number_input("Away Score", 0, 99, step=1, key="mgr_away_score")
                with _gsi4:
                    st.number_input("Home Score", 0, 99, step=1, key="mgr_home_score")

if pred_mode == "Fetch Live Matchup" and result_ranges:
    _gs_obc  = st.session_state.get("mgr_sheet_obc", "000")
    _gs_outs = int(st.session_state.get("mgr_sheet_outs") or 0)
    _gs_inn  = st.session_state.get("mgr_inning", 1)
    _gs_half = st.session_state.get("mgr_half", "Top")
    _gs_tri  = "▲" if _gs_half == "Top" else "▼"
    _gs_away = st.session_state.get("mgr_away_score", 0)
    _gs_home = st.session_state.get("mgr_home_score", 0)
    _gs_gm   = next((g for g in all_games_meta if g.get("id") == st.session_state.get("game_tab_sel")), None)
    _gs_away_lbl = _gs_gm.get("away_team", "Away") if _gs_gm else "Away"
    _gs_home_lbl = _gs_gm.get("home_team", "Home") if _gs_gm else "Home"
    _c_left, _c_right = st.columns([1, 3])
    with _c_left:
        _c_diag, _c_info = st.columns([3, 2])
        with _c_diag:
            st.markdown(utils.bases_diamond_svg(_gs_obc, _gs_outs), unsafe_allow_html=True)
        with _c_info:
            st.markdown(f"**{_gs_tri} {_gs_inn}**")
    with _c_right:
        st.caption(f"{_gs_away_lbl} **{_gs_away}** - {_gs_home_lbl} **{_gs_home}**")
        _c_pit2, _c_bat2 = st.columns(2)
        with _c_pit2:
            if _sp:
                _sp_rec = _pbyn.get(_sp, {})
                st.markdown(f"**{_sp}** (P)")
                st.caption(_player_attrs_md(_sp_rec, "pitcher"))
        with _c_bat2:
            if _sb:
                _sb_rec = _pbyn.get(_sb, {})
                st.markdown(f"**{_sb}** (B)")
                st.caption(_player_attrs_md(_sb_rec, "batter"))

# ── ITD slices (shared placeholder - actual slicing is per-tab) ───────────────

st.divider()

_perf_mark("Tab bar")
# ── tabs ──────────────────────────────────────────────────────────────────────

tab_p, tab_b, tab_c, tab_team, tab_m = st.tabs(
    ["⚾ Pitcher", "🦇 Batter", "🧤 Catcher", "🏟️ Team", "📊 Manager"])

# ══════════════════════════════════════════════════════════════════════════════
# PITCHER TAB
# ══════════════════════════════════════════════════════════════════════════════

_perf_mark("Tab: Pitcher")
with tab_p:
    # ── per-tab data filters ──────────────────────────────────────────────────
    with st.expander("Data Filters", expanded=False):
        _pf1, _pf2 = st.columns(2)
        with _pf1:
            tab_p_seasons = st.multiselect("Season", _meta_seasons, default=_meta_seasons, key="tab_p_seasons")
        _pf3, _pf4 = st.columns(2)
        with _pf3:
            if st.session_state.get("tab_p_team", "All") not in (["All"] + _all_teams):
                st.session_state["tab_p_team"] = "All"
            tab_p_team = st.selectbox("Pitcher Team", ["All"] + _all_teams,
                                      key="tab_p_team", on_change=_on_tab_p_team)
        with _pf4:
            _tab_p_pitchers = _players_for_team(tab_p_team)
            if st.session_state.get("tab_p_pitcher", "All") not in (["All"] + _tab_p_pitchers):
                st.session_state["tab_p_pitcher"] = "All"
            tab_p_pitcher = st.selectbox("Pitcher", ["All"] + _tab_p_pitchers,
                                         key="tab_p_pitcher")

    # Build pitcher tab df on demand
    if tab_p_pitcher != "All":
        _p_dfs = []
        if _source_key in ("real", "all") and _leagues_tuple:
            _p_dfs.append(_load_pitcher_plays(tab_p_pitcher, _leagues_tuple, st.session_state.get("_data_v", 0)))
        if _source_key in ("scrimmage", "all") and not _scrimmage_df.empty:
            _p_scrim = _scrimmage_df[_scrimmage_df.get("pitcher_name", pd.Series(dtype=str)) == tab_p_pitcher] \
                if "pitcher_name" in _scrimmage_df.columns else pd.DataFrame()
            if not _p_scrim.empty:
                _p_dfs.append(_p_scrim)
        df_p = pd.concat(_p_dfs, ignore_index=True) if _p_dfs else pd.DataFrame()
        if not df_p.empty and tab_p_seasons:
            _is_scrim_p = (df_p.get("game_type") == "scrimmage") if "game_type" in df_p.columns else pd.Series(False, index=df_p.index)
            df_p = df_p[df_p["season"].isin(tab_p_seasons) | _is_scrim_p]
        if not df_p.empty and tab_p_team != "All":
            df_p = df_p[df_p["def_team"] == tab_p_team]
    else:
        df_p = pd.DataFrame()

    df_p_pred = df_p[df_p["id"] < hist_id] if (hist_id and "id" in df_p.columns) else df_p

    if df_p.empty:
        if tab_p_pitcher == "All":
            st.info("Select a pitcher in the filters above to load data.")
        else:
            st.warning("No at-bats found for this pitcher with the current filters.")
    else:
        # OBR extension (SacF/DSacF) and the resulting OBR bounds for the current
        # Proposed Swing - set below once active_ranges is known, but initialized
        # here so they're always defined for code that runs whether or not
        # result_ranges is available (e.g. the Zone Distribution section further
        # down, which stays in scope past the `if result_ranges:` blocks below).
        _obr_extra_p = frozenset()
        _obr_lo_p = _obr_hi_p = _pred_swing_val_p = None

        # OBR / SacF rings for the At a Glance radials. The Proposed Swing widget (and the rest of the ring math) sits further
        # down the page, so this reads the same session-state values it will - the swing from the last run is what draws.
        # A swing dragged on those radials lands here first, so this run draws it (same hand-off as the pills below).
        if "_pend_swing" in st.session_state:
            st.session_state["pred_swing"] = st.session_state.pop("_pend_swing")
        _g_obr_p = None
        if result_ranges:
            _g_key_p = {"Bunt": "pred_bunt_ranges", "Hit and Run": "pred_hnr_ranges", "Infield In": "pred_ifinfield_ranges",
                        "HnR & Infield In": "pred_hnr_ifin_ranges"}.get(st.session_state.get("swing_type_sel", "Normal Swing"))
            _g_ranges_p = (st.session_state.get(_g_key_p) if _g_key_p else None) or result_ranges
            _g_extra_p = frozenset({"SacF", "DSacF", "GORA"}) if st.session_state.get("obr_incl_sac_p") else frozenset()
            _g_b_p = utils.obr_ring_bounds(_g_ranges_p, int(st.session_state.get("pred_swing", 500)), _g_extra_p)
            if _g_b_p[0] is not None:
                _g_obr_p = dict(zip(("obr_lo", "obr_hi", "sacf_lo", "sacf_hi"), _g_b_p))
        # Current leverage is prospective - the game state pulled from the
        # Google Sheet for the upcoming plate appearance (outs/obc/score),
        # not whatever the pitcher's most recent historical play happened
        # to be.
        _cf_gs_outs_p    = int(st.session_state.get("mgr_sheet_outs") or 0)
        _cf_gs_obc_p     = st.session_state.get("mgr_sheet_obc") or "000"
        _cf_gs_inn_p     = int(st.session_state.get("mgr_inning", 1))
        _cf_gs_half_p    = str(st.session_state.get("mgr_half", "Top")).lower()
        _cf_gs_away_p    = int(st.session_state.get("mgr_away_score", 0))
        _cf_gs_home_p    = int(st.session_state.get("mgr_home_score", 0))

        # The expected-swing-score rim the Context Filters radials wear, so the OBR outline sits on it the same way here.
        # Same cached model call (and the same OBP / SLG pick) as that section, so it is normally a free hit.
        _g_band_p = None
        if result_ranges and not df_p.empty:
            _g_pl_p = (
                _pitch_likelihood_explain(
                    df_p, tab_p_pitcher, hist_id, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                    leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                )
                if hist_id else
                _pitch_likelihood_prediction(
                    df_p, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                    leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                    live_inning=_cf_gs_inn_p, live_half=_cf_gs_half_p, live_outs=_cf_gs_outs_p,
                    live_obc=_cf_gs_obc_p, live_away_score=_cf_gs_away_p, live_home_score=_cf_gs_home_p,
                )
            )
            if _g_pl_p is not None:
                _g_band_p = utils.expected_swing_scores(
                    _g_pl_p["combined"], result_ranges,
                    "obp" if st.session_state.get(f"p_pl_swing_metric_{tab_p_pitcher}", "OBP") == "OBP" else "slg")

        # ── at a glance ──────────────────────────────────────────────────────────
        st.divider()
        _perf_mark("Pitcher: At a Glance")
        # The page layout is centered (a ~730px column); this one section breaks out to the window's width so the radials
        # are big and 5 fit across. Columns wrap below 230px each, so narrow windows and phones still read.
        _wide_css = """
        @media (min-width: 900px) {
          .st-key-KEY { width: 96vw !important; max-width: 96vw !important; position: relative; left: 50%;
                                transform: translateX(-50%); }
          .stApp:has([data-testid="stSidebar"][aria-expanded="true"]) .st-key-KEY {
                                width: calc(96vw - 21rem) !important; max-width: calc(96vw - 21rem) !important; }
        }
        .st-key-KEY [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: 0.25rem; }
        .st-key-KEY [data-testid="stColumn"] { min-width: 230px; flex: 1 1 230px; }
        .st-key-KEY [data-testid="stVerticalBlock"] { gap: 0.25rem; }
        """
        st.markdown("<style>" + "".join(_wide_css.replace("KEY", k) for k in ("glance_wide", "game_wide")) + "</style>",
                    unsafe_allow_html=True)
        with st.container(key="glance_wide"), st.expander("At a Glance", expanded=True):
            @st.fragment
            def _glance_section_p(df_, _g_obr=None, _g_band=None):
                _g1, _g2, _g3, _g4, _g5 = st.columns(5)
                with _g1:
                    _g_implied = st.toggle("Deltas as implied pitches", key="glance_implied_p", value=False,
                                           help="Adds each delta to the last pitch (shadow: to the last swing), so "
                                                "every radial reads on the same 1-1000 wheel.")
                with _g2:
                    # Same estimate the pitch model buckets history with (state only, no matchup ranges)
                    _g_now = utils.compute_leverage_re24(
                        utils.remaining_half_innings(_cf_gs_inn_p, _cf_gs_half_p,
                                                     utils.game_innings(st.session_state.get("mgr_league", "MLN"))),
                        _cf_gs_outs_p, _cf_gs_obc_p,
                        _cf_gs_home_p - _cf_gs_away_p if _cf_gs_half_p == "bottom" else _cf_gs_away_p - _cf_gs_home_p)
                    _g_auto = ("Current game" if _g_now is None else
                               f"Current: {utils.leverage_level(_g_now).title()} ({_g_now:.2f})")
                    _g_level = st.selectbox(
                        "Leverage", ["auto", *utils.LEVERAGE_LEVELS], key="glance_levlvl_p",
                        format_func=lambda v: _g_auto if v == "auto" else v.title(),
                        help="The pitch model's buckets: low under 0.5, med 0.5 to 1.0, high 1.0 and up. Current follows "
                             "the game state on the Manager tab (or the fetched live matchup).")
                with _g3:
                    _g_vw = st.selectbox("Previous pitch window", [50, 100, 125, 200, 250, 500], index=1,
                                         key="glance_vw_p")
                with _g4:
                    _g_dw = st.selectbox("Previous delta window", [25, 50, 100, 125, 250, 500], index=2,
                                         key="glance_dw_p")
                with _g5:
                    _g_first_sel = st.selectbox(
                        "Coming pitch", ["auto", "app", "inn", "none"], key="glance_first_p",
                        format_func={"auto": "Auto", "app": "First of appearance", "inn": "First of inning",
                                     "none": "Neither"}.get,
                        help="Auto: the pitcher's first pitch of the appearance, or first of a new half-inning, in the "
                             "live game (or the loaded historical play). Then his history on that kind of pitch fills "
                             "the empty spots in the last row. Pick one to see it regardless.")
                if df_.empty:
                    st.caption("No pitches before this point.")
                    return
                if _g_first_sel != "auto":
                    _g_first = None if _g_first_sel == "none" else _g_first_sel
                elif hist_id:
                    _g_first = glance.historical_first(df_p, hist_id)
                else:
                    _g_first = glance.upcoming_first(df_, st.session_state.get("game_tab_game_id"),
                                                     _cf_gs_inn_p, _cf_gs_half_p)
                _g_ctx, _g_figs = glance.panels(df_, implied=_g_implied, leverage=_g_now, level=None if _g_level == "auto" else _g_level,
                                                value_width=_g_vw, delta_width=_g_dw, obr=_g_obr,
                                                score_band=_g_band, first=_g_first)
                _g_key = " &nbsp; ".join(f"<span style='color:{c}'>&#9679;</span> {label}"
                                         for label, c in glance.color_key())
                _g_delta = "-" if _g_ctx["last_delta"] is None else f"{_g_ctx['last_delta']:+d}"
                st.markdown(f"Last pitch **{_g_ctx['last_pitch']}** &middot; last delta **{_g_delta}** &middot; "
                            f"last result **{_g_ctx['last_result'] or '-'}** &nbsp;&nbsp; {_g_key}",
                            unsafe_allow_html=True)
                st.caption(glance.COLOR_NOTE)
                # Every radial shares one swing: drag it around any rim and all of them follow in the browser.
                _g_sw = int(st.session_state.get("pred_swing", 500))
                _g_rng = None
                if _g_obr and _g_obr.get("obr_hi") is not None:       # half-widths; the page re-centers them on the dragged swing
                    _g_rng = {"obr": (_g_obr["obr_hi"] - _g_sw) % 1000, "obr_color": "#9aa0a6",
                              "sacf": (_g_obr["sacf_hi"] - _g_sw) % 1000 if _g_obr.get("sacf_hi") is not None else None,
                              "sacf_color": "#c4c7cb"}
                _g_picked = glance_drag.render(
                    _g_figs, _g_ctx, swing=_g_sw, implied=_g_implied,
                    dark=_dark_mode, ranges=_g_rng,
                    can_apply=bool(result_ranges), key="glance_drag_p")
                if _g_picked is not None:
                    st.session_state["_pend_swing"] = _g_picked
                    st.rerun()
                st.caption("Drag around the outer edge of any radial to move the swing (gold) on all of them."
                           + (" The outlined rim arc is its on-base range"
                              + (" (rim color = expected swing score at each spot)." if _g_band is not None else ".")
                              if _g_obr else ""))

            _glance_section_p(df_p_pred, _g_obr_p, _g_band_p)

        # ── combined pitch likelihood ────────────────────────────────────────────
        st.divider()
        _perf_mark("Pitcher: Combined Pitch Likelihood")
        with st.expander("Combined Pitch Likelihood", expanded=not _simple_mode):
            @st.fragment
            def _pitch_likelihood_section_p(df_p, df_p_full, hist_id):
                _pl_payload = None
                if hist_id:
                    _pl_payload = _pitch_likelihood_explain(
                        df_p_full, tab_p_pitcher, hist_id, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                        leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                    )
                    if _pl_payload is None:
                        st.caption("Not enough history before this pitch yet (need at least 2 prior pitches).")
                        return
                    _pl = {"state": _pl_payload["state"], "baseline": _pl_payload["baseline"],
                           "signals": _pl_payload["signals"], "combined": _pl_payload["combined"]}
                else:
                    _pl = _pitch_likelihood_prediction(
                        df_p, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                        leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                        # Same prospective game state the Context Filters
                        # section's own live Leverage caption already reads -
                        # activates the leverage signal here too instead of
                        # always sitting it out in live mode.
                        live_inning=_cf_gs_inn_p, live_half=_cf_gs_half_p, live_outs=_cf_gs_outs_p,
                        live_obc=_cf_gs_obc_p, live_away_score=_cf_gs_away_p, live_home_score=_cf_gs_home_p,
                    )
                    if _pl is None:
                        st.caption("Not enough history yet for a prediction (need at least 2 prior pitches).")
                        return

                _pl_state = _pl["state"]
                st.caption(
                    f"Most recent pitch: **{_pl_state['prev_pitch']}** &middot; "
                    f"Most recent PA result: **{_pl_state['prev_result_cat'] or '(none yet)'}**"
                    + (f" &middot; Leverage: **{_pl_state['target_leverage']:.2f}**"
                       if _pl_state.get('target_leverage') is not None else "")
                )
                if _pl_payload is not None:
                    _better = _pl_payload["logloss_combined"] < _pl_payload["logloss_baseline"]
                    st.caption(
                        f"Actual pitch thrown: **{_pl_payload['actual']}** &middot; "
                        f"log-loss baseline **{_pl_payload['logloss_baseline']:.3f}** &rarr; "
                        f"combined **{_pl_payload['logloss_combined']:.3f}** "
                        f"({'better' if _better else 'worse'}) &middot; PIT **{_pl_payload['pit']:.3f}**"
                    )
                if result_ranges:
                    st.markdown("**Expected Swing Score**")
                    st.caption("Combines pitch likelihoods and batter's ranges to optimize for either OBP/SLG.")
                    _pl_swing_metric = st.radio(
                        "Metric", ["OBP", "SLG"], horizontal=True, key=f"p_pl_swing_metric_{tab_p_pitcher}",
                    )
                    _pl_swing_metric_key = "obp" if _pl_swing_metric == "OBP" else "slg"
                    _pl_base_scores = utils.expected_swing_scores(
                        _pl["baseline"], result_ranges, _pl_swing_metric_key)
                    _pl_comb_scores = utils.expected_swing_scores(
                        _pl["combined"], result_ranges, _pl_swing_metric_key)
                    _pl_signal_scores = [
                        {"name": s["name"],
                         "scores": utils.expected_swing_scores(s["density"], result_ranges, _pl_swing_metric_key)}
                        for s in _pl["signals"]
                    ]
                    # Same last-100 replay the Suggested-Swing Backtest
                    # below uses (identical cache key), so this is free once
                    # either has run.
                    with st.spinner("Placing this prediction in context..."):
                        _pl_hist_pts = _recent_pitch_densities_cached(
                            df_p, 100, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                            leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                        )
                    _pl_conf = utils.swing_confidence_summary(
                        _pl["baseline"], _pl["combined"], _pl_swing_metric_key, result_ranges=result_ranges,
                        history_points=_pl_hist_pts)
                    _pl_conf_text = utils.swing_confidence_text(_pl_conf, _pl_swing_metric)
                    for _pl_conf_line in _pl_conf_text.split("\n"):
                        st.caption(_pl_conf_line)
                    _pl_shown_options = (["baseline"] + [k for k in utils._PL_SIGNAL_ORDER
                                          if k in {s["name"] for s in _pl_signal_scores}] + ["combined"])
                    _pl_shown = st.pills(
                        "Show on the radial", _pl_shown_options, selection_mode="multi",
                        default=[k for k in utils._PL_SWING_DEFAULT_SHOWN if k in _pl_shown_options],
                        format_func=lambda k: {"baseline": "Baseline", "combined": "Model (combined)"}.get(
                            k, utils._PL_SIGNAL_LABELS.get(k, k)),
                        key="p_pl_swing_shown",
                        help="Pick just one to see it as a heat ring.",
                    )
                    st.plotly_chart(
                        utils.expected_swing_score_radial_chart(
                            _pl_base_scores, _pl_signal_scores, _pl_comb_scores, _pl_swing_metric,
                            dark_mode=_dark_mode, shown=_pl_shown),
                        width="stretch", config={"displayModeBar": False}, key="p_pl_swing_radial",
                    )

                    # Every indication's own best swing in one place - the
                    # chart above only stars what is picked (any more
                    # stars and it's unreadable), so this table is where the
                    # other 7 signals' own suggested swing actually shows.
                    _swing_table_rows = [{
                        "Indication": "Baseline", "Best swing": int(np.argmax(_pl_base_scores)) + 1,
                        _pl_swing_metric: float(np.max(_pl_base_scores)),
                    }]
                    _pl_signal_scores_by_name = {s["name"]: s["scores"] for s in _pl_signal_scores}
                    for _sig_name in utils._PL_SIGNAL_ORDER:
                        _sig_scores = _pl_signal_scores_by_name.get(_sig_name)
                        if _sig_scores is None:
                            continue
                        _swing_table_rows.append({
                            "Indication": utils._PL_SIGNAL_LABELS[_sig_name],
                            "Best swing": int(np.argmax(_sig_scores)) + 1,
                            _pl_swing_metric: float(np.max(_sig_scores)),
                        })
                    _swing_table_rows.append({
                        "Indication": "Model (combined)", "Best swing": int(np.argmax(_pl_comb_scores)) + 1,
                        _pl_swing_metric: float(np.max(_pl_comb_scores)),
                    })
                    st.dataframe(
                        pd.DataFrame(_swing_table_rows), hide_index=True, use_container_width=True,
                        column_config={_pl_swing_metric: st.column_config.NumberColumn(format="%.3f")},
                    )

                _pl_default_pitch = (_pl_payload["actual"] if _pl_payload is not None
                                      else int(np.argmax(_pl["combined"])) + 1)
                _pl_inspect = st.number_input(
                    "Inspect pitch value", min_value=1, max_value=1000,
                    value=_pl_default_pitch, step=1, key=f"p_pl_inspect_{tab_p_pitcher}",
                    help="Defaults to the actual pitch thrown when grading a historical pitch, "
                         "otherwise the model's own top-predicted value.",
                )
                st.plotly_chart(
                    utils.pitch_likelihood_breakdown_chart(
                        _pl["baseline"], _pl["signals"], DEFAULT_WEIGHTS, 20.0,
                        int(_pl_inspect), dark_mode=_dark_mode, combined=_pl["combined"]),
                    width="stretch", config={"displayModeBar": False}, key="p_pl_breakdown",
                )

            _pitch_likelihood_section_p(df_p, df_p, hist_id)

            st.divider()
            st.markdown("**Suggested-Swing Backtest**")
            if not result_ranges:
                st.caption("Load a matchup (Fetch Live Matchup, or Historical / Manual) to get result "
                           "ranges first - this needs them to score a swing.")
            else:
                @st.fragment
                def _suggest_swing_backtest_section_p(df_p, result_ranges):
                    _swbt_n = 100
                    _swbt_metric = st.radio("Metric", ["OBP", "SLG"], horizontal=True,
                                            key=f"p_swbt_metric_{tab_p_pitcher}")

                    with st.spinner(f"Walking the last {_swbt_n} pitches..."):
                        _swbt_pts = _recent_pitch_densities_cached(
                            df_p, _swbt_n, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                            leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                        )
                    if not _swbt_pts:
                        st.caption("Not enough history yet for this window.")
                        return

                    _swbt_metric_key = "obp" if _swbt_metric == "OBP" else "slg"

                    # Fixed display order/keys/labels, same set every run -
                    # baseline and combined always have real data (every
                    # backtest point carries a real target_row), individual
                    # signals may not at every point (e.g. delta_sequence at
                    # a game's first pitch) - those points get None rather
                    # than dropping the whole row, so the grid/table/rolling
                    # chart below all stay aligned on the same N columns.
                    # "model_peak" isolates what the FFT/ranges-optimization
                    # step is actually buying over the naive "just swing at
                    # the model's own single most-likely pitch" strategy -
                    # same combined density as "Model (FFT-optimal)", just
                    # argmax'd directly instead of run through suggest_swing_
                    # from_density, so it needs no result_ranges to CHOOSE
                    # the swing (only to score the outcome, same as every
                    # other row here).
                    _swbt_keys = (["baseline"] + list(utils._PL_SIGNAL_ORDER)
                                  + ["model_peak", "combined"])
                    _swbt_labels = {"baseline": "Baseline", "model_peak": "Model (peak)",
                                    "combined": "Model (FFT-optimal)", **utils._PL_SIGNAL_SHORT_LABELS}
                    _swbt_results_by_key: dict[str, list[str | None]] = {k: [] for k in _swbt_keys}
                    # Every backtested pitch's own combined-model ("Model
                    # (FFT-optimal)") suggested swing, keyed by that pitch's
                    # id - stashed in session_state below so the Last N
                    # Pitches chart (outside this fragment, further down the
                    # page) can overlay it on the real pitch/swing lines.
                    _swbt_combined_swing_by_id: dict[int, int] = {}
                    for _pt in _swbt_pts:
                        _sig_density_by_name = {s["name"]: s["density"] for s in _pt["signals"]}
                        for _key in _swbt_keys:
                            if _key == "model_peak":
                                _swing = int(np.argmax(_pt["combined"])) + 1
                            else:
                                _density = (_pt["baseline"] if _key == "baseline"
                                            else _pt["combined"] if _key == "combined"
                                            else _sig_density_by_name.get(_key))
                                if _density is None:
                                    _swbt_results_by_key[_key].append(None)
                                    continue
                                _swing, _ = utils.suggest_swing_from_density(
                                    _density, result_ranges, _swbt_metric_key)
                            if _key == "combined":
                                _swbt_combined_swing_by_id[int(_pt["id"])] = _swing
                            _diff = utils.circular_diff(_pt["actual"], _swing)
                            _swbt_results_by_key[_key].append(utils._diff_to_result(_diff, result_ranges))

                    st.session_state[f"p_swbt_model_swing_{tab_p_pitcher}"] = {
                        "by_id": _swbt_combined_swing_by_id, "n": _swbt_n, "metric": _swbt_metric,
                    }

                    _swbt_rows = [{"key": k, "label": _swbt_labels[k], "results": _swbt_results_by_key[k]}
                                  for k in _swbt_keys]

                    # Column set for the per-result-type counts, in the
                    # active result_ranges' own lo-to-hi order (reads
                    # best-to-worst/worst-to-best the same way that ranges
                    # table already does) rather than alphabetical.
                    _swbt_seen_results = {res for r in _swbt_rows for res in r["results"] if res is not None}
                    _swbt_result_cols = [res for res, _, _ in result_ranges if res in _swbt_seen_results]

                    _swbt_table_rows = []
                    for r in _swbt_rows:
                        _avail = [res for res in r["results"] if res is not None]
                        _row_data = {
                            "Indication": r["label"], "N": len(_avail),
                            _swbt_metric: (sum(utils.result_metric_value(res, _swbt_metric_key) for res in _avail)
                                          / len(_avail)) if _avail else None,
                        }
                        _counts = pd.Series(_avail).value_counts() if _avail else pd.Series(dtype=int)
                        for _res_col in _swbt_result_cols:
                            _row_data[_res_col] = int(_counts.get(_res_col, 0))
                        _swbt_table_rows.append(_row_data)
                    _swbt_avg_table = pd.DataFrame(_swbt_table_rows)

                    st.plotly_chart(
                        utils.suggested_swing_backtest_chart(_swbt_rows, dark_mode=_dark_mode),
                        width="stretch", config={"displayModeBar": False}, key="p_swbt_chart",
                    )
                    st.dataframe(
                        _swbt_avg_table, hide_index=True, use_container_width=True,
                        column_config={_swbt_metric: st.column_config.NumberColumn(format="%.3f")},
                        # Explicit column_order (rather than letting Streamlit infer
                        # it) - the OBP/SLG column is a different NAME each time this
                        # fragment reruns on the Metric toggle, and without an
                        # explicit order the dataframe widget's own client-side
                        # column layout/visibility state (keyed to this same call
                        # site across reruns) doesn't always remap a newly-renamed
                        # column to "visible, right after N" - it can land hidden
                        # and pushed to the end instead.
                        column_order=["Indication", "N", _swbt_metric] + _swbt_result_cols,
                    )

                    # ── rolling performance ──────────────────────────────────────
                    st.markdown("**Rolling Performance**")
                    _swbt_window = st.slider(
                        "Rolling window (pitches)", 3, max(3, len(_swbt_pts)), min(30, len(_swbt_pts)),
                        key=f"p_swbt_window_{tab_p_pitcher}",
                    )
                    _swbt_rolling_rows = [
                        {"key": r["key"], "label": r["label"],
                         "values": [utils.result_metric_value(res, _swbt_metric_key) if res is not None
                                    else float("nan") for res in r["results"]]}
                        for r in _swbt_rows
                    ]
                    st.plotly_chart(
                        utils.suggested_swing_rolling_chart(
                            _swbt_rolling_rows, _swbt_window, _swbt_metric, dark_mode=_dark_mode,
                            default_shown=("combined", "pitch_sequence", "delta_sequence")),
                        width="stretch", config={"displayModeBar": False}, key="p_swbt_rolling_chart",
                    )

                _suggest_swing_backtest_section_p(df_p_pred, result_ranges)


        # ── recent PA window - shared by the percentile card and the Last N chart ──
        if tab_p_pitcher != "All":
            n_pitches = st.slider("Recent PA Window", 5, 100, 50, step=5, key="last_n_pitch")
        else:
            n_pitches = st.session_state.get("last_n_pitch", 50)

        # A pending pill selection (Optimal Swing "use this swing" pills, set
        # further down and consumed here) must land in session_state BEFORE
        # the Proposed Swing widget below instantiates with key="pred_swing" -
        # Streamlit forbids mutating a widget's session_state key after that
        # widget has already been instantiated in the same run.
        if "_pend_swing" in st.session_state:
            st.session_state["pred_swing"] = st.session_state.pop("_pend_swing")
        for _pk in st.session_state.pop("_pills_rst_p", []):
            st.session_state[_pk] = None

        # Proposed Swing (+ Swing Type) live here (rather than down in Swing
        # Analyzer, where the rest of that section's controls stay) so both
        # are set before Swing Suggestions reads them - pred_swing via
        # st.session_state, active_ranges via the local variable below, which
        # stays in scope for the OBR overlay and for Swing Analyzer further
        # down since Python doesn't scope by indentation.
        active_ranges = result_ranges
        if result_ranges:
            if "pred_swing" not in st.session_state:
                st.session_state["pred_swing"] = 500
            _ps_col, _st_col = st.columns([2, 1])
            with _ps_col:
                st.number_input("Proposed Swing", min_value=1, max_value=1000,
                                 step=1, key="pred_swing")
            with _st_col:
                _swing_type_keys = {
                    "Normal Swing":     None,
                    "Bunt":             "pred_bunt_ranges",
                    "Hit and Run":      "pred_hnr_ranges",
                    "Infield In":       "pred_ifinfield_ranges",
                    "HnR & Infield In": "pred_hnr_ifin_ranges",
                }
                # Same situational rules as the Hit & Run?/Infield In? checkboxes
                # in the Range Calculator (outs < 2 + specific runner states),
                # read from whichever state source matches the current mode -
                # the live-fetched game state in Fetch Live Matchup, the manual
                # Range Calculator inputs in Historical/Manual.
                if pred_mode == "Fetch Live Matchup":
                    _sv_outs = int(st.session_state.get("mgr_sheet_outs") or 0)
                    _sv_obc  = st.session_state.get("mgr_sheet_obc") or "000"
                else:
                    _sv_outs = int(st.session_state.get("pred_calc_outs", 0) or 0)
                    _sv_named_obc = (
                        ("1" if st.session_state.get("pred_calc_3b", "Empty") != "Empty" else "0")
                        + ("1" if st.session_state.get("pred_calc_2b", "Empty") != "Empty" else "0")
                        + ("1" if st.session_state.get("pred_calc_1b", "Empty") != "Empty" else "0")
                    )
                    _sv_hist_obc = st.session_state.get("pred_calc_hist_obc", "000") or "000"
                    _sv_obc = "".join(n if n == "1" else h for n, h in zip(_sv_named_obc, _sv_hist_obc))
                _sv_hnr_ok  = _sv_outs < 2 and _sv_obc in {"001", "010", "011", "101"}
                _sv_ifin_ok = _sv_outs < 2 and _sv_obc[:1] == "1"
                _swing_type_valid = {
                    "Normal Swing":     True,
                    "Bunt":             True,
                    "Hit and Run":      _sv_hnr_ok,
                    "Infield In":       _sv_ifin_ok,
                    "HnR & Infield In": _sv_hnr_ok and _sv_ifin_ok,
                }
                _swing_type_opts = [k for k in _swing_type_keys if _swing_type_valid[k]]
                if st.session_state.get("swing_type_sel") not in _swing_type_opts:
                    st.session_state["swing_type_sel"] = "Normal Swing"
                st.selectbox("Swing Type", _swing_type_opts, key="swing_type_sel")
            _sv_ranges_key = _swing_type_keys.get(st.session_state.get("swing_type_sel", "Normal Swing"))
            # Falls back to Normal Swing ranges when the selected scenario's
            # sheet wasn't fetched (e.g. Historical/Manual mode, or no stadium
            # sheet configured for this matchup) rather than leaving it empty.
            active_ranges = (st.session_state.get(_sv_ranges_key) if _sv_ranges_key else None) or result_ranges

            # SacF/DSacF are outs but run-scoring - optionally fold them into OBR
            # for scoring/overlay purposes on this page only (utils._OBR itself is
            # left untouched so nothing else on the site is affected). GORA sits
            # between BB and DSacF/SacF in the range table, so it's pulled in too
            # whenever this is on - otherwise the "extended OBR" would have a gap
            # of true outs (GORA) sitting inside its outer boundary.
            _obr_sac_present_p = any(r in ("SacF", "DSacF") for r, _lo, _hi in active_ranges)
            if _obr_sac_present_p:
                st.toggle(
                    "Include SacF/DSacF in OBR", key="obr_incl_sac_p", value=False,
                    help="Sac flies are outs but run-scoring - optionally count them (and GORA, "
                         "which sits between BB and the sac flies) as on-base for Swing "
                         "Suggestions, Optimal Swing, and the OBR overlays below.",
                )
            _obr_extra_p = frozenset({"SacF", "DSacF", "GORA"}) if st.session_state.get("obr_incl_sac_p") else frozenset()

            # OBR is always symmetric around the swing (+/- obr_max, a constant set
            # by the active ranges) - so setting one edge fully determines the swing.
            _obr_max_p = max((hi for r, _lo, hi in active_ranges if r in (utils._OBR | _obr_extra_p)), default=0)
            _pred_swing_val_p = int(st.session_state.get("pred_swing", 500))
            if _obr_max_p:
                _obr_lo_p = ((_pred_swing_val_p - _obr_max_p - 1) % 1000) + 1
                _obr_hi_p = ((_pred_swing_val_p + _obr_max_p - 1) % 1000) + 1

                with st.expander("Set Proposed Swing via OBR edge"):
                    st.caption(f"OBR is currently ±{_obr_max_p} around your swing "
                               f"({_obr_lo_p}-{_obr_hi_p}). Enter one edge to back-solve the swing.")
                    _edge_c1, _edge_c2, _edge_c3 = st.columns([1, 1, 1])
                    with _edge_c1:
                        _edge_side_p = st.radio("Edge", ["Low", "High"], key="obr_edge_side_p", horizontal=True)
                    with _edge_c2:
                        _edge_val_p = st.number_input("OBR edge value", min_value=1, max_value=1000,
                                                       step=1, key="obr_edge_val_p")
                    with _edge_c3:
                        st.write("")
                        st.write("")
                        if st.button("Apply", key="obr_edge_apply_p"):
                            if _edge_side_p == "Low":
                                _new_swing_p = ((int(_edge_val_p) + _obr_max_p - 1) % 1000) + 1
                            else:
                                _new_swing_p = ((int(_edge_val_p) - _obr_max_p - 1) % 1000) + 1
                            st.session_state["_pend_swing"] = _new_swing_p
                            st.rerun()

            # Ring overlays for the Context Filters radials further down (OBR,
            # optionally a wider SacF ring outside it) - off until the swing has
            # been moved from its untouched 500 default (or stays off entirely
            # if it never had an OBR to begin with), so radials don't show a
            # ring nobody asked for just because Proposed Swing defaults to 500.
            # SacF/DSacF's own range is looked up independently of the "Include
            # SacF/DSacF in OBR" toggle above - that toggle widens the core OBR
            # ring itself, so a separate SacF ring only adds anything when SacF
            # extends further out than whatever's already folded into OBR.
            _swing_touched_p = _pred_swing_val_p != 500
            _ring_obr_lo_p = _ring_obr_hi_p = _ring_sacf_lo_p = _ring_sacf_hi_p = None
            if _obr_max_p and _swing_touched_p:
                _ring_obr_lo_p, _ring_obr_hi_p, _ring_sacf_lo_p, _ring_sacf_hi_p = utils.obr_ring_bounds(
                    active_ranges, _pred_swing_val_p, _obr_extra_p)

        # ── context filters for the radial views ────────────────────────────────
        _perf_mark("Pitcher: Context Filters")
        with st.expander("Context Filters", expanded=True):
            st.caption("Condition the radial views below on what led into each historical pitch. "
                       "Active filters combine together.")
            _pf_sorted_p    = df_p_pred.sort_values("id") if not df_p_pred.empty else df_p_pred
            _pf_pitches_p   = _pf_sorted_p["pitch"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_delta_p     = _pf_sorted_p["pitch_circ_delta"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_delta2_p    = _pf_sorted_p["pitch_circ_delta2_signed"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_shadow_delta_p = _pf_sorted_p["pitch_shadow_delta_signed"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_team_swing_delta_p = _pf_sorted_p["pitch_team_swing_delta_signed"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_est_delta_p = _pf_sorted_p["pitch_est_delta_signed"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_swings_p    = _pf_sorted_p["swing"].dropna().astype(int).tolist() if not _pf_sorted_p.empty else []
            _pf_results_p   = _pf_sorted_p["result"].dropna().tolist() if not _pf_sorted_p.empty else []

            # Pre-read each widget's current (or preset-default) value from
            # session_state so the toggle label can show it before the widget
            # itself renders further down - Streamlit keeps a widget's state
            # keyed across reruns even on runs where it isn't drawn.
            _cf_pitch_def_p  = _pf_pitches_p[-1] if _pf_pitches_p else 500
            _cf_pitch_w_pre  = st.session_state.get("ctx_pitch_w_p", 100)
            _cf_pitch_v_pre  = int(st.session_state.get(f"ctx_pitch_v_p_{tab_p_pitcher}", _cf_pitch_def_p))
            _cf_pitch_lo_pre, _cf_pitch_hi_pre = utils._centered_match_interval(
                _cf_pitch_v_pre, _cf_pitch_w_pre, domain_hi=1000, domain_lo=1)
            _cf_pitch_lbl_p  = f"Prev pitch ({utils.fmt_bucket(_cf_pitch_lo_pre, _cf_pitch_hi_pre)})"

            _cf_delta_def_p  = _pf_delta_p[-1] if _pf_delta_p else 100
            _cf_delta_w_pre  = st.session_state.get("ctx_delta_w_p", 100)
            _cf_delta_v_pre  = int(st.session_state.get(f"ctx_delta_v_p_{tab_p_pitcher}", _cf_delta_def_p))
            if st.session_state.get("ctx_delta_abs_p", False):
                _cf_delta_lo_pre, _cf_delta_hi_pre = utils._abs_match_interval(_cf_delta_v_pre, _cf_delta_w_pre)
                _cf_delta_lbl_p  = f"Prev |Δ| ({_cf_delta_lo_pre}-{_cf_delta_hi_pre})"
            else:
                _cf_delta_lo_pre, _cf_delta_hi_pre = utils._centered_match_interval(
                    _cf_delta_v_pre, _cf_delta_w_pre, domain_hi=500, domain_lo=-500)
                _cf_delta_lbl_p  = f"Prev Δ ({utils.fmt_bucket(_cf_delta_lo_pre, _cf_delta_hi_pre)})"

            _cf_delta2_def_p = _pf_delta2_p[-1] if _pf_delta2_p else 100
            _cf_delta2_w_pre = st.session_state.get("ctx_delta2_w_p", 100)
            _cf_delta2_v_pre = int(st.session_state.get(f"ctx_delta2_v_p_{tab_p_pitcher}", _cf_delta2_def_p))
            _cf_delta2_lo_pre, _cf_delta2_hi_pre = utils._centered_match_interval(
                _cf_delta2_v_pre, _cf_delta2_w_pre, domain_hi=500, domain_lo=-500)
            _cf_delta2_lbl_p = f"Prev Δ² ({utils.fmt_bucket(_cf_delta2_lo_pre, _cf_delta2_hi_pre)})"

            _cf_shadow_delta_def_p = _pf_shadow_delta_p[-1] if _pf_shadow_delta_p else 100
            _cf_shadow_delta_w_pre = st.session_state.get("ctx_shadow_delta_w_p", 100)
            _cf_shadow_delta_v_pre = int(st.session_state.get(f"ctx_shadow_delta_v_p_{tab_p_pitcher}", _cf_shadow_delta_def_p))
            _cf_shadow_delta_lo_pre, _cf_shadow_delta_hi_pre = utils._centered_match_interval(
                _cf_shadow_delta_v_pre, _cf_shadow_delta_w_pre, domain_hi=500, domain_lo=-500)
            _cf_shadow_delta_lbl_p = f"Prev Shadow Δ ({utils.fmt_bucket(_cf_shadow_delta_lo_pre, _cf_shadow_delta_hi_pre)})"

            _cf_team_swing_def_p = _pf_team_swing_delta_p[-1] if _pf_team_swing_delta_p else 100
            _cf_team_swing_w_pre = st.session_state.get("ctx_team_swing_w_p", 100)
            _cf_team_swing_v_pre = int(st.session_state.get(f"ctx_team_swing_v_p_{tab_p_pitcher}", _cf_team_swing_def_p))
            _cf_team_swing_lo_pre, _cf_team_swing_hi_pre = utils._centered_match_interval(
                _cf_team_swing_v_pre, _cf_team_swing_w_pre, domain_hi=500, domain_lo=-500)
            _cf_team_swing_lbl_p = f"Prev Team Swing Δ ({utils.fmt_bucket(_cf_team_swing_lo_pre, _cf_team_swing_hi_pre)})"

            _cf_est_def_p = _pf_est_delta_p[-1] if _pf_est_delta_p else 100
            _cf_est_w_pre = st.session_state.get("ctx_est_w_p", 100)
            _cf_est_v_pre = int(st.session_state.get(f"ctx_est_v_p_{tab_p_pitcher}", _cf_est_def_p))
            _cf_est_lo_pre, _cf_est_hi_pre = utils._centered_match_interval(
                _cf_est_v_pre, _cf_est_w_pre, domain_hi=500, domain_lo=-500)
            _cf_est_lbl_p = f"Prev Est. Δ ({utils.fmt_bucket(_cf_est_lo_pre, _cf_est_hi_pre)})"

            _cf_result_def_p = (utils.seq_result_category(_pf_results_p[-1])
                                if _pf_results_p else utils.SEQ_RESULT_CATEGORIES[2])
            # Static toggle label on purpose: a label that embeds the current
            # selection changes the widget's identity every time the selection
            # changes, which resets the toggle (and the selections under it)
            # to off. The current selection is echoed in a caption instead.
            _cf_result_lbl_p = "Prev result"

            _cf_gs_remaining_p = utils.remaining_half_innings(
                _cf_gs_inn_p, _cf_gs_half_p, utils.game_innings(st.session_state.get("mgr_league", "MLN")))
            _cf_gs_lead_p    = (_cf_gs_home_p - _cf_gs_away_p if _cf_gs_half_p == "bottom"
                                else _cf_gs_away_p - _cf_gs_home_p)
            # Mirror the Manager tab's own Leverage caption exactly when the live
            # matchup's ranges are loaded, so the two tabs agree; fall back to the
            # generic RE24 estimate (state-only, no matchup ranges needed) otherwise.
            _cf_cur_leverage_p = (
                utils.compute_leverage(result_ranges, _cf_gs_remaining_p, _cf_gs_outs_p,
                                       _cf_gs_obc_p, _cf_gs_lead_p)
                if result_ranges else
                utils.compute_leverage_re24(_cf_gs_remaining_p, _cf_gs_outs_p, _cf_gs_obc_p, _cf_gs_lead_p)
            )
            _cf_leverage_lbl_p = (f"Leverage ({_cf_cur_leverage_p:.2f})" if _cf_cur_leverage_p is not None
                                  else "Leverage (n/a)")

            _cfp1, _cfp2 = st.columns(2)
            with _cfp1:
                _cf_pitch_on_p = st.toggle(_cf_pitch_lbl_p, key="ctx_pitch_on_p", value=False)
                _cf_pitch_bucket_p = None
                _cf_pitch_bucket2_p = None
                _cf_pitch_dir_p = None
                if _cf_pitch_on_p:
                    _cf_pitch_w_p = st.select_slider("Bucket size", options=[50, 100, 125, 200, 250, 500],
                                                      value=100, key="ctx_pitch_w_p")
                    _cf_pitch_val_p = st.number_input(
                        "Previous pitch value", min_value=1, max_value=1000, value=_cf_pitch_def_p,
                        step=1, key=f"ctx_pitch_v_p_{tab_p_pitcher}",
                    )
                    _cf_pitch_dir_label_p = st.radio(
                        "Δ into the previous pitch", ["Any", "Negative", "Positive"], horizontal=True,
                        key="ctx_pitch_dir_p",
                        help="Only keep sequences where the move INTO that previous pitch was downward "
                             "(negative Δ) or upward (positive Δ). Any (default) ignores how it got there.")
                    _cf_pitch_dir_p = {"Any": None, "Negative": "neg", "Positive": "pos"}[_cf_pitch_dir_label_p]
                    _cf_pitch_bucket_p = utils._centered_match_interval(
                        int(_cf_pitch_val_p), _cf_pitch_w_p, domain_hi=1000, domain_lo=1)
                    _cf_pitch_seq3_on_p = st.toggle(
                        "3-pitch pattern", key="ctx_pitch_seq3_p", value=False,
                        help="Also require the pitch two pitches back to match a bucket "
                             "centered on its own value, turning the 2-pitch match above "
                             "into a 3-pitch one.")
                    if _cf_pitch_seq3_on_p:
                        _cf_pitch_def2_p = _pf_pitches_p[-2] if len(_pf_pitches_p) >= 2 else _cf_pitch_def_p
                        _cf_pitch_val2_p = st.number_input(
                            "Prev-2 pitch value", min_value=1, max_value=1000, value=_cf_pitch_def2_p,
                            step=1, key=f"ctx_pitch_v2_p_{tab_p_pitcher}",
                        )
                        _cf_pitch_bucket2_p = utils._centered_match_interval(
                            int(_cf_pitch_val2_p), _cf_pitch_w_p, domain_hi=1000, domain_lo=1)

                _cf_delta_on_p = st.toggle(_cf_delta_lbl_p, key="ctx_delta_on_p", value=False)
                _cf_delta_bucket_p = None
                _cf_delta_bucket2_p = None
                _cf_delta_abs_p = False
                if _cf_delta_on_p:
                    _cf_delta_w_p = st.select_slider("Bucket size (Δ)", options=[25, 50, 100, 125, 250, 500],
                                                      value=100, key="ctx_delta_w_p")
                    _cf_delta_val_p = st.number_input(
                        "Previous Δ value", min_value=-500, max_value=500, value=_cf_delta_def_p,
                        step=1, key=f"ctx_delta_v_p_{tab_p_pitcher}",
                    )
                    _cf_delta_abs_p = st.toggle(
                        "Unsigned (±Δ)", key="ctx_delta_abs_p", value=False,
                        help="Match the size of the previous Δ, not its direction: a +400 Δ "
                             "with bucket 100 keeps history whose Δ was +350 to +450 OR "
                             "-350 to -450. Near 0 and 500 the window is just narrower.")
                    if _cf_delta_abs_p:
                        _cf_delta_bucket_p = utils._abs_match_interval(int(_cf_delta_val_p), _cf_delta_w_p)
                    else:
                        _cf_delta_bucket_p = utils._centered_match_interval(
                            int(_cf_delta_val_p), _cf_delta_w_p, domain_hi=500, domain_lo=-500)
                    _cf_delta_seq3_on_p = st.toggle(
                        "3-Δ pattern", key="ctx_delta_seq3_p", value=False,
                        help="Also require the Δ two pitches back to match a bucket "
                             "centered on its own value, turning the 2-Δ match above "
                             "into a 3-Δ one.")
                    if _cf_delta_seq3_on_p:
                        _cf_delta_def2_p = _pf_delta_p[-2] if len(_pf_delta_p) >= 2 else _cf_delta_def_p
                        _cf_delta_val2_p = st.number_input(
                            "Prev-2 Δ value", min_value=-500, max_value=500, value=_cf_delta_def2_p,
                            step=1, key=f"ctx_delta_v2_p_{tab_p_pitcher}",
                        )
                        _cf_delta_bucket2_p = (
                            utils._abs_match_interval(int(_cf_delta_val2_p), _cf_delta_w_p) if _cf_delta_abs_p else
                            utils._centered_match_interval(
                                int(_cf_delta_val2_p), _cf_delta_w_p, domain_hi=500, domain_lo=-500))

                _cf_delta2_on_p = st.toggle(_cf_delta2_lbl_p, key="ctx_delta2_on_p", value=False)
                _cf_delta2_bucket_p = None
                _cf_delta2_bucket2_p = None
                if _cf_delta2_on_p:
                    _cf_delta2_w_p = st.select_slider("Bucket size (Δ²)", options=[25, 50, 100, 125, 250, 500],
                                                       value=100, key="ctx_delta2_w_p")
                    _cf_delta2_val_p = st.number_input(
                        "Previous Δ² value", min_value=-500, max_value=500, value=_cf_delta2_def_p,
                        step=1, key=f"ctx_delta2_v_p_{tab_p_pitcher}",
                    )
                    _cf_delta2_bucket_p = utils._centered_match_interval(
                        int(_cf_delta2_val_p), _cf_delta2_w_p, domain_hi=500, domain_lo=-500)
                    _cf_delta2_seq3_on_p = st.toggle(
                        "3-Δ² pattern", key="ctx_delta2_seq3_p", value=False,
                        help="Also require the Δ² two pitches back to match a bucket "
                             "centered on its own value, turning the 2-Δ² match above "
                             "into a 3-Δ² one.")
                    if _cf_delta2_seq3_on_p:
                        _cf_delta2_def2_p = _pf_delta2_p[-2] if len(_pf_delta2_p) >= 2 else _cf_delta2_def_p
                        _cf_delta2_val2_p = st.number_input(
                            "Prev-2 Δ² value", min_value=-500, max_value=500, value=_cf_delta2_def2_p,
                            step=1, key=f"ctx_delta2_v2_p_{tab_p_pitcher}",
                        )
                        _cf_delta2_bucket2_p = utils._centered_match_interval(
                            int(_cf_delta2_val2_p), _cf_delta2_w_p, domain_hi=500, domain_lo=-500)

                _cf_delta2_combined_on_p = st.toggle(
                    "Include Δ² in Combined", key="ctx_delta2_combined_p", value=False,
                    help="Off: the Combined radial overlays only actual pitches and implied-Δ "
                         "points. On: it also overlays the implied-Δ² points shown on the "
                         "Delta² radial above.")

                _cf_shadow_delta_on_p = st.toggle(_cf_shadow_delta_lbl_p, key="ctx_shadow_delta_on_p", value=False,
                                                  help="Shadow Δ: circular distance from the PREVIOUS plate "
                                                       "appearance's swing to this pitch - see the Shadow |Δ| "
                                                       "heatmaps below.")
                _cf_shadow_delta_bucket_p = None
                _cf_shadow_delta_bucket2_p = None
                if _cf_shadow_delta_on_p:
                    _cf_shadow_delta_w_p = st.select_slider("Bucket size (Shadow Δ)", options=[25, 50, 100, 125, 250, 500],
                                                             value=100, key="ctx_shadow_delta_w_p")
                    _cf_shadow_delta_val_p = st.number_input(
                        "Previous Shadow Δ value", min_value=-500, max_value=500, value=_cf_shadow_delta_def_p,
                        step=1, key=f"ctx_shadow_delta_v_p_{tab_p_pitcher}",
                    )
                    _cf_shadow_delta_bucket_p = utils._centered_match_interval(
                        int(_cf_shadow_delta_val_p), _cf_shadow_delta_w_p, domain_hi=500, domain_lo=-500)
                    _cf_shadow_delta_seq3_on_p = st.toggle(
                        "3-Shadow-Δ pattern", key="ctx_shadow_delta_seq3_p", value=False,
                        help="Also require the Shadow Δ two pitches back to match a bucket "
                             "centered on its own value, turning the 2-point match above "
                             "into a 3-point one.")
                    if _cf_shadow_delta_seq3_on_p:
                        _cf_shadow_delta_def2_p = (_pf_shadow_delta_p[-2] if len(_pf_shadow_delta_p) >= 2
                                                   else _cf_shadow_delta_def_p)
                        _cf_shadow_delta_val2_p = st.number_input(
                            "Prev-2 Shadow Δ value", min_value=-500, max_value=500, value=_cf_shadow_delta_def2_p,
                            step=1, key=f"ctx_shadow_delta_v2_p_{tab_p_pitcher}",
                        )
                        _cf_shadow_delta_bucket2_p = utils._centered_match_interval(
                            int(_cf_shadow_delta_val2_p), _cf_shadow_delta_w_p, domain_hi=500, domain_lo=-500)

                # Always on: the "Next Pitch vs Prior Swing" radial only ever shows pitches that followed
                # a swing near the opponent's previous swing, so there is no toggle - just the center and width.
                _cf_pswing_def_p = _pf_swings_p[-1] if _pf_swings_p else 500
                _cf_pswing_w_p = st.select_slider(
                    "Bucket size (Prior swing)", options=[25, 50, 100, 125, 250, 500], value=100,
                    key="ctx_pswing_w_p",
                    help="Always applied to the Next Pitch vs Prior Swing radial: only pitches thrown right "
                         "after an opponent swing inside this window around the value below.")
                _cf_pswing_val_p = st.number_input(
                    "Prior opponent swing", min_value=1, max_value=1000, value=max(1, min(1000, int(_cf_pswing_def_p))),
                    step=1, key=f"ctx_pswing_v_p_{tab_p_pitcher}",
                    help="Defaults to the opponent's most recent swing.")
                _cf_pswing_bucket_p = utils._centered_match_interval(
                    int(_cf_pswing_val_p), _cf_pswing_w_p, domain_hi=1000, domain_lo=1)

                _cf_team_swing_on_p = st.toggle(
                    _cf_team_swing_lbl_p, key="ctx_team_swing_on_p", value=False,
                    help="Narrows the Deltas radial to pitches that followed a hitting-team swing change "
                         "(previous swing to latest swing) in this range - see the Next Pitch Δ vs Prior "
                         "Team Swing Δ heatmap below.")
                _cf_team_swing_bucket_p = None
                _cf_team_swing_bucket2_p = None
                if _cf_team_swing_on_p:
                    _cf_team_swing_w_p = st.select_slider("Bucket size (Team Swing Δ)", options=[25, 50, 100, 125, 250, 500],
                                                           value=100, key="ctx_team_swing_w_p")
                    _cf_team_swing_val_p = st.number_input(
                        "Previous Team Swing Δ value", min_value=-500, max_value=500, value=_cf_team_swing_def_p,
                        step=1, key=f"ctx_team_swing_v_p_{tab_p_pitcher}",
                    )
                    _cf_team_swing_bucket_p = utils._centered_match_interval(
                        int(_cf_team_swing_val_p), _cf_team_swing_w_p, domain_hi=500, domain_lo=-500)
                    _cf_team_swing_seq3_on_p = st.toggle(
                        "3-Team-Swing-Δ pattern", key="ctx_team_swing_seq3_p", value=False,
                        help="Also require the team swing Δ two pitches back to match a bucket "
                             "centered on its own value, turning the 2-point match above "
                             "into a 3-point one.")
                    if _cf_team_swing_seq3_on_p:
                        _cf_team_swing_def2_p = (_pf_team_swing_delta_p[-2] if len(_pf_team_swing_delta_p) >= 2
                                                 else _cf_team_swing_def_p)
                        _cf_team_swing_val2_p = st.number_input(
                            "Prev-2 Team Swing Δ value", min_value=-500, max_value=500, value=_cf_team_swing_def2_p,
                            step=1, key=f"ctx_team_swing_v2_p_{tab_p_pitcher}",
                        )
                        _cf_team_swing_bucket2_p = utils._centered_match_interval(
                            int(_cf_team_swing_val2_p), _cf_team_swing_w_p, domain_hi=500, domain_lo=-500)

                _cf_est_on_p = st.toggle(
                    _cf_est_lbl_p, key="ctx_est_on_p", value=False,
                    help="Estimated Δ: the hitters' latest swing minus the pitch before it - what they "
                         "guessed the pitcher's delta would be. Narrows the Deltas radial to pitches "
                         "that followed an estimated Δ in this range - see the Next Pitch Δ vs Prior "
                         "Est. Δ heatmap below.")
                _cf_est_bucket_p = None
                _cf_est_bucket2_p = None
                if _cf_est_on_p:
                    _cf_est_w_p = st.select_slider("Bucket size (Est. Δ)", options=[25, 50, 100, 125, 250, 500],
                                                    value=100, key="ctx_est_w_p")
                    _cf_est_val_p = st.number_input(
                        "Previous Est. Δ value", min_value=-500, max_value=500, value=_cf_est_def_p,
                        step=1, key=f"ctx_est_v_p_{tab_p_pitcher}",
                    )
                    _cf_est_bucket_p = utils._centered_match_interval(
                        int(_cf_est_val_p), _cf_est_w_p, domain_hi=500, domain_lo=-500)
                    _cf_est_seq3_on_p = st.toggle(
                        "3-Est-Δ pattern", key="ctx_est_seq3_p", value=False,
                        help="Also require the estimated Δ two pitches back to match a bucket "
                             "centered on its own value, turning the 2-point match above "
                             "into a 3-point one.")
                    if _cf_est_seq3_on_p:
                        _cf_est_def2_p = (_pf_est_delta_p[-2] if len(_pf_est_delta_p) >= 2
                                          else _cf_est_def_p)
                        _cf_est_val2_p = st.number_input(
                            "Prev-2 Est. Δ value", min_value=-500, max_value=500, value=_cf_est_def2_p,
                            step=1, key=f"ctx_est_v2_p_{tab_p_pitcher}",
                        )
                        _cf_est_bucket2_p = utils._centered_match_interval(
                            int(_cf_est_val2_p), _cf_est_w_p, domain_hi=500, domain_lo=-500)

            with _cfp2:
                _cf_result_on_p = st.toggle(_cf_result_lbl_p, key="ctx_result_on_p", value=False)
                _cf_result_cat_p = None
                _cf_result_lag_p = 1
                if _cf_result_on_p:
                    _cf_result_cat_p = st.selectbox(
                        "Previous result category", utils.SEQ_RESULT_FILTER_OPTIONS,
                        index=utils.SEQ_RESULT_FILTER_OPTIONS.index(_cf_result_def_p), key="ctx_result_v_p",
                        help="Defaults to the pitcher's actual last result's own category. The two combined "
                             "options (XBH + BB-1B, Out + K+) match either category.",
                    )
                    _cf_result_lag_p = st.selectbox(
                        "Pitches after result", [1, 2, 3, 4, 5], index=0, key="ctx_result_lag_p",
                        help="1 = the pitch right after this result (default). 2-5 = that many "
                             "pitches later, to see whether the result's effect lingers.",
                    )
                    st.caption(f"Keeping pitches thrown {_cf_result_lag_p} "
                               f"{'pitch' if _cf_result_lag_p == 1 else 'pitches'} after a "
                               f"**{_cf_result_cat_p}** result.")

                st.markdown(f"**{_cf_leverage_lbl_p}**")
                _cf_leverage_label_p = st.radio(
                    "Leverage entering the play", ["Off", "Low (<)", "High (≥)"],
                    horizontal=True, key="ctx_leverage_p", label_visibility="collapsed",
                )
                _cf_leverage_bucket_p = {"Off": None, "Low (<)": "low", "High (≥)": "high"}[_cf_leverage_label_p]
                _cf_leverage_threshold_p = 1.5
                if _cf_leverage_bucket_p is not None:
                    _cf_leverage_threshold_p = st.number_input(
                        "Threshold", min_value=0.0, max_value=10.0,
                        value=st.session_state.get(f"ctx_leverage_thresh_p_{tab_p_pitcher}", 1.5),
                        step=0.1, format="%.1f", key=f"ctx_leverage_thresh_p_{tab_p_pitcher}",
                    )

                # Base-out leverage: a second, independent leverage filter. It looks only at the outs and
                # runners (how much the PA can move run expectancy within the half-inning), ignoring inning
                # and score, so it can be combined with the game leverage filter above or used alone.
                _cf_bo_now_p = utils.compute_base_out_leverage(_cf_gs_outs_p, _cf_gs_obc_p)
                st.markdown("**Base-out leverage" + (f" ({_cf_bo_now_p:.2f})**" if _cf_bo_now_p is not None else " (n/a)**"),
                            help="How much the outs and runners alone can move run expectancy (RE24) in this "
                                 "half-inning, ignoring inning and score. 1.0 = an average base-out state: bases "
                                 "empty is about 0.5-0.8, runners on about 1.0-2.1, bases loaded 2.2-2.6.")
                _cf_bo_label_p = st.radio(
                    "Base-out leverage entering the play", ["Off", "Low (<)", "High (≥)"],
                    horizontal=True, key="ctx_leverage_bo_p", label_visibility="collapsed",
                )
                _cf_bo_bucket_p = {"Off": None, "Low (<)": "low", "High (≥)": "high"}[_cf_bo_label_p]
                _cf_bo_threshold_p = 1.5
                if _cf_bo_bucket_p is not None:
                    _cf_bo_threshold_p = st.number_input(
                        "Threshold ", min_value=0.0, max_value=10.0,
                        value=st.session_state.get(f"ctx_leverage_bo_thresh_p_{tab_p_pitcher}", 1.5),
                        step=0.1, format="%.1f", key=f"ctx_leverage_bo_thresh_p_{tab_p_pitcher}",
                    )

                _cf_fp_app_on_p = st.toggle("Pitch # in Appearance", key="ctx_fp_app_p", value=False,
                                            help="On: only this pitcher's 1st pitch of the game appearance. "
                                                 "Off: all pitches.")
                _cf_fp_inn_on_p = st.toggle("Pitch # in Inning", key="ctx_fp_inn_p", value=False,
                                            help="On: only the 1st pitch of the half-inning. "
                                                 "Off: all pitches.")

            # Previous pitch range only narrows the Pitches radial; previous Δ
            # range only narrows the Deltas radial; previous Δ² range only
            # narrows the Delta² radial; previous Shadow Δ range only narrows
            # the Shadow Δ radial; previous Team Swing Δ and Est. Δ ranges
            # also narrow only the Deltas radial (they condition the
            # pitcher's own delta history on what the hitters just did) -
            # previous result, leverage, and the
            # 1st-pitch toggles are shared context, so they narrow all four.
            _dot_color_label_p = st.radio(
                "Color radial dots by", ["Recency", "Leverage", "Prev result", "Result"], horizontal=True,
                key="ctx_dot_color_p",
                help="Recency (default): oldest blue to newest red. Leverage: the stakes each pitch "
                     "was thrown into - darker blue = lower, darker red = higher, white = neutral (1.0). "
                     "Prev result: the result of the pitch before it - dark blue = XBH, light blue = "
                     "BB-1B, light red = Out, dark red = K+. Result: the same scale, for the result of the "
                     "pitch itself. Radius still shows recency.",
            )
            _dot_color_by_p = {"Recency": None, "Leverage": "leverage", "Prev result": "result",
                               "Result": "result_own"}[_dot_color_label_p]
            _animate_radials_p = st.toggle(
                "Animate radials", key="ctx_animate_p", value=False,
                help="Off (default): the usual static radials. On: each radial gets Play / Pause and a slider that "
                     "replays the last N pitches arriving from oldest to newest - it opens on the window as it stood "
                     "just before the first of them, each new pitch lands on the outer ring and pushes the earlier "
                     "dots inward, and the last frame is the static chart. Works with every dot coloring and the "
                     "context filters. The newest pitch is ringed so it stands out. When the Suggested-Swing "
                     "Backtest below has run, a gold dot also shows the model's (FFT-optimal) swing for the newest "
                     "pitch and is replaced by the next pitch's own when it arrives (pitch-value views and the plain "
                     "Deltas view).")
            _secs_per_pitch_p = (
                st.select_slider("Seconds per pitch", options=[0.5, 1.0, 2.0, 3.0, 5.0], value=2.0,
                                 key="ctx_anim_speed_p",
                                 help="How long each pitch stays on screen when you press Play (the slider under a "
                                      "radial scrubs through it by hand).")
                if _animate_radials_p else 2.0)

            def _radial_ids_p(df_, col):
                """Ids of the rows that carry a dot for this radial (the steps of its replay)."""
                return df_.loc[df_[col].notna(), "id"].tolist() if (not df_.empty and col in df_.columns) else []

            def _last_at_p(col, cut):
                """His most recent non-null `col` among ALL his plays up to play id `cut` (what an implied-pitch view
                was anchored on at that moment)."""
                if cut is None or df_p_pred.empty or col not in df_p_pred.columns:
                    return None
                s_ = df_p_pred[(df_p_pred["id"] <= cut) & df_p_pred[col].notna()].sort_values("id")[col]
                return int(s_.iloc[-1]) if len(s_) else None

            # The model's FFT-optimal swing for each of his last 100 pitches (the Suggested-Swing Backtest, keyed by the
            # play id of the pitch it was made for) - the gold dot in the replay.
            _model_swing_by_id_p = (st.session_state.get(f"p_swbt_model_swing_{tab_p_pitcher}") or {}).get("by_id") or {}

            def _pred_pitch_domain_p(cut):
                """Prediction diamond for radials whose angle is a pitch value (Pitches, Combined, implied-pitch views)."""
                sw = _model_swing_by_id_p.get(int(cut)) if cut is not None else None
                return None if sw is None else (sw * 360.0 / 1000.0, f"Model (FFT) swing: {sw}")

            def _pred_delta_domain_p(cut):
                """Prediction diamond for the plain Deltas radial (angle = delta): the delta the model's swing implies
                from the pitch that came before the newest one."""
                sw = _model_swing_by_id_p.get(int(cut)) if cut is not None else None
                if sw is None or df_p_pred.empty:
                    return None
                prev = df_p_pred[(df_p_pred["id"] < cut) & df_p_pred["pitch"].notna()].sort_values("id")["pitch"]
                if prev.empty:
                    return None
                d = utils.circular_signed_delta(int(prev.iloc[-1]), int(sw))
                return ((d * 180.0 / 500.0) % 360.0, f"Model (FFT) swing: {sw} (delta {d:+d})")

            def _radial_fig_p(build, dfs, ids, pred=None):
                """The static radial by default; the replayable one when 'Animate radials' is on."""
                if not _animate_radials_p or not ids:
                    return build(dfs, None)
                return utils.radial_animation(build, dfs, ids, n_pitches, pitch_ms=int(_secs_per_pitch_p * 1000),
                                              pred=pred if _model_swing_by_id_p else None)
            # Always attach the leverage / previous-result columns: the radials'
            # hover text (LI + result) reads them whichever coloring is picked.
            _df_cf_base_p = (_dot_color_df_cached(df_p_pred, _dot_color_by_p)
                             if not df_p_pred.empty else df_p_pred)

            _cf_active_pitches_p = any([_cf_pitch_bucket_p, _cf_pitch_bucket2_p, _cf_result_cat_p,
                                        _cf_leverage_bucket_p, _cf_bo_bucket_p, _cf_fp_app_on_p, _cf_fp_inn_on_p])
            _cf_active_deltas_p  = any([_cf_delta_bucket_p, _cf_delta_bucket2_p,
                                        _cf_team_swing_bucket_p, _cf_team_swing_bucket2_p,
                                        _cf_est_bucket_p, _cf_est_bucket2_p, _cf_result_cat_p,
                                        _cf_leverage_bucket_p, _cf_bo_bucket_p, _cf_fp_app_on_p, _cf_fp_inn_on_p])
            _cf_active_delta2_p  = any([_cf_delta2_bucket_p, _cf_delta2_bucket2_p, _cf_result_cat_p,
                                        _cf_leverage_bucket_p, _cf_bo_bucket_p, _cf_fp_app_on_p, _cf_fp_inn_on_p])
            _cf_active_shadow_delta_p = any([_cf_shadow_delta_bucket_p, _cf_shadow_delta_bucket2_p, _cf_result_cat_p,
                                             _cf_leverage_bucket_p, _cf_bo_bucket_p, _cf_fp_app_on_p, _cf_fp_inn_on_p])
            if not df_p_pred.empty:      # the prior-swing radial's window is always active
                _df_ctx_p = _df_cf_base_p.copy()
                if _cf_leverage_bucket_p is not None and "_leverage" not in _df_ctx_p.columns:
                    _df_ctx_p["_leverage"] = utils.compute_play_leverage(_df_ctx_p)
                if _cf_bo_bucket_p is not None:
                    _df_ctx_p["_leverage_bo"] = utils.compute_play_base_out_leverage(_df_ctx_p)
                _df_radial_pitches_p = utils.filter_by_prior_context(
                    _df_ctx_p,
                    prev_pitch_bucket=_cf_pitch_bucket_p,
                    prev_pitch_bucket2=_cf_pitch_bucket2_p,
                    prev_pitch_delta_dir=_cf_pitch_dir_p,
                    prev_result_cat=_cf_result_cat_p,
                    prev_result_lag=_cf_result_lag_p,
                    leverage_bucket=_cf_leverage_bucket_p,
                    leverage_threshold=_cf_leverage_threshold_p,
                    base_out_bucket=_cf_bo_bucket_p, base_out_threshold=_cf_bo_threshold_p,
                    first_pitch_appearance=_cf_fp_app_on_p,
                    first_pitch_inning=_cf_fp_inn_on_p,
                ) if _cf_active_pitches_p else _df_ctx_p
                _df_radial_deltas_p = utils.filter_by_prior_context(
                    _df_ctx_p,
                    prev_delta_bucket=_cf_delta_bucket_p,
                    prev_delta_bucket2=_cf_delta_bucket2_p,
                    prev_delta_unsigned=_cf_delta_abs_p,
                    prev_team_swing_delta_bucket=_cf_team_swing_bucket_p,
                    prev_team_swing_delta_bucket2=_cf_team_swing_bucket2_p,
                    prev_est_delta_bucket=_cf_est_bucket_p,
                    prev_est_delta_bucket2=_cf_est_bucket2_p,
                    prev_result_cat=_cf_result_cat_p,
                    prev_result_lag=_cf_result_lag_p,
                    leverage_bucket=_cf_leverage_bucket_p,
                    leverage_threshold=_cf_leverage_threshold_p,
                    base_out_bucket=_cf_bo_bucket_p, base_out_threshold=_cf_bo_threshold_p,
                    first_pitch_appearance=_cf_fp_app_on_p,
                    first_pitch_inning=_cf_fp_inn_on_p,
                ) if _cf_active_deltas_p else _df_ctx_p
                _df_radial_delta2_p = utils.filter_by_prior_context(
                    _df_ctx_p,
                    prev_delta2_bucket=_cf_delta2_bucket_p,
                    prev_delta2_bucket2=_cf_delta2_bucket2_p,
                    prev_result_cat=_cf_result_cat_p,
                    prev_result_lag=_cf_result_lag_p,
                    leverage_bucket=_cf_leverage_bucket_p,
                    leverage_threshold=_cf_leverage_threshold_p,
                    base_out_bucket=_cf_bo_bucket_p, base_out_threshold=_cf_bo_threshold_p,
                    first_pitch_appearance=_cf_fp_app_on_p,
                    first_pitch_inning=_cf_fp_inn_on_p,
                ) if _cf_active_delta2_p else _df_ctx_p
                _df_radial_shadow_delta_p = utils.filter_by_prior_context(
                    _df_ctx_p,
                    prev_shadow_delta_bucket=_cf_shadow_delta_bucket_p,
                    prev_shadow_delta_bucket2=_cf_shadow_delta_bucket2_p,
                    prev_result_cat=_cf_result_cat_p,
                    prev_result_lag=_cf_result_lag_p,
                    leverage_bucket=_cf_leverage_bucket_p,
                    leverage_threshold=_cf_leverage_threshold_p,
                    base_out_bucket=_cf_bo_bucket_p, base_out_threshold=_cf_bo_threshold_p,
                    first_pitch_appearance=_cf_fp_app_on_p,
                    first_pitch_inning=_cf_fp_inn_on_p,
                ) if _cf_active_shadow_delta_p else _df_ctx_p
                _df_radial_pswing_p = utils.filter_by_prior_context(
                    _df_ctx_p,
                    prev_swing_bucket=_cf_pswing_bucket_p,
                    prev_result_cat=_cf_result_cat_p,
                    prev_result_lag=_cf_result_lag_p,
                    leverage_bucket=_cf_leverage_bucket_p,
                    leverage_threshold=_cf_leverage_threshold_p,
                    base_out_bucket=_cf_bo_bucket_p, base_out_threshold=_cf_bo_threshold_p,
                    first_pitch_appearance=_cf_fp_app_on_p,
                    first_pitch_inning=_cf_fp_inn_on_p,
                )
                st.caption(f"Pitches: {len(_df_radial_pitches_p)} · Deltas: {len(_df_radial_deltas_p)} · "
                          f"Delta²: {len(_df_radial_delta2_p)} · "
                          f"Shadow Δ: {len(_df_radial_shadow_delta_p)} · "
                          f"Prior swing: {len(_df_radial_pswing_p)} matching historical instance(s).")
            else:
                _df_radial_pitches_p = _df_cf_base_p
                _df_radial_deltas_p  = _df_cf_base_p
                _df_radial_delta2_p  = _df_cf_base_p
                _df_radial_shadow_delta_p = _df_cf_base_p
                _df_radial_pswing_p  = _df_cf_base_p

        # ── expected swing score rim band, shared by all 5 radials below ────────
        # Same combined-model density Combined Pitch Likelihood's own Expected
        # Swing Score section scores (st.cache_data makes this a free hit
        # whenever that section already computed it this run) - re-expressed
        # as a thin blue/white/red ring at each radial's own rim via
        # utils.expected_swing_scores + each chart's score_band_scores param.
        _pl_metric_sel_p = st.session_state.get(f"p_pl_swing_metric_{tab_p_pitcher}", "OBP")
        _pl_metric_key_p = "obp" if _pl_metric_sel_p == "OBP" else "slg"
        _score_band_scores_p = None
        if result_ranges:
            _pl_band_p = (
                _pitch_likelihood_explain(
                    df_p, tab_p_pitcher, hist_id, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                    leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                )
                if hist_id else
                _pitch_likelihood_prediction(
                    df_p, sigma=75.0, pitch_width=100, cooldown_radius=50.0,
                    leverage_width=0.5, min_effective_n=20.0, weights=DEFAULT_WEIGHTS,
                    live_inning=_cf_gs_inn_p, live_half=_cf_gs_half_p, live_outs=_cf_gs_outs_p,
                    live_obc=_cf_gs_obc_p, live_away_score=_cf_gs_away_p, live_home_score=_cf_gs_home_p,
                )
            )
            if _pl_band_p is not None:
                _score_band_scores_p = utils.expected_swing_scores(
                    _pl_band_p["combined"], result_ranges, _pl_metric_key_p)
                st.caption(
                    f"Outer rim band: this pitcher's current Expected {_pl_metric_sel_p} Swing Score "
                    "(Combined Pitch Likelihood's own model, above) at each point on the wheel - "
                    "blue = low odds, white = neutral, red = high odds."
                )

        _actual_pitches_radial_p = len(_df_radial_pitches_p["pitch"].dropna().tail(n_pitches)) if not _df_radial_pitches_p.empty else 0
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_recent_pitches_chart(
                    ds[0], n=n_pitches, value_col="pitch", title=f"Last {_actual_pitches_radial_p} Pitches",
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    score_band_scores=_score_band_scores_p, color_by=_dot_color_by_p),
                [_df_radial_pitches_p], _radial_ids_p(_df_radial_pitches_p, "pitch"),
                pred=_pred_pitch_domain_p),
            width="stretch", key="p_radial",
        )
        _actual_deltas_radial_p = len(_df_radial_deltas_p["pitch_circ_delta"].dropna().tail(n_pitches)) if not _df_radial_deltas_p.empty else 0
        _center_deltas_p = st.session_state.get("p_radial_delta_center", False)
        _deltas_radial_title_p = (f"Last {_actual_deltas_radial_p} Implied Pitches" if _center_deltas_p
                                  else f"Last {_actual_deltas_radial_p} Deltas")
        # True most-recent pitch, from the unfiltered df - context filters can
        # drop this pitcher's actual last pitch from _df_radial_deltas_p, but
        # implied-pitch points should still anchor to it, not to whatever's
        # last in the filtered subset.
        _pf_true_anchor_p = _pf_pitches_p[-1] if _pf_pitches_p else None
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_recent_deltas_chart(
                    ds[0], n=n_pitches, delta_col="pitch_circ_delta", title=_deltas_radial_title_p,
                    center_on_prev=_center_deltas_p,
                    anchor=_pf_true_anchor_p if cut is None else _last_at_p("pitch", cut),
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    score_band_scores=_score_band_scores_p, color_by=_dot_color_by_p),
                [_df_radial_deltas_p], _radial_ids_p(_df_radial_deltas_p, "pitch_circ_delta"),
                pred=_pred_pitch_domain_p if _center_deltas_p else _pred_delta_domain_p),
            width="stretch", key="p_radial_delta",
        )
        st.toggle(
            "Map onto previous pitch", key="p_radial_delta_center", value=False,
            help="Shows each recent delta applied to the last actual pitch, on the 1-1000 "
                 "pitch scale - i.e. the implied next pitch given the spread of recent deltas.",
        )
        _actual_delta2_radial_p = len(_df_radial_delta2_p["pitch_circ_delta2_signed"].dropna().tail(n_pitches)) if not _df_radial_delta2_p.empty else 0
        _center_delta2_p = st.session_state.get("p_radial_delta2_center", False)
        _delta2_radial_title_p = (f"Last {_actual_delta2_radial_p} Implied Pitches (Δ²)" if _center_delta2_p
                                  else f"Last {_actual_delta2_radial_p} Delta²s")
        # True most-recent signed delta, from the unfiltered df - mirrors
        # _pf_true_anchor_p's reasoning: context filters can drop this
        # pitcher's actual last delta from _df_radial_delta2_p, but implied-
        # pitch points should still anchor to it.
        _pf_true_anchor_delta_p = _pf_delta_p[-1] if _pf_delta_p else None
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_recent_delta2_chart(
                    ds[0], n=n_pitches, delta2_col="pitch_circ_delta2_signed", delta_col="pitch_circ_delta",
                    value_col="pitch", title=_delta2_radial_title_p, center_on_prev=_center_delta2_p,
                    anchor=_pf_true_anchor_p if cut is None else _last_at_p("pitch", cut),
                    anchor_delta=_pf_true_anchor_delta_p if cut is None else _last_at_p("pitch_circ_delta", cut),
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    score_band_scores=_score_band_scores_p, color_by=_dot_color_by_p),
                [_df_radial_delta2_p], _radial_ids_p(_df_radial_delta2_p, "pitch_circ_delta2_signed"),
                pred=_pred_pitch_domain_p if _center_delta2_p else None),
            width="stretch", key="p_radial_delta2",
        )
        st.toggle(
            "Map onto previous pitch", key="p_radial_delta2_center", value=False,
            help="Shows each recent delta² applied to the last actual pitch and delta, on the "
                 "1-1000 pitch scale - i.e. the implied next pitch given the spread of recent "
                 "delta²s.",
        )
        _actual_shadow_delta_radial_p = (
            len(_df_radial_shadow_delta_p["pitch_shadow_delta_signed"].dropna().tail(n_pitches))
            if not _df_radial_shadow_delta_p.empty else 0
        )
        _center_shadow_delta_p = st.session_state.get("p_radial_shadow_delta_center", False)
        _shadow_delta_radial_title_p = (f"Last {_actual_shadow_delta_radial_p} Implied Pitches (Shadow)"
                                        if _center_shadow_delta_p else f"Last {_actual_shadow_delta_radial_p} Shadow Δs")
        # Anchors on the batter's last actual SWING, not the pitcher's last
        # pitch like _pf_true_anchor_p/_pf_true_anchor_delta_p do - swing +
        # shadow delta is exactly how the upcoming pitch is estimated (see
        # enrich_df's pitch_shadow_delta_signed), so "map onto previous X"
        # means something different here than it does for Deltas/Delta².
        # From the unfiltered df for the same reason as those two: context
        # filters can drop this batter's actual last swing from
        # _df_radial_shadow_delta_p, but implied-pitch points should still
        # anchor to it.
        _pf_true_anchor_swing_p = _pf_swings_p[-1] if _pf_swings_p else None
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_recent_deltas_chart(
                    ds[0], n=n_pitches, delta_col="pitch_shadow_delta_signed", value_col="swing",
                    title=_shadow_delta_radial_title_p, center_on_prev=_center_shadow_delta_p,
                    anchor=_pf_true_anchor_swing_p if cut is None else _last_at_p("swing", cut),
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    score_band_scores=_score_band_scores_p, color_by=_dot_color_by_p),
                [_df_radial_shadow_delta_p],
                _radial_ids_p(_df_radial_shadow_delta_p, "pitch_shadow_delta_signed"),
                pred=_pred_pitch_domain_p if _center_shadow_delta_p else None),
            width="stretch", key="p_radial_shadow_delta",
        )
        st.toggle(
            "Map onto previous swing", key="p_radial_shadow_delta_center", value=False,
            help="Shows each recent shadow delta applied to the batter's last actual swing, on "
                 "the 1-1000 pitch scale - swing + shadow delta is exactly how the upcoming "
                 "pitch is estimated.",
        )
        # Next Pitch vs Prior Swing: the pitches he threw right after an opponent swing near the opponent's
        # previous swing (window from the Context Filters), plotted by pitch value like the Pitches radial.
        _actual_pswing_radial_p = (len(_df_radial_pswing_p["pitch"].dropna().tail(n_pitches))
                                   if not _df_radial_pswing_p.empty else 0)
        _pswing_lo_p, _pswing_hi_p = _cf_pswing_bucket_p
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_recent_pitches_chart(
                    ds[0], n=n_pitches, value_col="pitch",
                    title=f"Last {_actual_pswing_radial_p} Pitches After a Swing at "
                          f"{utils.fmt_bucket(_pswing_lo_p, _pswing_hi_p)}",
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    score_band_scores=_score_band_scores_p, color_by=_dot_color_by_p),
                [_df_radial_pswing_p], _radial_ids_p(_df_radial_pswing_p, "pitch"),
                pred=_pred_pitch_domain_p),
            width="stretch", key="p_radial_prior_swing",
        )
        _actual_combined_radial_p = max(
            _actual_pitches_radial_p, _actual_deltas_radial_p,
            _actual_delta2_radial_p if _cf_delta2_combined_on_p else 0,
        )
        _combined_ids_p = sorted(set(_radial_ids_p(_df_radial_pitches_p, "pitch"))
                                 | set(_radial_ids_p(_df_radial_deltas_p, "pitch_circ_delta"))
                                 | (set(_radial_ids_p(_df_radial_delta2_p, "pitch_circ_delta2_signed"))
                                    if _cf_delta2_combined_on_p else set()))
        st.plotly_chart(
            _radial_fig_p(
                lambda ds, cut: utils.radial_combined_chart(
                    ds[0], ds[1], n=n_pitches, value_col="pitch", delta_col="pitch_circ_delta",
                    title=f"Last {_actual_combined_radial_p} Combined",
                    anchor=_pf_true_anchor_p if cut is None else _last_at_p("pitch", cut),
                    df_delta2=ds[2] if _cf_delta2_combined_on_p else None,
                    delta2_col="pitch_circ_delta2_signed",
                    anchor_delta=_pf_true_anchor_delta_p if cut is None else _last_at_p("pitch_circ_delta", cut),
                    include_delta2=_cf_delta2_combined_on_p, score_band_scores=_score_band_scores_p,
                    obr_lo=_ring_obr_lo_p, obr_hi=_ring_obr_hi_p, sacf_lo=_ring_sacf_lo_p, sacf_hi=_ring_sacf_hi_p,
                    color_by=_dot_color_by_p),
                [_df_radial_pitches_p, _df_radial_deltas_p, _df_radial_delta2_p], _combined_ids_p,
                pred=_pred_pitch_domain_p),
            width="stretch", key="p_radial_combined",
        )

        _lnc_weights_p: list[float] = []
        if result_ranges:
            # PA weights for relevance-weighted optimal swing and swing predictor coloring
            _pa_df_p = (df_p_pred[df_p_pred["pitch"].notna()].sort_values("id").tail(n_pitches)
                        if not df_p_pred.empty else pd.DataFrame())
            _p_cur_obc  = (st.session_state.get("mgr_sheet_obc") or "000")
            _p_cur_outs = int(st.session_state.get("mgr_sheet_outs") or 0)
            _p_rel_kwargs = dict(
                recency_slider=st.session_state.get("p_rel_recency", 50),
                result_slider=st.session_state.get("p_rel_result",  50),
                state_slider=st.session_state.get("p_rel_state",   50),
                g1=st.session_state.get("p_rel_g1", 20),
                g2=st.session_state.get("p_rel_g2", 40),
                g3=st.session_state.get("p_rel_g3", 40),
                result_offset=bool(st.session_state.get("p_rel_result_offset", True)),
            )
            _pa_weights_p = utils.compute_pa_weights(
                _pa_df_p, _p_cur_obc, _p_cur_outs, **_p_rel_kwargs,
            ) if not _pa_df_p.empty else []
            _lnc_df_p = (df_p_pred[df_p_pred["pitch"].notna() & df_p_pred["swing"].notna()]
                         .sort_values("id").tail(n_pitches)
                         if not df_p_pred.empty else pd.DataFrame())
            _lnc_weights_p = utils.compute_pa_weights(
                _lnc_df_p, _p_cur_obc, _p_cur_outs, **_p_rel_kwargs,
            ) if not _lnc_df_p.empty else []


        # ── last N pitches ────────────────────────────────────────────────────
        st.divider()
        _actual_pitches_p = len(df_p_pred.sort_values("id").tail(n_pitches)) if not df_p_pred.empty else 0
        _perf_mark("Pitcher: Last N Pitches")
        st.subheader(f"Last {_actual_pitches_p} Pitches")
        _p_chart_c1, _p_chart_c2 = st.columns([3, 2])
        with _p_chart_c1:
            swing_off_p = st.radio("Swing offset", ["Off", "+1"], horizontal=True, key="swing_off_p",
                                   help="+1: shifts swing markers right by one AB.")
        with _p_chart_c2:
            est_delta_p = st.toggle("Est. Δ overlay", key="est_delta_p", value=False,
                                    help="Shows batter's estimated delta (swing vs prior pitch) as a diamond line on the delta chart.")
        # The Suggested-Swing Backtest above now runs automatically (its own
        # @st.fragment, st.session_state read here) - this toggle's own
        # availability still only updates on this chart's next full-page
        # rerun, not instantly the moment that fragment's data lands.
        _swbt_model_data_p = st.session_state.get(f"p_swbt_model_swing_{tab_p_pitcher}")
        _model_overlay_by_id_p = None
        if _swbt_model_data_p and _swbt_model_data_p.get("by_id"):
            _model_overlay_on_p = st.toggle(
                "Model Swings", key="p_lnc_model_overlay", value=False,
                help=f"From the Suggested-Swing Backtest above (N={_swbt_model_data_p['n']}, "
                     f"{_swbt_model_data_p['metric']}) - each backtested pitch's own combined-model "
                     "(Model (FFT-optimal)) best swing, plotted alongside the actual pitch it was "
                     "graded against.",
            )
            if _model_overlay_on_p:
                _model_overlay_by_id_p = _swbt_model_data_p["by_id"]
        st.plotly_chart(
            utils.last_n_combined_chart(df_p_pred, n=n_pitches, delta_col="pitch",
                                        title=f"Last {_actual_pitches_p} Pitches",
                                        swing_offset=(swing_off_p == "+1"),
                                        segment_games=True,
                                        tick_weights=_lnc_weights_p or None,
                                        pannable=True,
                                        est_delta_overlay=est_delta_p,
                                        model_swing_overlay=_model_overlay_by_id_p),
            width="stretch", key="p_last_n",
        )

        st.divider()
        # ── pitch barcode ───────────────────────────────────────────────────
        _perf_mark("Pitcher: Pitch Barcode")
        st.subheader("Pitch Barcode")
        _bc_c = st.columns([1, 1.4, 1, 1, 0.9])
        _bc_bands = _bc_c[0].radio("Bands", [5, 4], horizontal=True, format_func=lambda v: f"{v} bands",
                                   key="p_bc_bands")
        _bc_lab = utils.BARCODE_SCHEMES[_bc_bands]["labels"]
        _bc_sort = _bc_c[1].selectbox("Sort games", list(utils.BARCODE_SORTS), format_func=utils.BARCODE_SORTS.get,
                                      key="p_bc_sort")
        _bc_first = _bc_c[2].selectbox("Pattern: first", [None] + list(range(_bc_bands)),
                                       format_func=lambda i: "Any" if i is None else _bc_lab[i],
                                       key=f"p_bc_first_{_bc_bands}")
        _bc_second = _bc_c[3].selectbox("then", [None] + list(range(_bc_bands)),
                                        format_func=lambda i: "Any" if i is None else _bc_lab[i],
                                        key=f"p_bc_second_{_bc_bands}")
        _bc_hl = st.toggle("Highlight", value=True, key="p_bc_hl")
        _bc_min = _bc_c[4].number_input("Min pitches", min_value=1, max_value=100, value=1, step=1, key="p_bc_min")
        _bc_fig, _bc_note = utils.pitch_barcode_chart(df_p_pred, bands=_bc_bands, sort=_bc_sort, first=_bc_first,
                                                      second=_bc_second, highlight=_bc_hl,
                                                      row_h=14 if _is_mobile else 11, min_pitches=int(_bc_min))
        if _bc_fig is None:
            st.caption("No appearances to show.")
        else:
            st.plotly_chart(_bc_fig, width="stretch", config={"displayModeBar": False}, key="p_barcode")
            if _bc_note:
                st.caption(_bc_note)

        # ── delta barcode ───────────────────────────────────────────────────
        _perf_mark("Pitcher: Delta Barcode")
        st.subheader("Delta Barcode")
        _dbc_lab = utils.DELTA_BARCODE_SCHEME["labels"]
        _dbc_c = st.columns([1.5, 1, 1, 0.9])
        _dbc_sort = _dbc_c[0].selectbox("Sort games", list(utils.DELTA_BARCODE_SORTS),
                                        format_func=utils.DELTA_BARCODE_SORTS.get, key="p_dbc_sort")
        _dbc_first = _dbc_c[1].selectbox("Pattern: first", [None] + list(range(5)),
                                         format_func=lambda i: "Any" if i is None else _dbc_lab[i], key="p_dbc_first")
        _dbc_second = _dbc_c[2].selectbox("then", [None] + list(range(5)),
                                          format_func=lambda i: "Any" if i is None else _dbc_lab[i], key="p_dbc_second")
        _dbc_hl = st.toggle("Highlight", value=True, key="p_dbc_hl")
        _dbc_min = _dbc_c[3].number_input("Min pitches", min_value=1, max_value=100, value=1, step=1, key="p_dbc_min")
        _dbc_fig, _dbc_note = utils.pitch_barcode_chart(df_p_pred, kind="delta", sort=_dbc_sort, first=_dbc_first,
                                                        second=_dbc_second, highlight=_dbc_hl,
                                                        row_h=14 if _is_mobile else 11, min_pitches=int(_dbc_min))
        if _dbc_fig is None:
            st.caption("No appearances to show.")
        else:
            st.plotly_chart(_dbc_fig, width="stretch", config={"displayModeBar": False}, key="p_delta_barcode")
            if _dbc_note:
                st.caption(_dbc_note)

        # ── game summary ─────────────────────────────────────────────────────────
        _perf_mark("Pitcher: Game Summary")
        with st.container(key="game_wide"), st.expander("Game Summary", expanded=True):
            @st.fragment
            def _game_summary_section_p(df_):
                _gs_games = game_summary.games(df_)
                if not _gs_games:
                    st.caption("No games yet.")
                    return
                _gs_i = st.selectbox("Game", range(len(_gs_games)), format_func=lambda i: _gs_games[i]["label"],
                                     key=f"gs_game_p_{tab_p_pitcher}",
                                     help="Newest first.")
                _gs_ctx, _gs_figs = game_summary.panels(df_, _gs_games[_gs_i]["game_id"])
                st.markdown("Dot color = inning &nbsp; " + " &nbsp; ".join(
                    f"<span style='color:{c}'>&#9679;</span> {label}" for label, c in game_summary.inning_key(_gs_ctx["innings"])),
                    unsafe_allow_html=True)
                for _gs_row in (("pitch", "swing", "delta", "est"), ("pair", "pair_delta")):
                    for _gs_col, _gs_k in zip(st.columns(4), _gs_row):
                        with _gs_col:
                            st.plotly_chart(_gs_figs[_gs_k], width="stretch", config={"displayModeBar": False},
                                            key=f"gs_{_gs_k}_p")

            _game_summary_section_p(df_p_pred)

        st.divider()
        # ── pitch zone cooldown ─────────────────────────────────────────────
        _perf_mark("Pitcher: Pitch Zone Cooldown")
        st.subheader("Pitch Zone Cooldown")
        if st.session_state.get("p_cooldown_view") == "Zone return map":  # view was removed; a saved choice would error
            st.session_state["p_cooldown_view"] = "Return CDF"
        _cd_view_p = st.radio("View", ["Return CDF", "Distance by lag"], horizontal=True,
                              key="p_cooldown_view")
        if _cd_view_p == "Return CDF":
            st.caption(
                "Following a result, what's the % chance that they'd have thrown another "
                "pitch within the radius of the pitch by X pitches later? Yellow diamonds "
                "are still-open cooldowns.")
        if _cd_view_p == "Distance by lag":
            _render_cooldown_lag_view(df_p_pred, "pitch", "pitch", "p_cd_lag", _is_mobile)
        else:
            _cd_bucket_p = st.select_slider(
                "Bucket size", options=[50, 100, 125, 200, 250, 500], value=100, key="p_cooldown_bucket",
                help="Same bucket sizes as the Hot Zone Pitch Matrix. A later pitch "
                     "must land within +/- half this width (circular pitch-value "
                     "distance) of the trigger pitch to count as 'returning' to that "
                     "zone.")
            _cd_radius_p = _cd_bucket_p / 2
            # League overlay must be the table fit at THIS radius - radius 50 is
            # the model's own production table; every other bucket size comes
            # from tools/cooldown_league_tables.py (None -> no overlay, never a
            # mismatched one).
            _cd_league_p = (COOLDOWN_LEAGUE_RATES if _cd_radius_p == 50.0
                            else utils.cooldown_league_rates_for_radius("pitch", _cd_radius_p))
            _cd_events_p = utils.cooldown_events(df_p_pred, value_col="pitch", radius=_cd_radius_p)
            if _cd_events_p.empty:
                st.caption("Not enough history to compute cooldown returns.")
            else:
                # Stack single-column on mobile so the categories read top
                # to bottom in SEQ_RESULT_CATEGORIES order - a 2-col grid
                # would otherwise interleave as XBH, Out, BB-1B, K+ once
                # narrow columns stack.
                _cd_n_cols_p = 1 if _is_mobile else 2
                _cd_cols_p = st.columns(_cd_n_cols_p)
                for _cd_i, _cd_cat in enumerate(utils.SEQ_RESULT_CATEGORIES):
                    _cd_cat_events_p = _cd_events_p[_cd_events_p["category"] == _cd_cat]
                    _cd_resolved_p = _cd_cat_events_p.loc[_cd_cat_events_p["resolved"], "pitches"]
                    _cd_live_p = _cd_cat_events_p.loc[~_cd_cat_events_p["resolved"]]
                    with _cd_cols_p[_cd_i % _cd_n_cols_p]:
                        if not _cd_resolved_p.empty or not _cd_live_p.empty:
                            st.plotly_chart(
                                utils.cooldown_cdf_chart(_cd_resolved_p, title=_cd_cat, live=_cd_live_p,
                                                         league_pmf=(_cd_league_p or {}).get(_cd_cat)),
                                width="stretch", config={"displayModeBar": False},
                                key=f"p_cooldown_{_cd_cat}",
                            )
                        else:
                            st.caption(f"No {_cd_cat} triggers yet.")

                # ── all categories overlaid on one CDF ───────────────────────────
                st.markdown("**All Categories**")
                st.plotly_chart(
                    utils.cooldown_cdf_overlay_chart(_cd_events_p),
                    width="stretch", config={"displayModeBar": False},
                    key="p_cooldown_overlay",
                )

                # ── open cooldowns, all categories at once ──────────────────────
                _cd_live_all_p = _cd_events_p.loc[~_cd_events_p["resolved"]
                                                  & (_cd_events_p["pitches"] < utils.COOLDOWN_EXPIRE_ELAPSED)]
                st.markdown("**Open Cooldowns**")
                st.caption(
                    "Ring color: the chance each still-open cooldown comes back on the very next pitch, versus "
                    f"the {utils.cooldown_chance(_cd_radius_p) * 100:.1f}% you'd get by chance alone (white), "
                    "averaged where zones overlap - red = unusually likely, blue = unlikely. Triggers older than "
                    f"{utils.COOLDOWN_EXPIRE_ELAPSED} pitches are dropped: past that the return rate is no better "
                    "than chance.")
                if _cd_live_all_p.empty:
                    st.caption("No open cooldowns from the last "
                               f"{utils.COOLDOWN_EXPIRE_ELAPSED} pitches.")
                else:
                    st.plotly_chart(
                        utils.cooldown_radial_chart(
                            _cd_events_p, radius=_cd_radius_p,
                            league_hazard=(default_tables()["cooldown_hazard"] if _cd_radius_p == 50.0 else None)),
                        width="stretch", config={"displayModeBar": False},
                        key="p_cooldown_radial",
                    )

        # ── high / low streaks ───────────────────────────────────────────
        _perf_mark("Pitcher: High / Low Streaks")
        st.subheader("High / Low Streaks")
        st.caption(
            "How many pitches in a row a pitcher stays on one side of the threshold (default 500: high is 500+, "
            "low is below) before switching. In the histogram, the white tick on each bar is the number of runs you'd "
            "see if each pitch's side were an independent flip weighted by his own high/low split. A bar above its "
            "tick means more runs of that length than chance, and the number at the bar's end is the difference "
            "(green = more, orange = fewer).")
        _hl_c1, _hl_c2, _hl_c3 = st.columns(3)
        with _hl_c1:
            _hl_thr = st.number_input("Threshold", min_value=100, max_value=900, value=500, step=25, key="p_hl_thr")
        with _hl_c2:
            _hl_db = st.select_slider("Dead band", options=[0, 25, 50, 75, 100], value=0, key="p_hl_db",
                                      help="Pitches this close to the threshold count as neither side and don't "
                                           "break a run. Useful because 499 vs 501 (or 1 vs 1000) isn't a real switch.")
        with _hl_c3:
            _hl_cross = st.toggle("Runs can span games", value=False, key="p_hl_cross",
                                  help="Off: a run ends at the end of a game. On: it carries into the next game.")
        _hl = utils.highlow_run_stats(df_p_pred, threshold=_hl_thr, deadband=_hl_db, same_game=not _hl_cross)
        if _hl is None:
            st.caption("Not enough history for high/low streaks.")
        else:
            _hl_runs = _hl["runs"]
            _hl_done = _hl_runs[_hl_runs["resolved"]]
            _hl_cur = _hl["current"]
            _hl_m = st.columns(4)
            _hl_m[0].metric("High share", f"{_hl['share']['high'] * 100:.0f}%", help=f"{_hl['n_pitches']} counted pitches")
            _hl_mean_h = _hl_done.loc[_hl_done["side"] == "high", "length"].mean()
            _hl_mean_l = _hl_done.loc[_hl_done["side"] == "low", "length"].mean()
            _hl_m[1].metric("Avg high run", f"{_hl_mean_h:.1f}" if pd.notna(_hl_mean_h) else "-")
            _hl_m[2].metric("Avg low run", f"{_hl_mean_l:.1f}" if pd.notna(_hl_mean_l) else "-")
            if _hl_cur:
                _hz = _hl["hazard"][_hl_cur[0]]
                _kk = min(_hl_cur[1], _hl["cap"])
                _row = _hz[_hz["k"] == _kk].iloc[0]
                _hl_help = (f"After {_hl_cur[0]} runs of {'%d+' % _kk if _kk == _hl['cap'] else _kk}, he has switched "
                            f"{int(_row['switches'])} of {int(_row['at_risk'])} times"
                            + (f" ({_row['hazard'] * 100:.0f}%)." if _row["at_risk"] else "."))
                _hl_m[3].metric("Current streak", f"{_hl_cur[1]} {_hl_cur[0]}", help=_hl_help)
                st.caption(_hl_help + f" His overall switch rate after a {_hl_cur[0]} pitch is "
                           f"{(1 - _hl['share'][_hl_cur[0]]) * 100:.0f}%.")
            else:
                _hl_m[3].metric("Current streak", "-")
            st.plotly_chart(utils.highlow_trace_chart(df_p_pred, threshold=_hl_thr, deadband=_hl_db), width="stretch",
                            config={"displayModeBar": False}, key="p_hl_trace")
            st.plotly_chart(utils.highlow_runs_chart(_hl), width="stretch",
                            config={"displayModeBar": False}, key="p_hl_runs")
            st.plotly_chart(utils.highlow_hazard_chart(_hl), width="stretch",
                            config={"displayModeBar": False}, key="p_hl_hazard")
            st.caption("Hazard chart: dot size is how many decisions it rests on, so read the big dots. The dotted "
                       "lines are his overall switch rate; a line climbing above it means he tends to break a "
                       "streak after that many.")

        # ── delta cooldown ───────────────────────────────────────────────
        _perf_mark("Pitcher: Delta Cooldown")
        st.subheader("Delta Cooldown")
        st.caption(
            "Similar to Pitch Zone Cooldown, but return value is delta instead of "
            "pitch value.")
        _dcd_view_p = st.radio("View", ["Return CDF", "Distance by lag"], horizontal=True,
                              key="p_delta_cooldown_view")
        if _dcd_view_p == "Distance by lag":
            _render_cooldown_lag_view(df_p_pred, "pitch_circ_delta", "delta", "p_dcd_lag", _is_mobile)
        else:
            _dcd_bucket_p = st.select_slider(
                "Bucket size", options=[50, 100, 125, 200, 250, 500], value=100, key="p_delta_cooldown_bucket",
                help="A later pitch's own delta must land within +/- half this width "
                     "(circular delta distance) of the trigger delta to count as "
                     "'returning' to that move size.")
            _dcd_radius_p = _dcd_bucket_p / 2
            _dcd_league_p = (DELTA_COOLDOWN_LEAGUE_RATES if _dcd_radius_p == 50.0
                             else utils.cooldown_league_rates_for_radius("delta", _dcd_radius_p))
            _dcd_events_p = utils.cooldown_events(df_p_pred, value_col="pitch_circ_delta", radius=_dcd_radius_p)
            if _dcd_events_p.empty:
                st.caption("Not enough history to compute delta cooldown returns.")
            else:
                _dcd_n_cols_p = 1 if _is_mobile else 2
                _dcd_cols_p = st.columns(_dcd_n_cols_p)
                for _dcd_i, _dcd_cat in enumerate(utils.SEQ_RESULT_CATEGORIES):
                    _dcd_cat_events_p = _dcd_events_p[_dcd_events_p["category"] == _dcd_cat]
                    _dcd_resolved_p = _dcd_cat_events_p.loc[_dcd_cat_events_p["resolved"], "pitches"]
                    _dcd_live_p = _dcd_cat_events_p.loc[~_dcd_cat_events_p["resolved"]]
                    with _dcd_cols_p[_dcd_i % _dcd_n_cols_p]:
                        if not _dcd_resolved_p.empty or not _dcd_live_p.empty:
                            st.plotly_chart(
                                utils.cooldown_cdf_chart(_dcd_resolved_p, title=_dcd_cat, live=_dcd_live_p,
                                                         signed=True, league_pmf=(_dcd_league_p or {}).get(_dcd_cat)),
                                width="stretch", config={"displayModeBar": False},
                                key=f"p_delta_cooldown_{_dcd_cat}",
                            )
                        else:
                            st.caption(f"No {_dcd_cat} triggers yet.")

                st.markdown("**All Categories**")
                st.plotly_chart(
                    utils.cooldown_cdf_overlay_chart(_dcd_events_p, title="All Categories"),
                    width="stretch", config={"displayModeBar": False},
                    key="p_delta_cooldown_overlay",
                )

                _dcd_live_all_p = _dcd_events_p.loc[~_dcd_events_p["resolved"]
                                                    & (_dcd_events_p["pitches"] < utils.COOLDOWN_EXPIRE_ELAPSED)]
                st.markdown("**Open Delta Cooldowns**")
                st.caption(
                    "Same odds-versus-chance coloring as above, on deltas. Open deltas older than "
                    f"{utils.COOLDOWN_EXPIRE_ELAPSED} pitches are dropped.")
                if _dcd_live_all_p.empty:
                    st.caption("No open delta cooldowns from the last "
                               f"{utils.COOLDOWN_EXPIRE_ELAPSED} pitches.")
                else:
                    # True most-recent pitch (unfiltered history) - what each open delta is applied to when mapped.
                    _dcd_anchor_vals_p = (df_p_pred[df_p_pred["pitch"].notna()].sort_values("id")["pitch"]
                                          if not df_p_pred.empty else [])
                    _dcd_anchor_p = int(_dcd_anchor_vals_p.iloc[-1]) if len(_dcd_anchor_vals_p) else None
                    _dcd_map_p = st.toggle(
                        "Map onto previous pitch", key="p_delta_cooldown_radial_map", value=False,
                        disabled=_dcd_anchor_p is None,
                        help="Shows each open delta applied to the last actual pitch, on the 1-1000 pitch "
                             "scale - i.e. where the pitch would land if he repeated that move. The ring "
                             "colors and odds are unchanged; the zones just rotate with the anchor.")
                    st.plotly_chart(
                        utils.cooldown_radial_chart(
                            _dcd_events_p, radius=_dcd_radius_p,
                            title="Open Delta Cooldowns (implied pitch)" if _dcd_map_p else "Open Delta Cooldowns",
                            domain_lo=-500.0, tickvals=utils._delta_value_ticks()[0],
                            ticktext=utils._delta_value_ticks()[1], value_label="Δ", signed=True,
                            league_hazard=(default_tables()["delta_cooldown_hazard"] if _dcd_radius_p == 50.0 else None),
                            anchor=_dcd_anchor_p if _dcd_map_p else None,
                        ),
                        width="stretch", config={"displayModeBar": False},
                        key="p_delta_cooldown_radial",
                    )

        _h_outs   = int(st.session_state.get("mgr_sheet_outs") or 0)
        _h_obc    = st.session_state.get("mgr_sheet_obc") or "000"
        _h_dd_bkt = st.session_state.get("dd_bucket_p", 100)
        _h_dd2_bkt = st.session_state.get("dd2_bucket_p", 100)
        _h_hz_bkt = st.session_state.get("hz_init_bucket_p", 100)

        _h_recent = (
            df_p_pred[df_p_pred["pitch"].notna()].sort_values("id").tail(n_pitches)["pitch"]
            .astype(int).tolist()
        ) if not df_p_pred.empty else []
        _h_delta_hist = (
            df_p[df_p["pitch_circ_delta"].notna()].sort_values("id")["pitch_circ_delta"]
            .abs().astype(int).tolist()
        ) if "pitch_circ_delta" in df_p.columns else []
        _h_d2sq_hist = (
            df_p[df_p["pitch_circ_delta2"].notna()].sort_values("id")["pitch_circ_delta2"]
            .abs().astype(int).tolist()
        ) if "pitch_circ_delta2" in df_p.columns else []
        _h_diff_hist = (
            df_p[df_p["diff"].notna()].sort_values("id")["diff"].abs().astype(int).tolist()
        ) if "diff" in df_p.columns else []
        _h_result_hist = (
            df_p[df_p["result"].notna()].sort_values("id")["result"].tolist()
        ) if "result" in df_p.columns else []

        _h_prior_pitch  = _h_recent[-1]      if len(_h_recent) >= 1 else None
        _h_prior_pitch2 = _h_recent[-2]      if len(_h_recent) >= 2 else None
        _h_prior_delta  = _h_delta_hist[-1]  if len(_h_delta_hist) >= 1 else None
        _h_prior_delta2 = _h_delta_hist[-2]  if len(_h_delta_hist) >= 2 else None
        _h_prior_d2sq   = _h_d2sq_hist[-1]   if len(_h_d2sq_hist)  >= 1 else None
        _h_prior_d2sq2  = _h_d2sq_hist[-2]   if len(_h_d2sq_hist)  >= 2 else None
        _h_prior_diff   = _h_diff_hist[-1]   if len(_h_diff_hist)  >= 1 else None
        _h_prior_rescat  = utils.seq_result_category(_h_result_hist[-1]) if _h_result_hist else None
        _h_prior_rescat2 = utils.seq_result_category(_h_result_hist[-2]) if len(_h_result_hist) >= 2 else None


        # ── sequence viewer ───────────────────────────────────────────────────
        _perf_mark("Pitcher: Sequence Viewer")
        st.subheader("Sequence Viewer")

        # 2-seq / 3-seq toggle. Lives outside the fragment: switching modes changes
        # the match population, which is computed at page level, so it needs a full
        # rerun. The callback clears both charts' click-filters - a bin selection
        # from one population must not silently carry into a stricter one.
        _sv_mode = st.radio(
            "Match on", ["Last 1 value", "Last 2 values"],
            horizontal=True, key="sv_seq_mode",
            on_change=lambda: (st.session_state.pop("sv_pitch_chart", None),
                               st.session_state.pop("sv_delta_chart", None),
                               st.session_state.pop("sv_delta2_chart", None)),
        )
        _sv_use2 = _sv_mode == "Last 2 values"
        _sv_note = "matched on last 2 values" if _sv_use2 else None

        # Click-to-filter lives in a fragment so a bar click reruns only the chart
        # and its controls, not the whole 2,500-line page.
        @st.fragment
        def _sv_fragment(matches, current_seq, y_range, y_label, group_bucket, wkey, mobile, mode_note):
            # The chart renders before this run's click event can reach it, so read
            # the prior run's stored selection to pick the highlighted bin.
            _sel_bin = None
            _wstate = st.session_state.get(wkey)
            if _wstate and _wstate.get("selection", {}).get("points"):
                _bpts = [p for p in _wstate["selection"]["points"]
                         if p.get("curve_number") == utils.SEQ_VIEWER_BAR_TRACE]
                if _bpts:
                    _pi = _bpts[0].get("point_index", _bpts[0].get("point_number"))
                    _sel_bin = int(_pi) if _pi is not None else None
            st.plotly_chart(
                utils.sequence_viewer_figure(
                    matches, current_seq=current_seq, y_range=y_range, y_label=y_label,
                    group_bucket=group_bucket, selected_bin=_sel_bin, mode_note=mode_note,
                    mobile=mobile,
                ),
                use_container_width=True, on_select="rerun", key=wkey,
                config={"displayModeBar": False},
            )
            if _sel_bin is not None:
                st.button("Clear filter", key=f"{wkey}_clear",
                          on_click=lambda: st.session_state.pop(wkey, None))
            st.caption("Click an outcome bar to filter the paths to that next-value bin.")

        _sv_pitch_tab, _sv_delta_tab, _sv_delta2_tab = st.tabs(["Pitch #", "Delta", "Delta²"])
        with _sv_pitch_tab:
            if _h_prior_pitch is None or (_sv_use2 and _h_prior_pitch2 is None):
                st.caption("No historical matches for this context.")
            else:
                _sv_res = utils.sequence_matches(
                    df_p, "pitch", _h_hz_bkt, _h_prior_pitch,
                    prior_val2=_h_prior_pitch2 if _sv_use2 else None, domain="value")
                if not _sv_res:
                    st.caption("No historical matches for this context.")
                else:
                    _sv_fragment(_sv_res["matches"], _h_recent[-3:], (1, 1000), "Pitch value",
                                 st.session_state.get("hz_follow_bucket_p", 100),
                                 "sv_pitch_chart", _is_mobile, _sv_note)
        with _sv_delta_tab:
            if _h_prior_delta is None or (_sv_use2 and _h_prior_delta2 is None):
                st.caption("No historical matches for this context.")
            else:
                _sv_res = utils.sequence_matches(
                    df_p, "pitch", _h_dd_bkt, _h_prior_delta,
                    prior_val2=_h_prior_delta2 if _sv_use2 else None, domain="delta")
                if not _sv_res:
                    st.caption("No historical matches for this context.")
                else:
                    _sv_fragment(_sv_res["matches"], _h_delta_hist[-3:], (0, 500), "|Δ|",
                                 _h_dd_bkt, "sv_delta_chart", _is_mobile, _sv_note)
        with _sv_delta2_tab:
            if _h_prior_d2sq is None or (_sv_use2 and _h_prior_d2sq2 is None):
                st.caption("No historical matches for this context.")
            else:
                _sv_res = utils.sequence_matches(
                    df_p, "pitch", _h_dd2_bkt, _h_prior_d2sq,
                    prior_val2=_h_prior_d2sq2 if _sv_use2 else None, domain="delta2")
                if not _sv_res:
                    st.caption("No historical matches for this context.")
                else:
                    _sv_fragment(_sv_res["matches"], _h_d2sq_hist[-3:], (0, 500), "|Δ²|",
                                 _h_dd2_bkt, "sv_delta2_chart", _is_mobile, _sv_note)

        # ── swing predictor ───────────────────────────────────────────────────
        _perf_mark("Pitcher: Swing Analyzer")
        st.subheader("Swing Analyzer")

        if result_ranges:
            with st.expander("Relevance Weighting", expanded=not _simple_mode):
                st.caption("Weight how recent pitches influence the Optimal Swing. At 50 on Recency and Result and 0 on State, weighting is equal for each recent pitch.")
                _prw1, _prw2, _prw3 = st.columns(3)
                with _prw1:
                    st.markdown("**1 - Recency**")
                    st.slider("Older vs Newer", 0, 100, value=50, key="p_rel_recency",
                              help="50=equal. 0=weight older pitches more. 100=weight recent pitches more.")
                    st.number_input("Weight", 0, 100, value=20, step=1, key="p_rel_g1")
                with _prw2:
                    st.markdown("**2 - Result**")
                    st.slider("Pitcher vs Batter", 0, 100, value=50, key="p_rel_result",
                              help="50=equal. 0=upweight good pitching results (K, DP). 100=upweight good batting results (HR, XBH).")
                    st.number_input("Weight ", 0, 100, value=40, step=1, key="p_rel_g2")
                    st.toggle("Previous result", key="p_rel_result_offset", value=True,
                              help="Weight each pitch by the result of the previous pitch instead of its own result.")
                with _prw3:
                    st.markdown("**3 - State**")
                    st.slider("Any vs Similar", 0, 100, value=0, key="p_rel_state",
                              help="50=equal. 100=upweight pitches from similar OBC + outs situations.")
                    st.number_input("Weight  ", 0, 100, value=40, step=1, key="p_rel_g3")
                _prg1 = st.session_state.get("p_rel_g1", 20)
                _prg2 = st.session_state.get("p_rel_g2", 40)
                _prg3 = st.session_state.get("p_rel_g3", 40)
                _prg_tot = max(_prg1 + _prg2 + _prg3, 1)
                st.caption(
                    f"Normalized: Recency {_prg1/_prg_tot*100:.0f}% | "
                    f"Result {_prg2/_prg_tot*100:.0f}% | "
                    f"State {_prg3/_prg_tot*100:.0f}%"
                )

            _df_tick_p = _pa_df_p if not _pa_df_p.empty else pd.DataFrame(columns=["id","pitch","swing"])
            _tick_lbl_p = f"Last {n_pitches} pitches (pre-AB)" if hist_id and not df_p_pred.empty \
                          else f"Last {n_pitches} pitches"
            st.plotly_chart(
                utils.swing_predictor_chart(_df_tick_p, swing=int(st.session_state["pred_swing"]), n=n_pitches,
                                            result_ranges=active_ranges, tick_label=_tick_lbl_p,
                                            tick_weights=_pa_weights_p, obr_extra=_obr_extra_p),
                width="stretch", key="p_swing_pred",
            )

            st.markdown("**Optimal Swing**")
            _recent_p = _pa_df_p["pitch"].astype(int).tolist() if not _pa_df_p.empty else []
            _delta_p  = utils.project_from_deltas(_recent_p)
            _delta2_p = utils.project_from_delta2s(_recent_p)
            _delta_weights_p  = (_pa_weights_p[1:] if len(_pa_weights_p) > 1 else None)
            _delta2_weights_p = (
                [w for w in _pa_weights_p[2:] for _ in range(2)]
                if len(_pa_weights_p) > 2 else None
            )
            _opt_rows_p = [
                ("Based on Recent Pitch Values", _recent_p,  _pa_weights_p or None),
                ("Based on Recent Pitch Δ",      _delta_p,   _delta_weights_p),
                ("Based on Recent Pitch Δ²",     _delta2_p,  _delta2_weights_p),
            ]
            st.markdown("""<style>
button[data-testid="stBaseButton-pills"] {
    border: 1.5px solid #2ca02c !important;
}
button[data-testid="stBaseButton-pills"] + button[data-testid="stBaseButton-pills"] {
    border: 1.5px solid #d62728 !important;
}
</style>""", unsafe_allow_html=True)
            if _simple_mode:
                col_obp_p = st.columns(1)[0]
            else:
                col_obp_p, col_slg_p = st.columns(2)
            with col_obp_p:
                st.markdown("**OBP Optimal Swing**" if _simple_mode else "**OBP**")
                for _i, (_lbl, _vals, _wts) in enumerate(_opt_rows_p):
                    st.markdown(f"<div style='font-size:0.8rem;opacity:0.6;margin-bottom:-1.3rem'>{_lbl}</div>",
                                unsafe_allow_html=True)
                    if _vals:
                        _bv, _bs, _cv, _cs = utils.suggest_swing(_vals, active_ranges, "obp", True, weights=_wts, obr_extra=_obr_extra_p)
                        _sig_p_obp_tgt = utils.swing_signal_strength(_vals, active_ranges, "obp", True, weights=_wts, zone="best", obr_extra=_obr_extra_p)
                        _sig_p_obp_avd = utils.swing_signal_strength(_vals, active_ranges, "obp", True, weights=_wts, zone="worst", obr_extra=_obr_extra_p)
                        _pk = f"pill_obp_{_i}_p"
                        _opts = {
                            f"↑ {_bv} ({_bs:.3f}) · {_sig_p_obp_tgt:.0f}%": _bv,
                            f"↓ {_cv} ({_cs:.3f}) · {_sig_p_obp_avd:.0f}%": _cv,
                        }
                        _sel = st.pills("", list(_opts.keys()), key=_pk)
                        if _sel:
                            st.session_state["_pend_swing"] = _opts[_sel]
                            st.session_state.setdefault("_pills_rst_p", []).append(_pk)
                            st.rerun()
                        st.plotly_chart(
                            utils.optimal_swing_chart(_vals, active_ranges, "obp", True,
                                                      compact=True, weights=_wts, obr_extra=_obr_extra_p),
                            use_container_width=True, key=f"p_opt_obp_{_i}")
            if not _simple_mode:
                with col_slg_p:
                    st.markdown("**SLG**")
                    for _i, (_lbl, _vals, _wts) in enumerate(_opt_rows_p):
                        st.markdown(f"<div style='font-size:0.8rem;opacity:0.6;margin-bottom:-1.3rem'>{_lbl}</div>",
                                    unsafe_allow_html=True)
                        if _vals:
                            _bv, _bs, _cv, _cs = utils.suggest_swing(_vals, active_ranges, "slg", True, weights=_wts)
                            _sig_p_slg_tgt = utils.swing_signal_strength(_vals, active_ranges, "slg", True, weights=_wts, zone="best")
                            _sig_p_slg_avd = utils.swing_signal_strength(_vals, active_ranges, "slg", True, weights=_wts, zone="worst")
                            _pk = f"pill_slg_{_i}_p"
                            _opts = {
                                f"↑ {_bv} ({_bs:.3f}) · {_sig_p_slg_tgt:.0f}%": _bv,
                                f"↓ {_cv} ({_cs:.3f}) · {_sig_p_slg_avd:.0f}%": _cv,
                            }
                            _sel = st.pills("", list(_opts.keys()), key=_pk)
                            if _sel:
                                st.session_state["_pend_swing"] = _opts[_sel]
                                st.session_state.setdefault("_pills_rst_p", []).append(_pk)
                                st.rerun()
                            st.plotly_chart(
                                utils.optimal_swing_chart(_vals, active_ranges, "slg", True,
                                                          compact=True, weights=_wts),
                                use_container_width=True, key=f"p_opt_slg_{_i}")
        else:
            if pred_mode == "Fetch Live Matchup":
                st.info("Select a matchup above to enable the predictor.")

        # ── swing suggestions panel ───────────────────────────────────────────
        with st.expander("Swing Suggestions", expanded=True):
            def _hstr(prob, n, n_bkts):
                pct = prob * 100
                exp = 100.0 / n_bkts
                return f"{pct:.0f}% ({pct-exp:+.0f}%) n={n}"

            _hint_rows_p = []
            _h_dd_n = 500 // _h_dd_bkt
            _h_dd2_n = 500 // _h_dd2_bkt
            _h_hz_n = 1000 // _h_hz_bkt
            _hint_centered_p = st.session_state.get("hint_centered_p", True)

            # OBP rows (always at top when matchup is loaded)
            if result_ranges and _h_recent:
                _h_pa_df = (
                    df_p_pred[df_p_pred["pitch"].notna()].sort_values("id").tail(n_pitches)
                    if not df_p_pred.empty else pd.DataFrame()
                )
                _h_rel_kw = dict(
                    recency_slider=st.session_state.get("p_rel_recency", 50),
                    result_slider=st.session_state.get("p_rel_result", 50),
                    state_slider=st.session_state.get("p_rel_state", 0),
                    g1=st.session_state.get("p_rel_g1", 20),
                    g2=st.session_state.get("p_rel_g2", 40),
                    g3=st.session_state.get("p_rel_g3", 40),
                    result_offset=bool(st.session_state.get("p_rel_result_offset", True)),
                )
                _h_wts   = utils.compute_pa_weights(_h_pa_df, _h_obc, _h_outs, **_h_rel_kw) if not _h_pa_df.empty else []
                _h_dwts  = _h_wts[1:] if len(_h_wts) > 1 else None
                _h_d2wts = [w for w in _h_wts[2:] for _ in range(2)] if len(_h_wts) > 2 else None
                _h_dvals  = utils.project_from_deltas(_h_recent)
                _h_d2vals = utils.project_from_delta2s(_h_recent)
                _h_obp_p  = utils.obp_zone_signal(_h_recent,  active_ranges, _h_wts or None, True, obr_extra=_obr_extra_p)
                _h_obp_d  = utils.obp_zone_signal(_h_dvals,   active_ranges, _h_dwts,        True, obr_extra=_obr_extra_p)
                _h_obp_d2 = utils.obp_zone_signal(_h_d2vals,  active_ranges, _h_d2wts,       True, paired=True, obr_extra=_obr_extra_p)
                _hint_rows_p.append({"Signal": "OBP recent pitch",
                                     "lo": _h_obp_p["lo"] if _h_obp_p else None,
                                     "hi": _h_obp_p["hi"] if _h_obp_p else None,
                                     "Strength": _hstr(_h_obp_p["prob"], _h_obp_p["n"], _h_obp_p["n_bkts"]) if _h_obp_p else "",
                                     "_zscore": _h_obp_p["z"] if _h_obp_p else None,
                                     "_best_zone_only": True})
                _hint_rows_p.append({"Signal": "OBP recent Δ",
                                     "lo": _h_obp_d["lo"] if _h_obp_d else None,
                                     "hi": _h_obp_d["hi"] if _h_obp_d else None,
                                     "Strength": _hstr(_h_obp_d["prob"], _h_obp_d["n"], _h_obp_d["n_bkts"]) if _h_obp_d else "",
                                     "_zscore": _h_obp_d["z"] if _h_obp_d else None,
                                     "_best_zone_only": True})
                _hint_rows_p.append({"Signal": "OBP recent Δ²",
                                     "lo": _h_obp_d2["lo"] if _h_obp_d2 else None,
                                     "hi": _h_obp_d2["hi"] if _h_obp_d2 else None,
                                     "Strength": _hstr(_h_obp_d2["prob"], _h_obp_d2["n"], _h_obp_d2["n_bkts"]) if _h_obp_d2 else "",
                                     "_zscore": _h_obp_d2["z"] if _h_obp_d2 else None,
                                     "_best_zone_only": True})

            def _delta_row_p(signal, h_dict, n_bkts):
                _zs = utils.hint_zscore(h_dict["prob"], h_dict["n"], n_bkts)
                _dc = h_dict.get("all_counts")
                _dd_bkt_z = h_dict.get("delta_bucket_size", _h_dd_bkt)
                extra = []
                if _h_prior_pitch is not None:
                    _all_bkts = [(h_dict["delta_lo"], h_dict["delta_hi"])] + h_dict.get("tied_buckets", [])
                    _merged = utils.merge_delta_ranges(_all_bkts)
                    _arms = []
                    for _mlo, _mhi in _merged:
                        _arms.extend(utils.delta_to_pitch_ranges(_h_prior_pitch, _mlo, _mhi))
                    r1 = _arms[0] if len(_arms) > 0 else (None, None)
                    r2 = _arms[1] if len(_arms) > 1 else (None, None)
                    extra = [a for a in _arms[2:] if a[0] is not None]
                    return {"Signal": signal,
                            "lo": r1[0], "hi": r1[1],
                            "lo2": r2[0], "hi2": r2[1],
                            "extra_ranges": extra,
                            "Strength": _hstr(h_dict["prob"], h_dict["n"], n_bkts),
                            "_zscore": _zs,
                            "_delta_counts": _dc,
                            "_prior_pitch_for_zone": _h_prior_pitch,
                            "_dd_bkt_for_zone": _dd_bkt_z}
                return {"Signal": signal, "lo": None, "hi": None,
                        "extra_ranges": extra,
                        "Strength": _hstr(h_dict["prob"], h_dict["n"], n_bkts),
                        "_zscore": _zs,
                        "_delta_counts": _dc,
                        "_prior_pitch_for_zone": _h_prior_pitch,
                        "_dd_bkt_for_zone": _dd_bkt_z}

            def _delta2_row_p(signal, h_dict, n_bkts):
                # Compound a predicted |Δ²| bucket into next-pitch arms, mirroring
                # project_from_delta2s: keep the SIGNED last delta L and form L ± d2.
                # Needs the prior TWO pitches for L (not the unsigned _h_prior_delta).
                _zs = utils.hint_zscore(h_dict["prob"], h_dict["n"], n_bkts)
                if _h_prior_pitch is not None and _h_prior_pitch2 is not None:
                    _L = utils.circular_signed_delta(_h_prior_pitch2, _h_prior_pitch)
                    _all_bkts = [(h_dict["d2_lo"], h_dict["d2_hi"])] + h_dict.get("tied_buckets", [])
                    _merged_d2 = utils.merge_delta_ranges(_all_bkts)
                    _arms = []
                    for _d2lo, _d2hi in _merged_d2:
                        _arms.extend(utils.delta2_to_pitch_ranges(_h_prior_pitch, _L, _d2lo, _d2hi))
                    r1 = _arms[0] if len(_arms) > 0 else (None, None)
                    r2 = _arms[1] if len(_arms) > 1 else (None, None)
                    extra = list(_arms[2:])
                    return {"Signal": signal,
                            "lo": r1[0], "hi": r1[1],
                            "lo2": r2[0], "hi2": r2[1],
                            "extra_ranges": extra,
                            "Strength": _hstr(h_dict["prob"], h_dict["n"], n_bkts),
                            "_zscore": _zs,
                            "_d2sq_counts": h_dict.get("all_counts"),
                            "_last_delta_for_zone": _L,
                            "_prior_pitch_for_zone": _h_prior_pitch,
                            "_dd2_bkt_for_zone": h_dict.get("d2_bucket_size", _h_dd2_bkt)}
                return {"Signal": signal, "lo": None, "hi": None,
                        "extra_ranges": [],
                        "Strength": _hstr(h_dict["prob"], h_dict["n"], n_bkts),
                        "_zscore": _zs}

            if _h_prior_delta is not None:
                _h = utils.seq2_delta_hint(df_p, "pitch", _h_dd_bkt, _h_prior_delta, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append(_delta_row_p("2-Δ seq", _h, _h_dd_n))

            if _h_prior_delta is not None and _h_prior_delta2 is not None:
                _h = utils.seq3_delta_hint(df_p, "pitch", _h_dd_bkt, _h_prior_delta2, _h_prior_delta, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append(_delta_row_p("3-Δ seq", _h, _h_dd_n))

            if _h_prior_d2sq is not None:
                _h = utils.seq2_delta2_hint(df_p, "pitch", _h_dd2_bkt, _h_prior_d2sq, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append(_delta2_row_p("2-Δ² seq", _h, _h_dd2_n))

            if _h_prior_d2sq is not None and _h_prior_d2sq2 is not None:
                _h = utils.seq3_delta2_hint(df_p, "pitch", _h_dd2_bkt, _h_prior_d2sq2, _h_prior_d2sq, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append(_delta2_row_p("3-Δ² seq", _h, _h_dd2_n))

            if _h_prior_diff is not None:
                _h = utils.diff_to_delta_hint(df_p, "pitch", _h_prior_diff, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append(_delta_row_p("Prior diff → Δ", _h, 5))

            if _h_prior_rescat is not None:
                _h = utils.prior_result_delta_hint(df_p, "pitch", _h_prior_rescat)
                if _h:
                    _hint_rows_p.append(_delta_row_p("Prior result → Δ", _h, 5))

            if _h_prior_rescat is not None and _h_prior_rescat2 is not None:
                _h = utils.result_seq_delta_hint(df_p, "pitch", _h_prior_rescat2, _h_prior_rescat)
                if _h:
                    _hint_rows_p.append(_delta_row_p("Result seq → Δ", _h, 5))

            if _h_prior_pitch is not None:
                _h = utils.seq2_hint(df_p, "pitch", _h_hz_bkt, _h_prior_pitch, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append({"Signal": "2-pitch seq",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "Strength": _hstr(_h["prob"], _h["n"], _h_hz_n),
                                         "_zone_dist": utils.seq2_zone_dist(df_p, "pitch", _h_hz_bkt, _h_prior_pitch, centered=_hint_centered_p),
                                         "_zone_bucket_size": _h_hz_bkt,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], _h_hz_n)})

            if _h_prior_pitch is not None and _h_prior_pitch2 is not None:
                _h = utils.seq3_hint(df_p, "pitch", _h_hz_bkt, _h_prior_pitch2, _h_prior_pitch, centered=_hint_centered_p)
                if _h:
                    _hint_rows_p.append({"Signal": "3-pitch seq",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "Strength": _hstr(_h["prob"], _h["n"], _h_hz_n),
                                         "_zone_dist": utils.seq3_zone_dist(df_p, "pitch", _h_hz_bkt, _h_prior_pitch2, _h_prior_pitch, centered=_hint_centered_p),
                                         "_zone_bucket_size": _h_hz_bkt,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], _h_hz_n)})

            if "obc" in df_p.columns:
                _obc_is_zero = (_h_obc == "000")
                _obc_mask_p  = df_p["obc"] == "000" if _obc_is_zero else df_p["obc"] != "000"
                _obc_lbl_p   = "Empty" if _obc_is_zero else "Runner(s) on"
                _h = utils.best_zone_hint(df_p[_obc_mask_p], "pitch")
                if _h:
                    _hint_rows_p.append({"Signal": f"Base state ({_obc_lbl_p})",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            _cur_game_id  = st.session_state.get("game_tab_sel")
            _cur_inn      = int(st.session_state.get("mgr_inning", 1))
            _p_last_sw    = df_p[df_p["pitch"].notna()].sort_values("id")
            _p_last_row   = _p_last_sw.iloc[-1] if not _p_last_sw.empty else None
            _p_last_game  = (int(_p_last_row["game_id"]) if _p_last_row is not None
                             and pd.notna(_p_last_row.get("game_id")) else None)
            _p_last_inn   = (int(_p_last_row["inning"]) if _p_last_row is not None
                             and pd.notna(_p_last_row.get("inning")) else None)
            _show_fp_app_p = (_cur_game_id is not None
                              and (_p_last_game is None or _p_last_game != _cur_game_id))
            _show_fp_inn_p = (_cur_game_id is not None
                              and (_p_last_game is None or _p_last_game != _cur_game_id
                                   or _p_last_inn != _cur_inn))

            if _show_fp_app_p:
                _h = utils.between_game_delta_hint(df_p, "pitch")
                if _h:
                    _hint_rows_p.append(_delta_row_p("Between-Game Δ", _h, 5))

            if _show_fp_inn_p and not _show_fp_app_p:
                _h = utils.between_inning_delta_hint(df_p, "pitch")
                if _h:
                    _hint_rows_p.append(_delta_row_p("Between-Inning Δ", _h, 5))

            if "is_fp_inn" in df_p.columns and _show_fp_inn_p:
                _h = utils.best_zone_hint(df_p[df_p["is_fp_inn"] == True], "pitch")
                if _h:
                    _hint_rows_p.append({"Signal": "1st pitch inning",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            if "is_fp_app" in df_p.columns and _show_fp_app_p:
                _h = utils.best_zone_hint(df_p[df_p["is_fp_app"] == True], "pitch")
                if _h:
                    _hint_rows_p.append({"Signal": "1st pitch appearance",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            # Sort ALL rows by z-score descending - OBP rows are no longer pinned
            # at top; their z-scores are now on the same statistical footing as
            # every other indication, so they compete in the same ranking.
            _hint_rows_p.sort(key=lambda r: r.get("_zscore", 0.0), reverse=True)

            # Scouting-recency stoplight: attach a state to each matching row. The
            # Outs(...) and Base state (...) Signals are dynamic, so map them to
            # the engine's canonical keys. OBP rows get their own backtest-driven
            # states (separate loader/cache), merged in below.
            _stop_states = {}
            _insp_order = list(_STOPLIGHT_ORDER)
            # Keys for the OBP loaders - always defined when a pitcher is selected
            # so the inspector call below can reference them regardless of gating.
            _obp_ranges_key = tuple(tuple(r) for r in (active_ranges or []))
            _obp_rel_key = (
                st.session_state.get("p_rel_recency", 50),
                st.session_state.get("p_rel_result", 50),
                st.session_state.get("p_rel_state", 0),
                st.session_state.get("p_rel_g1", 20),
                st.session_state.get("p_rel_g2", 40),
                st.session_state.get("p_rel_g3", 40),
                bool(st.session_state.get("p_rel_result_offset", True)),
            )
            # Per-kind slider widths define the OBP signals, so they double as the
            # cache key: pitch <- following-bucket, delta <- dd, delta2 <- dd2.
            _obp_widths_key = (
                int(st.session_state.get("hz_follow_bucket_p", 100)),
                int(_h_dd_bkt), int(_h_dd2_bkt),
            )
            if tab_p_pitcher != "All":
                _stop_states = _load_pitcher_stoplights(
                    tab_p_pitcher, _leagues_tuple, st.session_state.get("_data_v", 0),
                    int(n_pitches), int(_h_hz_bkt), int(_h_dd_bkt), int(_h_dd2_bkt), utils.scouting_cache_sig(),
                )
                if result_ranges:
                    _stop_states.update(_load_pitcher_obp_stoplights(
                        tab_p_pitcher, _leagues_tuple, st.session_state.get("_data_v", 0),
                        int(n_pitches), _obp_ranges_key, _obp_rel_key, _obp_widths_key,
                        utils.scouting_cache_sig(),
                    ))
                _order_seen = []
                for _r in _hint_rows_p:
                    _sig = _r["Signal"]
                    if _sig.startswith("Outs("):
                        _key = "Outs"
                    elif _sig.startswith("Base state ("):
                        _key = "Base state"
                    else:
                        _key = _sig
                    _st = _stop_states.get(_key)
                    if _st and _st.get("state"):
                        _r["_stoplight"] = _st["state"]
                    if _key in _STOPLIGHT_ORDER and _key not in _order_seen:
                        _order_seen.append(_key)
                # Inspector follows the Suggestions order (z-score); any indication
                # not currently displayed is appended in canonical order.
                _insp_order = _order_seen + [k for k in _STOPLIGHT_ORDER if k not in _order_seen]

            if _hint_rows_p:
                _tc1, _tc2 = st.columns(2)
                with _tc1:
                    _hint_all_p = st.toggle("All zones", value=False, key="hint_all_p")
                with _tc2:
                    _hint_centered_p = st.toggle("Centered", value=True, key="hint_centered_p")
                _hp_swing_val = int(st.session_state["pred_swing"]) if "pred_swing" in st.session_state and result_ranges else None
                _hp_obr_lo = _hp_obr_hi = None
                if _hp_swing_val is not None:
                    _hp_obr_max = max((hi for _, _lo, hi in active_ranges if _ in (utils._OBR | _obr_extra_p)), default=0)
                    if _hp_obr_max:
                        _hp_obr_lo = ((_hp_swing_val - _hp_obr_max - 1) % 1000) + 1
                        _hp_obr_hi = ((_hp_swing_val + _hp_obr_max - 1) % 1000) + 1
                _sugg_tab, _insp_tab = st.tabs(["Suggestions", "Inspector"])
                with _sugg_tab:
                    st.plotly_chart(
                        utils.hint_bars_figure(
                            _hint_rows_p,
                            mode="all" if _hint_all_p else "best",
                            mobile=_is_mobile,
                            prior_val=_h_prior_pitch,
                            prior_val2=_h_prior_pitch2,
                            swing_val=_hp_swing_val,
                            obr_lo=_hp_obr_lo,
                            obr_hi=_hp_obr_hi,
                        ),
                        use_container_width=True,
                        config={"displayModeBar": False},
                    )
                with _insp_tab:
                    if tab_p_pitcher == "All" or not _stop_states:
                        st.caption("Select a specific pitcher to inspect the scouting-recency calc.")
                    else:
                        _stoplight_inspector(
                            tab_p_pitcher, _leagues_tuple, st.session_state.get("_data_v", 0),
                            int(n_pitches), int(_h_hz_bkt), int(_h_dd_bkt), int(_h_dd2_bkt),
                            _obp_ranges_key, _obp_rel_key, _obp_widths_key, _stop_states, _insp_order,
                        )
            elif not result_ranges or not _h_recent:
                st.caption("Fetch a matchup and select a pitcher to see suggestions.")
            else:
                st.caption("Not enough history to generate sequence suggestions.")

        # Captured BEFORE the rebind below - Behavioral Tendencies/
        # Tendencies Over Time (further down) want this pitcher's FULL
        # career history, not truncated to before a loaded historical
        # play the way every other section below the rebind wants.
        _df_p_full_p = df_p

        # rebind so all sections below are ITD
        df_p = df_p_pred
        _p_total = len(df_p)

        # Calculate deltas for downstream sections (game-scoped)
        _deltas_p = df_p["pitch_circ_delta"].dropna()
        _delta2_p = df_p["pitch_circ_delta2"].dropna()
        _approach_p = df_p["pitch_approach"].dropna()

        st.divider()
        with st.expander("Pitch Analysis", expanded=not _simple_mode):
            _perf_mark("Pitcher: Next Pitch Delta vs Prior Pitch Delta")
            st.subheader("Next Pitch Delta vs Prior Pitch Delta")
            dd_bucket_p = st.select_slider("Bucket size", options=[25, 50, 100, 125, 250, 500], value=100, key="dd_bucket_p")
            st.plotly_chart(
                utils.next_delta_vs_prior_delta_heatmap(df_p, title="Next Pitch Δ vs Prior Pitch Δ", value_col="pitch", bucket_size=dd_bucket_p),
                width="stretch", config={"displayModeBar": False}, key="p_delta_delta_hm",
            )

            _dd_p_abs_hist = (
                df_p[df_p["pitch_circ_delta"].notna()]
                .sort_values("id")["pitch_circ_delta"].abs().astype(int).tolist()
            )
            _dd_p_def_init   = _dd_p_abs_hist[-2] if len(_dd_p_abs_hist) >= 2 else 250
            _dd_p_def_follow = _dd_p_abs_hist[-1] if _dd_p_abs_hist else 250
            _ddc1_p, _ddc2_p = st.columns(2)
            with _ddc1_p:
                _dd_p_init_val = st.number_input(
                    "Initial |Δ|", min_value=0, max_value=500,
                    value=_dd_p_def_init, step=1, key=f"dd_p_init_{tab_p_pitcher}",
                )
            with _ddc2_p:
                _dd_p_follow_val = st.number_input(
                    "Following |Δ|", min_value=0, max_value=500,
                    value=_dd_p_def_follow, step=1, key=f"dd_p_follow_{tab_p_pitcher}",
                )
            _n_bkts_p = 500 // dd_bucket_p
            _dd_p_ii = min(max(0, (_dd_p_init_val - 1) // dd_bucket_p if _dd_p_init_val > 0 else 0), _n_bkts_p - 1)
            _dd_p_fi = min(max(0, (_dd_p_follow_val - 1) // dd_bucket_p if _dd_p_follow_val > 0 else 0), _n_bkts_p - 1)
            _dd_p_init_lbl   = f"{_dd_p_ii * dd_bucket_p}-{(_dd_p_ii + 1) * dd_bucket_p}"
            _dd_p_follow_lbl = f"{_dd_p_fi * dd_bucket_p}-{(_dd_p_fi + 1) * dd_bucket_p}"
            _third_delta_fig_p = utils.delta_third_dist(
                df_p, value_col="pitch", bucket_size=dd_bucket_p,
                init_label=_dd_p_init_lbl, follow_label=_dd_p_follow_lbl,
            )
            if _third_delta_fig_p:
                st.plotly_chart(_third_delta_fig_p, width="stretch",
                                config={"displayModeBar": False}, key="p_delta_third")
            else:
                st.caption("Not enough data for this delta sequence.")

            st.divider()
            _perf_mark("Pitcher: Next Pitch Delta² vs Prior Pitch Delta²")
            st.subheader("Next Pitch Delta² vs Prior Pitch Delta²")
            dd2_bucket_p = st.select_slider("Bucket size (Δ²)", options=[25, 50, 100, 125, 250, 500], value=100, key="dd2_bucket_p")
            st.plotly_chart(
                utils.next_delta2_vs_prior_delta2_heatmap(df_p, title="Next Pitch Δ² vs Prior Pitch Δ²", value_col="pitch", bucket_size=dd2_bucket_p),
                width="stretch", config={"displayModeBar": False}, key="p_delta2_delta2_hm",
            )

            _dd2_p_abs_hist = (
                df_p[df_p["pitch_circ_delta2"].notna()]
                .sort_values("id")["pitch_circ_delta2"].abs().astype(int).tolist()
            )
            _dd2_p_def_init   = _dd2_p_abs_hist[-2] if len(_dd2_p_abs_hist) >= 2 else 250
            _dd2_p_def_follow = _dd2_p_abs_hist[-1] if _dd2_p_abs_hist else 250
            _dd2c1_p, _dd2c2_p = st.columns(2)
            with _dd2c1_p:
                _dd2_p_init_val = st.number_input(
                    "Initial |Δ²|", min_value=0, max_value=500,
                    value=_dd2_p_def_init, step=1, key=f"dd2_p_init_{tab_p_pitcher}",
                )
            with _dd2c2_p:
                _dd2_p_follow_val = st.number_input(
                    "Following |Δ²|", min_value=0, max_value=500,
                    value=_dd2_p_def_follow, step=1, key=f"dd2_p_follow_{tab_p_pitcher}",
                )
            _n_bkts2_p = 500 // dd2_bucket_p
            _dd2_p_ii = min(max(0, (_dd2_p_init_val - 1) // dd2_bucket_p if _dd2_p_init_val > 0 else 0), _n_bkts2_p - 1)
            _dd2_p_fi = min(max(0, (_dd2_p_follow_val - 1) // dd2_bucket_p if _dd2_p_follow_val > 0 else 0), _n_bkts2_p - 1)
            _dd2_p_init_lbl   = f"{_dd2_p_ii * dd2_bucket_p}-{(_dd2_p_ii + 1) * dd2_bucket_p}"
            _dd2_p_follow_lbl = f"{_dd2_p_fi * dd2_bucket_p}-{(_dd2_p_fi + 1) * dd2_bucket_p}"
            _third_delta2_fig_p = utils.delta2_third_dist(
                df_p, value_col="pitch", bucket_size=dd2_bucket_p,
                init_label=_dd2_p_init_lbl, follow_label=_dd2_p_follow_lbl,
            )
            if _third_delta2_fig_p:
                st.plotly_chart(_third_delta2_fig_p, width="stretch",
                                config={"displayModeBar": False}, key="p_delta2_third")
            else:
                st.caption("Not enough data for this delta sequence.")

            st.divider()
            _perf_mark("Pitcher: Next Pitch Delta vs Prior Diff")
            st.subheader("Next Pitch Delta vs Prior Diff")
            st.plotly_chart(
                utils.diff_vs_next_pitch_delta_heatmap(df_p, title="Next Pitch Δ vs Prior Diff"),
                width="stretch", config={"displayModeBar": False}, key="p_diff_delta_hm",
            )

            st.divider()
            _perf_mark("Pitcher: Next Pitch Delta vs Prior Result")
            st.subheader("Next Pitch Delta vs Prior Result")
            st.plotly_chart(
                utils.next_pitch_delta_vs_prior_result_heatmap(df_p, title="Next Pitch Δ vs Prior Result"),
                width="stretch", config={"displayModeBar": False}, key="p_result_delta_hm",
            )

            st.divider()
            _perf_mark("Pitcher: Next Pitch Delta following a Result Sequence")
            st.subheader("Next Pitch Delta following a Result Sequence")
            _rs_cats = utils.SEQ_RESULT_CATEGORIES
            # Default both boxes to the pitcher's own last two result categories,
            # mirroring how the Δ/Δ² Initial/Following inputs default from history.
            _rs_res_hist_p = (
                df_p[df_p["result"].notna()].sort_values("id")["result"].tolist()
                if "result" in df_p.columns else []
            )
            _rs_def_older_p = (utils.seq_result_category(_rs_res_hist_p[-2])
                               if len(_rs_res_hist_p) >= 2 else None)
            _rs_def_newer_p = (utils.seq_result_category(_rs_res_hist_p[-1])
                               if _rs_res_hist_p else None)
            _rs_c1_p, _rs_c2_p = st.columns(2)
            with _rs_c1_p:
                _rs_older_p = st.selectbox(
                    "Result 2 PAs ago", _rs_cats,
                    index=_rs_cats.index(_rs_def_older_p) if _rs_def_older_p in _rs_cats else 0,
                    key=f"rs_older_p_{tab_p_pitcher}",
                )
            with _rs_c2_p:
                _rs_newer_p = st.selectbox(
                    "Most recent result", _rs_cats,
                    index=_rs_cats.index(_rs_def_newer_p) if _rs_def_newer_p in _rs_cats else 0,
                    key=f"rs_newer_p_{tab_p_pitcher}",
                )
            _rs_fig_p = utils.result_seq_delta_dist(df_p, "pitch", _rs_older_p, _rs_newer_p)
            if _rs_fig_p:
                st.plotly_chart(_rs_fig_p, width="stretch",
                                config={"displayModeBar": False}, key="p_result_seq_dist")
            else:
                st.caption("Not enough data for this result sequence.")

            # ── hot zone ─────────────────────────────────────────────────────────
            st.divider()
            _perf_mark("Pitcher: Hot Zone Pitch Matrix")
            st.subheader("Hot Zone Pitch Matrix")
            _hzp_sl1, _hzp_sl2 = st.columns(2)
            with _hzp_sl1:
                init_bucket_p   = st.select_slider("Initial bucket size",   options=[50,100,125,200,250,500], value=100, key="hz_init_bucket_p")
            with _hzp_sl2:
                follow_bucket_p = st.select_slider("Following bucket size", options=[50,100,125,200,250,500], value=100, key="hz_follow_bucket_p")
            group_cols_p = ["game_id","pitcher_name"] if tab_p_pitcher != "All" else ["pitcher_name"]

            st.plotly_chart(
                utils.hot_zone_matrix(df_p, value_col="pitch", group_cols=group_cols_p,
                                      init_bucket_size=init_bucket_p, follow_bucket_size=follow_bucket_p),
                width="stretch", key="p_hot_zone",
            )

            _hz_p_recent     = df_p[df_p["pitch"].notna()].sort_values("id")["pitch"].astype(int).tolist()
            _hz_p_def_init   = max(1, _hz_p_recent[-2]) if len(_hz_p_recent) >= 2 else (max(1, _hz_p_recent[-1]) if _hz_p_recent else None)
            _hz_p_def_follow = max(1, _hz_p_recent[-1]) if _hz_p_recent else None
            _hzp_c1, _hzp_c2 = st.columns(2)
            with _hzp_c1:
                _hz_p_init_val   = st.number_input("Initial pitch",   min_value=1, max_value=1000, value=_hz_p_def_init,   step=1, key=f"hz_p_init_{tab_p_pitcher}",   placeholder="1-1000")
            with _hzp_c2:
                _hz_p_follow_val = st.number_input("Following pitch", min_value=1, max_value=1000, value=_hz_p_def_follow, step=1, key=f"hz_p_follow_{tab_p_pitcher}", placeholder="1-1000")

            if _hz_p_init_val is not None and _hz_p_follow_val is not None:
                _p_ii = (int(_hz_p_init_val)   - 1) // init_bucket_p
                _p_fi = (int(_hz_p_follow_val) - 1) // follow_bucket_p
                _hz_p_init_label   = f"{_p_ii * init_bucket_p + 1}-{min((_p_ii + 1) * init_bucket_p, 1000)}"
                _hz_p_follow_label = f"{_p_fi * follow_bucket_p + 1}-{min((_p_fi + 1) * follow_bucket_p, 1000)}"
                _third_fig_p = utils.hot_zone_third_dist(
                    df_p, value_col="pitch", group_cols=group_cols_p,
                    init_bucket_size=init_bucket_p, follow_bucket_size=follow_bucket_p,
                    init_label=_hz_p_init_label, follow_label=_hz_p_follow_label,
                )
                if _third_fig_p:
                    st.plotly_chart(_third_fig_p, width="stretch",
                                    config={"displayModeBar": False}, key="p_third_dist")
                else:
                    st.caption("Not enough data for this sequence.")

            st.divider()
            _perf_mark("Pitcher: Shadow |Δ| vs Prior Result")
            st.subheader("Shadow |Δ| vs Prior Result")
            st.caption("Given how the previous plate appearance ended (XBH / BB-1B / Out / K+), how close does the pitcher's next pitch land to that same swing?")
            st.plotly_chart(
                utils.shadow_delta_vs_prior_result_heatmap(df_p, title="Shadow |Δ| vs Prior Result"),
                width="stretch", config={"displayModeBar": False}, key="p_shadow_delta_result_hm",
            )

            _perf_mark("Pitcher: Shadow |Δ| vs Prior Diff")
            st.subheader("Shadow |Δ| vs Prior Diff")
            st.caption("Given how close the previous plate appearance's swing was to that pitch, how close does the pitcher's next pitch land to that same swing?")
            st.plotly_chart(
                utils.shadow_delta_vs_prior_diff_heatmap(df_p, title="Shadow |Δ| vs Prior Diff"),
                width="stretch", config={"displayModeBar": False}, key="p_shadow_delta_hm",
            )

            st.divider()
            _perf_mark("Pitcher: Next Pitch vs Prior Swing")
            st.subheader("Next Pitch vs Prior Swing")
            st.caption("Where the pitcher goes next given where the opponent's previous swing landed. Each column "
                       "(prior swing zone) sums to 100%; the counts along the top are how many pitches follow a "
                       "swing in that zone.")
            _nps_c1_p, _nps_c2_p = st.columns(2)
            with _nps_c1_p:
                _nps_x_bucket_p = st.select_slider("Prior swing bucket size", options=[50, 100, 125, 200, 250, 500],
                                                   value=100, key="nps_x_bucket_p")
            with _nps_c2_p:
                _nps_y_bucket_p = st.select_slider("Next pitch bucket size", options=[50, 100, 125, 200, 250, 500],
                                                   value=100, key="nps_y_bucket_p")
            st.plotly_chart(
                utils.hot_zone_matrix(df_p, value_col="pitch", group_cols=group_cols_p, prior_swing=True,
                                      init_bucket_size=_nps_x_bucket_p, follow_bucket_size=_nps_y_bucket_p),
                width="stretch", key="p_next_pitch_prior_swing",
            )

            st.divider()
            _perf_mark("Pitcher: Next Pitch Δ vs Prior Team Swing Δ")
            st.subheader("Next Pitch Δ vs Prior Team Swing Δ")
            st.caption("How much does the pitcher change up their next pitch given how much the hitting team "
                       "just changed up its swing (previous swing to latest swing)?")
            _hm_sig_bucket_p = st.select_slider("Bucket size", options=[25, 50, 100, 125, 250, 500], value=100,
                                                key="hm_sig_bucket_p")
            st.plotly_chart(
                utils.next_pitch_delta_vs_prior_team_swing_delta_heatmap(
                    df_p, title="Next Pitch Δ vs Prior Team Swing Δ", bucket_size=_hm_sig_bucket_p),
                width="stretch", config={"displayModeBar": False}, key="p_team_swing_delta_hm",
            )

            _perf_mark("Pitcher: Next Pitch Δ vs Prior Est. Δ")
            st.subheader("Next Pitch Δ vs Prior Est. Δ")
            st.caption("The hitters' estimated delta is their latest swing minus the pitch before it - what "
                       "they guessed the pitcher's delta would be. How does the pitcher's next delta follow it?")
            st.plotly_chart(
                utils.next_pitch_delta_vs_prior_est_delta_heatmap(
                    df_p, title="Next Pitch Δ vs Prior Est. Δ", bucket_size=_hm_sig_bucket_p),
                width="stretch", config={"displayModeBar": False}, key="p_est_delta_hm",
            )

            # ── zone charts ──────────────────────────────────────────────────────
            st.divider()
            @st.fragment
            def _zone_delta_section_p(df_p, _deltas_p, _obr_lo, _obr_hi, _swing_val):
                _perf_mark("Pitcher: Zone Distribution (All)")
                st.subheader("Zone Distribution (All)")
                _zone_counts_p = df_p["pitch_zone"].value_counts().to_dict()
                st.plotly_chart(utils.zone_polar(_zone_counts_p, title="Pitch Zone Frequency"),
                                width="stretch", key="p_zone_all")

                # ── OBR pitch frequency (speedometer) ──────────────────────────────────
                _perf_mark("Pitcher: OBR Pitch Frequency")
                st.subheader("OBR Pitch Frequency")
                if _obr_lo is not None and _obr_hi is not None:
                    _obrg_c1, _obrg_c2 = st.columns(2)
                    with _obrg_c1:
                        _obrg_bucket = st.select_slider(
                            "Pitch bucket size", options=[5, 10, 15, 20, 25, 50], value=10, key="obr_gauge_bucket_p",
                        )
                    with _obrg_c2:
                        _obrg_pad = st.number_input(
                            "Padding outside OBR", min_value=0, max_value=300, value=100, step=10,
                            key="obr_gauge_pad_p",
                        )
                    _obrg_vals_p = df_p[df_p["pitch"].notna()]["pitch"].astype(int).tolist()
                    st.plotly_chart(
                        utils.obr_gauge_donut(
                            _obrg_vals_p, _obr_lo, _obr_hi, _swing_val,
                            padding=int(_obrg_pad), bucket_width=int(_obrg_bucket),
                        ),
                        width="stretch", key="p_obr_gauge",
                    )
                else:
                    st.caption("Set a Proposed Swing above (with result ranges loaded) to see this pitcher's "
                               "pitch frequency across the active OBR.")

                # ── first pitch tendencies ────────────────────────────────────────────
                _perf_mark("Pitcher: First Pitch Tendencies")
                st.subheader("First Pitch Tendencies")
                _fpa = df_p[df_p["is_fp_app"] == True]
                _fpi = df_p[df_p["is_fp_inn"] == True]
                col_a_p, col_b_p = st.columns(2)
                with col_a_p:
                    _fpa_counts = _fpa["pitch_zone"].value_counts().to_dict() if not _fpa.empty else {}
                    st.plotly_chart(utils.zone_polar(_fpa_counts, title="First Pitch of Appearance"),
                                    width="stretch", config={"displayModeBar": False}, key="p_fpa")
                with col_b_p:
                    _fpi_counts = _fpi["pitch_zone"].value_counts().to_dict() if not _fpi.empty else {}
                    st.plotly_chart(utils.zone_polar(_fpi_counts, title="First Pitch of Inning"),
                                    width="stretch", config={"displayModeBar": False}, key="p_fpi")

                # ── zone by out count ─────────────────────────────────────────────────
                _perf_mark("Pitcher: Zone by Out Count")
                st.subheader("Zone by Out Count")
                _cols_p = st.columns(3)
                for _i, _oc in enumerate([0, 1, 2]):
                    _dfo = df_p[df_p["outs"] == _oc]
                    _oc_counts = _dfo["pitch_zone"].value_counts().to_dict() if not _dfo.empty else {}
                    with _cols_p[_i]:
                        st.plotly_chart(utils.zone_polar(_oc_counts, title=f"{_oc} Outs", compact=True),
                                        width="stretch", key=f"p_oc_{_oc}")

                # ── zone by base state ────────────────────────────────────────────────
                _perf_mark("Pitcher: Zone by Base State")
                st.subheader("Zone by Base State")
                _col_e_p, _col_r_p = st.columns(2)
                for _col, (_lbl, _obc_vals) in zip([_col_e_p, _col_r_p], [
                    ("Empty", ["000"]),
                    ("Runner(s) On", ["001","010","100","011","101","110","111"]),
                ]):
                    _df_obc = df_p[df_p["obc"].isin(_obc_vals)]
                    _obc_counts = _df_obc["pitch_zone"].value_counts().to_dict() if not _df_obc.empty else {}
                    with _col:
                        st.plotly_chart(utils.zone_polar(_obc_counts, title=_lbl),
                                        width="stretch", key=f"p_obc_{_lbl}")

                # ── pitch delta distributions ─────────────────────────────────────────
                _perf_mark("Pitcher: Pitch Delta Distributions")
                st.subheader("Pitch Delta Distributions")
                _inn_deltas_p  = utils.between_inning_deltas(df_p, value_col="pitch")
                _game_deltas_p = utils.between_game_deltas(df_p, value_col="pitch")
                _p_delta_signed = st.toggle("Signed", value=True, key="p_delta_signed",
                                            help="Signed shows +/- direction with green/red. Unsigned shows magnitude only.")
                _bd_c1_p, _bd_c2_p = st.columns(2)
                with _bd_c1_p:
                    if not _inn_deltas_p.empty:
                        st.plotly_chart(
                            utils.delta_histogram(_inn_deltas_p, title="Between-Inning", signed=_p_delta_signed),
                            width="stretch", config={"displayModeBar": False}, key="p_inn_delta",
                        )
                    else:
                        st.caption("Not enough between-inning data.")
                with _bd_c2_p:
                    if not _game_deltas_p.empty:
                        st.plotly_chart(
                            utils.delta_histogram(_game_deltas_p, title="Between-Game", signed=_p_delta_signed),
                            width="stretch", config={"displayModeBar": False}, key="p_game_delta",
                        )
                    else:
                        st.caption("Not enough between-game data.")
                if not _deltas_p.empty:
                    st.plotly_chart(
                        utils.delta_histogram(_deltas_p, title="Previous AB", signed=_p_delta_signed),
                        width="stretch", config={"displayModeBar": False}, key="p_delta",
                    )
                else:
                    st.caption("Need at least 2 at-bats from the same pitcher.")
                _shadow_deltas_p = df_p["pitch_shadow_delta_signed"].dropna()
                if not _shadow_deltas_p.empty:
                    st.plotly_chart(
                        utils.delta_histogram(_shadow_deltas_p, title="Shadow Δ (Prior Swing)", signed=_p_delta_signed),
                        width="stretch", config={"displayModeBar": False}, key="p_shadow_delta_dist",
                    )
                else:
                    st.caption("Need at least 2 at-bats from the same pitcher.")

            _zone_delta_section_p(df_p, _deltas_p, _obr_lo_p, _obr_hi_p, _pred_swing_val_p)

        # ── percentile card ───────────────────────────────────────────────────────
        if tab_p_pitcher != "All" and not df_p.empty:
            _pitcher_stats_df = _load_pitcher_stats()
            _ma_percentiles   = _load_ma_percentiles()
            _recent_df    = _df_p_full_p.sort_values("id").tail(n_pitches)
            _recent_stats = utils.compute_recent_pitcher_stats(_recent_df)
            _recent_n     = int(_recent_df["swing"].notna().sum())
            _pct_fig = utils.pitcher_percentile_card(
                tab_p_pitcher, _pitcher_stats_df,
                recent_vals=_recent_stats if _recent_stats else None,
                recent_n=_recent_n if _recent_stats else None,
                player_id=_name_to_pid.get(tab_p_pitcher),
                ma_percentiles=_ma_percentiles if _ma_percentiles else None,
            )
            with st.expander("Behavioral Tendencies", expanded=not _simple_mode):
                if _pct_fig is not None:
                    st.plotly_chart(_pct_fig, width="stretch",
                                    config={"displayModeBar": False}, key="p_pct_card")
                else:
                    st.caption("No career stats on file - run Refresh Pitcher Stats on the Games page.")

            with st.expander("Tendencies Over Time", expanded=False):
                @st.fragment
                def _ma_section_p(df):
                    _metric = st.radio(
                        "Metric",
                        options=list(utils._MA_METRICS.keys()),
                        format_func=lambda m: utils._MA_METRICS[m]["label"],
                        horizontal=True,
                        label_visibility="collapsed",
                        key="ma_metric_p",
                    )
                    _fig = utils.pitcher_ma_figure(df, _metric)
                    if _fig is not None:
                        st.plotly_chart(_fig, use_container_width=True,
                                        config={"displayModeBar": False}, key="ma_chart_p")
                    else:
                        st.caption("Not enough data.")
                _ma_section_p(_df_p_full_p)

        # ── tendencies ────────────────────────────────────────────────────────
        st.divider()
        st.plotly_chart(
            utils.last2_digit_radial_chart(df_p, value_col="pitch", last2_col="pitch_last2",
                                           title="Last 2 Digits", count_label="Pitches",
                                           baseline_probs=scouting_data.load_last2_digit_baseline()["pitch"],
                                           reference=scouting_data.load_last2_digit_reference()["pitch"],
                                           dark_mode=_dark_mode),
            width="stretch", config={"displayModeBar": False}, key="p_last2_radial",
        )
        with st.expander("Tendencies", expanded=not _simple_mode):
            _tm_p, _tl_p = st.columns(2)
            with _tm_p:
                st.markdown("**Meme Pitches (1, 67, 69, 420, 666, 1000)**")
                _mc = {str(n): int((df_p["pitch"] == n).sum()) for n in utils.MEME_NUMBERS}
                _mt = sum(_mc.values())
                st.metric("Meme Pitches", _mt, help=f"{_mt / _p_total * 100:.1f}% of all pitches" if _p_total else "")
                for _num, _cnt in _mc.items():
                    st.write(f"  **{_num}**: {_cnt} ({_cnt / _p_total * 100:.1f}%)" if _p_total else f"  **{_num}**: {_cnt}")
            with _tl_p:
                st.markdown("**Most Common Last 2 Digits**")
                _last2_p = df_p["pitch_last2"].value_counts().head(5)
                for _dig, _cnt in _last2_p.items():
                    _dig = int(_dig)
                    st.write(f"  **{_dig:02d}**: {_cnt} ({_cnt / _p_total * 100:.1f}%)" if _p_total else f"  **{_dig:02d}**: {_cnt}")


        # ── raw data ──────────────────────────────────────────────────────────
        with st.expander("Raw Plate Appearance Data"):
            _disp_p = df_p[["season","game_id","inning","outs","obc","pitcher_name","batter_name",
                             "pitch","swing","diff","result","res_category",
                             "pitch_circ_delta","pitch_circ_delta2_signed","pitch_circ_delta2"]].copy()
            _disp_p["obc"] = _disp_p["obc"].map(utils.obc_display)
            _disp_p["_delta_abs"] = _disp_p["pitch_circ_delta"].abs()
            _disp_p = _disp_p[["season","game_id","inning","outs","obc","pitcher_name","batter_name",
                                "pitch","swing","diff","result","res_category",
                                "pitch_circ_delta","_delta_abs","pitch_circ_delta2_signed","pitch_circ_delta2"]]
            _disp_p.columns = ["Season","Game","Inn","Outs","Runners","Pitcher","Batter",
                                "Pitch","Swing","Diff","Result","Category",
                                "Δ","|Δ|","Δ²","|Δ²|"]
            _disp_p = _disp_p.iloc[::-1].reset_index(drop=True)
            st.dataframe(_disp_p, use_container_width=True, hide_index=True)

# ══════════════════════════════════════════════════════════════════════════════
# BATTER TAB
# ══════════════════════════════════════════════════════════════════════════════

_perf_mark("Tab: Batter")
with tab_b:
    # ── per-tab data filters ──────────────────────────────────────────────────
    with st.expander("Data Filters", expanded=False):
        _bf1, _bf2 = st.columns(2)
        with _bf1:
            tab_b_seasons = st.multiselect("Season", _meta_seasons, default=_meta_seasons, key="tab_b_seasons")
        _bf3, _bf4, _bf5 = st.columns(3)
        with _bf3:
            if st.session_state.get("tab_b_team", "All") not in (["All"] + _all_teams):
                st.session_state["tab_b_team"] = "All"
            tab_b_team = st.selectbox("Batter Team", ["All"] + _all_teams,
                                      key="tab_b_team", on_change=_on_tab_b_team)
        with _bf4:
            _tab_b_batters = _players_for_team(tab_b_team)
            if st.session_state.get("tab_b_batter", "All") not in (["All"] + _tab_b_batters):
                st.session_state["tab_b_batter"] = "All"
            tab_b_batter = st.selectbox("Batter", ["All"] + _tab_b_batters,
                                        key="tab_b_batter")
        with _bf5:
            if tab_b_batter != "All":
                tab_b_scope = st.radio("Scope", ["Solo", "Full Team"], horizontal=True, key="tab_b_scope",
                                       help="Solo: only this batter. Full Team: all ABs from their team.")
            else:
                tab_b_scope = "Solo"

    # Build batter tab df on demand
    if tab_b_batter != "All" and tab_b_scope == "Full Team" and tab_b_team != "All":
        _b_dfs = []
        if _source_key in ("real", "all") and _leagues_tuple:
            _b_dfs.append(_load_team_offense_plays(tab_b_team, _leagues_tuple, st.session_state.get("_data_v", 0)))
        if _source_key in ("scrimmage", "all") and not _scrimmage_df.empty:
            _b_scrim = _scrimmage_df[_scrimmage_df["off_team"] == tab_b_team] \
                if "off_team" in _scrimmage_df.columns else pd.DataFrame()
            if not _b_scrim.empty:
                _b_dfs.append(_b_scrim)
        df_b = pd.concat(_b_dfs, ignore_index=True) if _b_dfs else pd.DataFrame()
    elif tab_b_batter != "All":
        _b_dfs = []
        if _source_key in ("real", "all") and _leagues_tuple:
            _b_dfs.append(_load_batter_plays(tab_b_batter, _leagues_tuple, st.session_state.get("_data_v", 0)))
        if _source_key in ("scrimmage", "all") and not _scrimmage_df.empty:
            _b_scrim = _scrimmage_df[_scrimmage_df["batter_name"] == tab_b_batter] \
                if "batter_name" in _scrimmage_df.columns else pd.DataFrame()
            if not _b_scrim.empty:
                _b_dfs.append(_b_scrim)
        df_b = pd.concat(_b_dfs, ignore_index=True) if _b_dfs else pd.DataFrame()
    else:
        df_b = pd.DataFrame()

    if not df_b.empty and tab_b_seasons:
        _is_scrim_b = (df_b.get("game_type") == "scrimmage") if "game_type" in df_b.columns else pd.Series(False, index=df_b.index)
        df_b = df_b[df_b["season"].isin(tab_b_seasons) | _is_scrim_b]
    if not df_b.empty and tab_b_team != "All":
        df_b = df_b[df_b["off_team"] == tab_b_team]

    df_b_pred = df_b[df_b["id"] < hist_id] if (hist_id and "id" in df_b.columns) else df_b

    # ── recent PA window - shared by predictor and Last N chart ───────────────
    if tab_b_batter != "All":
        n_swings = st.slider("Recent PA Window", 5, 100, 50, step=5, key="last_n_swing")
    else:
        n_swings = st.session_state.get("last_n_swing", 50)

    if df_b.empty:
        if tab_b_batter == "All":
            st.info("Select a batter in the filters above to load data.")
        else:
            st.warning("No at-bats found for this batter with the current filters.")
    else:
        # ── pitch suggestions panel ───────────────────────────────────────────
        with st.expander("Pitch Suggestions", expanded=False):
            _hb_outs   = int(st.session_state.get("mgr_sheet_outs") or 0)
            _hb_obc    = st.session_state.get("mgr_sheet_obc") or "000"
            _hb_dd_bkt = st.session_state.get("dd_bucket_b", 100)
            _hb_hz_bkt = st.session_state.get("hz_init_bucket_b", 200)

            _hb_recent = (
                df_b_pred[df_b_pred["swing"].notna()].sort_values("id").tail(n_swings)["swing"]
                .astype(int).tolist()
            ) if not df_b_pred.empty else []
            _hb_delta_hist = (
                df_b[df_b["swing_circ_delta"].notna()].sort_values("id")["swing_circ_delta"]
                .abs().astype(int).tolist()
            ) if "swing_circ_delta" in df_b.columns else []
            _hb_diff_hist = (
                df_b[df_b["diff"].notna()].sort_values("id")["diff"].abs().astype(int).tolist()
            ) if "diff" in df_b.columns else []

            _hb_prior_swing  = _hb_recent[-1]      if len(_hb_recent) >= 1 else None
            _hb_prior_swing2 = _hb_recent[-2]      if len(_hb_recent) >= 2 else None
            _hb_prior_delta  = _hb_delta_hist[-1]  if len(_hb_delta_hist) >= 1 else None
            _hb_prior_delta2 = _hb_delta_hist[-2]  if len(_hb_delta_hist) >= 2 else None
            _hb_prior_diff   = _hb_diff_hist[-1]   if len(_hb_diff_hist)  >= 1 else None

            def _hbstr(prob, n, n_bkts):
                pct = prob * 100
                exp = 100.0 / n_bkts
                return f"{pct:.0f}% ({pct-exp:+.0f}%) n={n}"

            _hint_rows_b = []
            _hint_centered_b = st.session_state.get("hint_centered_b", True)

            if result_ranges and _hb_recent:
                _hb_pa_df = (
                    df_b_pred[df_b_pred["swing"].notna()].sort_values("id").tail(n_swings)
                    if not df_b_pred.empty else pd.DataFrame()
                )
                _hb_rel_kw = dict(
                    recency_slider=st.session_state.get("b_rel_recency", 50),
                    result_slider=st.session_state.get("b_rel_result", 50),
                    state_slider=st.session_state.get("b_rel_state", 0),
                    g1=st.session_state.get("b_rel_g1", 20),
                    g2=st.session_state.get("b_rel_g2", 40),
                    g3=st.session_state.get("b_rel_g3", 40),
                    result_offset=bool(st.session_state.get("b_rel_result_offset", True)),
                )
                _hb_wts   = utils.compute_pa_weights(_hb_pa_df, _hb_obc, _hb_outs, **_hb_rel_kw) if not _hb_pa_df.empty else []
                _hb_dwts  = _hb_wts[1:] if len(_hb_wts) > 1 else None
                _hb_d2wts = [w for w in _hb_wts[2:] for _ in range(2)] if len(_hb_wts) > 2 else None
                _hb_dvals  = utils.project_from_deltas(_hb_recent)
                _hb_d2vals = utils.project_from_delta2s(_hb_recent)
                _hb_obp_p  = utils.obp_zone_signal(_hb_recent,  result_ranges, _hb_wts or None, False)
                _hb_obp_d  = utils.obp_zone_signal(_hb_dvals,   result_ranges, _hb_dwts,        False)
                _hb_obp_d2 = utils.obp_zone_signal(_hb_d2vals,  result_ranges, _hb_d2wts,       False, paired=True)
                _hint_rows_b.append({"Signal": "OBP recent swing",
                                     "lo": _hb_obp_p["lo"] if _hb_obp_p else None,
                                     "hi": _hb_obp_p["hi"] if _hb_obp_p else None,
                                     "Strength": _hbstr(_hb_obp_p["prob"], _hb_obp_p["n"], _hb_obp_p["n_bkts"]) if _hb_obp_p else "",
                                     "_zscore": _hb_obp_p["z"] if _hb_obp_p else None,
                                     "_best_zone_only": True})
                _hint_rows_b.append({"Signal": "OBP recent Δ",
                                     "lo": _hb_obp_d["lo"] if _hb_obp_d else None,
                                     "hi": _hb_obp_d["hi"] if _hb_obp_d else None,
                                     "Strength": _hbstr(_hb_obp_d["prob"], _hb_obp_d["n"], _hb_obp_d["n_bkts"]) if _hb_obp_d else "",
                                     "_zscore": _hb_obp_d["z"] if _hb_obp_d else None,
                                     "_best_zone_only": True})
                _hint_rows_b.append({"Signal": "OBP recent Δ²",
                                     "lo": _hb_obp_d2["lo"] if _hb_obp_d2 else None,
                                     "hi": _hb_obp_d2["hi"] if _hb_obp_d2 else None,
                                     "Strength": _hbstr(_hb_obp_d2["prob"], _hb_obp_d2["n"], _hb_obp_d2["n_bkts"]) if _hb_obp_d2 else "",
                                     "_zscore": _hb_obp_d2["z"] if _hb_obp_d2 else None,
                                     "_best_zone_only": True})

            _hb_dd_n = 500 // _hb_dd_bkt
            _hb_hz_n = 1000 // _hb_hz_bkt

            def _delta_row_b(signal, h_dict, n_bkts):
                _zs = utils.hint_zscore(h_dict["prob"], h_dict["n"], n_bkts)
                _dc = h_dict.get("all_counts")
                _dd_bkt_z = h_dict.get("delta_bucket_size", _hb_dd_bkt)
                extra = []
                if _hb_prior_swing is not None:
                    _all_bkts = [(h_dict["delta_lo"], h_dict["delta_hi"])] + h_dict.get("tied_buckets", [])
                    _merged = utils.merge_delta_ranges(_all_bkts)
                    _arms = []
                    for _mlo, _mhi in _merged:
                        _arms.extend(utils.delta_to_pitch_ranges(_hb_prior_swing, _mlo, _mhi))
                    r1 = _arms[0] if len(_arms) > 0 else (None, None)
                    r2 = _arms[1] if len(_arms) > 1 else (None, None)
                    extra = [a for a in _arms[2:] if a[0] is not None]
                    return {"Signal": signal,
                            "lo": r1[0], "hi": r1[1],
                            "lo2": r2[0], "hi2": r2[1],
                            "extra_ranges": extra,
                            "Strength": _hbstr(h_dict["prob"], h_dict["n"], n_bkts),
                            "_zscore": _zs,
                            "_delta_counts": _dc,
                            "_prior_pitch_for_zone": _hb_prior_swing,
                            "_dd_bkt_for_zone": _dd_bkt_z}
                return {"Signal": signal, "lo": None, "hi": None,
                        "extra_ranges": extra,
                        "Strength": _hbstr(h_dict["prob"], h_dict["n"], n_bkts),
                        "_zscore": _zs,
                        "_delta_counts": _dc,
                        "_prior_pitch_for_zone": _hb_prior_swing,
                        "_dd_bkt_for_zone": _dd_bkt_z}

            if _hb_prior_delta is not None:
                _h = utils.seq2_delta_hint(df_b, "swing", _hb_dd_bkt, _hb_prior_delta, centered=_hint_centered_b)
                if _h:
                    _hint_rows_b.append(_delta_row_b("2-Δ seq", _h, _hb_dd_n))

            if _hb_prior_delta is not None and _hb_prior_delta2 is not None:
                _h = utils.seq3_delta_hint(df_b, "swing", _hb_dd_bkt, _hb_prior_delta2, _hb_prior_delta, centered=_hint_centered_b)
                if _h:
                    _hint_rows_b.append(_delta_row_b("3-Δ seq", _h, _hb_dd_n))

            if _hb_prior_diff is not None:
                _h = utils.diff_to_delta_hint(df_b, "swing", _hb_prior_diff, centered=_hint_centered_b)
                if _h:
                    _hint_rows_b.append(_delta_row_b("Prior diff → Δ", _h, 5))

            if _hb_prior_swing is not None:
                _h = utils.seq2_hint(df_b, "swing", _hb_hz_bkt, _hb_prior_swing, centered=_hint_centered_b)
                if _h:
                    _hint_rows_b.append({"Signal": "2-pitch seq",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "Strength": _hbstr(_h["prob"], _h["n"], _hb_hz_n),
                                         "_zone_dist": utils.seq2_zone_dist(df_b, "swing", _hb_hz_bkt, _hb_prior_swing, centered=_hint_centered_b),
                                         "_zone_bucket_size": _hb_hz_bkt,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], _hb_hz_n)})

            if _hb_prior_swing is not None and _hb_prior_swing2 is not None:
                _h = utils.seq3_hint(df_b, "swing", _hb_hz_bkt, _hb_prior_swing2, _hb_prior_swing, centered=_hint_centered_b)
                if _h:
                    _hint_rows_b.append({"Signal": "3-pitch seq",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "Strength": _hbstr(_h["prob"], _h["n"], _hb_hz_n),
                                         "_zone_dist": utils.seq3_zone_dist(df_b, "swing", _hb_hz_bkt, _hb_prior_swing2, _hb_prior_swing, centered=_hint_centered_b),
                                         "_zone_bucket_size": _hb_hz_bkt,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], _hb_hz_n)})

            if "outs" in df_b.columns:
                _h = utils.best_zone_hint(df_b[df_b["outs"] == _hb_outs], "swing")
                if _h:
                    _hint_rows_b.append({"Signal": f"Outs({_hb_outs})",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hbstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            if "obc" in df_b.columns:
                _obc_is_zero_b = (_hb_obc == "000")
                _obc_mask_b    = df_b["obc"] == "000" if _obc_is_zero_b else df_b["obc"] != "000"
                _obc_lbl_b     = "Empty" if _obc_is_zero_b else "Runner(s) on"
                _h = utils.best_zone_hint(df_b[_obc_mask_b], "swing")
                if _h:
                    _hint_rows_b.append({"Signal": f"Base state ({_obc_lbl_b})",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hbstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            _cur_game_id_b = st.session_state.get("game_tab_sel")
            _cur_inn_b     = int(st.session_state.get("mgr_inning", 1))
            _b_last_sw     = df_b[df_b["swing"].notna()].sort_values("id")
            _b_last_row    = _b_last_sw.iloc[-1] if not _b_last_sw.empty else None
            _b_last_game   = (int(_b_last_row["game_id"]) if _b_last_row is not None
                              and pd.notna(_b_last_row.get("game_id")) else None)
            _b_last_inn    = (int(_b_last_row["inning"]) if _b_last_row is not None
                              and pd.notna(_b_last_row.get("inning")) else None)
            _show_fp_app_b = (_cur_game_id_b is not None
                              and (_b_last_game is None or _b_last_game != _cur_game_id_b))
            _show_fp_inn_b = (_cur_game_id_b is not None
                              and (_b_last_game is None or _b_last_game != _cur_game_id_b
                                   or _b_last_inn != _cur_inn_b))

            if "is_fp_inn" in df_b.columns and _show_fp_inn_b:
                _h = utils.best_zone_hint(df_b[df_b["is_fp_inn"] == True], "swing")
                if _h:
                    _hint_rows_b.append({"Signal": "1st pitch inning",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hbstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            if "is_fp_app" in df_b.columns and _show_fp_app_b:
                _h = utils.best_zone_hint(df_b[df_b["is_fp_app"] == True], "swing")
                if _h:
                    _hint_rows_b.append({"Signal": "1st pitch appearance",
                                         "lo": _h["lo"], "hi": _h["hi"],
                                         "lo2": _h.get("lo2"), "hi2": _h.get("hi2"),
                                         "Strength": _hbstr(_h["prob"], _h["n"], len(utils.ZONES)),
                                         "_zone_dist": _h.get("_zone_dist"),
                                         "_zone_bucket_size": 100,
                                         "_zscore": utils.hint_zscore(_h["prob"], _h["n"], len(utils.ZONES))})

            # Sort ALL rows by z-score descending - OBP rows are no longer pinned
            # at top; their z-scores are now on the same statistical footing as
            # every other indication, so they compete in the same ranking.
            _hint_rows_b.sort(key=lambda r: r.get("_zscore", 0.0), reverse=True)

            if _hint_rows_b:
                _tb1, _tb2 = st.columns(2)
                with _tb1:
                    _hint_all_b = st.toggle("All zones", value=False, key="hint_all_b")
                with _tb2:
                    _hint_centered_b = st.toggle("Centered", value=True, key="hint_centered_b")
                _hb_swing_val = int(st.session_state["pred_pitch"]) if "pred_pitch" in st.session_state and result_ranges else None
                _hb_obr_lo = _hb_obr_hi = None
                if _hb_swing_val is not None:
                    _hb_obr_max = max((hi for _, _lo, hi in result_ranges if _ in utils._OBR), default=0)
                    if _hb_obr_max:
                        _hb_obr_lo = ((_hb_swing_val - _hb_obr_max - 1) % 1000) + 1
                        _hb_obr_hi = ((_hb_swing_val + _hb_obr_max - 1) % 1000) + 1
                st.plotly_chart(
                    utils.hint_bars_figure(
                        _hint_rows_b,
                        mode="all" if _hint_all_b else "best",
                        mobile=_is_mobile,
                        prior_val=_hb_prior_swing,
                        prior_val2=_hb_prior_swing2,
                        swing_val=_hb_swing_val,
                        obr_lo=_hb_obr_lo,
                        obr_hi=_hb_obr_hi,
                    ),
                    use_container_width=True,
                    config={"displayModeBar": False},
                )
            elif not result_ranges or not _hb_recent:
                st.caption("Fetch a matchup and select a batter to see suggestions.")
            else:
                st.caption("Not enough history to generate sequence suggestions.")

        # ── pitch predictor ───────────────────────────────────────────────────
        _perf_mark("Batter: Pitch Analyzer")
        st.subheader("Pitch Analyzer")
        st.caption("Enter a proposed pitch to see what each of this batter's recent swings would give.")
        _lnc_weights_b: list[float] = []

        if result_ranges:
            if "_pend_pitch" in st.session_state:
                st.session_state["pred_pitch"] = st.session_state.pop("_pend_pitch")
            for _pk in st.session_state.pop("_pills_rst_b", []):
                st.session_state[_pk] = None

            with st.expander("Relevance Weighting", expanded=not _simple_mode):
                st.caption("Weight how recent swings influence the Optimal Pitch. At 50 on all behavior sliders, weighting is uniform.")
                _brw1, _brw2, _brw3 = st.columns(3)
                with _brw1:
                    st.markdown("**1 - Recency**")
                    st.slider("Older vs Newer", 0, 100, value=50, key="b_rel_recency",
                              help="50=equal. 0=weight older swings more. 100=weight recent swings more.")
                    st.number_input("Weight", 0, 100, value=20, step=1, key="b_rel_g1")
                with _brw2:
                    st.markdown("**2 - Result**")
                    st.slider("Pitcher vs Batter", 0, 100, value=50, key="b_rel_result",
                              help="50=equal. 0=upweight good pitching results (K, DP). 100=upweight good batting results (HR, XBH).")
                    st.number_input("Weight ", 0, 100, value=40, step=1, key="b_rel_g2")
                    st.toggle("Previous result", key="b_rel_result_offset", value=True,
                              help="Weight each swing by the result of the previous swing instead of its own result.")
                with _brw3:
                    st.markdown("**3 - State**")
                    st.slider("Any vs Similar", 0, 100, value=50, key="b_rel_state",
                              help="50=equal. 100=upweight swings from similar OBC + outs situations.")
                    st.number_input("Weight  ", 0, 100, value=40, step=1, key="b_rel_g3")
                _brg1 = st.session_state.get("b_rel_g1", 20)
                _brg2 = st.session_state.get("b_rel_g2", 40)
                _brg3 = st.session_state.get("b_rel_g3", 40)
                _brg_tot = max(_brg1 + _brg2 + _brg3, 1)
                st.caption(
                    f"Normalized: Recency {_brg1/_brg_tot*100:.0f}% | "
                    f"Result {_brg2/_brg_tot*100:.0f}% | "
                    f"State {_brg3/_brg_tot*100:.0f}%"
                )

            if "pred_pitch" not in st.session_state:
                st.session_state["pred_pitch"] = 500
            proposed_pitch = st.number_input("Proposed Pitch", min_value=1, max_value=1000,
                                             step=1, key="pred_pitch")

            # PA weights for relevance-weighted optimal pitch and swing predictor coloring
            _pa_df_b = (df_b_pred[df_b_pred["swing"].notna()].sort_values("id").tail(n_swings)
                        if not df_b_pred.empty else pd.DataFrame())
            _b_cur_obc  = (st.session_state.get("mgr_sheet_obc") or "000")
            _b_cur_outs = int(st.session_state.get("mgr_sheet_outs") or 0)
            _b_rel_kwargs = dict(
                recency_slider=st.session_state.get("b_rel_recency", 50),
                result_slider=st.session_state.get("b_rel_result",  50),
                state_slider=st.session_state.get("b_rel_state",   50),
                g1=st.session_state.get("b_rel_g1", 20),
                g2=st.session_state.get("b_rel_g2", 40),
                g3=st.session_state.get("b_rel_g3", 40),
                result_offset=bool(st.session_state.get("b_rel_result_offset", True)),
            )
            _pa_weights_b = utils.compute_pa_weights(
                _pa_df_b, _b_cur_obc, _b_cur_outs, **_b_rel_kwargs,
            ) if not _pa_df_b.empty else []
            _lnc_df_b = (df_b_pred[df_b_pred["pitch"].notna() & df_b_pred["swing"].notna()]
                         .sort_values("id").tail(n_swings)
                         if not df_b_pred.empty else pd.DataFrame())
            _lnc_weights_b = utils.compute_pa_weights(
                _lnc_df_b, _b_cur_obc, _b_cur_outs, **_b_rel_kwargs,
            ) if not _lnc_df_b.empty else []

            _df_tick_b = _pa_df_b if not _pa_df_b.empty else pd.DataFrame(columns=["id","pitch","swing"])
            _tick_lbl_b = f"Last {n_swings} swings (pre-AB)" if hist_id and not df_b_pred.empty \
                          else f"Last {n_swings} swings"
            st.plotly_chart(
                utils.swing_predictor_chart(_df_tick_b, swing=int(proposed_pitch), n=n_swings,
                                            result_ranges=result_ranges, tick_label=_tick_lbl_b,
                                            value_col="swing", x_label="Swing Values", ref_label="Pitch",
                                            tick_weights=_pa_weights_b),
                width="stretch", key="b_swing_pred",
            )

            st.markdown("**Optimal Pitch**")
            _recent_b = _pa_df_b["swing"].astype(int).tolist() if not _pa_df_b.empty else []
            _delta_b  = utils.project_from_deltas(_recent_b)
            _delta2_b = utils.project_from_delta2s(_recent_b)
            _delta_weights_b  = (_pa_weights_b[1:] if len(_pa_weights_b) > 1 else None)
            _delta2_weights_b = (
                [w for w in _pa_weights_b[2:] for _ in range(2)]
                if len(_pa_weights_b) > 2 else None
            )
            _opt_rows_b = [
                ("Based on Recent Swing Values", _recent_b,  _pa_weights_b or None),
                ("Based on Recent Swing Δ",      _delta_b,   _delta_weights_b),
                ("Based on Recent Swing Δ²",     _delta2_b,  _delta2_weights_b),
            ]
            st.markdown("""<style>
button[data-testid="stBaseButton-pills"] {
    border: 1.5px solid #2ca02c !important;
}
button[data-testid="stBaseButton-pills"] + button[data-testid="stBaseButton-pills"] {
    border: 1.5px solid #d62728 !important;
}
</style>""", unsafe_allow_html=True)
            if _simple_mode:
                col_obp_b = st.columns(1)[0]
            else:
                col_obp_b, col_slg_b = st.columns(2)
            with col_obp_b:
                st.markdown("**OBP Optimal Pitch**" if _simple_mode else "**OBP**")
                for _i, (_lbl, _vals, _wts) in enumerate(_opt_rows_b):
                    st.markdown(f"<div style='font-size:0.8rem;opacity:0.6;margin-bottom:-1.3rem'>{_lbl}</div>",
                                unsafe_allow_html=True)
                    if _vals:
                        _bv, _bs, _cv, _cs = utils.suggest_swing(_vals, result_ranges, "obp", False, weights=_wts)
                        _sig_b_obp_tgt = utils.swing_signal_strength(_vals, result_ranges, "obp", False, weights=_wts, zone="best")
                        _sig_b_obp_avd = utils.swing_signal_strength(_vals, result_ranges, "obp", False, weights=_wts, zone="worst")
                        _pk = f"pill_obp_{_i}_b"
                        _opts = {
                            f"↑ {_bv} ({_bs:.3f}) · {_sig_b_obp_tgt:.0f}%": _bv,
                            f"↓ {_cv} ({_cs:.3f}) · {_sig_b_obp_avd:.0f}%": _cv,
                        }
                        _sel = st.pills("", list(_opts.keys()), key=_pk)
                        if _sel:
                            st.session_state["_pend_pitch"] = _opts[_sel]
                            st.session_state.setdefault("_pills_rst_b", []).append(_pk)
                            st.rerun()
                        st.plotly_chart(
                            utils.optimal_swing_chart(_vals, result_ranges, "obp", False,
                                                      compact=True, weights=_wts),
                            use_container_width=True, key=f"b_opt_obp_{_i}")
            if not _simple_mode:
                with col_slg_b:
                    st.markdown("**SLG**")
                    for _i, (_lbl, _vals, _wts) in enumerate(_opt_rows_b):
                        st.markdown(f"<div style='font-size:0.8rem;opacity:0.6;margin-bottom:-1.3rem'>{_lbl}</div>",
                                    unsafe_allow_html=True)
                        if _vals:
                            _bv, _bs, _cv, _cs = utils.suggest_swing(_vals, result_ranges, "slg", False, weights=_wts)
                            _sig_b_slg_tgt = utils.swing_signal_strength(_vals, result_ranges, "slg", False, weights=_wts, zone="best")
                            _sig_b_slg_avd = utils.swing_signal_strength(_vals, result_ranges, "slg", False, weights=_wts, zone="worst")
                            _pk = f"pill_slg_{_i}_b"
                            _opts = {
                                f"↑ {_bv} ({_bs:.3f}) · {_sig_b_slg_tgt:.0f}%": _bv,
                                f"↓ {_cv} ({_cs:.3f}) · {_sig_b_slg_avd:.0f}%": _cv,
                            }
                            _sel = st.pills("", list(_opts.keys()), key=_pk)
                            if _sel:
                                st.session_state["_pend_pitch"] = _opts[_sel]
                                st.session_state.setdefault("_pills_rst_b", []).append(_pk)
                                st.rerun()
                            st.plotly_chart(
                                utils.optimal_swing_chart(_vals, result_ranges, "slg", False,
                                                          compact=True, weights=_wts),
                                use_container_width=True, key=f"b_opt_slg_{_i}")
        else:
            if pred_mode == "Fetch Live Matchup":
                st.info("Select a matchup above to enable the predictor.")

        # ── last N swings ─────────────────────────────────────────────────────
        st.divider()
        _actual_swings_b = len(df_b_pred.sort_values("id").tail(n_swings)) if not df_b_pred.empty else 0
        _perf_mark("Batter: Last N Swings")
        st.subheader(f"Last {_actual_swings_b} Swings")
        swing_off_b = st.radio("Swing offset", ["Off", "+1"], horizontal=True, key="swing_off_b",
                               help="+1: shifts swing markers right by one AB.")

        _hl_name = tab_b_batter if (tab_b_batter != "All" and tab_b_scope == "Full Team") else None
        st.plotly_chart(
            utils.last_n_combined_chart(df_b_pred, n=n_swings, delta_col="swing",
                                        title=f"Last {_actual_swings_b} Swings",
                                        swing_offset=(swing_off_b == "+1"),
                                        highlight_name=_hl_name,
                                        tick_weights=_lnc_weights_b or None,
                                        pannable=True),
            width="stretch", key="b_last_n",
        )

        # rebind so all sections below are ITD
        df_b = df_b_pred
        _b_total = len(df_b)

        # Calculate swing deltas for downstream sections (game-scoped)
        _deltas_b = df_b["swing_circ_delta"].dropna() if "swing_circ_delta" in df_b.columns else pd.Series(dtype=float)

        st.divider()
        with st.expander("Swing Analysis", expanded=not _simple_mode):
            _perf_mark("Batter: Next Swing Delta vs Prior Swing Delta")
            st.subheader("Next Swing Delta vs Prior Swing Delta")
            st.caption("How does a batter adjust their next swing based on their previous swing movement?")
            dd_bucket_b = st.select_slider("Bucket size", options=[25, 50, 100, 125, 250, 500], value=100, key="dd_bucket_b")
            st.plotly_chart(
                utils.next_delta_vs_prior_delta_heatmap(df_b, title="Next Swing Δ vs Prior Swing Δ", value_col="swing", bucket_size=dd_bucket_b),
                width="stretch", config={"displayModeBar": False}, key="b_delta_delta_hm",
            )

            _dd_b_abs_hist = (
                df_b[df_b["swing_circ_delta"].notna()]
                .sort_values("id")["swing_circ_delta"].abs().astype(int).tolist()
            ) if "swing_circ_delta" in df_b.columns else []
            _dd_b_def_init   = _dd_b_abs_hist[-2] if len(_dd_b_abs_hist) >= 2 else 250
            _dd_b_def_follow = _dd_b_abs_hist[-1] if _dd_b_abs_hist else 250
            _ddc1_b, _ddc2_b = st.columns(2)
            with _ddc1_b:
                _dd_b_init_val = st.number_input(
                    "Initial |Δ|", min_value=0, max_value=500,
                    value=_dd_b_def_init, step=1, key=f"dd_b_init_{tab_b_batter}",
                )
            with _ddc2_b:
                _dd_b_follow_val = st.number_input(
                    "Following |Δ|", min_value=0, max_value=500,
                    value=_dd_b_def_follow, step=1, key=f"dd_b_follow_{tab_b_batter}",
                )
            _n_bkts_b = 500 // dd_bucket_b
            _dd_b_ii = min(max(0, (_dd_b_init_val - 1) // dd_bucket_b if _dd_b_init_val > 0 else 0), _n_bkts_b - 1)
            _dd_b_fi = min(max(0, (_dd_b_follow_val - 1) // dd_bucket_b if _dd_b_follow_val > 0 else 0), _n_bkts_b - 1)
            _dd_b_init_lbl   = f"{_dd_b_ii * dd_bucket_b}-{(_dd_b_ii + 1) * dd_bucket_b}"
            _dd_b_follow_lbl = f"{_dd_b_fi * dd_bucket_b}-{(_dd_b_fi + 1) * dd_bucket_b}"
            _third_delta_fig_b = utils.delta_third_dist(
                df_b, value_col="swing", bucket_size=dd_bucket_b,
                init_label=_dd_b_init_lbl, follow_label=_dd_b_follow_lbl,
            )
            if _third_delta_fig_b:
                st.plotly_chart(_third_delta_fig_b, width="stretch",
                                config={"displayModeBar": False}, key="b_delta_third")
            else:
                st.caption("Not enough data for this delta sequence.")

            st.divider()
            _perf_mark("Batter: Next Swing Delta vs Prior Diff")
            st.subheader("Next Swing Delta vs Prior Diff")
            st.caption("How does a batter adjust their next swing based on how close the previous pitch was?")
            st.plotly_chart(
                utils.diff_vs_next_pitch_delta_heatmap(df_b, value_col="swing", title="Next Swing Δ vs Prior Diff"),
                width="stretch", config={"displayModeBar": False}, key="b_diff_delta_hm",
            )

            # ── hot zone ─────────────────────────────────────────────────────────
            st.divider()
            _perf_mark("Batter: Hot Zone Swing Matrix")
            st.subheader("Hot Zone Swing Matrix")
            st.caption("How often each swing range is followed by each other swing range. Click a cell to see the 3rd swing distribution.")
            _hzb_sl1, _hzb_sl2 = st.columns(2)
            with _hzb_sl1:
                init_bucket_b   = st.select_slider("Initial bucket size",   options=[50,100,125,200,250,500], value=200, key="hz_init_bucket_b")
            with _hzb_sl2:
                follow_bucket_b = st.select_slider("Following bucket size", options=[50,100,125,200,250,500], value=200, key="hz_follow_bucket_b")
            group_cols_b = ["game_id","batter_name"] if tab_b_batter != "All" else ["batter_name"]

            st.plotly_chart(
                utils.hot_zone_matrix(df_b, value_col="swing", group_cols=group_cols_b,
                                      init_bucket_size=init_bucket_b, follow_bucket_size=follow_bucket_b),
                width="stretch", key="b_hot_zone",
            )

            _hz_b_recent     = df_b[df_b["swing"].notna()].sort_values("id")["swing"].astype(int).tolist()
            _hz_b_def_init   = max(1, _hz_b_recent[-2]) if len(_hz_b_recent) >= 2 else (max(1, _hz_b_recent[-1]) if _hz_b_recent else None)
            _hz_b_def_follow = max(1, _hz_b_recent[-1]) if _hz_b_recent else None
            _hzb_c1, _hzb_c2 = st.columns(2)
            with _hzb_c1:
                _hz_b_init_val   = st.number_input("Initial swing",   min_value=1, max_value=1000, value=_hz_b_def_init,   step=1, key=f"hz_b_init_{tab_b_batter}",   placeholder="1-1000")
            with _hzb_c2:
                _hz_b_follow_val = st.number_input("Following swing", min_value=1, max_value=1000, value=_hz_b_def_follow, step=1, key=f"hz_b_follow_{tab_b_batter}", placeholder="1-1000")

            if _hz_b_init_val is not None and _hz_b_follow_val is not None:
                _b_ii = (int(_hz_b_init_val)   - 1) // init_bucket_b
                _b_fi = (int(_hz_b_follow_val) - 1) // follow_bucket_b
                _hz_b_init_label   = f"{_b_ii * init_bucket_b + 1}-{min((_b_ii + 1) * init_bucket_b, 1000)}"
                _hz_b_follow_label = f"{_b_fi * follow_bucket_b + 1}-{min((_b_fi + 1) * follow_bucket_b, 1000)}"
                _third_fig_b = utils.hot_zone_third_dist(
                    df_b, value_col="swing", group_cols=group_cols_b,
                    init_bucket_size=init_bucket_b, follow_bucket_size=follow_bucket_b,
                    init_label=_hz_b_init_label, follow_label=_hz_b_follow_label,
                )
                if _third_fig_b:
                    st.plotly_chart(_third_fig_b, width="stretch",
                                    config={"displayModeBar": False}, key="b_third_dist")
                else:
                    st.caption("Not enough data for this sequence.")

            # ── zone distribution ─────────────────────────────────────────────────
            st.divider()
            @st.fragment
            def _zone_delta_section_b(df_b, _deltas_b):
                _perf_mark("Batter: Swing Zone Distribution (All)")
                st.subheader("Swing Zone Distribution (All)")
                _zone_counts_b = df_b["swing_zone"].value_counts().to_dict()
                st.plotly_chart(utils.zone_polar(_zone_counts_b, title="Swing Zone Frequency"),
                                width="stretch", key="b_zone_all")

                # ── first pitch swing tendencies ──────────────────────────────────────
                _perf_mark("Batter: First Pitch Swing Tendencies")
                st.subheader("First Pitch Swing Tendencies")
                col_a_b, col_b_b = st.columns(2)
                with col_a_b:
                    _fpab = df_b[df_b["is_fp_app"] == True]
                    st.plotly_chart(utils.zone_polar(_fpab["swing_zone"].value_counts().to_dict() if not _fpab.empty else {},
                                                     title="First Pitch of Appearance"),
                                    width="stretch", config={"displayModeBar": False}, key="b_fpa")
                with col_b_b:
                    _fpib = df_b[df_b["is_fp_inn"] == True]
                    st.plotly_chart(utils.zone_polar(_fpib["swing_zone"].value_counts().to_dict() if not _fpib.empty else {},
                                                     title="First Pitch of Inning"),
                                    width="stretch", config={"displayModeBar": False}, key="b_fpi")

                # ── zone by out count ─────────────────────────────────────────────────
                _perf_mark("Batter: Swing Zone by Out Count")
                st.subheader("Swing Zone by Out Count")
                _cols_b = st.columns(3)
                for _i, _oc in enumerate([0, 1, 2]):
                    _dfo_b = df_b[df_b["outs"] == _oc]
                    with _cols_b[_i]:
                        st.plotly_chart(utils.zone_polar(_dfo_b["swing_zone"].value_counts().to_dict() if not _dfo_b.empty else {},
                                                         title=f"{_oc} Outs", compact=True), width="stretch", key=f"b_oc_{_oc}")

                # ── zone by base state ────────────────────────────────────────────────
                _perf_mark("Batter: Swing Zone by Base State")
                st.subheader("Swing Zone by Base State")
                _col_e_b, _col_r_b = st.columns(2)
                for _col, (_lbl, _obc_vals) in zip([_col_e_b, _col_r_b], [
                    ("Empty", ["000"]),
                    ("Runner(s) On", ["001","010","100","011","101","110","111"]),
                ]):
                    _df_obc_b = df_b[df_b["obc"].isin(_obc_vals)]
                    with _col:
                        st.plotly_chart(utils.zone_polar(_df_obc_b["swing_zone"].value_counts().to_dict() if not _df_obc_b.empty else {},
                                                         title=_lbl), width="stretch", key=f"b_obc_{_lbl}")

                # ── swing delta distributions ─────────────────────────────────────────
                _perf_mark("Batter: Swing Delta Distributions")
                st.subheader("Swing Delta Distributions")
                st.caption("Left: last swing of one inning → first of next. Middle: last swing of one game → first of next. Right: consecutive at-bats within the same game.")
                _inn_deltas_b  = utils.between_inning_deltas(df_b, value_col="swing")
                _game_deltas_b = utils.between_game_deltas(df_b, value_col="swing")
                _b_delta_signed = st.toggle("Signed", value=True, key="b_delta_signed",
                                            help="Signed shows +/- direction with green/red. Unsigned shows magnitude only.")
                _bd_c1_b, _bd_c2_b = st.columns(2)
                with _bd_c1_b:
                    if not _inn_deltas_b.empty:
                        st.plotly_chart(
                            utils.delta_histogram(_inn_deltas_b, title="Between-Inning", signed=_b_delta_signed),
                            width="stretch", config={"displayModeBar": False}, key="b_inn_delta",
                        )
                    else:
                        st.caption("Not enough between-inning data.")
                with _bd_c2_b:
                    if not _game_deltas_b.empty:
                        st.plotly_chart(
                            utils.delta_histogram(_game_deltas_b, title="Between-Game", signed=_b_delta_signed),
                            width="stretch", config={"displayModeBar": False}, key="b_game_delta",
                        )
                    else:
                        st.caption("Not enough between-game data.")
                if not _deltas_b.empty:
                    st.plotly_chart(
                        utils.delta_histogram(_deltas_b, title="Previous AB", signed=_b_delta_signed),
                        width="stretch", config={"displayModeBar": False}, key="b_delta",
                    )
                    _dc1b, _dc2b, _dc3b = st.columns(3)
                    _dc1b.metric("Avg Δ", f"{_deltas_b.mean():+.1f}")
                    _dc2b.metric("Avg |Δ|", f"{_deltas_b.abs().mean():.1f}")
                    _dc3b.metric("n", len(_deltas_b))
                else:
                    st.caption("Need at least 2 at-bats from the same batter.")
            _zone_delta_section_b(df_b, _deltas_b)

        # ── tendencies ────────────────────────────────────────────────────────
        st.divider()
        st.plotly_chart(
            utils.last2_digit_radial_chart(df_b, value_col="swing", last2_col=None, title="Last 2 Digits",
                                           count_label="Swings",
                                           baseline_probs=scouting_data.load_last2_digit_baseline()["swing"],
                                           reference=scouting_data.load_last2_digit_reference()["swing"],
                                           dark_mode=_dark_mode),
            width="stretch", config={"displayModeBar": False}, key="b_last2_radial",
        )
        with st.expander("Tendencies", expanded=not _simple_mode):
            _tm_b, _tl_b = st.columns(2)
            with _tm_b:
                st.markdown("**Meme Swings (1, 67, 69, 420, 666, 1000)**")
                _mc_b = {str(n): int((df_b["swing"] == n).sum()) for n in utils.MEME_NUMBERS}
                _mt_b = sum(_mc_b.values())
                st.metric("Meme Swings", _mt_b, help=f"{_mt_b / _b_total * 100:.1f}% of all swings" if _b_total else "")
                for _num, _cnt in _mc_b.items():
                    st.write(f"  **{_num}**: {_cnt} ({_cnt / _b_total * 100:.1f}%)" if _b_total else f"  **{_num}**: {_cnt}")
            with _tl_b:
                st.markdown("**Most Common Last 2 Digits**")
                _last2_b = df_b["swing"].dropna().apply(lambda s: int(str(int(s)).zfill(2)[-2:])).value_counts().head(5)
                for _dig, _cnt in _last2_b.items():
                    st.write(f"  **{int(_dig):02d}**: {_cnt} ({_cnt / _b_total * 100:.1f}%)" if _b_total else f"  **{int(_dig):02d}**: {_cnt}")


        # ── raw data ──────────────────────────────────────────────────────────
        with st.expander("Raw Plate Appearance Data"):
            _disp_b = df_b[["season","game_id","inning","outs","obc","pitcher_name","batter_name",
                             "pitch","swing","diff","result","res_category"]].copy()
            _disp_b["obc"] = _disp_b["obc"].map(utils.obc_display)
            _disp_b.columns = ["Season","Game","Inn","Outs","Runners","Pitcher","Batter",
                                "Pitch","Swing","Diff","Result","Category"]
            _disp_b = _disp_b.iloc[::-1].reset_index(drop=True)
            st.dataframe(_disp_b, use_container_width=True, hide_index=True)

# ══════════════════════════════════════════════════════════════════════════════
# CATCHER TAB
# ══════════════════════════════════════════════════════════════════════════════
#
# Scouts a catcher's throw numbers (throw_num) on steal attempts the same way
# the Pitcher tab scouts pitch numbers - throw_num is the catcher's roll,
# steal_num is the runner's roll (see utils.enrich_catcher_df). Unlike the
# Pitcher/Batter tabs, catcher-throw volume per player is low enough that
# deltas here span games rather than resetting at each game boundary -
# enrich_catcher_df already builds throw_num_circ_delta* that way, so every
# delta-based view below inherits it for free.

_perf_mark("Tab: Catcher")
with tab_c:
    # ── per-tab data filters ──────────────────────────────────────────────────
    with st.expander("Data Filters", expanded=False):
        _cf1, _cf2 = st.columns(2)
        with _cf1:
            tab_c_seasons = st.multiselect("Season", _meta_seasons, default=_meta_seasons, key="tab_c_seasons")
        _cf3, _cf4 = st.columns(2)
        with _cf3:
            if st.session_state.get("tab_c_team", "All") not in (["All"] + _all_teams):
                st.session_state["tab_c_team"] = "All"
            tab_c_team = st.selectbox("Catcher Team", ["All"] + _all_teams,
                                      key="tab_c_team", on_change=_on_tab_c_team)
        with _cf4:
            _tab_c_catchers = _players_for_team(tab_c_team)
            if st.session_state.get("tab_c_catcher", "All") not in (["All"] + _tab_c_catchers):
                st.session_state["tab_c_catcher"] = "All"
            tab_c_catcher = st.selectbox("Catcher", ["All"] + _tab_c_catchers,
                                         key="tab_c_catcher")

    # Build catcher tab df on demand
    if tab_c_catcher != "All":
        _c_dfs = []
        if _source_key in ("real", "all") and _leagues_tuple:
            _c_dfs.append(_load_catcher_plays(tab_c_catcher, _leagues_tuple, st.session_state.get("_data_v", 0)))
        if _source_key in ("scrimmage", "all"):
            _c_scrim_all = _load_scrimmage_catcher_plays()
            _c_scrim = _c_scrim_all[_c_scrim_all["catcher_name"] == tab_c_catcher] \
                if "catcher_name" in _c_scrim_all.columns else pd.DataFrame()
            if not _c_scrim.empty:
                _c_dfs.append(_c_scrim)
        df_c = pd.concat(_c_dfs, ignore_index=True) if _c_dfs else pd.DataFrame()
        if not df_c.empty and tab_c_seasons:
            _is_scrim_c = (df_c.get("game_type") == "scrimmage") if "game_type" in df_c.columns else pd.Series(False, index=df_c.index)
            df_c = df_c[df_c["season"].isin(tab_c_seasons) | _is_scrim_c]
        if not df_c.empty and tab_c_team != "All":
            df_c = df_c[df_c["def_team"] == tab_c_team]
    else:
        df_c = pd.DataFrame()

    df_c_pred = df_c[df_c["id"] < hist_id] if (hist_id and "id" in df_c.columns) else df_c

    # ── recent window - shared by Steal Analyzer weighting and Last N chart ────
    if tab_c_catcher != "All":
        n_throws = st.slider("Recent Throw Window", 5, 100, 50, step=5, key="last_n_throw")
    else:
        n_throws = st.session_state.get("last_n_throw", 50)

    if df_c.empty:
        if tab_c_catcher == "All":
            st.info("Select a catcher in the filters above to load data.")
        else:
            st.warning("No steal attempts found for this catcher with the current filters.")
    else:
        # A pending pill selection (Optimal Steal "use this steal" pills, set
        # further down and consumed here) must land in session_state BEFORE the
        # Proposed Steal widget below instantiates with key="pred_steal".
        if "_pend_steal" in st.session_state:
            st.session_state["pred_steal"] = st.session_state.pop("_pend_steal")
        for _pk in st.session_state.pop("_pills_rst_c", []):
            st.session_state[_pk] = None

        if "pred_steal" not in st.session_state:
            st.session_state["pred_steal"] = 500
        st.number_input("Proposed Steal", min_value=1, max_value=1000, step=1, key="pred_steal")

        # Safe range comes from the currently-loaded live matchup's runner tab
        # (utils.parse_gameplay_from_sheet -> steal_runners, cached in
        # session_state by the Range Calculator above the tabs - same source
        # the Manager tab's own steal EV panel reads).
        _c_steal_runners = st.session_state.get("steal_runner_data") or []
        if _c_steal_runners:
            _c_safe_opts = {
                f"{r['base']} (range: {r['safe_range']})": r["safe_range"]
                for r in _c_steal_runners
            }
            _c_safe_sel = st.selectbox("Stealing runner (safe range source)",
                                       list(_c_safe_opts.keys()), key="c_safe_runner_sel")
            _c_sheet_safe_range = _c_safe_opts[_c_safe_sel]
        else:
            st.caption("No live matchup runner loaded above (Fetch Live Matchup) - using a default safe range of 50.")
            _c_sheet_safe_range = 50

        _c_safe_range = st.number_input(
            "Safe Range (override)", min_value=1, max_value=500,
            value=int(_c_sheet_safe_range), step=1, key="c_safe_range_override",
        )

        _pred_steal_val_c = int(st.session_state.get("pred_steal", 500))
        _safe_lo_c = ((_pred_steal_val_c - _c_safe_range - 1) % 1000) + 1
        _safe_hi_c = ((_pred_steal_val_c + _c_safe_range - 1) % 1000) + 1

        with st.expander("Set Proposed Steal via Safe edge"):
            st.caption(f"Safe range is currently ±{_c_safe_range} around your steal "
                       f"({_safe_lo_c}-{_safe_hi_c}). Enter one edge to back-solve the steal.")
            _sedge_c1, _sedge_c2, _sedge_c3 = st.columns([1, 1, 1])
            with _sedge_c1:
                _safe_edge_side_c = st.radio("Edge", ["Low", "High"], key="c_safe_edge_side", horizontal=True)
            with _sedge_c2:
                _safe_edge_val_c = st.number_input("Safe edge value", min_value=1, max_value=1000,
                                                    step=1, key="c_safe_edge_val")
            with _sedge_c3:
                st.write("")
                st.write("")
                if st.button("Apply", key="c_safe_edge_apply"):
                    if _safe_edge_side_c == "Low":
                        _new_steal_c = ((int(_safe_edge_val_c) + _c_safe_range - 1) % 1000) + 1
                    else:
                        _new_steal_c = ((int(_safe_edge_val_c) - _c_safe_range - 1) % 1000) + 1
                    st.session_state["_pend_steal"] = _new_steal_c
                    st.rerun()

        _c_steal_ranges = utils.steal_result_ranges(_c_safe_range)

        # ── steal analyzer ──────────────────────────────────────────────────────
        _perf_mark("Catcher: Steal Analyzer")
        st.subheader("Steal Analyzer")
        st.caption("Enter a proposed steal to see what each of this catcher's recent throws would give.")
        _lnc_weights_c: list[float] = []

        with st.expander("Relevance Weighting", expanded=not _simple_mode):
            st.caption("Weight how recent throws influence the Optimal Steal. At 50 on Recency and Result and 0 on State, weighting is equal for each recent throw.")
            _crw1, _crw2, _crw3 = st.columns(3)
            with _crw1:
                st.markdown("**1 - Recency**")
                st.slider("Older vs Newer", 0, 100, value=50, key="c_rel_recency",
                          help="50=equal. 0=weight older throws more. 100=weight recent throws more.")
                st.number_input("Weight", 0, 100, value=20, step=1, key="c_rel_g1")
            with _crw2:
                st.markdown("**2 - Result**")
                st.slider("Catcher vs Runner", 0, 100, value=50, key="c_rel_result",
                          help="50=equal. 0=upweight good catcher results (CS). 100=upweight good runner results (SB).")
                st.number_input("Weight ", 0, 100, value=40, step=1, key="c_rel_g2")
                st.toggle("Previous result", key="c_rel_result_offset", value=True,
                          help="Weight each throw by the result of the previous throw instead of its own result.")
            with _crw3:
                st.markdown("**3 - State**")
                st.slider("Any vs Similar", 0, 100, value=0, key="c_rel_state",
                          help="50=equal. 100=upweight throws from similar OBC + outs situations.")
                st.number_input("Weight  ", 0, 100, value=40, step=1, key="c_rel_g3")
            _crg1 = st.session_state.get("c_rel_g1", 20)
            _crg2 = st.session_state.get("c_rel_g2", 40)
            _crg3 = st.session_state.get("c_rel_g3", 40)
            _crg_tot = max(_crg1 + _crg2 + _crg3, 1)
            st.caption(
                f"Normalized: Recency {_crg1/_crg_tot*100:.0f}% | "
                f"Result {_crg2/_crg_tot*100:.0f}% | "
                f"State {_crg3/_crg_tot*100:.0f}%"
            )

        _pa_df_c = (df_c_pred[df_c_pred["throw_num"].notna()].sort_values("id").tail(n_throws)
                    if not df_c_pred.empty else pd.DataFrame())
        _c_cur_obc  = (st.session_state.get("mgr_sheet_obc") or "000")
        _c_cur_outs = int(st.session_state.get("mgr_sheet_outs") or 0)
        _c_rel_kwargs = dict(
            recency_slider=st.session_state.get("c_rel_recency", 50),
            result_slider=st.session_state.get("c_rel_result",  50),
            state_slider=st.session_state.get("c_rel_state",   50),
            g1=st.session_state.get("c_rel_g1", 20),
            g2=st.session_state.get("c_rel_g2", 40),
            g3=st.session_state.get("c_rel_g3", 40),
            result_offset=bool(st.session_state.get("c_rel_result_offset", True)),
        )
        _pa_weights_c = utils.compute_pa_weights(
            _pa_df_c, _c_cur_obc, _c_cur_outs, **_c_rel_kwargs,
        ) if not _pa_df_c.empty else []
        _lnc_df_c = (df_c_pred[df_c_pred["throw_num"].notna() & df_c_pred["steal_num"].notna()]
                     .sort_values("id").tail(n_throws)
                     if not df_c_pred.empty else pd.DataFrame())
        _lnc_weights_c = utils.compute_pa_weights(
            _lnc_df_c, _c_cur_obc, _c_cur_outs, **_c_rel_kwargs,
        ) if not _lnc_df_c.empty else []

        _df_tick_c = _pa_df_c if not _pa_df_c.empty else pd.DataFrame(columns=["id", "throw_num", "steal_num"])
        _tick_lbl_c = f"Last {n_throws} throws (pre-attempt)" if hist_id and not df_c_pred.empty \
                      else f"Last {n_throws} throws"
        st.plotly_chart(
            utils.swing_predictor_chart(_df_tick_c, swing=int(st.session_state["pred_steal"]), n=n_throws,
                                        result_ranges=_c_steal_ranges, tick_label=_tick_lbl_c,
                                        value_col="throw_num", x_label="Throw Values", ref_label="Steal",
                                        tick_weights=_pa_weights_c, obr_extra=frozenset({"SB"})),
            width="stretch", key="c_throw_pred",
        )

        st.markdown("**Optimal Steal**")
        _recent_c = _pa_df_c["throw_num"].astype(int).tolist() if not _pa_df_c.empty else []
        _delta_c  = utils.project_from_deltas(_recent_c)
        _delta2_c = utils.project_from_delta2s(_recent_c)
        _delta_weights_c  = (_pa_weights_c[1:] if len(_pa_weights_c) > 1 else None)
        _delta2_weights_c = (
            [w for w in _pa_weights_c[2:] for _ in range(2)]
            if len(_pa_weights_c) > 2 else None
        )
        _opt_rows_c = [
            ("Based on Recent Throw Values", _recent_c, _pa_weights_c or None),
            ("Based on Recent Throw Δ",      _delta_c,  _delta_weights_c),
            ("Based on Recent Throw Δ²",     _delta2_c, _delta2_weights_c),
        ]
        for _i, (_lbl, _vals, _wts) in enumerate(_opt_rows_c):
            st.markdown(f"<div style='font-size:0.8rem;opacity:0.6;margin-bottom:-1.3rem'>{_lbl}</div>",
                        unsafe_allow_html=True)
            if _vals:
                _bv, _bs, _cv, _cs = utils.suggest_swing(_vals, _c_steal_ranges, "obp", True,
                                                         weights=_wts, obr_extra=frozenset({"SB"}))
                _sig_c_tgt = utils.swing_signal_strength(_vals, _c_steal_ranges, "obp", True,
                                                         weights=_wts, zone="best", obr_extra=frozenset({"SB"}))
                _sig_c_avd = utils.swing_signal_strength(_vals, _c_steal_ranges, "obp", True,
                                                         weights=_wts, zone="worst", obr_extra=frozenset({"SB"}))
                _pk = f"pill_steal_{_i}_c"
                _opts = {
                    f"↑ {_bv} ({_bs:.3f}) · {_sig_c_tgt:.0f}%": _bv,
                    f"↓ {_cv} ({_cs:.3f}) · {_sig_c_avd:.0f}%": _cv,
                }
                _sel = st.pills("", list(_opts.keys()), key=_pk)
                if _sel:
                    st.session_state["_pend_steal"] = _opts[_sel]
                    st.session_state.setdefault("_pills_rst_c", []).append(_pk)
                    st.rerun()
                st.plotly_chart(
                    utils.optimal_swing_chart(_vals, _c_steal_ranges, "obp", True,
                                              compact=True, weights=_wts, obr_extra=frozenset({"SB"}),
                                              metric_label="Safe%", x_label="Steal"),
                    use_container_width=True, key=f"c_opt_steal_{_i}")

        # ── last N throws ────────────────────────────────────────────────────────
        st.divider()
        _actual_throws_c = len(df_c_pred.sort_values("id").tail(n_throws)) if not df_c_pred.empty else 0
        _perf_mark("Catcher: Last N Throws")
        st.subheader(f"Last {_actual_throws_c} Throws")
        _c_chart_c1, _c_chart_c2 = st.columns([3, 2])
        with _c_chart_c1:
            steal_off_c = st.radio("Steal offset", ["Off", "+1"], horizontal=True, key="steal_off_c",
                                   help="+1: shifts steal markers right by one attempt.")
        with _c_chart_c2:
            est_delta_c = st.toggle("Est. Δ overlay", key="est_delta_c", value=False,
                                    help="Shows runner's estimated delta (steal vs prior throw) as a diamond line on the delta chart.")
        st.plotly_chart(
            utils.last_n_combined_chart(df_c_pred, n=n_throws, value_col="throw_num", opp_col="steal_num",
                                        delta_col="throw_num", title=f"Last {_actual_throws_c} Throws",
                                        swing_offset=(steal_off_c == "+1"),
                                        segment_games=True,
                                        tick_weights=_lnc_weights_c or None,
                                        pannable=True,
                                        est_delta_overlay=est_delta_c,
                                        value_label="Throw", opp_label="Steal", pa_label="Attempt"),
            width="stretch", key="c_last_n",
        )

        # ── context filters for the radial views ────────────────────────────────
        _perf_mark("Catcher: Context Filters")
        with st.expander("Context Filters", expanded=True):
            st.caption("Condition both radial views below on what led into each historical throw. "
                       "Active filters combine together.")
            _cf_sorted_c    = df_c_pred.sort_values("id") if not df_c_pred.empty else df_c_pred
            _cf_throws_c    = _cf_sorted_c["throw_num"].dropna().astype(int).tolist() if not _cf_sorted_c.empty else []
            _cf_delta_c     = _cf_sorted_c["throw_num_circ_delta"].dropna().astype(int).tolist() if not _cf_sorted_c.empty else []
            _cf_results_c   = _cf_sorted_c["result"].dropna().tolist() if not _cf_sorted_c.empty else []

            _cf_throw_def_c  = _cf_throws_c[-1] if _cf_throws_c else 500
            _cf_throw_w_pre  = st.session_state.get("ctx_throw_w_c", 200)
            _cf_throw_v_pre  = int(st.session_state.get(f"ctx_throw_v_c_{tab_c_catcher}", _cf_throw_def_c))
            _cf_throw_lo_pre, _cf_throw_hi_pre = utils._centered_match_interval(
                _cf_throw_v_pre, _cf_throw_w_pre, domain_hi=1000, domain_lo=1)
            _cf_throw_lbl_c  = f"Prev throw ({utils.fmt_bucket(_cf_throw_lo_pre, _cf_throw_hi_pre)})"

            _cf_delta_def_c  = _cf_delta_c[-1] if _cf_delta_c else 100
            _cf_delta_w_pre  = st.session_state.get("ctx_delta_w_c", 100)
            _cf_delta_v_pre  = int(st.session_state.get(f"ctx_delta_v_c_{tab_c_catcher}", _cf_delta_def_c))
            _cf_delta_lo_pre, _cf_delta_hi_pre = utils._centered_match_interval(
                _cf_delta_v_pre, _cf_delta_w_pre, domain_hi=500, domain_lo=-500)
            _cf_delta_lbl_c  = f"Prev Δ ({utils.fmt_bucket(_cf_delta_lo_pre, _cf_delta_hi_pre)})"

            _cf_result_def_c = (utils.steal_result_category(_cf_results_c[-1])
                                if _cf_results_c else utils.STEAL_RESULT_CATEGORIES[1])
            _cf_result_pre_c = st.session_state.get("ctx_result_v_c", _cf_result_def_c)
            _cf_result_lbl_c = f"Prev result ({_cf_result_pre_c})"

            _cf_gs_outs_c    = int(st.session_state.get("mgr_sheet_outs") or 0)
            _cf_gs_obc_c     = st.session_state.get("mgr_sheet_obc") or "000"
            _cf_gs_inn_c     = int(st.session_state.get("mgr_inning", 1))
            _cf_gs_half_c    = str(st.session_state.get("mgr_half", "Top")).lower()
            _cf_gs_away_c    = int(st.session_state.get("mgr_away_score", 0))
            _cf_gs_home_c    = int(st.session_state.get("mgr_home_score", 0))
            _cf_gs_remaining_c = utils.remaining_half_innings(
                _cf_gs_inn_c, _cf_gs_half_c, utils.game_innings(st.session_state.get("mgr_league", "MLN")))
            _cf_gs_lead_c    = (_cf_gs_home_c - _cf_gs_away_c if _cf_gs_half_c == "bottom"
                                else _cf_gs_away_c - _cf_gs_home_c)
            _cf_cur_leverage_c = utils.compute_leverage_re24(_cf_gs_remaining_c, _cf_gs_outs_c, _cf_gs_obc_c, _cf_gs_lead_c)
            _cf_leverage_lbl_c = (f"Leverage ({_cf_cur_leverage_c:.2f})" if _cf_cur_leverage_c is not None
                                  else "Leverage (n/a)")

            _cfc1, _cfc2 = st.columns(2)
            with _cfc1:
                _cf_throw_on_c = st.toggle(_cf_throw_lbl_c, key="ctx_throw_on_c", value=False)
                _cf_throw_bucket_c = None
                if _cf_throw_on_c:
                    _cf_throw_w_c = st.select_slider("Bucket size", options=[50, 100, 125, 200, 250, 500],
                                                      value=200, key="ctx_throw_w_c")
                    _cf_throw_val_c = st.number_input(
                        "Previous throw value", min_value=1, max_value=1000, value=_cf_throw_def_c,
                        step=1, key=f"ctx_throw_v_c_{tab_c_catcher}",
                    )
                    _cf_throw_bucket_c = utils._centered_match_interval(
                        int(_cf_throw_val_c), _cf_throw_w_c, domain_hi=1000, domain_lo=1)

                _cf_delta_on_c = st.toggle(_cf_delta_lbl_c, key="ctx_delta_on_c", value=False)
                _cf_delta_bucket_c = None
                if _cf_delta_on_c:
                    _cf_delta_w_c = st.select_slider("Bucket size (Δ)", options=[25, 50, 100, 125, 250, 500],
                                                      value=100, key="ctx_delta_w_c")
                    _cf_delta_val_c = st.number_input(
                        "Previous Δ value", min_value=-500, max_value=500, value=_cf_delta_def_c,
                        step=1, key=f"ctx_delta_v_c_{tab_c_catcher}",
                    )
                    _cf_delta_bucket_c = utils._centered_match_interval(
                        int(_cf_delta_val_c), _cf_delta_w_c, domain_hi=500, domain_lo=-500)

            with _cfc2:
                _cf_result_on_c = st.toggle(_cf_result_lbl_c, key="ctx_result_on_c", value=False)
                _cf_result_cat_c = None
                if _cf_result_on_c:
                    _cf_result_cat_c = st.selectbox(
                        "Previous result category", utils.STEAL_RESULT_CATEGORIES,
                        index=utils.STEAL_RESULT_CATEGORIES.index(_cf_result_def_c), key="ctx_result_v_c",
                    )

                st.markdown(f"**{_cf_leverage_lbl_c}**")
                _cf_leverage_label_c = st.radio(
                    "Leverage entering the play", ["Off", "Low (<)", "High (≥)"],
                    horizontal=True, key="ctx_leverage_c", label_visibility="collapsed",
                )
                _cf_leverage_bucket_c = {"Off": None, "Low (<)": "low", "High (≥)": "high"}[_cf_leverage_label_c]
                _cf_leverage_threshold_c = 1.5
                if _cf_leverage_bucket_c is not None:
                    _cf_leverage_threshold_c = st.number_input(
                        "Threshold", min_value=0.0, max_value=10.0,
                        value=st.session_state.get(f"ctx_leverage_thresh_c_{tab_c_catcher}", 1.5),
                        step=0.1, format="%.1f", key=f"ctx_leverage_thresh_c_{tab_c_catcher}",
                    )

                _cf_ft_app_on_c = st.toggle("Throw # in Appearance", key="ctx_ft_app_c", value=False,
                                            help="On: only this catcher's 1st throw of the game appearance. "
                                                 "Off: all throws.")
                _cf_ft_inn_on_c = st.toggle("Throw # in Inning", key="ctx_ft_inn_c", value=False,
                                            help="On: only the 1st throw of the half-inning. "
                                                 "Off: all throws.")

            _cf_active_throws_c = any([_cf_throw_bucket_c, _cf_result_cat_c, _cf_leverage_bucket_c,
                                       _cf_ft_app_on_c, _cf_ft_inn_on_c])
            _cf_active_deltas_c  = any([_cf_delta_bucket_c, _cf_result_cat_c, _cf_leverage_bucket_c,
                                        _cf_ft_app_on_c, _cf_ft_inn_on_c])
            if (_cf_active_throws_c or _cf_active_deltas_c) and not df_c_pred.empty:
                _df_ctx_c = df_c_pred.copy()
                if _cf_leverage_bucket_c is not None:
                    _df_ctx_c["_leverage"] = utils.compute_play_leverage(_df_ctx_c)
                _cf_kwargs_c = dict(
                    pitch_col="throw_num", delta_col="throw_num_circ_delta",
                    fp_app_col="is_ft_app", fp_inn_col="is_ft_inn",
                    result_category_fn=utils.steal_result_category,
                )
                _df_radial_throws_c = utils.filter_by_prior_context(
                    _df_ctx_c,
                    prev_pitch_bucket=_cf_throw_bucket_c,
                    prev_result_cat=_cf_result_cat_c,
                    leverage_bucket=_cf_leverage_bucket_c,
                    leverage_threshold=_cf_leverage_threshold_c,
                    first_pitch_appearance=_cf_ft_app_on_c,
                    first_pitch_inning=_cf_ft_inn_on_c,
                    **_cf_kwargs_c,
                ) if _cf_active_throws_c else _df_ctx_c
                _df_radial_deltas_c = utils.filter_by_prior_context(
                    _df_ctx_c,
                    prev_delta_bucket=_cf_delta_bucket_c,
                    prev_result_cat=_cf_result_cat_c,
                    leverage_bucket=_cf_leverage_bucket_c,
                    leverage_threshold=_cf_leverage_threshold_c,
                    first_pitch_appearance=_cf_ft_app_on_c,
                    first_pitch_inning=_cf_ft_inn_on_c,
                    **_cf_kwargs_c,
                ) if _cf_active_deltas_c else _df_ctx_c
                st.caption(f"Throws: {len(_df_radial_throws_c)} · Deltas: {len(_df_radial_deltas_c)} "
                          "matching historical instance(s).")
            else:
                _df_radial_throws_c = df_c_pred
                _df_radial_deltas_c  = df_c_pred

        # Safe-range ring on the radials (same idea as the pitcher's OBR ring) -
        # off until the steal has been moved from its untouched 500 default.
        _ring_lo_c, _ring_hi_c = (_safe_lo_c, _safe_hi_c) if _pred_steal_val_c != 500 else (None, None)
        # Rim band under the pill outline, like the Pitcher's score band: 1 where a throw would be Safe, 0 where Out.
        _band_scores_c = None
        if _ring_lo_c is not None:
            _band_d_c = np.abs(np.arange(1, 1001) - _pred_steal_val_c)
            _band_scores_c = (np.minimum(_band_d_c, 1000 - _band_d_c) <= _c_safe_range).astype(float)
        _actual_throws_radial_c = len(_df_radial_throws_c["throw_num"].dropna().tail(n_throws)) if not _df_radial_throws_c.empty else 0
        st.plotly_chart(
            utils.radial_recent_pitches_chart(_df_radial_throws_c, n=n_throws, value_col="throw_num",
                                              title=f"Last {_actual_throws_radial_c} Throws",
                                              obr_lo=_ring_lo_c, obr_hi=_ring_hi_c,
                                              score_band_scores=_band_scores_c),
            width="stretch", key="c_radial",
        )
        _actual_deltas_radial_c = len(_df_radial_deltas_c["throw_num_circ_delta"].dropna().tail(n_throws)) if not _df_radial_deltas_c.empty else 0
        _center_deltas_c = st.session_state.get("c_radial_delta_center", False)
        _deltas_radial_title_c = (f"Last {_actual_deltas_radial_c} Implied Throws" if _center_deltas_c
                                  else f"Last {_actual_deltas_radial_c} Deltas")
        _cf_true_anchor_c = _cf_throws_c[-1] if _cf_throws_c else None
        st.plotly_chart(
            utils.radial_recent_deltas_chart(_df_radial_deltas_c, n=n_throws, delta_col="throw_num_circ_delta",
                                             value_col="throw_num", title=_deltas_radial_title_c,
                                             center_on_prev=_center_deltas_c,
                                             anchor=_cf_true_anchor_c,
                                             obr_lo=_ring_lo_c, obr_hi=_ring_hi_c,
                                             score_band_scores=_band_scores_c),
            width="stretch", key="c_radial_delta",
        )
        st.toggle(
            "Map onto previous throw", key="c_radial_delta_center", value=False,
            help="Shows each recent delta applied to the last actual throw, on the 1-1000 "
                 "throw scale - i.e. the implied next throw given the spread of recent deltas.",
        )
        _actual_combined_radial_c = max(_actual_throws_radial_c, _actual_deltas_radial_c)
        st.plotly_chart(
            utils.radial_combined_chart(_df_radial_throws_c, _df_radial_deltas_c, n=n_throws,
                                        value_col="throw_num", delta_col="throw_num_circ_delta",
                                        title=f"Last {_actual_combined_radial_c} Combined",
                                        anchor=_cf_true_anchor_c,
                                        obr_lo=_ring_lo_c, obr_hi=_ring_hi_c,
                                        score_band_scores=_band_scores_c),
            width="stretch", key="c_radial_combined",
        )

        # rebind so all sections below are ITD
        df_c = df_c_pred
        _c_total = len(df_c)
        _deltas_c = df_c["throw_num_circ_delta"].dropna()

        st.divider()
        with st.expander("Throw Analysis", expanded=not _simple_mode):
            _perf_mark("Catcher: Next Throw Delta vs Prior Throw Delta")
            st.subheader("Next Throw Delta vs Prior Throw Delta")
            st.caption("How does a catcher adjust their next throw movement based on their previous throw movement?")
            dd_bucket_c = st.select_slider("Bucket size", options=[25, 50, 100, 125, 250, 500], value=100, key="dd_bucket_c")
            st.plotly_chart(
                utils.next_delta_vs_prior_delta_heatmap(
                    df_c, title="Next Throw Δ vs Prior Throw Δ", value_col="throw_num", bucket_size=dd_bucket_c,
                    delta_col="throw_num_circ_delta", group_cols=["catcher_name"],
                ),
                width="stretch", config={"displayModeBar": False}, key="c_delta_delta_hm",
            )

            st.divider()
            _perf_mark("Catcher: Hot Zone Throw Matrix")
            st.subheader("Hot Zone Throw Matrix")
            st.caption("How often each throw range is followed by each other throw range.")
            _hzc_sl1, _hzc_sl2 = st.columns(2)
            with _hzc_sl1:
                init_bucket_c   = st.select_slider("Initial bucket size",   options=[50,100,125,200,250,500], value=200, key="hz_init_bucket_c")
            with _hzc_sl2:
                follow_bucket_c = st.select_slider("Following bucket size", options=[50,100,125,200,250,500], value=200, key="hz_follow_bucket_c")
            st.plotly_chart(
                utils.hot_zone_matrix(df_c, value_col="throw_num", group_cols=["catcher_name"],
                                      title="Hot Zone Throw Matrix",
                                      init_bucket_size=init_bucket_c, follow_bucket_size=follow_bucket_c),
                width="stretch", key="c_hot_zone",
            )

            st.divider()
            @st.fragment
            def _zone_delta_section_c(df_c, _deltas_c, _safe_lo, _safe_hi, _steal_val):
                _perf_mark("Catcher: Zone Distribution (All)")
                st.subheader("Zone Distribution (All)")
                _zone_counts_c = df_c["throw_zone"].value_counts().to_dict()
                st.plotly_chart(utils.zone_polar(_zone_counts_c, title="Throw Zone Frequency"),
                                width="stretch", key="c_zone_all")

                _perf_mark("Catcher: Safe Range Throw Frequency")
                st.subheader("Safe Range Throw Frequency")
                if _safe_lo is not None and _safe_hi is not None:
                    _sfg_c1, _sfg_c2 = st.columns(2)
                    with _sfg_c1:
                        _sfg_bucket = st.select_slider(
                            "Throw bucket size", options=[5, 10, 15, 20, 25, 50], value=10, key="obr_gauge_bucket_c",
                        )
                    with _sfg_c2:
                        _sfg_pad = st.number_input(
                            "Padding outside safe range", min_value=0, max_value=300, value=100, step=10,
                            key="obr_gauge_pad_c",
                        )
                    _sfg_vals_c = df_c[df_c["throw_num"].notna()]["throw_num"].astype(int).tolist()
                    st.plotly_chart(
                        utils.obr_gauge_donut(
                            _sfg_vals_c, _safe_lo, _safe_hi, _steal_val,
                            padding=int(_sfg_pad), bucket_width=int(_sfg_bucket),
                            title="Safe Range Throw Frequency",
                        ),
                        width="stretch", key="c_obr_gauge",
                    )
                else:
                    st.caption("Set a Proposed Steal above to see this catcher's throw frequency across the safe range.")

                _perf_mark("Catcher: Throw Delta Distributions")
                st.subheader("Throw Delta Distributions")
                st.caption("Consecutive steal attempts against this catcher (spans games - throw volume per catcher is low).")
                _c_delta_signed = st.toggle("Signed", value=True, key="c_delta_signed",
                                            help="Signed shows +/- direction with green/red. Unsigned shows magnitude only.")
                if not _deltas_c.empty:
                    st.plotly_chart(
                        utils.delta_histogram(_deltas_c, title="Previous AB", signed=_c_delta_signed),
                        width="stretch", config={"displayModeBar": False}, key="c_delta",
                    )
                else:
                    st.caption("Need at least 2 steal attempts against the same catcher.")
            _zone_delta_section_c(df_c, _deltas_c, _safe_lo_c, _safe_hi_c, _pred_steal_val_c)

        # ── tendencies ────────────────────────────────────────────────────────
        st.divider()
        st.plotly_chart(
            utils.last2_digit_radial_chart(df_c, value_col="throw_num", last2_col="throw_last2",
                                           title="Last 2 Digits", count_label="Throws",
                                           baseline_probs=scouting_data.load_last2_digit_baseline()["throw_num"],
                                           reference=scouting_data.load_last2_digit_reference()["throw_num"],
                                           dark_mode=_dark_mode),
            width="stretch", config={"displayModeBar": False}, key="c_last2_radial",
        )
        with st.expander("Tendencies", expanded=not _simple_mode):
            _tm_c, _tl_c = st.columns(2)
            with _tm_c:
                st.markdown("**Meme Throws (1, 67, 69, 420, 666, 1000)**")
                _mc_c = {str(n): int((df_c["throw_num"] == n).sum()) for n in utils.MEME_NUMBERS}
                _mt_c = sum(_mc_c.values())
                st.metric("Meme Throws", _mt_c, help=f"{_mt_c / _c_total * 100:.1f}% of all throws" if _c_total else "")
                for _num, _cnt in _mc_c.items():
                    st.write(f"  **{_num}**: {_cnt} ({_cnt / _c_total * 100:.1f}%)" if _c_total else f"  **{_num}**: {_cnt}")
            with _tl_c:
                st.markdown("**Most Common Last 2 Digits**")
                _last2_c = df_c["throw_last2"].value_counts().head(5)
                for _dig, _cnt in _last2_c.items():
                    _dig = int(_dig)
                    st.write(f"  **{_dig:02d}**: {_cnt} ({_cnt / _c_total * 100:.1f}%)" if _c_total else f"  **{_dig:02d}**: {_cnt}")

        # ── raw data ──────────────────────────────────────────────────────────
        with st.expander("Raw Throw Data"):
            _disp_c = df_c[["season","game_id","inning","outs","obc","catcher_name","runner_name",
                             "throw_num","steal_num","diff","result","res_category"]].copy()
            _disp_c["obc"] = _disp_c["obc"].map(utils.obc_display)
            _disp_c["_delta_abs"] = df_c["throw_num_circ_delta"].abs()
            _disp_c["throw_num_circ_delta"] = df_c["throw_num_circ_delta"]
            _disp_c["throw_num_circ_delta2_signed"] = df_c["throw_num_circ_delta2_signed"]
            _disp_c["throw_num_circ_delta2"] = df_c["throw_num_circ_delta2"]
            _disp_c = _disp_c[["season","game_id","inning","outs","obc","catcher_name","runner_name",
                                "throw_num","steal_num","diff","result","res_category",
                                "throw_num_circ_delta","_delta_abs","throw_num_circ_delta2_signed","throw_num_circ_delta2"]]
            _disp_c.columns = ["Season","Game","Inn","Outs","Runners","Catcher","Runner",
                                "Throw","Steal","Diff","Result","Category",
                                "Δ","|Δ|","Δ²","|Δ²|"]
            _disp_c = _disp_c.iloc[::-1].reset_index(drop=True)
            st.dataframe(_disp_c, use_container_width=True, hide_index=True)

# ══════════════════════════════════════════════════════════════════════════════
# TEAM TAB
# ══════════════════════════════════════════════════════════════════════════════

_tt_current_season = max((t.get("season") or 0) for t in _teams_by_season) if _teams_by_season else None
_tt_team_options = sorted({
    t.get("name") or t.get("full_team") or t.get("team_name") or t["abbrev"]
    for t in _teams_by_season if t.get("season") == _tt_current_season and t.get("abbrev")
})

_perf_mark("Tab: Team")
with tab_team:
    # Default to the fetched/active matchup's batting team on first visit (same
    # signal the Batter tab's own Team filter follows - pred_calc_b_team, kept
    # current by both Fetch Live Matchup and manual player selection elsewhere
    # in this page) - but only as a one-time seed, so picking a different team
    # here doesn't get silently overwritten on every rerun.
    if "tab_team_team" not in st.session_state:
        _tt_fetched_team = st.session_state.get("pred_calc_b_team")
        if _tt_fetched_team in _tt_team_options:
            st.session_state["tab_team_team"] = _tt_fetched_team
    _tt1, _tt2, _tt3, _tt4 = st.columns(4)
    with _tt1:
        tab_team_team = st.selectbox("Team", _tt_team_options, key="tab_team_team") if _tt_team_options else None
    with _tt2:
        tab_team_topn = st.slider("Swings shown", 3, 10, 5, key="tab_team_topn")
    with _tt3:
        tab_team_bucket = st.slider("Bucket size", 1, 10, 1, key="tab_team_bucket",
                                     help="1 = exact swing values. Wider buckets group each hitter's top swings "
                                          "into ranges instead (e.g. 05-14), rolling through every possible "
                                          "10-wide start point rather than a fixed 00-09/10-19/... grid.")

    with _tt4:
        tab_team_sort = st.selectbox(
            "Sort hitters", ["Default", "Batting order (current game)"], key="tab_team_sort",
            help="Default: by pitch-plan gain. Batting order: the lineup of the game pulled in on the sheet, "
                 "slots 1-9 on top, bench and subbed-out players below it.")

    # Lineup of the pulled-in game for the selected team (slot + position), keyed by lowercased name.
    _tt_lineup: dict[str, tuple[int, str]] = {}
    if tab_team_sort != "Default":
        _tt_sheet = st.session_state.get("pred_sheet_sel")
        if not _tt_sheet:
            st.caption("No game pulled in - showing the default sort.")
        else:
            try:
                _tt_lus = _load_sheet_lineups(_tt_sheet)
                _tt_ab = _team_name_to_abbrev.get(tab_team_team, tab_team_team)
                _tt_key = next((k for k in _tt_lus if str(k).lower() in (str(tab_team_team).lower(), str(_tt_ab).lower())), None)
                if _tt_key is None:
                    st.caption("The selected team isn't in the pulled-in game - showing the default sort.")
                else:
                    _tt_lineup = {x["name"].lower(): (x["order"], x["pos"]) for x in _tt_lus[_tt_key]}
            except Exception as _tt_err:
                st.caption(f"Couldn't read the game lineup ({type(_tt_err).__name__}) - showing the default sort.")

    df_team = pd.DataFrame()
    if tab_team_team and _tt_current_season and _leagues_tuple:
        # Roster = the current season's Active/Captain players on this team in the players table
        # (not just whoever has batted for them, so departed or minor-use players drop out).
        _tt_abbrev = _team_name_to_abbrev.get(tab_team_team, tab_team_team)
        _tt_roster = sorted({
            p["name"] for p in _all_players
            if p.get("name") and p.get("season") == _tt_current_season and p.get("team") == _tt_abbrev
            and p.get("status") in ("Active", "Captain")
        })
        # The roster only decides WHO is shown - the cheat sheet itself runs on each of those hitters' full
        # career plays (every season, any team), so a player who just arrived isn't judged on a tiny sample.
        # Plays are loaded by shared player_id but keep the name the player had at the time, so a renamed
        # hitter's old seasons would show up as a separate "player". Label every play from its batter_id with
        # that human's most recent name instead, so the table effectively groups by player_id.
        def _tt_relabel(d: pd.DataFrame, fallback: str) -> pd.DataFrame:
            if d.empty:
                return d
            recent = d["batter_id"].map(
                lambda x: _pid_recent_name.get(x) or _pid_recent_name.get(str(x)) or _pid_recent_name.get(_to_int(x)))
            return d.assign(batter_name=recent.fillna(fallback))

        def _to_int(x):
            try:
                return int(float(x))
            except (TypeError, ValueError):
                return None

        _tt_dfs = [_tt_relabel(_load_batter_plays(name, _leagues_tuple, st.session_state.get("_data_v", 0)), name)
                   for name in _tt_roster]
        _tt_dfs = [d for d in _tt_dfs if not d.empty]
        df_team = pd.concat(_tt_dfs, ignore_index=True) if _tt_dfs else pd.DataFrame()
        if not df_team.empty:
            # The pitcher's previous pitch in that game (league-wide lookup; batter frames only hold own rows).
            try:
                df_team["prev_pitch"] = df_team["id"].map(scouting_data.load_prev_pitch_map(st.session_state.get("_data_v", 0)))
            except Exception as _tt_pp_err:
                st.caption(f"Couldn't load previous pitches ({type(_tt_pp_err).__name__}) - Doubled down column hidden.")

    if df_team.empty:
        st.info("No batting data for this team/league selection.")
    else:
        # ── Pitch plan inputs: which last-2 digits minimise the hitter's SLG ──
        # Pitcher seeds once from the fetched/active matchup's pitcher (same signal
        # as the Team select above); "-- Manual --" falls back to the calculator's
        # own manual pitcher ratings.
        if "tab_team_pitcher" not in st.session_state:
            _tp_fetched = st.session_state.get("pred_calc_p_name")
            st.session_state["tab_team_pitcher"] = _tp_fetched if _tp_fetched in _pbyn else "-- Manual --"
        _pp1, _pp2, _pp3, _pp4, _pp5 = st.columns(5)
        with _pp1:
            _tp_name = st.selectbox("Pitcher", ["-- Manual --"] + list(_all_player_names), key="tab_team_pitcher")
        with _pp2:
            _tp_metric = st.selectbox(
                "Minimise", ["wOBA", "SLG", "OBP", "OPS"], key="tab_team_pp_metric",
                help="wOBA weights each result by its pooled run value above an average out (HR, 3B, 2B, 1B, BB, "
                     "K and DP are all different), scaled so a neutral matchup's wOBA equals its OBP.")
        with _pp3:
            _tp_mode = st.selectbox(
                "Hundreds digit", ["Unknown (averaged)", "Within 100 (wraps)"], key="tab_team_pp_mode",
                help="Within 100: the pitch lands within 100 of the swing on the wheel, so only the last two digits "
                     "set the diff, circularly (99 and 00 are adjacent; x00 vs x50 = diff 50, max 50). Unknown: the "
                     "first digit is treated as random, so each last-2 pair is averaged over all ten hundreds "
                     "offsets - a more cautious read. Within 100 assumes the hundreds digit is already settled and you only "
                     "choose the last two, so you can only get so far away (max diff 50, no outs); it shows which "
                     "hitters are most exploitable from fine aiming alone.")
        with _pp4:
            _tp_prior = st.slider(
                "Prior swings", 0, 200, 50, 10, key="tab_team_pp_prior",
                help="Shrinks each hitter toward 'no favorite spot' as if he had this many extra evenly spread "
                     "swings. Confidence = n / (n + this). 0 = trust the raw counts.")
        with _pp5:
            _tp_tol = st.slider(
                "Near-best tolerance", 0.0, 0.05, 0.01, 0.005, format="%.3f", key="tab_team_pp_tol",
                help="Pitch values whose expected number is within this of the best are shaded green on each "
                     "hitter's small 0-99 ring (the best one outlined, his most common swing in red).")
        _tp_p = _pbyn.get(_tp_name) if _tp_name != "-- Manual --" else None
        if _tp_p:
            _tp_stats = dict(hand=_hand(_tp_p), mov=_stat(_tp_p, "mov"), cmd=_stat(_tp_p, "cmd"),
                             vel=_stat(_tp_p, "vel"), awr=_stat(_tp_p, "awr"))
        else:
            _tp_stats = dict(hand=st.session_state.get("pred_calc_p_hand", "R"),
                             mov=int(st.session_state.get("pred_calc_p_mov", 3)),
                             cmd=int(st.session_state.get("pred_calc_p_cmd", 3)),
                             vel=int(st.session_state.get("pred_calc_p_vel", 3)),
                             awr=int(st.session_state.get("pred_calc_p_awr", 3)))

        def _tp_ranges(batter: str) -> list:
            bp = _pbyn.get(batter, {})
            return utils.compute_at_bat_ranges(
                pitcher_hand=_tp_stats["hand"], pitcher_mov=_tp_stats["mov"], pitcher_cmd=_tp_stats["cmd"],
                pitcher_vel=_tp_stats["vel"], pitcher_awr=_tp_stats["awr"],
                batter_hand=_hand(bp), batter_con=_stat(bp, "con"), batter_eye=_stat(bp, "eye"),
                batter_pow=_stat(bp, "pow"), batter_spd=_stat(bp, "spd"),
            )

        _tp_batters = sorted(df_team["batter_name"].dropna().unique())
        _tp_by_batter = {b: _tp_ranges(b) for b in _tp_batters}
        st.caption(
            "Rows sort by gain. Ring = pitch last-2 values 00-99 (00 at top): green = within tolerance of the best, outlined wedge = the single best pitch, red line = his most common swing, gray = the rest. Bases empty, no outs, swing ranges from each hitter's own ratings against this pitcher. "
            "Gain = how much lower the hitter's expected number is at the best pitch vs a random last-2 "
            "(a hitter who piles swings onto one spot shows a big gain; a spread-out hitter shows ~0). "
            "Gain is already shrunk for sample size; Confidence = n / (n + prior swings)."
        )
        _tp_plan = utils.pitch_plan_rows(
            df_team, _tp_by_batter[_tp_batters[0]], batter_ranges=_tp_by_batter,
            metric=_tp_metric.lower(), same_hundreds=_tp_mode == "Within 100 (wraps)", prior_n=float(_tp_prior),
            tol=float(_tp_tol),
        )
        st.markdown(
            utils.team_swing_cheatsheet_html(df_team, top_n=tab_team_topn, bucket_size=tab_team_bucket,
                                              dark_mode=_dark_mode, plan=_tp_plan, plan_label=_tp_metric,
                                              lineup=_tt_lineup or None),
            unsafe_allow_html=True,
        )

# The Game tab was removed. "game_tab_sel" is still the page's notion of the current game (Fetch Matchup sets it; the
# Pitcher/Batter sequence viewers and the Manager header read it), so keep its default seed: the most recent game.
if "game_tab_sel" not in st.session_state:
    _g_seed = [g for g in all_games_meta if g.get("away_team") and g.get("home_team")]
    _g_seed.sort(key=lambda g: (g.get("season") or 0, g.get("session_number") or 0), reverse=True)
    if _g_seed:
        st.session_state["game_tab_sel"] = _g_seed[0]["id"]

# ══════════════════════════════════════════════════════════════════════════════
# MANAGER TAB
# ══════════════════════════════════════════════════════════════════════════════

_perf_mark("Tab: Manager")
with tab_m:
    # Game state: Historical/Manual overrides sheet fetch, which overrides default
    _sheet_outs = st.session_state.get("mgr_sheet_outs")
    _sheet_obc  = st.session_state.get("mgr_sheet_obc")
    if pred_mode == "Historical / Manual":
        _man_outs = st.session_state.get("pred_calc_outs", 0)
        _mr1 = st.session_state.get("pred_calc_1b", "Empty")
        _mr2 = st.session_state.get("pred_calc_2b", "Empty")
        _mr3 = st.session_state.get("pred_calc_3b", "Empty")
        _current_outs = int(_man_outs) if _man_outs is not None else 0
        if any(r != "Empty" for r in [_mr1, _mr2, _mr3]):
            _current_obc = (
                f"{'1' if _mr3 != 'Empty' else '0'}"
                f"{'1' if _mr2 != 'Empty' else '0'}"
                f"{'1' if _mr1 != 'Empty' else '0'}"
            )
        else:
            # Runner names couldn't be resolved - use obc stored from imported play
            _current_obc = st.session_state.get("pred_calc_hist_obc", "000") or "000"
    elif _sheet_outs is not None and _sheet_obc is not None:
        _current_outs = int(_sheet_outs)
        _current_obc  = _sheet_obc
    else:
        _current_outs = 0
        _current_obc  = "000"
    _current_er   = utils.get_expected_runs(_current_outs, _current_obc) or 0
    _run_lookup   = _load_run_lookup()


    def _norm(entry):
        if isinstance(entry, dict):
            return entry["result"], entry["low"], entry["high"]
        return entry

    def _lookup(result, obc, outs=None):
        """Return (runs, new_obc, nout_after) from import_BRC.
        nout_after = total outs after the play (eOuts from CSV).
        """
        o = _current_outs if outs is None else outs
        return manager_calc._lookup(_run_lookup, result, obc, o)

    def _calc_ev_and_probs(ranges):
        return manager_calc.calc_ev_and_probs(_run_lookup, ranges, _current_obc, _current_outs)

    def _outcome_grid(ranges, obc, outs, remaining=None, batting_lead=0, stealer=None):
        """Build flat outcome breakdown DataFrame sorted by (ER After + Runs) desc."""
        rows = []
        for entry in (ranges or []):
            r, lo, hi = _norm(entry)
            prob = min((hi - lo + 1) * 2 / 1000, 1.0)

            if r == "Safe":
                runs = 0
                new_obc_code, _ = utils.steal_advance(obc, outs, stealer)
                nout = outs
            elif r == "Out":
                # Caught stealing: the stealing group's front runner is out, runners behind him advance one base
                runs = 0
                new_obc_code, _ = utils.steal_cs(obc, stealer)
                nout = min(outs + 1, 3)
            else:
                runs, new_obc_code, nout = _lookup(r, obc, outs)
                nout = min(nout, 3)

            er_after = round(utils.get_expected_runs(nout, new_obc_code) or 0, 2) if nout < 3 else 0.0
            total    = runs + er_after

            _display_r = "SB" if r == "Safe" else ("CS" if r == "Out" else r)
            row = {
                "_sort":      total,
                "Result":     _display_r,
                "Range":      f"{lo}-{hi}",
                "Prob":       f"{prob * 100:.1f}%",
                "3-2-1":      utils.obc_circles(new_obc_code),
                "Outs After": "End" if nout >= 3 else nout,
                "Runs":       int(runs),
                "ER After":   er_after,
            }
            if remaining is not None and _wp_table_ready:
                new_bl   = batting_lead + int(round(runs))
                wp_after = _wp_for_state(remaining, nout, new_obc_code, new_bl)
                row["Exp WP"] = f"{wp_after * 100:.1f}%"
            rows.append(row)

        df = pd.DataFrame(rows)
        if df.empty:
            return df
        return df.sort_values("_sort", ascending=False).drop(columns=["_sort"]).reset_index(drop=True)

    def _outcome_scatter(grid):
        import plotly.graph_objects as go
        from collections import defaultdict

        probs      = grid["Prob"].str.rstrip("%").astype(float)
        total_runs = grid["Runs"].astype(float) + grid["ER After"].astype(float)

        # Stack probabilities at each unique x value, collect result names
        prob_at: dict[float, float]       = defaultdict(float)
        names_at: dict[float, list[str]]  = defaultdict(list)
        for x, p, r in zip(total_runs, probs, grid["Result"]):
            xr = round(float(x), 3)
            prob_at[xr]  += float(p)
            names_at[xr].append(r)

        xs     = sorted(prob_at.keys())
        ys     = [prob_at[x] for x in xs]
        labels = ["/".join(names_at[x]) for x in xs]

        fig = go.Figure()

        # Stems: vertical lines from y=0 to y=prob for each x
        stem_x, stem_y = [], []
        for x, y in zip(xs, ys):
            stem_x += [x, x, None]
            stem_y += [0, y, None]
        fig.add_trace(go.Scatter(
            x=stem_x, y=stem_y,
            mode="lines",
            line=dict(color="rgba(100,160,255,0.7)", width=2),
            hoverinfo="skip", showlegend=False,
        ))

        # Dots + labels at the top of each stem
        fig.add_trace(go.Scatter(
            x=xs, y=ys,
            mode="markers+text",
            marker=dict(size=9, color="rgba(100,160,255,1)", line=dict(color="white", width=1)),
            text=labels,
            textposition="top center",
            textfont=dict(size=11),
            hovertemplate="%{text}<br>Total: %{x:.3f}<br>Prob: %{y:.1f}%<extra></extra>",
            showlegend=False,
        ))

        fig.update_layout(
            xaxis=dict(title=dict(text="Runs + ER After", font=dict(size=10)),
                       gridcolor="#333", zeroline=False),
            yaxis=dict(title=dict(text="Prob %", font=dict(size=10)), gridcolor="#333",
                       rangemode="tozero", range=[0, max(ys) * 1.35]),
            height=260,
            margin=dict(l=45, r=10, t=30, b=40),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            dragmode=False, showlegend=False,
            modebar_remove=["zoom2d","pan2d","select2d","lasso2d","zoomIn2d",
                            "zoomOut2d","autoScale2d","resetScale2d","toImage"],
        )
        return fig

    def _show_outcome_grid(ranges, obc, outs, key, remaining=None, batting_lead=0, stealer=None):
        grid = _outcome_grid(ranges, obc, outs, remaining, batting_lead, stealer)
        if grid.empty:
            return
        st.plotly_chart(_outcome_scatter(grid), use_container_width=True, key=f"{key}_scatter")
        with st.expander("Outcome Breakdown", expanded=False):
            st.dataframe(grid, use_container_width=True, hide_index=True, key=key)

    def _show_debug_panel(dbg: dict, label: str):
        if not dbg:
            return
        with st.container(border=True):
            st.caption(f"Debug: {label}")
            _dc1, _dc2 = st.columns(2)
            with _dc1:
                st.dataframe(pd.DataFrame({
                    "Stat": ["d_hit", "d_pow", "d_spd", "d_eye", "hnd"],
                    "Value": [dbg.get("d_hit"), dbg.get("d_pow"), dbg.get("d_spd"),
                              dbg.get("d_eye"), dbg.get("hnd")],
                }), hide_index=True, use_container_width=True)
            with _dc2:
                st.dataframe(pd.DataFrame({
                    "OBR": ["HR", "3B", "2B", "1B", "IF1B", "BB", "K"],
                    "Width": [dbg.get("w_hr"), dbg.get("w_3b"), dbg.get("w_2b"),
                              dbg.get("w_1b"), dbg.get("w_if1b"), dbg.get("w_bb"),
                              dbg.get("w_k")],
                }), hide_index=True, use_container_width=True)
            if dbg.get("mode") == "bunt":
                _bunt_items = [
                    ("total_hit",   dbg.get("total_hit")),
                    ("base_hit",    dbg.get("base_hit")),
                    ("B1BWH",       dbg.get("b1bwh")),
                    ("B1B",         dbg.get("b1b")),
                    ("TP base",     dbg.get("b_tp_base")),
                    ("LOTP base",   dbg.get("b_lotp_base")),
                    ("pool",        dbg.get("b_go_pool")),
                    ("SacB rate",   f"{dbg.get('sacb_rate', 0):.4f}"),
                    ("BDP rate",    f"{dbg.get('bdp_rate', 0):.4f}"),
                    ("SacB",        dbg.get("b_sacb")),
                    ("BDP",         dbg.get("b_bdp")),
                    ("TP final",    dbg.get("b_tp_final")),
                    ("LOTP final",  dbg.get("b_lotp_final")),
                    ("GO/BFC",      dbg.get("b_go")),
                ]
                st.dataframe(pd.DataFrame({
                    "Checkpoint": [x[0] for x in _bunt_items],
                    "Value":      [x[1] for x in _bunt_items],
                }), hide_index=True, use_container_width=True)
            else:
                # --- Well-Hit rates ---
                _wh_items: list[tuple[str, object]] = [
                    ("s1 (1B spd)",   dbg.get("s1")),
                    ("s2 (2B spd)",   dbg.get("s2")),
                    ("s3 (3B spd)",   dbg.get("s3")),
                    ("lead spd",      dbg.get("lead_spd")),
                    ("trail spd",     dbg.get("trail_spd")),
                    ("lead WH%",      f"{dbg.get('lead_wh', 0):.4f}"),
                    ("trail WH%",     f"{dbg.get('trail_wh') or 0:.4f}"),
                    ("2BWH rate",     f"{dbg.get('2bwh_rate', 0):.4f}"),
                    ("1BWH rate",     f"{dbg.get('1bwh_rate', 0):.4f}"),
                    ("1BWH2 rate",    f"{dbg.get('1bwh2_rate', 0):.4f}"),
                    ("IF1B bonus",    dbg.get("if1b_bonus")),
                    ("w_2BWH",        dbg.get("w_2bwh")),
                    ("w_1BWH",        dbg.get("w_1bwh")),
                    ("w_1BWH2",       dbg.get("w_1bwh2")),
                    ("w_1B plain",    dbg.get("w_1b_plain")),
                ]
                # --- FO detail ---
                _fo_items: list[tuple[str, object]] = [
                    ("after_hits",    dbg.get("after_hits")),
                    ("FO rate",       f"{dbg.get('fo_rate', 0):.4f}"),
                    ("PO rate",       f"{dbg.get('po_rate', 0):.4f}"),
                    ("w_FO pool",     dbg.get("w_fo")),
                    ("w_PO",          dbg.get("w_po")),
                    ("DFO%",          f"{dbg.get('dfo_pct', 0):.4f}"),
                ]
                for _fn, _fw in (dbg.get("fo_rows") or []):
                    _fo_items.append((_fn, _fw))
                # --- GO detail ---
                _go_items: list[tuple[str, object]] = [
                    ("GO pool",       dbg.get("w_go")),
                    ("dp_base",       f"{dbg.get('dp_base', 0):.4f}"),
                    ("dp_mult",       dbg.get("dp_mult")),
                ]
                for _gn, _gr, _gw in (dbg.get("go_detail") or []):
                    _go_items.append((f"{_gn} rate", _gr))
                    _go_items.append((f"{_gn} width", _gw))
                _dc3, _dc4, _dc5 = st.columns(3)
                with _dc3:
                    st.dataframe(pd.DataFrame({
                        "Well-Hit":  [x[0] for x in _wh_items],
                        "Value":     [x[1] for x in _wh_items],
                    }), hide_index=True, use_container_width=True)
                with _dc4:
                    st.dataframe(pd.DataFrame({
                        "FO Detail": [x[0] for x in _fo_items],
                        "Value":     [x[1] for x in _fo_items],
                    }), hide_index=True, use_container_width=True)
                with _dc5:
                    st.dataframe(pd.DataFrame({
                        "GO Detail": [x[0] for x in _go_items],
                        "Value":     [x[1] for x in _go_items],
                    }), hide_index=True, use_container_width=True)

    def _hnr_outcome_grid(hnr_ranges, obc, outs, hnr_k_steal_safe_rng, remaining=None, batting_lead=0):
        """Like _outcome_grid but splits K into K+SB and K+CS rows using normal steal speed."""
        sp = min(hnr_k_steal_safe_rng * 2 / 1000, 1.0)
        op = 1.0 - sp
        rows = []
        for entry in (hnr_ranges or []):
            r, lo, hi = _norm(entry)
            prob = min((hi - lo + 1) * 2 / 1000, 1.0)
            if r == "K":
                _, _, k_nout = _lookup("K", obc, outs)
                k_nout = min(k_nout, 3)
                # K + SB row
                sb_obc, sb_runs = _hnr_steal_advance_obc(obc)
                sb_er = round(utils.get_expected_runs(k_nout, sb_obc) or 0, 2) if k_nout < 3 else 0.0
                sb_row = {
                    "_sort":      sb_runs + sb_er,
                    "Result":     "K+SB",
                    "Range":      f"{lo}-{hi}",
                    "Prob":       f"{prob * sp * 100:.1f}%",
                    "3-2-1":      utils.obc_circles(sb_obc),
                    "Outs After": "End" if k_nout >= 3 else k_nout,
                    "Runs":       int(sb_runs),
                    "ER After":   sb_er,
                }
                if remaining is not None and _wp_table_ready:
                    sb_row["Exp WP"] = f"{_wp_for_state(remaining, k_nout, sb_obc, batting_lead + int(round(sb_runs))) * 100:.1f}%"
                rows.append(sb_row)
                # K + CS row
                cs_nout = min(k_nout + 1, 3)
                cs_obc  = "000" if cs_nout >= 3 else _hnr_steal_cs_obc(obc)
                cs_er   = round(utils.get_expected_runs(cs_nout, cs_obc) or 0, 2) if cs_nout < 3 else 0.0
                cs_row = {
                    "_sort":      cs_er,
                    "Result":     "K+CS",
                    "Range":      f"{lo}-{hi}",
                    "Prob":       f"{prob * op * 100:.1f}%",
                    "3-2-1":      utils.obc_circles(cs_obc),
                    "Outs After": "End" if cs_nout >= 3 else cs_nout,
                    "Runs":       0,
                    "ER After":   cs_er,
                }
                if remaining is not None and _wp_table_ready:
                    cs_row["Exp WP"] = f"{_wp_for_state(remaining, cs_nout, cs_obc, batting_lead) * 100:.1f}%"
                rows.append(cs_row)
            else:
                runs, new_obc_code, nout = _lookup(r, obc, outs)
                nout = min(nout, 3)
                er_after = round(utils.get_expected_runs(nout, new_obc_code) or 0, 2) if nout < 3 else 0.0
                row = {
                    "_sort":      runs + er_after,
                    "Result":     r,
                    "Range":      f"{lo}-{hi}",
                    "Prob":       f"{prob * 100:.1f}%",
                    "3-2-1":      utils.obc_circles(new_obc_code),
                    "Outs After": "End" if nout >= 3 else nout,
                    "Runs":       int(runs),
                    "ER After":   er_after,
                }
                if remaining is not None and _wp_table_ready:
                    row["Exp WP"] = f"{_wp_for_state(remaining, nout, new_obc_code, batting_lead + int(round(runs))) * 100:.1f}%"
                rows.append(row)
        df = pd.DataFrame(rows)
        if df.empty:
            return df
        return df.sort_values("_sort", ascending=False).drop(columns=["_sort"]).reset_index(drop=True)

    def _show_hnr_outcome_grid(hnr_ranges, obc, outs, hnr_k_steal_safe_rng, key, remaining=None, batting_lead=0):
        grid = _hnr_outcome_grid(hnr_ranges, obc, outs, hnr_k_steal_safe_rng, remaining, batting_lead)
        if grid.empty:
            return
        st.plotly_chart(_outcome_scatter(grid), use_container_width=True, key=f"{key}_scatter")
        with st.expander("Outcome Breakdown", expanded=False):
            st.dataframe(grid, use_container_width=True, hide_index=True, key=key)

    def _calc_steal_ev_and_probs(safe_range, stealer=None):
        return manager_calc.calc_steal_ev_and_probs(_current_obc, _current_outs, safe_range, stealer)

    _hnr_steal_advance_obc = manager_calc._hnr_steal_advance_obc
    _hnr_steal_cs_obc      = manager_calc._hnr_steal_cs_obc

    def _calc_ev_hnr_and_probs(hnr_ranges, hnr_k_steal_safe_rng, no_steal=False):
        return manager_calc.calc_ev_hnr_and_probs(_run_lookup, _current_obc, _current_outs,
                                                   hnr_ranges, hnr_k_steal_safe_rng, no_steal)

    _bunt_ranges      = st.session_state.get("pred_bunt_ranges") or result_ranges
    _bunt_from_sheet  = bool(st.session_state.get("pred_bunt_ranges"))

    # Helper: look up runner speed from session state given a base key and OBC bit
    def _mgr_rspd(base_ltr: str, obc_bit: str) -> int | None:
        if obc_bit != "1":
            return None
        _n = st.session_state.get(f"pred_calc_{base_ltr}b", "Empty")
        if _n != "Empty":
            return _stat(_pbyn.get(_n, {}), "spd") if _n in _pbyn else None
        return st.session_state.get(f"pred_calc_{base_ltr}b_spd")

    _mgr_r1 = _mgr_rspd("1", _current_obc[2])
    _mgr_r2 = _mgr_rspd("2", _current_obc[1])
    _mgr_r3 = _mgr_rspd("3", _current_obc[0])

    _mgr_kwargs = dict(
        pitcher_hand=st.session_state.get("pred_calc_p_hand", "R"),
        pitcher_mov=int(st.session_state.get("pred_calc_p_mov", 3)),
        pitcher_cmd=int(st.session_state.get("pred_calc_p_cmd", 3)),
        pitcher_vel=int(st.session_state.get("pred_calc_p_vel", 3)),
        pitcher_awr=int(st.session_state.get("pred_calc_p_awr", 3)),
        batter_hand=st.session_state.get("pred_calc_b_hand", "R"),
        batter_con=int(st.session_state.get("pred_calc_b_con", 3)),
        batter_eye=int(st.session_state.get("pred_calc_b_eye", 3)),
        batter_pow=int(st.session_state.get("pred_calc_b_pow", 3)),
        batter_spd=int(st.session_state.get("pred_calc_b_spd", 3)),
        outs=_current_outs,
        runners_on=_current_obc != "000",
        obc=_current_obc,
        runner_1b_spd=_mgr_r1,
        runner_2b_spd=_mgr_r2,
        runner_3b_spd=_mgr_r3,
    )
    _if_in_checked = bool(st.session_state.get("pred_calc_if_in", False))

    _ifin_from_sheet = bool(st.session_state.get("pred_ifinfield_ranges"))
    _if_in_ranges = (
        st.session_state.get("pred_ifinfield_ranges")
        or utils.compute_at_bat_ranges(
            bunt=False, hit_and_run=False, infield_in=True, **_mgr_kwargs,
        )
    )
    _hnr_sheet_key = "pred_hnr_ifin_ranges" if _if_in_checked else "pred_hnr_ranges"
    _hnr_from_sheet = bool(st.session_state.get(_hnr_sheet_key))
    _hnr_ranges = (
        st.session_state.get(_hnr_sheet_key)
        or utils.compute_at_bat_ranges(
            bunt=False, hit_and_run=True, infield_in=_if_in_checked, **_mgr_kwargs,
        )
    )

    _steal_runners = st.session_state.get("steal_runner_data") or []
    if pred_mode == "Historical / Manual" and _current_obc != "000":
        _p_awr     = int(st.session_state.get("pred_calc_p_awr", 3))
        _c_eye     = int(st.session_state.get("pred_calc_c_eye", 3))
        _def_stat  = (_p_awr + _c_eye) / 2.0
        _steal_to  = {"1B": "2nd", "2B": "3rd", "3B": "home"}
        _base_bit  = {"3B": 0, "2B": 1, "1B": 2}
        _run_key   = {"3B": "pred_calc_3b", "2B": "pred_calc_2b", "1B": "pred_calc_1b"}
        _man_runners = []
        for _base in ("3B", "2B", "1B"):
            if _current_obc[_base_bit[_base]] == "1":
                _rname = st.session_state.get(_run_key[_base], "Empty")
                _rspd  = _stat(_pbyn.get(_rname, {}), "spd")
                _diff  = _rspd - _def_stat
                _tidx  = min(range(len(utils.STEAL_DIFFS)), key=lambda i: abs(utils.STEAL_DIFFS[i] - _diff))
                _man_runners.append({"base": _base, "safe_range": utils.STEAL_TABLE[_steal_to[_base]][_tidx]})
        _steal_runners = _man_runners
    # Default safe range: lead runner from sheet/manual, or fallback to 50
    _default_stealer = manager_calc.default_stealer(_current_obc, _steal_runners)
    _default_safe_rng = _default_stealer["safe_range"] if _default_stealer else 50

    # H&R valid with < 2 outs and runner on 1B, 2B, 1B+2B, or 1B+3B
    _HNR_VALID_OBCS = {"001", "010", "011", "101"}
    _has_hnr = _current_obc in _HNR_VALID_OBCS and _current_outs < 2 and bool(_steal_runners)
    if _has_hnr:
        # For OBC 101 (1B+3B), H&R steals with the 1B runner; all others use the lead runner
        _hnr_steal_runner = (
            next((r for r in _steal_runners if r["base"] == "1B"), None)
            if _current_obc == "101"
            else (_steal_runners[0] if _steal_runners else None)
        )
        _hnr_normal_rng = _hnr_steal_runner["safe_range"] if _hnr_steal_runner else 50
    else:
        _hnr_steal_runner = None
        _hnr_normal_rng   = 50

    # Infield In valid when runner on 3rd and fewer than 2 outs
    _has_if_in = _current_obc[0] == "1" and _current_outs < 2

    _wp_table_ready = utils.get_win_probability(1, 0, "000", 0) is not None

    _wp_for_state = manager_calc.wp_for_state

    def _calc_wp_after(ranges, remaining, batting_lead):
        return manager_calc.calc_wp_after(_run_lookup, ranges, _current_obc, _current_outs,
                                           remaining, batting_lead)

    def _calc_steal_wp_after(steal_ev_rng, remaining, batting_lead, stealer=None):
        return manager_calc.calc_steal_wp_after(_current_obc, _current_outs, steal_ev_rng,
                                                 remaining, batting_lead, stealer)

    def _calc_hnr_wp_after(hnr_ranges, hnr_k_steal_safe_rng, remaining, batting_lead, no_steal=False):
        return manager_calc.calc_hnr_wp_after(_run_lookup, _current_obc, _current_outs, hnr_ranges,
                                               hnr_k_steal_safe_rng, remaining, batting_lead, no_steal)

    @st.fragment
    def _manager_fragment():
        # Steal: sheet value drives the color bar; editable input drives the EV table
        _sheet_safe_rng = _default_safe_rng  # locked to sheet pull
        _steal_base = None                   # None = lead runner (every runner goes)
        if _steal_runners:
            _steal_opts = {
                f"{r['base']} (range: {r['safe_range']})": r
                for r in _steal_runners
            }
            _steal_sel = st.selectbox("Stealing runner", list(_steal_opts.keys()),
                                      index=_steal_runners.index(_default_stealer),
                                      key="mgr_steal_runner")
            _sheet_safe_rng = _steal_opts[_steal_sel]["safe_range"]
            _steal_base = _steal_opts[_steal_sel]["base"]

        _has_runners = _current_obc != "000" and bool(_steal_runners)

        if _has_runners:
            _steal_ev_rng = st.number_input(
                "Steal Safe Diff Range (for EV)", min_value=1, max_value=500,
                value=int(_sheet_safe_rng), step=1, key="mgr_steal_ev_range",
            )
        else:
            _steal_ev_rng = _sheet_safe_rng

        if _has_hnr:
            _hnr_no_steal = st.toggle(
                "H&R: No Steal", key="mgr_hnr_no_steal",
                help="On a K during the hit-and-run, score it as a plain K instead of splitting into "
                     "safe/caught-stealing - keeps the contact-play upside without pricing in the risk "
                     "of sending the runner on a swinging/called third strike.",
            )
        else:
            _hnr_no_steal = False

        # Read game state inputs set in Matchup Setup
        _mgr_inning     = int(st.session_state.get("mgr_inning", 1))
        _mgr_half       = str(st.session_state.get("mgr_half", "Top"))
        _mgr_away_score = int(st.session_state.get("mgr_away_score", 0))
        _mgr_home_score = int(st.session_state.get("mgr_home_score", 0))
        _mgr_remaining  = utils.remaining_half_innings(_mgr_inning, _mgr_half.lower(), utils.game_innings(st.session_state.get("mgr_league", "MLN")))
        _mgr_batting_lead = (
            _mgr_home_score - _mgr_away_score if _mgr_half == "Bottom"
            else _mgr_away_score - _mgr_home_score
        )
        if _wp_table_ready:
            _current_wp = utils.get_win_probability_interpolated(
                _mgr_remaining, _current_outs, _current_obc, _mgr_batting_lead
            ) or 0.5

        ev_swing, s_p1r, s_p2r, s_p3pr = _calc_ev_and_probs(result_ranges)
        ev_bunt,  b_p1r, b_p2r, b_p3pr = _calc_ev_and_probs(_bunt_ranges)
        if _has_runners:
            ev_steal, st_p1r, st_p2r, st_p3pr = _calc_steal_ev_and_probs(_steal_ev_rng, _steal_base)
        else:
            ev_steal = st_p1r = st_p2r = st_p3pr = None
        if _has_hnr:
            ev_hr, hr_p1r, hr_p2r, hr_p3pr = _calc_ev_hnr_and_probs(_hnr_ranges, _hnr_normal_rng, _hnr_no_steal)
        else:
            ev_hr = hr_p1r = hr_p2r = hr_p3pr = None
        if _has_if_in:
            ev_ifin, ii_p1r, ii_p2r, ii_p3pr = _calc_ev_and_probs(_if_in_ranges)
        else:
            ev_ifin = ii_p1r = ii_p2r = ii_p3pr = None

        # WP after each decision
        if _wp_table_ready:
            wp_swing = _calc_wp_after(result_ranges, _mgr_remaining, _mgr_batting_lead)
            wp_bunt  = _calc_wp_after(_bunt_ranges,  _mgr_remaining, _mgr_batting_lead)
            wp_steal = _calc_steal_wp_after(_steal_ev_rng, _mgr_remaining, _mgr_batting_lead, _steal_base) if _has_runners else None
            wp_hnr   = _calc_hnr_wp_after(_hnr_ranges, _hnr_normal_rng, _mgr_remaining, _mgr_batting_lead,
                                           _hnr_no_steal) if _has_hnr else None
            wp_ifin  = _calc_wp_after(_if_in_ranges, _mgr_remaining, _mgr_batting_lead) if _has_if_in else None
        else:
            wp_swing = wp_bunt = wp_steal = wp_hnr = wp_ifin = None

        # EV summary table
        _gs_col, _tbl_col = st.columns([1, 2])
        with _gs_col:
            if _wp_table_ready:
                st.caption(f"Current WP: {_current_wp * 100:.1f}%")
                _li = utils.compute_leverage(result_ranges, _mgr_remaining, _current_outs, _current_obc, _mgr_batting_lead)
                if _li is not None:
                    st.caption(f"Leverage: {_li:.2f}")
            st.caption(f"Baseline ER: {_current_er:.2f}")
        with _tbl_col:
            _decisions = ["Normal Swing", "Bunt"]
            _exp_runs  = [f"{ev_swing:.2f}", f"{ev_bunt:.2f}"]
            _p1r_col   = [f"{s_p1r*100:.1f}%", f"{b_p1r*100:.1f}%"]
            _p2r_col   = [f"{s_p2r*100:.1f}%", f"{b_p2r*100:.1f}%"]
            _p3pr_col  = [f"{s_p3pr*100:.1f}%", f"{b_p3pr*100:.1f}%"]
            _wp_col    = [f"{wp_swing*100:.1f}%" if wp_swing is not None else "-",
                          f"{wp_bunt*100:.1f}%"  if wp_bunt  is not None else "-"]
            if _has_runners:
                _decisions += ["Steal"]
                _exp_runs  += [f"{ev_steal:.2f}"]
                _p1r_col   += [f"{st_p1r*100:.1f}%"]
                _p2r_col   += [f"{st_p2r*100:.1f}%"]
                _p3pr_col  += [f"{st_p3pr*100:.1f}%"]
                _wp_col    += [f"{wp_steal*100:.1f}%" if wp_steal is not None else "-"]
            if _has_hnr:
                _decisions += ["Hit and Run (No Steal)" if _hnr_no_steal else "Hit and Run"]
                _exp_runs  += [f"{ev_hr:.2f}"]
                _p1r_col   += [f"{hr_p1r*100:.1f}%"]
                _p2r_col   += [f"{hr_p2r*100:.1f}%"]
                _p3pr_col  += [f"{hr_p3pr*100:.1f}%"]
                _wp_col    += [f"{wp_hnr*100:.1f}%" if wp_hnr is not None else "-"]
            if _has_if_in:
                _decisions += ["vs. Infield In"]
                _exp_runs  += [f"{ev_ifin:.2f}"]
                _p1r_col   += [f"{ii_p1r*100:.1f}%"]
                _p2r_col   += [f"{ii_p2r*100:.1f}%"]
                _p3pr_col  += [f"{ii_p3pr*100:.1f}%"]
                _wp_col    += [f"{wp_ifin*100:.1f}%" if wp_ifin is not None else "-"]

            _sandbox_ranges = st.session_state.get("pred_sandbox_ranges")
            _sandbox_diffs: list[str] = []
            if _sandbox_ranges:
                _sandbox_cmp_state = {
                    "pitcher": tab_p_pitcher, "batter": tab_b_batter, "catcher": tab_c_catcher,
                    "swing_type": st.session_state.get("pred_sheet_swing_type", "Normal Swing"),
                    "infield_in": st.session_state.get("pred_sheet_if_in", False),
                    "obc": _current_obc,
                    "sandbox_pitcher": st.session_state.get("pred_sandbox_pitcher"),
                    "sandbox_batter": st.session_state.get("pred_sandbox_batter"),
                    "sandbox_catcher": st.session_state.get("pred_sandbox_catcher"),
                    "sandbox_swing_type": st.session_state.get("pred_sandbox_swing_type"),
                    "sandbox_infield_in": st.session_state.get("pred_sandbox_infield_in"),
                    "sandbox_obc": st.session_state.get("pred_sandbox_obc"),
                    "steal_runners": _steal_runners,
                    "sandbox_steal_runners": st.session_state.get("pred_sandbox_steal_runners"),
                }
                _sandbox_diffs = manager_calc.compare_sandbox_inputs(_sandbox_cmp_state)
                if _sandbox_diffs:
                    _sandbox_obc = st.session_state.get("pred_sandbox_obc") or "000"
                    ev_sandbox, sb_p1r, sb_p2r, sb_p3pr = manager_calc.calc_ev_and_probs(
                        _run_lookup, _sandbox_ranges, _sandbox_obc, _current_outs)
                    wp_sandbox = (manager_calc.calc_wp_after(_run_lookup, _sandbox_ranges, _sandbox_obc,
                                  _current_outs, _mgr_remaining, _mgr_batting_lead) if _wp_table_ready else None)
                    _decisions += ["Sandbox *"]
                    _exp_runs  += [f"{ev_sandbox:.2f}"]
                    _p1r_col   += [f"{sb_p1r*100:.1f}%"]
                    _p2r_col   += [f"{sb_p2r*100:.1f}%"]
                    _p3pr_col  += [f"{sb_p3pr*100:.1f}%"]
                    _wp_col    += [f"{wp_sandbox*100:.1f}%" if wp_sandbox is not None else "-"]

            _tbl_data = {"Decision": _decisions}
            if _wp_table_ready:
                _tbl_data["Exp WP"] = _wp_col
            _tbl_data.update({
                "Exp Runs": _exp_runs,
                "P(1R)": _p1r_col,
                "P(2R)": _p2r_col,
                "P(3+R)": _p3pr_col,
            })
            st.dataframe(
                pd.DataFrame(_tbl_data),
                use_container_width=True, hide_index=True,
            )
            if _sandbox_diffs:
                st.caption(f"\\* Sandbox differs from Normal Swing: {', '.join(_sandbox_diffs)}")

        # Substitutions: every legal PH / PR / reliever / better-EYE catcher, scored with the sheet calculator
        # (substitutions.py). Live-sheet mode only - it reads the lineups and rosters off the selected game sheet.
        _sub_url = st.session_state.get("pred_sheet_sel")
        if pred_mode != "Historical / Manual" and _sub_url:
            with st.expander("Substitutions"):
                st.caption("Checks every legal pinch hitter, pinch runner, reliever and better-EYE catcher against the "
                           "current situation, one at a time. Bench = Active roster players who haven't appeared "
                           "(replaced players can't return); lineups must stay legal per rulebook Section 8.")
                if st.button("Analyze substitutions", key="mgr_sub_run"):
                    with st.spinner("Reading lineups and rosters, scoring substitutions..."):
                        _sub_game = next((g for g in all_games_meta if g.get("sheet_url") == _sub_url), {})
                        _sub_plays = db.get_plays_for_game(_sub_game["id"]) if _sub_game.get("id") else []
                        try:
                            st.session_state["mgr_sub_result"] = (_sub_url, substitutions.analyze_sheet(
                                _sub_url,
                                {"obc": _current_obc, "outs": _current_outs, "inning": _mgr_inning, "half": _mgr_half,
                                 "away_score": _mgr_away_score, "home_score": _mgr_home_score,
                                 "league": st.session_state.get("mgr_league", "MLN")},
                                _run_lookup, _sub_plays or [], bool(st.session_state.get("pred_calc_if_in", False))))
                        except Exception as _sub_err:
                            st.session_state["mgr_sub_result"] = (_sub_url, {"error": f"{type(_sub_err).__name__}: {_sub_err}"})
                _sub_saved = st.session_state.get("mgr_sub_result")
                if _sub_saved and _sub_saved[0] == _sub_url:
                    _sub_res = _sub_saved[1]
                    if _sub_res.get("error"):
                        st.warning(_sub_res["error"])
                    else:
                        _sb = _sub_res["baseline"]
                        st.caption(
                            f"Now: {_sb['pitcher']} vs {_sb['batter']} (C {_sb['catcher']}, EYE {_sb['catcher_eye']}) - "
                            f"best is {_sb['best']}"
                            + (f", Exp WP {_sb['exp_wp'] * 100:.1f}%" if _sb["exp_wp"] is not None else "")
                            + f", Exp Runs {_sb['exp_runs']:.2f}. Snapshot taken when you pressed Analyze.")
                        if _sub_res["verified"].get("detail"):
                            st.warning(_sub_res["verified"]["detail"])
                        for _n in _sub_res.get("notes", []):
                            st.caption(_n)
                        for _title, _key in ((f"Hitting - {_sub_res['teams']['batting']} batting", "hitting"),
                                             (f"Pitching - {_sub_res['teams']['fielding']}", "pitching"),
                                             (f"Catching - {_sub_res['teams']['fielding']}", "catching")):
                            st.markdown(f"**{_title}**")
                            if _key == "catching" and not _sb["runners"]:
                                st.caption("No runners on - catcher EYE only matters for steals and hit and run.")
                                continue
                            _srows = substitutions.sub_rows(_sub_res, _key)
                            if not _srows:
                                st.caption("No eligible bench options.")
                                continue
                            if not any(r["helps"] for r in _srows):
                                st.caption("None beats the current matchup - closest shown.")
                            st.dataframe(pd.DataFrame(_srows).drop(columns=["helps"]),
                                         use_container_width=True, hide_index=True)
                        st.caption("+ in the 'vs now' columns = helps the sub's own team. Single plate-appearance view: "
                                   "later at-bats, defense and bench depth are not valued.")

        _proposed  = st.number_input("Proposed Value", min_value=1, max_value=1000,
                                    value=500, step=1, key="mgr_proposed")
        _mgr_debug = st.toggle("Debug Info", key="mgr_debug")

        if _mgr_debug:
            _dbg_base_url = st.session_state.get("_dbg_base_url", "(not fetched yet)")
            _dbg_sheets   = st.session_state.get("_dbg_stadium_sheets", {})
            _dbg_sc_errs  = st.session_state.get("_dbg_scenario_errors", {})
            st.caption(f"Stadium lookup URL: `{_dbg_base_url}`")
            st.caption(f"Stadium sheet columns: `{_dbg_sheets}`")
            if _dbg_sc_errs:
                st.caption(f"Scenario fetch errors: `{_dbg_sc_errs}`")
            _, _swing_dbg = utils.compute_at_bat_ranges(
                bunt=False, hit_and_run=False, infield_in=False, _debug=True, **_mgr_kwargs,
            )
            _, _bunt_dbg = utils.compute_at_bat_ranges(
                bunt=True, hit_and_run=False, infield_in=False, _debug=True, **_mgr_kwargs,
            )
            _, _hnr_dbg = utils.compute_at_bat_ranges(
                bunt=False, hit_and_run=True,
                infield_in=bool(st.session_state.get("pred_calc_if_in", False)),
                _debug=True, **_mgr_kwargs,
            )
            _, _ifin_dbg = utils.compute_at_bat_ranges(
                bunt=False, hit_and_run=False, infield_in=True, _debug=True, **_mgr_kwargs,
            )
        else:
            _swing_dbg = _bunt_dbg = _hnr_dbg = _ifin_dbg = {}

        st.divider()

        _perf_mark("Manager: Normal Swing")
        st.subheader("Normal Swing")
        st.caption("Ranges: from stadium sheet")
        st.plotly_chart(utils.manager_color_bar(int(_proposed), result_ranges,
                        label="Swing", x_label="Swing Values"),
                        use_container_width=True, key="mgr_bar_swing")
        if _mgr_debug:
            _show_debug_panel(_swing_dbg, "Normal Swing")
        _show_outcome_grid(result_ranges, _current_obc, _current_outs, "grid_swing",
                           _mgr_remaining if _wp_table_ready else None, _mgr_batting_lead)

        st.divider()

        _perf_mark("Manager: Bunt")
        st.subheader("Bunt")
        st.caption("Ranges: from stadium sheet" if _bunt_from_sheet else "Ranges: no bunt sheet - using normal swing ranges")
        st.plotly_chart(utils.manager_color_bar(int(_proposed), _bunt_ranges,
                        label="Bunt", x_label="Bunt Values"),
                        use_container_width=True, key="mgr_bar_bunt")
        if _mgr_debug:
            _show_debug_panel(_bunt_dbg, "Bunt")
        _show_outcome_grid(_bunt_ranges, _current_obc, _current_outs, "grid_bunt",
                           _mgr_remaining if _wp_table_ready else None, _mgr_batting_lead)

        if _has_runners:
            st.divider()
            _perf_mark("Manager: Steal")
            st.subheader("Steal")
            st.caption(f"Color bar uses sheet safe range: {_sheet_safe_rng}")
            st.plotly_chart(utils.steal_color_bar(int(_proposed), int(_sheet_safe_rng),
                            label="Steal", x_label="Steal Values"),
                            use_container_width=True, key="mgr_bar_steal")
            _steal_ranges_for_grid = [
                ("Safe", 1, _sheet_safe_rng),
                ("Out",  _sheet_safe_rng + 1, 500),
            ]
            _show_outcome_grid(_steal_ranges_for_grid, _current_obc, _current_outs, "grid_steal",
                               _mgr_remaining if _wp_table_ready else None, _mgr_batting_lead,
                               stealer=_steal_base)

        if _has_hnr:
            st.divider()
            _perf_mark("Manager: Hit and Run")
            st.subheader("Hit and Run")
            st.caption("Ranges: from stadium sheet" if _hnr_from_sheet else "Ranges: calculated live")
            _hnr_base_lbl = _hnr_steal_runner["base"] if _hnr_steal_runner else "?"
            _orig_rng     = _hnr_steal_runner["safe_range"] if _hnr_steal_runner else "?"
            st.caption(f"K: {_hnr_base_lbl} runner steals at normal range {_orig_rng}")
            st.plotly_chart(utils.manager_color_bar(int(_proposed), _hnr_ranges,
                            label="Swing", x_label="Swing Values"),
                            use_container_width=True, key="mgr_bar_hr")
            if _mgr_debug:
                _show_debug_panel(_hnr_dbg, "Hit and Run")
            _show_hnr_outcome_grid(_hnr_ranges, _current_obc, _current_outs, _hnr_normal_rng,
                                   "grid_hr", _mgr_remaining if _wp_table_ready else None, _mgr_batting_lead)

        if _has_if_in:
            st.divider()
            _perf_mark("Manager: Infield In (opponent defensive option)")
            st.subheader("Infield In (opponent defensive option)")
            st.caption("Ranges: from stadium sheet" if _ifin_from_sheet else "Ranges: calculated live")
            st.caption("+20 to 1B, IF1B shifted to 1B, GORA disabled.")
            st.plotly_chart(utils.manager_color_bar(int(_proposed), _if_in_ranges,
                            label="Swing", x_label="Swing Values"),
                            use_container_width=True, key="mgr_bar_ifin")
            if _mgr_debug:
                _show_debug_panel(_ifin_dbg, "Infield In")
            _show_outcome_grid(_if_in_ranges, _current_obc, _current_outs, "grid_ifin",
                               _mgr_remaining if _wp_table_ready else None, _mgr_batting_lead)

    _manager_fragment()

_perf_mark("Manager: tail")
_perf_report()
