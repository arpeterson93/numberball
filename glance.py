"""At a Glance: the pitcher radials looked at most often, built once for both the Scouting page and the bot's /pitcher glance.

Columns are Pitches and Deltas, rows are the filters (all, after a similar previous value, after the same previous result,
leverage at or above a threshold), plus one unfiltered Shadow delta radial. The filters fill themselves in from the last
play in df. Dot color is the PREVIOUS result, except in the after-same-result row, where every dot shares that previous
result and so the color is the result of the pitch itself. Radius is recency, as on every other radial.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

import utils

VALUE_WIDTH = 200          # total width of the "similar previous pitch" window
DELTA_WIDTH = 100          # total width of the "similar previous delta" window
LEVERAGE_THRESHOLD = 1.5
HEIGHT = 360               # px of one panel on the Scouting page
ROW_KEYS = ("all", "similar", "result", "leverage")
COLOR_NOTE = "Dot color = previous result (in the after-same-result charts: that pitch's own result). Outer = newest."


def color_key() -> list[tuple[str, str]]:
    """(result category, hex color), best result for the batter first."""
    return [(c, utils._COOLDOWN_CAT_COLORS[c]) for c in utils.SEQ_RESULT_CATEGORIES]


def _last(df: pd.DataFrame, col: str) -> int | None:
    if col not in df.columns:
        return None
    s = df[col].dropna()
    return int(s.iloc[-1]) if len(s) else None


def panels(df: pd.DataFrame, n: int = 50, implied: bool = False, leverage_threshold: float = LEVERAGE_THRESHOLD,
           value_width: int = VALUE_WIDTH, delta_width: int = DELTA_WIDTH) -> tuple[dict, dict]:
    """(context, {(kind, row_key): figure}) for kind "pitch" / "delta" (every row) and "shadow" ("all" only).

    implied=True draws the delta and shadow radials as implied next pitches (last pitch + delta; for shadow, last swing +
    shadow delta), putting every radial on the same 1-1000 wheel."""
    base = utils.add_dot_color_columns(df, "result")      # must see the unfiltered history (previous-row columns)
    results = base["result"].dropna() if "result" in base.columns else []
    ctx = {
        "last_pitch": _last(base, "pitch"), "last_delta": _last(base, "pitch_circ_delta"),
        "last_swing": _last(base, "swing"),
        "last_result": utils.seq_result_category(results.iloc[-1]) if len(results) else None,
    }

    def narrowed(kind: str, row: str) -> pd.DataFrame | None:
        if row == "all":
            return base
        if row == "similar":
            if kind == "pitch":
                if ctx["last_pitch"] is None:
                    return None
                return utils.filter_by_prior_context(base, prev_pitch_bucket=utils._centered_match_interval(
                    ctx["last_pitch"], value_width, domain_hi=1000, domain_lo=1))
            if ctx["last_delta"] is None:
                return None
            return utils.filter_by_prior_context(base, prev_delta_bucket=utils._centered_match_interval(
                ctx["last_delta"], delta_width, domain_hi=500, domain_lo=-500))
        if row == "result":
            if ctx["last_result"] is None:
                return None
            return utils.filter_by_prior_context(base, prev_result_cat=ctx["last_result"])
        return utils.filter_by_prior_context(base, leverage_bucket="high", leverage_threshold=leverage_threshold)

    labels = {
        ("pitch", "similar"): f"After {ctx['last_pitch']} (+/-{value_width // 2})",
        ("delta", "similar"): (f"After {ctx['last_delta']:+d} (+/-{delta_width // 2})"
                               if ctx["last_delta"] is not None else "After a similar delta"),
    }
    out = {}
    for kind, row in [(k, r) for r in ROW_KEYS for k in ("pitch", "delta")] + [("shadow", "all")]:
        label = labels.get((kind, row)) or {"all": "All", "result": f"After {ctx['last_result']}",
                                             "leverage": f"Leverage >= {leverage_threshold:g}"}[row]
        name = {"pitch": "Pitches", "delta": "Deltas", "shadow": "Shadow deltas"}[kind]
        if implied and kind != "pitch":
            name += " (implied)"
        df_f = narrowed(kind, row)
        color_by = "result_own" if row == "result" else "result"
        col = {"pitch": "pitch", "delta": "pitch_circ_delta", "shadow": "pitch_shadow_delta_signed"}[kind]
        count = min(n, int(df_f[col].notna().sum())) if (df_f is not None and col in df_f.columns) else 0
        fig = go.Figure()
        if count:
            if kind == "pitch":
                fig = utils.radial_recent_pitches_chart(df_f, n=n, value_col="pitch", color_by=color_by)
            else:
                value_col, anchor = (("pitch", ctx["last_pitch"]) if kind == "delta" else ("swing", ctx["last_swing"]))
                fig = utils.radial_recent_deltas_chart(df_f, n=n, delta_col=col, value_col=value_col,
                                                       center_on_prev=implied, anchor=anchor, color_by=color_by)
        out[(kind, row)] = _compact(fig, f"{name} - {label}", count)
    return ctx, out


def _compact(fig: go.Figure, title: str, count: int) -> go.Figure:
    """Small-multiple styling: no colorbar (one shared key instead), one-line title, margins just wide enough for the
    spoke labels so the wheel is as big as the cell allows."""
    for tr in fig.data:
        if tr.type == "scatterpolar" and tr.mode == "markers":
            if tr.marker.showscale:
                tr.marker.showscale = False
            if tr.marker.size == 6.7:
                tr.marker.size = 8
    if not fig.data:
        fig.add_annotation(text="No matching pitches", showarrow=False, xref="paper", yref="paper", x=0.5, y=0.5)
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False)
        fig.update_layout(plot_bgcolor="rgba(0,0,0,0)")
    fig.update_layout(
        title=dict(text=f"{title} ({count})", x=0.5, xanchor="center", y=0.99, yanchor="top", font=dict(size=13)),
        height=HEIGHT, margin=dict(l=24, r=24, t=40, b=18), showlegend=False,
    )
    fig.update_polars(angularaxis=dict(tickfont=dict(size=10), ticklen=0))
    return fig
