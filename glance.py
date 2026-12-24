"""At a Glance: the pitcher radials looked at most often, built once for both the Scouting page and the bot's /pitcher glance.

Columns are Pitches and Deltas, rows are the filters (all, after a similar previous value, after the same previous result,
the current game's leverage bucket), plus an unfiltered Shadow delta radial, the pitches thrown after an opponent swing near
the last one, and a bottom row of the zoom radials and a last-30-pitches trace. The filters fill
themselves in from the last play in df and the leverage passed in. Dot color is the PREVIOUS result, except in the after-same-result row, where every dot shares that previous
result and so the color is the result of the pitch itself. Radius is recency, as on every other radial.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

import utils

VALUE_WIDTH = 100          # total width of the "similar previous pitch" window
DELTA_WIDTH = 100          # total width of the "similar previous delta" window
SWING_WIDTH = 100          # total width of the "similar prior swing" window
TRACE_N = 30               # pitches on the trace panel
HEIGHT = 360               # px of one panel on the Scouting page
ZOOM_N = 15                # pitches / deltas in the zoom row
ZOOM_HEIGHT = 440
FIRST_FLAGS = {"app": ("is_fp_app", "First pitch of appearance"), "inn": ("is_fp_inn", "First pitch of inning")}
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


def upcoming_first(df: pd.DataFrame, game_id, inning, half) -> str | None:
    """What the coming pitch is for this pitcher in the live game: "app" (he has not thrown yet this game), "inn" (the
    half-inning has changed since his last pitch of it) or None. df is his history, game_id the live game's internal id."""
    if game_id is None or inning is None or not half or "game_id" not in df.columns:
        return None
    cur = df[df["game_id"] == game_id]
    if cur.empty:
        return "app"
    last = cur.sort_values("id").iloc[-1]
    same = (int(last["inning"]) == int(inning)) and str(last["half"]).lower()[:1] == str(half).lower()[:1]
    return None if same else "inn"


def historical_first(df: pd.DataFrame, play_id) -> str | None:
    """The same, for a historical play (the Scouting page's "as of this play" view): off the play's own first-pitch flags."""
    row = df[df["id"] == play_id] if "id" in df.columns else df.iloc[0:0]
    if row.empty:
        return None
    r = row.iloc[0]
    return "app" if bool(r.get("is_fp_app")) else ("inn" if bool(r.get("is_fp_inn")) else None)


def panels(df: pd.DataFrame, n: int = 50, implied: bool = False, leverage: float | None = None,
           level: str | None = None, value_width: int = VALUE_WIDTH, delta_width: int = DELTA_WIDTH,
           obr: dict | None = None, score_band: "list | None" = None, first: str | None = None) -> tuple[dict, dict]:
    """(context, {(kind, row_key): figure}) for kind "pitch" / "delta" (every row), "shadow", "pswing" (pitches after an
    opponent swing near the last one) and "trace" ("all" only), plus
    "zoom" "pitch" / "delta": the last ZOOM_N pitches / deltas joined in order, larger, on a backdrop colored from his
    whole history (not just those few dots).

    obr: optional {"obr_lo", "obr_hi", "sacf_lo", "sacf_hi"} (utils.obr_ring_bounds) - draws the proposed swing's OBR ring
    on every radial, translated into each one's own domain (delta radials: from the last pitch, shadow: from the last swing).
    score_band: optional utils.expected_swing_scores curve (1000 long) - the thin blue/white/red rim under the OBR outline.

    first: "app" when the coming pitch is the pitcher's first of the appearance, "inn" when it is the first of a half-inning
    (and not of the appearance) - adds ("fp", "pitch") / ("fp", "delta") radials of his history on that same kind of pitch,
    for the empty right-hand spots of the zoom row.

    The leverage row keeps pitches thrown in one of the pitch model's buckets (utils.LEVERAGE_BUCKET_EDGES): level
    ("low" / "med" / "high") if given, else the bucket of `leverage` (the current game's), else high.

    implied=True draws the delta and shadow radials as implied next pitches (last pitch + delta; for shadow, last swing +
    shadow delta), putting every radial on the same 1-1000 wheel."""
    base = utils.add_dot_color_columns(df, "result")      # must see the unfiltered history (previous-row columns)
    results = base["result"].dropna() if "result" in base.columns else []
    ctx = {
        "last_pitch": _last(base, "pitch"), "last_delta": _last(base, "pitch_circ_delta"),
        "last_swing": _last(base, "swing"),
        "last_result": utils.seq_result_category(results.iloc[-1]) if len(results) else None,
    }

    rings = {k: v for k, v in (obr or {}).items() if k in ("obr_lo", "obr_hi", "sacf_lo", "sacf_hi")}
    if score_band is not None:
        rings["score_band_scores"] = score_band
    ctx["level"] = level or (utils.leverage_level(leverage) if leverage is not None else "high")
    ctx["leverage"] = leverage
    idx = utils.LEVERAGE_LEVELS.index(ctx["level"])
    lev_lo = (0.0, *utils.LEVERAGE_BUCKET_EDGES)[idx]
    lev_hi = (*utils.LEVERAGE_BUCKET_EDGES, float("inf"))[idx]
    lo_edge, hi_edge = utils.LEVERAGE_BUCKET_EDGES
    lev_range = {"low": f"< {lo_edge:g}", "med": f"{lo_edge:g}-{hi_edge:g}", "high": f"{hi_edge:g}+"}[ctx["level"]]
    lev_label = f"{ctx['level'].title()} leverage ({lev_range})"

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
        if "_leverage" not in base.columns:
            return None
        return base[(base["_leverage"] >= lev_lo) & (base["_leverage"] < lev_hi)]


    labels = {
        ("pitch", "similar"): f"After {ctx['last_pitch']} (+/-{value_width // 2})",
        ("delta", "similar"): (f"After {ctx['last_delta']:+d} (+/-{delta_width // 2})"
                               if ctx["last_delta"] is not None else "After a similar delta"),
    }
    out = {}
    for kind, row in [(k, r) for r in ROW_KEYS for k in ("pitch", "delta")] + [("shadow", "all")]:
        label = labels.get((kind, row)) or {"all": "All", "result": f"After {ctx['last_result']}",
                                             "leverage": lev_label}[row]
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
                fig = utils.radial_recent_pitches_chart(df_f, n=n, value_col="pitch", color_by=color_by, **rings)
            else:
                value_col, anchor = (("pitch", ctx["last_pitch"]) if kind == "delta" else ("swing", ctx["last_swing"]))
                fig = utils.radial_recent_deltas_chart(df_f, n=n, delta_col=col, value_col=value_col,
                                                       center_on_prev=implied, anchor=anchor, color_by=color_by, **rings)
        out[(kind, row)] = _compact(fig, f"{name} - {label}", count)
    # the pitches he threw right after an opponent swing near the last one (the Context Filters' prior-swing radial)
    after, title, count = None, "Pitches - After a similar swing", 0
    if ctx["last_swing"] is not None:
        lo, hi = utils._centered_match_interval(ctx["last_swing"], SWING_WIDTH, domain_hi=1000, domain_lo=1)
        after = utils.filter_by_prior_context(base, prev_swing_bucket=(lo, hi))
        title = f"Pitches - After swing at {utils.fmt_bucket(lo, hi)}"
        count = min(n, int(after["pitch"].notna().sum()))
    out[("pswing", "all")] = _compact(
        utils.radial_recent_pitches_chart(after, n=n, value_col="pitch", color_by="result", **rings)
        if count else go.Figure(), title, count)
    out[("trace", "all")] = _trace(df)
    if first in FIRST_FLAGS:
        flag, what = FIRST_FLAGS[first]
        fp = base[base[flag].astype(bool)] if flag in base.columns else base.iloc[0:0]
        if first == "app" and not fp.empty:
            # A delta never crosses games in the data, so a first pitch has none - measure it from his last pitch of the
            # previous appearance instead, the same pitch the live radials' deltas start from.
            seq = base.sort_values("id")
            seq = seq[seq["pitch"].notna() & seq["swing"].notna()]
            prev = seq["pitch"].shift(1)
            seq = seq.assign(pitch_circ_delta=[utils.circular_signed_delta(int(p), int(c)) if pd.notna(p) else float("nan")
                                               for p, c in zip(prev, seq["pitch"])])
            fp = seq[seq[flag].astype(bool)]
        for kind, col in (("pitch", "pitch"), ("delta", "pitch_circ_delta")):
            count = min(n, int(fp[col].notna().sum())) if col in fp.columns else 0
            fig = go.Figure()
            if count:
                if kind == "pitch":
                    fig = utils.radial_recent_pitches_chart(fp, n=n, value_col="pitch", color_by="result", **rings)
                else:
                    fig = utils.radial_recent_deltas_chart(fp, n=n, delta_col=col, value_col="pitch", center_on_prev=implied,
                                                           anchor=ctx["last_pitch"], color_by="result", **rings)
            name = ("Pitches" if kind == "pitch" else "Deltas" + (" (implied)" if implied else ""))
            out[("fp", kind)] = _compact(fig, f"{name} - {what}", count)
            out[("fp", kind)].update_layout(height=ZOOM_HEIGHT)
    out[("zoom", "pitch")] = _zoom(utils.radial_recent_pitches_chart(
        base, n=ZOOM_N, value_col="pitch", color_by="result", connect=True, backdrop_df=base, **rings),
        f"Last {min(ZOOM_N, int(base['pitch'].notna().sum()))} pitches, in order")
    out[("zoom", "delta")] = _zoom(utils.radial_recent_deltas_chart(
        base, n=ZOOM_N, delta_col="pitch_circ_delta", value_col="pitch", center_on_prev=implied, anchor=ctx["last_pitch"],
        color_by="result", connect=True, backdrop_df=base, **rings),
        f"Last {min(ZOOM_N, int(base['pitch_circ_delta'].notna().sum()))} " + ("implied pitches" if implied else "deltas") + ", in order")
    return ctx, out


def _zoom(fig: go.Figure, title: str) -> go.Figure:
    """The zoom row's bigger radial: no colorbar, bigger dots, a one-line title."""
    if not fig.data:
        return _compact(fig, title, 0)
    for tr in fig.data:
        if tr.type == "scatterpolar" and "markers" in (tr.mode or ""):
            if tr.marker.showscale:
                tr.marker.showscale = False
            if tr.marker.size == 6.7:
                tr.marker.size = 12
    fig.update_layout(title=dict(text=title, x=0.5, xanchor="center", y=0.99, yanchor="top", font=dict(size=14)),
                      height=ZOOM_HEIGHT, margin=dict(l=30, r=30, t=44, b=18), showlegend=False)
    fig.update_polars(angularaxis=dict(tickfont=dict(size=11), ticklen=0))
    return fig


def _trace(df: pd.DataFrame) -> go.Figure:
    """The High / Low Streaks trace, sized for the zoom row and titled like the radials."""
    fig = utils.highlow_trace_chart(df, n=TRACE_N)
    if not fig.data:
        return _compact(fig, "Last pitches", 0)
    fig.update_layout(
        title=dict(text=f"Last {len(fig.data[-1].y)} pitches (dotted = new game)", x=0.5, xanchor="center", y=0.99,
                   yanchor="top", font=dict(size=13)),
        height=ZOOM_HEIGHT, margin=dict(l=34, r=10, t=40, b=24), showlegend=False,
    )
    fig.update_xaxes(title=None, zeroline=False)
    fig.update_yaxes(title=None)
    return fig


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
