"""Game Summary: what one pitcher has thrown, and what our hitters swung, over a single game - built once for the Scouting
page and the bot's /pitcher game.

Four radials, every dot of the game on each (oldest in the middle, newest on the rim): the pitches, our swings, the pitcher's
pitch-to-pitch deltas, and our team's estimated deltas (previous pitch -> the swing we took). Dots are colored by inning,
so the breaks between innings show up as color changes along the way. Two more radials pair the pitch with our swing (and
the pitch delta with our estimated delta) from the same plate appearance at one radius, joined by an arc.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

import glance
import utils


def games(df: pd.DataFrame) -> list[dict]:
    """The pitcher's games, newest first: {"game_id", "label", "pitches"}."""
    if df.empty or "game_id" not in df.columns:
        return []
    out = []
    for gid, g in df.dropna(subset=["game_id"]).groupby("game_id"):
        last = g.sort_values("id").iloc[-1]
        season = f"S{int(last['season'])} " if pd.notna(last.get("season")) else ""
        if pd.notna(last.get("session_number")):
            season += f"SN{int(last['session_number'])} "
        opp = _abbrev(last.get("off_team"), last.get("season"))
        out.append({"game_id": gid, "id": int(last["id"]), "pitches": int(g["pitch"].notna().sum()),
                    "label": season + (f"vs {opp}" if opp else "game")})
    return sorted(out, key=lambda r: r["id"], reverse=True)


def _abbrev(team, season) -> str:
    """The team's abbreviation that season (e.g. BBEG); falls back to the name if the lookup is unavailable."""
    if not isinstance(team, str) or not team:
        return ""
    try:
        import database
        for t in database.get_mln_teams_for_season(int(season)):
            if t["full_team"] == team:
                return t["abbrev"]
    except Exception:
        pass
    return team


def inning_key(present: list[int]) -> list[tuple[str, str]]:
    """(inning label, hex color) for the innings on the radials, in order."""
    return [(str(i), utils.inning_color(i)) for i in sorted(present)]


def _paired(g: pd.DataFrame, a_col: str, b_col: str, delta: bool, a_name: str, b_name: str) -> go.Figure:
    """One radial pairing two values from the same plate appearance: both sit at the same radius (the PA's order in the game,
    oldest in the middle) and an arc along the short way round joins them. a = filled circle, b = diamond, both in the
    inning's color. delta=False reads on the 1-1000 wheel, delta=True on the signed -500..+500 delta wheel."""
    d = g[g[a_col].notna() & g[b_col].notna()].sort_values("id")
    m = len(d)
    if not m:
        return go.Figure()
    scale = 180.0 / 500.0 if delta else 360.0 / 1000.0
    a_vals, b_vals = d[a_col].astype(int).tolist(), d[b_col].astype(int).tolist()
    th_a = [(v * scale) % 360.0 for v in a_vals]
    th_b = [(v * scale) % 360.0 for v in b_vals]
    inn = pd.to_numeric(d["inning"], errors="coerce").tolist()
    colors = [utils.inning_color(i) if pd.notna(i) else "#888888" for i in inn]
    fmt = (lambda v: f"{v:+d}") if delta else str
    hover = [f"PA {k + 1}, inning {'-' if pd.isna(i) else int(i)}<br>{a_name} {fmt(a)}<br>{b_name} {fmt(b)}"
             for k, (i, a, b) in enumerate(zip(inn, a_vals, b_vals))]
    r_max = m * 1.05 + 0.5
    fig = go.Figure()
    fig.add_trace(utils._slice_background_trace(th_a + th_b, r_max))
    for k in range(m):                                   # the arc, the short way round
        gap = ((th_b[k] - th_a[k] + 180.0) % 360.0) - 180.0
        steps = max(2, int(abs(gap) / 4))
        fig.add_trace(go.Scatterpolar(
            r=[k + 1] * (steps + 1), theta=[(th_a[k] + gap * j / steps) % 360.0 for j in range(steps + 1)],
            mode="lines", line=dict(color=colors[k], width=2.5), opacity=0.75, hoverinfo="skip", showlegend=False))
    for name, th, vals, symbol in ((a_name, th_a, a_vals, "circle"), (b_name, th_b, b_vals, "diamond")):
        fig.add_trace(go.Scatterpolar(
            r=list(range(1, m + 1)), theta=th, mode="markers", showlegend=False,
            marker=dict(size=8.5 if symbol == "circle" else 9.5, symbol=symbol, color=colors,
                        line=dict(color="rgba(40,40,40,0.8)", width=1)),
            text=hover, hoverinfo="text"))
    tickvals, ticktext = utils._delta_value_ticks() if delta else utils._pitch_value_ticks()
    fig.update_layout(
        polar=dict(hole=0.08,
                   angularaxis=dict(direction="clockwise", rotation=90, tickmode="array", tickvals=tickvals,
                                    ticktext=ticktext, gridcolor="rgba(128,128,128,0.3)"),
                   radialaxis=dict(showticklabels=False, ticks="", showline=False, range=[0, r_max],
                                   gridcolor="rgba(128,128,128,0.2)")),
        height=390, margin=dict(l=30, r=30, t=48, b=10), showlegend=False)
    return fig


def panels(df: pd.DataFrame, game_id) -> tuple[dict, dict]:
    """(context, {"pitch" | "swing" | "delta" | "est": figure}) for one game of this pitcher's plays. context carries the
    innings present and the pitch / swing counts."""
    g = utils.add_dot_color_columns(df[df["game_id"] == game_id], None)
    n = max(len(g), 1)
    inn = pd.to_numeric(g.loc[g["pitch"].notna(), "inning"], errors="coerce").dropna().astype(int)
    ctx = {"innings": sorted(set(inn)), "pitches": int(g["pitch"].notna().sum()), "swings": int(g["swing"].notna().sum())}
    figs = {
        "pitch": utils.radial_recent_pitches_chart(g, n=n, value_col="pitch", color_by="inning"),
        "swing": utils.radial_recent_pitches_chart(g, n=n, value_col="swing", color_by="inning"),
        "delta": utils.radial_recent_deltas_chart(g, n=n, delta_col="pitch_circ_delta", value_col="pitch",
                                                  color_by="inning"),
        "est": utils.radial_recent_deltas_chart(g, n=n, delta_col="pitch_est_delta_signed", value_col="pitch",
                                                color_by="inning"),
    }
    figs["pair"] = _paired(g, "pitch", "swing", False, "Pitch", "Swing")
    figs["pair_delta"] = _paired(g, "pitch_circ_delta", "pitch_est_delta_signed", True, "Pitch delta", "Our est. delta")
    counts = {"pair": len(g[g["pitch"].notna() & g["swing"].notna()]),
              "pair_delta": len(g[g["pitch_circ_delta"].notna() & g["pitch_est_delta_signed"].notna()]),
              "pitch": g["pitch"].notna().sum(), "swing": g["swing"].notna().sum(),
              "delta": g["pitch_circ_delta"].notna().sum(), "est": g["pitch_est_delta_signed"].notna().sum()}
    names = {"pitch": "Pitches", "swing": "Our swings", "delta": "Pitch deltas", "est": "Our estimated deltas",
             "pair": "Pitch \u25cf and our swing \u25c6",
             "pair_delta": "Pitch \u0394 \u25cf and our est. \u0394 \u25c6"}
    for k, fig in figs.items():
        figs[k] = glance._compact(fig if fig.data else go.Figure(), names[k], int(counts[k]))
    return ctx, figs
