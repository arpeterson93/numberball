"""Discord bot exposing Numberball scouting charts as slash commands.

Single-channel bot. Player resolution for /pitcher, /batter, /catcher
commands follows this precedence, mirroring how the Streamlit app's "Fetch
Live Matchup" mode drives its dropdowns but still allows a manual override:

  1. An explicit `name:` on the command - always wins, and becomes the new
     fallback for that role.
  2. The active game - the one pinned with `/game set`, else the live Pioneers
     game found automatically (so a restart doesn't lose it) - re-read live off
     its Google Sheet on every call, since who's pitching/batting/catching
     changes play to play.
  3. The last name used for that role (plain globals - this bot lives in one
     channel, so there's no per-channel/per-user state to track).

Requires DISCORD_BOT_TOKEN, plus the SUPABASE_URL / SUPABASE_KEY env vars
database.py already reads for non-Streamlit (CLI) contexts. All of them can live
in the gitignored .env next to this file (loaded at startup; real env vars win).
"""
from __future__ import annotations

import asyncio
import io
import os
import time

import discord
from discord import app_commands
from discord.ext import commands

import bot_charts
import draft_order
import manager_calc
import substitutions
import swing_game
import scouting_data
import sync_plays
import utils

def _load_dotenv(path: str = ".env") -> None:
    """KEY=VALUE lines from a (gitignored) .env next to this file, so the token
    doesn't have to be re-set in every terminal. Real env vars win."""
    full = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if not os.path.exists(full):
        return
    for line in open(full, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
TOKEN = os.environ.get("DISCORD_BOT_TOKEN")
if not TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN is not set. Put DISCORD_BOT_TOKEN=... in a .env file next to "
                     "discord_bot.py (or set it in the environment).")
# Optional: set this to your test server's id for instant command sync while
# developing (global sync can take up to an hour to show up). Leave unset for
# the real deployment, where commands should be available in any server.
TEST_GUILD_ID = os.environ.get("DISCORD_GUILD_ID")

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)

ROLES = ("pitcher", "batter", "catcher")
# Read through scouting_data.fresh_plays (not the hour-cached load_*_plays): it keeps the history in memory and re-reads just
# the newest plays per command, so a scouting command sees whatever the last sync landed.
_LOADERS = {role: (lambda name, _r=role: scouting_data.fresh_plays(_r, name)) for role in ROLES}

_active_game_code: int | None = None   # pinned with /game set; None = follow the live Pioneers game
_auto_game: dict = {"at": 0.0, "code": None}
_AUTO_GAME_TTL = 60   # seconds a live-game lookup is reused


def _active_game() -> int | None:
    """The game scouting commands tie to: the one pinned with /game set, else the live Pioneers game (the same lookup PioBall
    uses, cached briefly), so a bot restart doesn't lose it. None when neither exists. Blocking: call off the event loop."""
    if _active_game_code is not None:
        return _active_game_code
    now = time.time()
    if now - _auto_game["at"] > _AUTO_GAME_TTL:
        code = None
        try:
            g = swing_game.find_live_game()
            code = int(g["game_code"]) if g else None
        except Exception as e:
            print(f"live game lookup failed: {e!r}")
        _auto_game.update(at=now, code=code)
    return _auto_game["code"]


_last_player: dict[str, str | None] = {r: None for r in ROLES}
_last_hot_zone = {"init_bucket": bot_charts.HOT_ZONE_DEFAULT_BUCKET,
                   "follow_bucket": bot_charts.HOT_ZONE_DEFAULT_BUCKET}


def _write_png(fig, buf) -> None:
    if getattr(fig, "frames", None):
        # an animated radial (bot_charts.*_radial_anim): the bytes are an animated GIF, not a PNG
        buf.write(bot_charts.radial_gif_bytes(fig))
        return
    with bot_charts.KALEIDO_LOCK:
        _write_png_locked(fig, buf)


def _write_png_locked(fig, buf) -> None:
    bot_charts.apply_dark_theme(fig)
    # fig.layout.width/height (set via update_layout) are silently ignored by
    # write_image unless passed explicitly here - without this, every figure
    # renders at kaleido's fixed default canvas regardless of what the chart
    # actually needs (most charts don't set an explicit size, so this only
    # changes behavior for ones that do, like the Manager strategy table).
    width, height = fig.layout.width, fig.layout.height
    if width and height:
        fig.write_image(buf, format="png", scale=2, width=width, height=height)
    else:
        fig.write_image(buf, format="png", scale=2)


def _player_header(player: str, df) -> str:
    """"**Name** · Last Pitch: x · Last Swing: y" - the most recent recorded
    pitch and swing in the loaded history, so it's visible at a glance
    whether the latest plays have synced to Supabase. Each is the last
    NON-null value in id order (a play can have a pitch recorded before its
    swing is). Reflects the plays table as of the last sync (the loaders re-read the newest plays each command)."""
    parts = [f"**{player}**"]
    try:
        ordered = df.sort_values("id") if "id" in df.columns else df
        for label, col in (("Last Pitch", "pitch"), ("Last Swing", "swing")):
            vals = ordered[col].dropna() if col in ordered.columns else []
            parts.append(f"{label}: {int(vals.iloc[-1])}" if len(vals) else f"{label}: -")
    except Exception:
        return f"**{player}**"
    return " · ".join(parts)


async def _player_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    current = current.lower()
    matches = [n for n in scouting_data.all_player_names() if current in n.lower()]
    return [app_commands.Choice(name=n, value=n) for n in matches[:25]]


async def _run_chart_command(interaction: discord.Interaction, role: str, name: str | None,
                              builder, filename: str, already_deferred: bool = False,
                              **builder_kwargs) -> None:
    if not already_deferred:
        await interaction.response.defer()

    def _resolve_and_build():
        player = name or _last_player[role]
        gid = _active_game()
        if not name and gid is not None:
            live_name = scouting_data.resolve_game_roles(gid).get(role)
            if live_name:
                player = live_name
        if not player:
            return "no_player", None
        _last_player[role] = player

        df = _LOADERS[role](player)
        if df.empty:
            return "no_data", player
        fig = builder(df, **builder_kwargs)
        note = None
        if isinstance(fig, tuple):  # a builder may return (figure, one-line note for the message)
            fig, note = fig
        if fig is None:
            return "no_figs", player
        buf = io.BytesIO()
        _write_png(fig, buf)
        buf.seek(0)
        return "ok", (_player_header(player, df) + (f"\n{note}" if note else ""), buf)

    status, payload = await asyncio.to_thread(_resolve_and_build)
    if status == "no_figs":
        await interaction.followup.send(f"Not enough data for **{payload}**.", ephemeral=True)
        return
    if status == "no_player":
        await interaction.followup.send(
            f"No {role} specified yet - include `name:`, or set an active game with `/game set`.", ephemeral=True)
        return
    if status == "no_data":
        await interaction.followup.send(f"No plays found for **{payload}**.", ephemeral=True)
        return
    player, buf = payload
    await interaction.followup.send(content=player, file=discord.File(buf, filename=filename))


async def _run_multi_chart_command(interaction: discord.Interaction, role: str, name: str | None,
                                    builder, already_deferred: bool = False, separate: bool = False, **builder_kwargs) -> None:
    """Like _run_chart_command, but builder returns {filename: fig|PNG BytesIO|None} and every
    non-None entry is sent as a separate attachment in one message. separate=True posts one message
    per image instead, so each shows full width on a phone."""
    if not already_deferred:
        await interaction.response.defer()

    def _resolve_and_build():
        player = name or _last_player[role]
        gid = _active_game()
        if not name and gid is not None:
            live_name = scouting_data.resolve_game_roles(gid).get(role)
            if live_name:
                player = live_name
        if not player:
            return "no_player", None
        _last_player[role] = player

        df = _LOADERS[role](player)
        if df.empty:
            return "no_data", player
        figs = builder(df, **builder_kwargs)
        files = []
        for fname, fig in (figs or {}).items():
            if fig is None:
                continue
            if isinstance(fig, io.BytesIO):
                buf = fig
            else:
                buf = io.BytesIO()
                _write_png(fig, buf)
                buf.seek(0)
            files.append((fname, buf))
        if not files:
            return "no_figs", player
        return "ok", (_player_header(player, df), files)

    status, payload = await asyncio.to_thread(_resolve_and_build)
    if status == "no_player":
        await interaction.followup.send(
            f"No {role} specified yet - include `name:`, or set an active game with `/game set`.", ephemeral=True)
        return
    if status == "no_data":
        await interaction.followup.send(f"No plays found for **{payload}**.", ephemeral=True)
        return
    if status == "no_figs":
        await interaction.followup.send(f"Not enough data for **{payload}**.", ephemeral=True)
        return
    player, files = payload
    discord_files = [discord.File(buf, filename=fname) for fname, buf in files]
    if separate:
        for i, f in enumerate(discord_files):
            await interaction.followup.send(content=player if i == 0 else "", file=f)
        return
    await interaction.followup.send(content=player, files=discord_files)


def _game_leverage(game_code: int) -> float | None:
    """Leverage entering the live game's next play - the same state-only estimate the pitch model buckets history with."""
    state = scouting_data.resolve_game_state(game_code)
    if not state:
        return None
    half = str(state["half"]).lower()
    lead = state["home_score"] - state["away_score"]
    return utils.compute_leverage_re24(
        utils.remaining_half_innings(int(state["inning"]), half, utils.game_innings(state["league"])),
        int(state["outs"]), str(state["obc"]), lead if half == "bottom" else -lead)


def _live_first_state(game_code: int) -> dict | None:
    """The live game's id, inning/half and current pitcher - what /pitcher glance needs to tell whether the coming pitch is
    the pitcher's first of the appearance or of a half-inning."""
    state = scouting_data.resolve_game_state(game_code)
    if not state:
        return None
    return {"game_id": state.get("game_id"), "inning": state.get("inning"), "half": state.get("half"),
            "pitcher": state.get("pitcher")}


_SACF_EXTRA = frozenset({"SacF", "DSacF", "GORA"})


def _resolve_result_ranges(game_code: int | None, swing_type: str) -> list:
    """Normal/bunt result ranges for a swing-value-dependent chart - from a
    live game's sheet when game_code is given (falling back to the active
    game set via /game set when it isn't), else utils.RESULT_RANGES (the
    generic default, what swing_predictor_chart itself falls back to)."""
    game_code = game_code if game_code is not None else _active_game()
    if game_code is None:
        return utils.RESULT_RANGES
    state = scouting_data.resolve_game_state(game_code)
    if swing_type == "Bunt":
        return state.get("bunt_ranges") or state.get("result_ranges") or utils.RESULT_RANGES
    return state.get("result_ranges") or utils.RESULT_RANGES


def _live_ctx_from_game_code(game_code: int | None) -> dict:
    """live_inning/live_half/live_outs/live_obc/live_away_score/live_home_score
    kwargs for bot_charts' pitch-likelihood functions, from a live game's
    current state (same fields pages/2_Scouting.py's own Context Filters
    section reads for its live Leverage caption) - falls back to the active
    game set via /game set when game_code isn't given; {} (leverage sits
    out, same as the Streamlit page with no matchup loaded) when neither is
    set, or the game has no sheet on file."""
    game_code = game_code if game_code is not None else _active_game()
    if game_code is None:
        return {}
    state = scouting_data.resolve_game_state(game_code)
    if not state:
        return {}
    return dict(
        live_inning=state.get("inning"), live_half=state.get("half"),
        live_outs=state.get("outs"), live_obc=state.get("obc"),
        live_away_score=state.get("away_score"), live_home_score=state.get("home_score"),
    )


async def _resolve_obr(swing_value: int | None, swing_type: str, extend_sacf: bool,
                        game_code: int | None) -> tuple[tuple[int, int] | None, tuple[int, int] | None, dict | None]:
    """(obr, sacf) pitch-domain bounds for the radial ring overlays. sacf is
    the wider Sac Fly/DSacF range as its own ring, independent of
    extend_sacf (which folds SacF into the core obr band instead) - None
    whenever it wouldn't add anything beyond what obr already covers."""
    if swing_value is None:
        return None, None, None

    def _work():
        ranges = _resolve_result_ranges(game_code, swing_type)
        extra = _SACF_EXTRA if extend_sacf else frozenset()
        obr = bot_charts.obr_bounds(swing_value, ranges, extra)
        obr_radius = max((hi for r, _lo, hi in ranges if r in (utils._OBR | extra)), default=0)
        sacf = bot_charts.sacf_bounds(swing_value, ranges, obr_radius)
        # the rim under the OBR outline: expected OBP at every spot, from the model's prediction (live game state if set)
        return obr, sacf, {"ranges": ranges, "metric": "obp", "live_ctx": _live_ctx_from_game_code(game_code)}

    return await asyncio.to_thread(_work)


_swing_type_choices = [app_commands.Choice(name="Normal Swing", value="Normal Swing"),
                        app_commands.Choice(name="Bunt", value="Bunt")]
_metric_choices = [app_commands.Choice(name="OBP", value="obp"), app_commands.Choice(name="SLG", value="slg")]
_GAME_CODE_RANGES_DESCRIBE = ("Game to pull live ranges from (defaults to the active game set via "
                              "/game set, else the generic ranges table)")
_OBR_DESCRIBE = dict(
    swing_value="Proposed swing - overlays the On-Base Range on the radial as a gray band",
    swing_type="Which ranges table to use for the OBR (default: Normal Swing)",
    extend_sacf="Include SacF/DSacF/GORA in the OBR band",
    game_code=_GAME_CODE_RANGES_DESCRIBE,
)


def _radial_context_kwargs(prev_value, value_width, default_width, result_cat, leverage,
                            leverage_threshold, first_pitch_appearance, first_pitch_inning,
                            base_out=None, base_out_threshold=1.5) -> dict:
    return dict(
        prev_value=prev_value, value_width=value_width or default_width,
        result_cat=result_cat, leverage=leverage, leverage_threshold=leverage_threshold,
        base_out=base_out, base_out_threshold=base_out_threshold,
        first_pitch_appearance=first_pitch_appearance, first_pitch_inning=first_pitch_inning,
    )


_value_bucket_choices = [app_commands.Choice(name=str(v), value=v) for v in bot_charts.VALUE_BUCKET_CHOICES]
_delta_bucket_choices = [app_commands.Choice(name=str(v), value=v) for v in bot_charts.DELTA_BUCKET_CHOICES]
_hot_zone_choices = [app_commands.Choice(name=str(v), value=v) for v in bot_charts.HOT_ZONE_BUCKET_CHOICES]
_seq_result_choices = [app_commands.Choice(name=c, value=c) for c in utils.SEQ_RESULT_FILTER_OPTIONS]
_steal_result_choices = [app_commands.Choice(name=c, value=c) for c in utils.STEAL_RESULT_CATEGORIES]
_leverage_choices = [app_commands.Choice(name="Low (< threshold)", value="low"),
                      app_commands.Choice(name="High (>= threshold)", value="high")]

_base_out_choices = [app_commands.Choice(name="Low (< threshold)", value="low"),
                      app_commands.Choice(name="High (>= threshold)", value="high")]
# Pitcher radials only (the catcher commands share _CONTEXT_DESCRIBE and have no base-out filter).
_BASE_OUT_DESCRIBE = dict(
    base_out="Filter: base-out leverage (outs + runners only, ignores inning and score)",
    base_out_threshold="Base-out leverage threshold (default 1.5; 1.0 = average state)",
)

_NAME_HELP = "Name (defaults to the active game's {role}, or the last one used)"
_CONTEXT_DESCRIBE = dict(
    prev_value="Filter: previous value", value_width="Bucket width around the previous value",
    result_cat="Filter: previous result category", leverage="Filter: previous play's leverage",
    leverage_threshold="Leverage threshold (default 1.5)",
    first_pitch_appearance="Filter: only the 1st of the appearance",
    first_pitch_inning="Filter: only the 1st of the half-inning",
)

_ANIMATE_DESCRIBE = dict(
    animate="Send an animated GIF instead: the last N points arrive oldest to newest (default: static image)",
)

pitcher_group = app_commands.Group(name="pitcher", description="Pitcher scouting charts")
pitcher_radial_group = app_commands.Group(name="pitcher-radial", description="Pitcher radial charts - pitches & deltas")
pitcher_radial_adv_group = app_commands.Group(name="pitcher-radial-adv",
                                               description="Pitcher radial charts - delta-squared & combined")
pitcher_analysis_group = app_commands.Group(name="pitcher-analysis",
                                             description="Pitcher heatmaps, swing & result analysis")
pitcher_likelihood_group = app_commands.Group(
    name="pitcher-likelihood",
    description="Pitch-likelihood model - swing scoring, breakdown, and backtest")
batter_group = app_commands.Group(name="batter", description="Batter scouting charts")
catcher_group = app_commands.Group(name="catcher", description="Catcher scouting charts")
catcher_radial_group = app_commands.Group(name="catcher-radial", description="Catcher radial charts - throws & deltas")
game_group = app_commands.Group(name="game", description="Tie scouting commands to a live game's active players")
manager_group = app_commands.Group(name="manager", description="Manager decision-support tools")
matchup_group = app_commands.Group(name="matchup", description="Matchup tools - result ranges from player ratings")
league_group = app_commands.Group(name="league", description="League-wide tools")


# Discord caps a top-level command's serialized definition (name/description/
# options/choices, all subcommands included) at 8000 characters. /pitcher and
# /catcher had grown past that with their full set of radial/heatmap/analysis
# subcommands, so those are split out into sibling top-level groups above.


# ── pitcher ──────────────────────────────────────────────────────────────────

@pitcher_group.command(name="hotzone", description="Hot zone pitch matrix")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"),
                        init_bucket="Initial pitch bucket size (defaults to the last one used)",
                        follow_bucket="Following pitch bucket size (defaults to the last one used)")
@app_commands.choices(init_bucket=_hot_zone_choices, follow_bucket=_hot_zone_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_hotzone(interaction: discord.Interaction, name: str | None = None,
                           init_bucket: int | None = None, follow_bucket: int | None = None) -> None:
    if init_bucket is not None:
        _last_hot_zone["init_bucket"] = init_bucket
    if follow_bucket is not None:
        _last_hot_zone["follow_bucket"] = follow_bucket
    await _run_chart_command(interaction, "pitcher", name, bot_charts.hot_zone_fig, "hotzone.png", **_last_hot_zone)


@pitcher_group.command(name="zones", description="Pitch zone frequency")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_zones(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.zone_polar_fig, "zones.png")


@pitcher_group.command(name="shadow", description="Shadow |delta| vs prior diff")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_shadow(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.shadow_delta_fig, "shadow.png")


@pitcher_group.command(name="shadow-result", description="Shadow |delta| vs prior result")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_shadow_result(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.shadow_delta_result_fig, "shadow_result.png")


@pitcher_group.command(name="game", description="One game: the pitches, our swings, pitch deltas and our estimated deltas, by inning")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"),
                        game_code="Game to show (default: the pitcher's most recent game)")
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_game(interaction: discord.Interaction, name: str | None = None, game_code: int | None = None) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.game_summary_images, game_code=game_code)


@pitcher_group.command(name="glance", description="Your go-to radials on one page: pitches and deltas by filter")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"),
                        implied="Show deltas as implied next pitches (last pitch + delta)",
                        leverage="Leverage row bucket (default: the current game's)",
                        game_code="Game whose leverage to use (defaults to the active game set via /game set)",
                        value_width="Window around the last pitch (default 100)",
                        delta_width="Window around the last delta (default 100)",
                        layout="One wide sheet (default) or phone-sized images")
@app_commands.choices(value_width=_value_bucket_choices, delta_width=_delta_bucket_choices,
                       layout=[app_commands.Choice(name="One sheet", value="sheet"),
                               app_commands.Choice(name="Phone (3 images)", value="phone")],
                       leverage=[app_commands.Choice(name="Low (under 0.5)", value="low"),
                                 app_commands.Choice(name="Med (0.5 to 1.0)", value="med"),
                                 app_commands.Choice(name="High (1.0 and up)", value="high")])
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_glance(interaction: discord.Interaction, name: str | None = None, implied: bool = False,
                          leverage: str | None = None, value_width: int | None = None,
                          delta_width: int | None = None, layout: str = "sheet", game_code: int | None = None) -> None:
    await interaction.response.defer()
    gid = game_code if game_code is not None else await asyncio.to_thread(_active_game)
    now = await asyncio.to_thread(_game_leverage, gid) if leverage is None and gid is not None else None
    live = await asyncio.to_thread(_live_first_state, gid) if gid is not None else None
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.glance_images, separate=True,
                                    already_deferred=True, implied=implied, leverage=now, level=leverage,
                                    value_width=value_width, delta_width=delta_width, layout=layout, live=live)


@pitcher_radial_group.command(name="pitches", description="Recent pitches, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent pitches to show",
                        **_CONTEXT_DESCRIBE, **_BASE_OUT_DESCRIBE, **_OBR_DESCRIBE, **_ANIMATE_DESCRIBE)
@app_commands.choices(value_width=_value_bucket_choices, result_cat=_seq_result_choices, leverage=_leverage_choices,
                       base_out=_base_out_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_radial_pitches(interaction: discord.Interaction, name: str | None = None,
                                  n: int = bot_charts.RADIAL_DEFAULT_N, prev_value: int | None = None,
                                  value_width: int | None = None, result_cat: str | None = None,
                                  leverage: str | None = None, leverage_threshold: float = 1.5, base_out: str | None = None,
                                  base_out_threshold: float = 1.5,
                                  first_pitch_appearance: bool = False, first_pitch_inning: bool = False,
                                  swing_value: int | None = None, swing_type: str = "Normal Swing",
                                  extend_sacf: bool = False, game_code: int | None = None, animate: bool = False) -> None:
    await interaction.response.defer()
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.VALUE_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning,
                                  base_out, base_out_threshold)
    obr, sacf, band = await _resolve_obr(swing_value, swing_type, extend_sacf, game_code)
    await _run_chart_command(interaction, "pitcher", name, (bot_charts.pitches_radial_anim if animate else bot_charts.pitches_radial_fig),
                              ("pitches_radial.gif" if animate else "pitches_radial.png"), already_deferred=True, n=n, obr=obr, sacf=sacf, band=band, **ctx)


@pitcher_radial_group.command(name="deltas", description="Recent pitch deltas, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent deltas to show",
                        center_on_prev="Map each delta onto the last actual pitch (implied next pitch)",
                        **_CONTEXT_DESCRIBE, **_BASE_OUT_DESCRIBE, **_OBR_DESCRIBE, **_ANIMATE_DESCRIBE)
@app_commands.choices(value_width=_delta_bucket_choices, result_cat=_seq_result_choices, leverage=_leverage_choices,
                       base_out=_base_out_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_radial_deltas(interaction: discord.Interaction, name: str | None = None,
                                 n: int = bot_charts.RADIAL_DEFAULT_N, center_on_prev: bool = False,
                                 prev_value: int | None = None, value_width: int | None = None,
                                 result_cat: str | None = None, leverage: str | None = None,
                                 leverage_threshold: float = 1.5, base_out: str | None = None,
                                  base_out_threshold: float = 1.5, first_pitch_appearance: bool = False,
                                 first_pitch_inning: bool = False, swing_value: int | None = None,
                                 swing_type: str = "Normal Swing", extend_sacf: bool = False,
                                 game_code: int | None = None, animate: bool = False) -> None:
    await interaction.response.defer()
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.DELTA_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning,
                                  base_out, base_out_threshold)
    obr, sacf, band = await _resolve_obr(swing_value, swing_type, extend_sacf, game_code)
    await _run_chart_command(interaction, "pitcher", name, (bot_charts.deltas_radial_anim if animate else bot_charts.deltas_radial_fig),
                              ("deltas_radial.gif" if animate else "deltas_radial.png"), already_deferred=True, n=n,
                              center_on_prev=center_on_prev, obr=obr, sacf=sacf, band=band, **ctx)


@pitcher_radial_group.command(name="shadow-delta", description="Recent shadow deltas (vs prior swing), radial view")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent shadow deltas to show",
                        center_on_prev="Map each shadow delta onto the batter's last actual swing "
                                       "(implied next pitch)",
                        **_CONTEXT_DESCRIBE, **_BASE_OUT_DESCRIBE, **_OBR_DESCRIBE, **_ANIMATE_DESCRIBE)
@app_commands.choices(value_width=_delta_bucket_choices, result_cat=_seq_result_choices, leverage=_leverage_choices,
                       base_out=_base_out_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_radial_shadow_delta(interaction: discord.Interaction, name: str | None = None,
                                       n: int = bot_charts.RADIAL_DEFAULT_N, center_on_prev: bool = False,
                                       prev_value: int | None = None, value_width: int | None = None,
                                       result_cat: str | None = None, leverage: str | None = None,
                                       leverage_threshold: float = 1.5, base_out: str | None = None,
                                  base_out_threshold: float = 1.5, first_pitch_appearance: bool = False,
                                       first_pitch_inning: bool = False, swing_value: int | None = None,
                                       swing_type: str = "Normal Swing", extend_sacf: bool = False,
                                       game_code: int | None = None, animate: bool = False) -> None:
    await interaction.response.defer()
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.DELTA_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning,
                                  base_out, base_out_threshold)
    obr, sacf, band = await _resolve_obr(swing_value, swing_type, extend_sacf, game_code)
    await _run_chart_command(interaction, "pitcher", name, (bot_charts.shadow_delta_radial_anim if animate else bot_charts.shadow_delta_radial_fig),
                              ("shadow_delta_radial.gif" if animate else "shadow_delta_radial.png"), already_deferred=True, n=n,
                              center_on_prev=center_on_prev, obr=obr, sacf=sacf, band=band, **ctx)


@pitcher_radial_adv_group.command(name="delta2", description="Recent pitch delta-squareds, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent delta-squareds to show",
                        center_on_prev="Map each delta-squared onto the last actual pitch (implied next pitch)",
                        **_CONTEXT_DESCRIBE, **_BASE_OUT_DESCRIBE, **_OBR_DESCRIBE, **_ANIMATE_DESCRIBE)
@app_commands.choices(value_width=_delta_bucket_choices, result_cat=_seq_result_choices, leverage=_leverage_choices,
                       base_out=_base_out_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_radial_delta2(interaction: discord.Interaction, name: str | None = None,
                                 n: int = bot_charts.RADIAL_DEFAULT_N, center_on_prev: bool = False,
                                 prev_value: int | None = None, value_width: int | None = None,
                                 result_cat: str | None = None, leverage: str | None = None,
                                 leverage_threshold: float = 1.5, base_out: str | None = None,
                                  base_out_threshold: float = 1.5, first_pitch_appearance: bool = False,
                                 first_pitch_inning: bool = False, swing_value: int | None = None,
                                 swing_type: str = "Normal Swing", extend_sacf: bool = False,
                                 game_code: int | None = None, animate: bool = False) -> None:
    await interaction.response.defer()
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.DELTA_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning,
                                  base_out, base_out_threshold)
    obr, sacf, band = await _resolve_obr(swing_value, swing_type, extend_sacf, game_code)
    await _run_chart_command(interaction, "pitcher", name, (bot_charts.delta2_radial_anim if animate else bot_charts.delta2_radial_fig),
                              ("delta2_radial.gif" if animate else "delta2_radial.png"), already_deferred=True, n=n,
                              center_on_prev=center_on_prev, obr=obr, sacf=sacf, band=band, **ctx)


@pitcher_radial_adv_group.command(name="combined", description="Pitches + deltas overlaid, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent points to show",
                        include_delta2="Also overlay implied-delta-squared points", **_CONTEXT_DESCRIBE, **_BASE_OUT_DESCRIBE,
                        **_OBR_DESCRIBE, **_ANIMATE_DESCRIBE)
@app_commands.choices(value_width=_value_bucket_choices, result_cat=_seq_result_choices, leverage=_leverage_choices,
                       base_out=_base_out_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_radial_combined(interaction: discord.Interaction, name: str | None = None,
                                   n: int = bot_charts.RADIAL_DEFAULT_N, include_delta2: bool = False,
                                   prev_value: int | None = None, value_width: int | None = None,
                                   result_cat: str | None = None, leverage: str | None = None,
                                   leverage_threshold: float = 1.5, base_out: str | None = None,
                                  base_out_threshold: float = 1.5, first_pitch_appearance: bool = False,
                                   first_pitch_inning: bool = False, swing_value: int | None = None,
                                   swing_type: str = "Normal Swing", extend_sacf: bool = False,
                                   game_code: int | None = None, animate: bool = False) -> None:
    await interaction.response.defer()
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.VALUE_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning,
                                  base_out, base_out_threshold)
    obr, sacf, band = await _resolve_obr(swing_value, swing_type, extend_sacf, game_code)
    await _run_chart_command(interaction, "pitcher", name, (bot_charts.combined_radial_anim if animate else bot_charts.combined_radial_fig),
                              ("combined_radial.gif" if animate else "combined_radial.png"), already_deferred=True, n=n,
                              include_delta2=include_delta2, obr=obr, sacf=sacf, band=band, **ctx)


@pitcher_group.command(name="lastn", description="Last N pitches, combined chart")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), n="How many recent pitches to show",
                        show_swings="Also show the batter's swing values (default: pitches only)",
                        swing_offset="Shift swing markers right by one AB",
                        est_delta_overlay="Overlay the batter's estimated delta vs. prior pitch",
                        model_swings="Overlay each pitch's own combined pitch-likelihood model "
                                     "best swing (FFT-optimal, same definition the Streamlit app's "
                                     "Suggested-Swing Backtest uses for its 'combined' row)",
                        metric="Score the model swing overlay optimizes for",
                        swing_type="Ranges table the model swing overlay scores against",
                        game_code="Game to pull live ranges from for the overlay (defaults to the active "
                                  "game set via /game set, else the generic ranges table)")
@app_commands.choices(metric=_metric_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_lastn(interaction: discord.Interaction, name: str | None = None,
                         n: int = bot_charts.RADIAL_DEFAULT_N, show_swings: bool = False,
                         swing_offset: bool = False, est_delta_overlay: bool = False,
                         model_swings: bool = False, metric: str = "obp",
                         swing_type: str = "Normal Swing", game_code: int | None = None) -> None:
    await interaction.response.defer()
    ranges = (await asyncio.to_thread(_resolve_result_ranges, game_code, swing_type)
              if model_swings else None)
    await _run_chart_command(interaction, "pitcher", name, bot_charts.last_n_fig, "last_n.png",
                              already_deferred=True, n=n, show_swings=show_swings, swing_offset=swing_offset,
                              est_delta_overlay=est_delta_overlay, model_swings=model_swings,
                              metric=metric, result_ranges=ranges)


# ── pitcher-likelihood ───────────────────────────────────────────────────────

_PL_GAME_CODE_DESCRIBE = ("Live game to activate the leverage signal from (defaults to the active game "
                          "set via /game set, else no live context, same as the Streamlit page with no "
                          "matchup loaded)")


@pitcher_likelihood_group.command(name="breakdown",
                                   description="How each signal pushes the combined prediction at one pitch value")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"),
                        pitch_value="Pitch value to inspect (1-1000, defaults to the model's own top-predicted value)",
                        game_code=_PL_GAME_CODE_DESCRIBE)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_likelihood_breakdown(interaction: discord.Interaction, name: str | None = None,
                                        pitch_value: int | None = None, game_code: int | None = None) -> None:
    await interaction.response.defer()
    ctx = await asyncio.to_thread(_live_ctx_from_game_code, game_code)
    await _run_chart_command(interaction, "pitcher", name, bot_charts.pitch_likelihood_breakdown_fig,
                              "pitch_likelihood_breakdown.png", already_deferred=True,
                              pitch_value=pitch_value, live_ctx=ctx)


_swing_indication_choices = (
    [app_commands.Choice(name="Pitch + Delta sequence", value="pair")]
    + [app_commands.Choice(name=utils._PL_SIGNAL_LABELS[k], value=k) for k in utils._PL_SIGNAL_ORDER]
    + [app_commands.Choice(name="Model (combined)", value="combined"),
       app_commands.Choice(name="Baseline", value="baseline"),
       app_commands.Choice(name="Everything", value="all")])


@pitcher_likelihood_group.command(name="swing-score",
                                   description="Expected OBP/SLG by swing value, from the pitch-likelihood model")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), metric="Score to optimize",
                        indication="What to draw (default: Pitch + Delta sequence; one indication = heat ring)",
                        swing_type="Ranges table to use",
                        game_code="Game to pull live ranges AND leverage context from "
                                  "(defaults to the active game set via /game set, else the "
                                  "generic ranges table with no leverage context)")
@app_commands.choices(metric=_metric_choices, swing_type=_swing_type_choices, indication=_swing_indication_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_likelihood_swing_score(interaction: discord.Interaction, name: str | None = None,
                                          metric: str = "obp", swing_type: str = "Normal Swing",
                                          game_code: int | None = None, indication: str = "pair") -> None:
    await interaction.response.defer()
    ranges = await asyncio.to_thread(_resolve_result_ranges, game_code, swing_type)
    ctx = await asyncio.to_thread(_live_ctx_from_game_code, game_code)
    await _run_chart_command(interaction, "pitcher", name, bot_charts.expected_swing_score_fig,
                              "expected_swing_score.png", already_deferred=True,
                              result_ranges=ranges, metric=metric, live_ctx=ctx, indication=indication)


@pitcher_likelihood_group.command(
    name="backtest",
    description="Suggested-Swing Backtest - per-pitch grid, averages table, and rolling performance")
@app_commands.describe(
    name=_NAME_HELP.format(role="pitcher"), n="How many recent pitches to backtest",
    metric="Score to optimize", swing_type="Ranges table to use",
    window="Rolling-average window, in pitches, for the rolling performance chart",
    game_code="Game to pull live ranges from (defaults to the active game set via /game set, else the "
              "generic ranges table) - leverage context for each backtested pitch always comes from "
              "that pitch's own real recorded game state, regardless of this")
@app_commands.choices(metric=_metric_choices, swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_likelihood_backtest(interaction: discord.Interaction, name: str | None = None,
                                       n: int = 100, metric: str = "obp", swing_type: str = "Normal Swing",
                                       window: int = 30, game_code: int | None = None) -> None:
    await interaction.response.defer()
    ranges = await asyncio.to_thread(_resolve_result_ranges, game_code, swing_type)
    # Live game state only feeds the averages table's "Swing" column (each
    # indication's suggested swing for the upcoming pitch) - the backtested
    # points themselves always use their own recorded state.
    ctx = await asyncio.to_thread(_live_ctx_from_game_code, game_code)
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.suggested_swing_backtest_figs,
                                    already_deferred=True, n=n, result_ranges=ranges, metric=metric, window=window,
                                    live_ctx=ctx)


@pitcher_analysis_group.command(name="delta-heatmap", description="Next pitch delta vs prior pitch delta")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), bucket="Bucket size")
@app_commands.choices(bucket=_delta_bucket_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_delta_heatmap(interaction: discord.Interaction, name: str | None = None,
                                 bucket: int = bot_charts.DELTA_DEFAULT_BUCKET) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.delta_heatmap_fig,
                              "delta_heatmap.png", bucket=bucket)


@pitcher_analysis_group.command(name="delta2-heatmap", description="Next pitch delta-squared vs prior delta-squared")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), bucket="Bucket size")
@app_commands.choices(bucket=_delta_bucket_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_delta2_heatmap(interaction: discord.Interaction, name: str | None = None,
                                  bucket: int = bot_charts.DELTA_DEFAULT_BUCKET) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.delta2_heatmap_fig,
                              "delta2_heatmap.png", bucket=bucket)


@pitcher_analysis_group.command(name="diff-delta-heatmap", description="Next pitch delta vs prior diff")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_diff_delta_heatmap(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.diff_delta_heatmap_fig, "diff_delta.png")


@pitcher_analysis_group.command(name="result-delta-heatmap", description="Next pitch delta vs prior result")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_result_delta_heatmap(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.result_delta_heatmap_fig, "result_delta.png")


@pitcher_analysis_group.command(name="result-sequence", description="Next pitch delta following a 2-PA result sequence")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), older="Result 2 plate appearances ago",
                        newer="Most recent plate appearance's result")
@app_commands.choices(older=_seq_result_choices, newer=_seq_result_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_result_sequence(interaction: discord.Interaction, older: str, newer: str,
                                   name: str | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.result_sequence_fig,
                              "result_sequence.png", older_cat=older, newer_cat=newer)


@pitcher_analysis_group.command(name="obr-gauge", description="Pitch frequency across a result range (e.g. an OBR)")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), low="Range low bound (1-1000)",
                        high="Range high bound (1-1000)", swing_value="A specific value to mark on the gauge",
                        bucket="Pitch bucket size", padding="Padding outside the range shown")
async def pitcher_obr_gauge(interaction: discord.Interaction, low: int, high: int, swing_value: int,
                             name: str | None = None, bucket: int = 10, padding: int = 100) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.obr_gauge_fig, "obr_gauge.png",
                              obr_lo=low, obr_hi=high, swing_val=swing_value, bucket=bucket, padding=padding)


@pitcher_group.command(name="first-pitch", description="Zone on the first pitch of the appearance/inning")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_first_pitch(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.first_pitch_figs)


@pitcher_group.command(name="zone-by-outs", description="Pitch zone frequency split by out count")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_zone_by_outs(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.zone_by_outs_figs)


@pitcher_group.command(name="zone-by-base", description="Pitch zone frequency split by base state")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_zone_by_base(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.zone_by_base_figs)


@pitcher_group.command(name="delta-distributions", description="Between-inning/game/AB pitch delta histograms")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), signed="Show signed (+/-) deltas vs. magnitude only")
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_delta_distributions(interaction: discord.Interaction, name: str | None = None,
                                       signed: bool = True) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.delta_distributions_figs, signed=signed)


async def _barcode_band_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    bands = getattr(interaction.namespace, "bands", None) or 5
    labels = utils.BARCODE_SCHEMES.get(bands, utils.BARCODE_SCHEMES[5])["labels"]
    return [app_commands.Choice(name=lab, value=str(i)) for i, lab in enumerate(labels)]


@pitcher_group.command(name="barcode", description="Every game as a row of colored pitches, with per-game band mix")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), bands="Pitch bands (default 5)",
                        sort="Game order (default chronological)",
                        first="Pattern: band of the first pitch", then="Pattern: band of the next pitch",
                        highlight="Dim everything but the pattern (default on)",
                        min_pitches="Skip appearances with fewer pitches than this (default 1)")
@app_commands.choices(bands=[app_commands.Choice(name="5 bands", value=5), app_commands.Choice(name="4 bands", value=4)],
                       sort=[app_commands.Choice(name=v, value=k) for k, v in utils.BARCODE_SORTS.items()])
@app_commands.autocomplete(name=_player_autocomplete, first=_barcode_band_autocomplete, then=_barcode_band_autocomplete)
async def pitcher_barcode(interaction: discord.Interaction, name: str | None = None, bands: int = 5,
                           sort: str = "chrono", first: str | None = None, then: str | None = None,
                           highlight: bool = True, min_pitches: app_commands.Range[int, 1, 100] = 1) -> None:
    try:
        f = int(first) if first not in (None, "") else None
        t = int(then) if then not in (None, "") else None
    except ValueError:
        f = t = -1
    if any(v is not None and not 0 <= v < bands for v in (f, t)):
        await interaction.response.send_message("Pick the pattern bands from the list.", ephemeral=True)
        return
    await _run_chart_command(interaction, "pitcher", name, bot_charts.pitch_barcode_fig, "barcode.png",
                              bands=bands, sort=sort, first=f, second=t, highlight=highlight, min_pitches=min_pitches)


async def _delta_barcode_band_autocomplete(interaction: discord.Interaction,
                                            current: str) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=lab, value=str(i)) for i, lab in enumerate(utils.DELTA_BARCODE_SCHEME["labels"])]


@pitcher_group.command(name="delta-barcode", description="Every game as a row of colored pitch moves (deltas)")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), sort="Game order (default chronological)",
                        first="Pattern: delta band of the first pitch", then="Pattern: delta band of the next pitch",
                        highlight="Dim everything but the pattern (default on)",
                        min_pitches="Skip appearances with fewer pitches than this (default 1)")
@app_commands.choices(sort=[app_commands.Choice(name=v, value=k) for k, v in utils.DELTA_BARCODE_SORTS.items()])
@app_commands.autocomplete(name=_player_autocomplete, first=_delta_barcode_band_autocomplete,
                           then=_delta_barcode_band_autocomplete)
async def pitcher_delta_barcode(interaction: discord.Interaction, name: str | None = None, sort: str = "chrono",
                                 first: str | None = None, then: str | None = None, highlight: bool = True,
                                 min_pitches: app_commands.Range[int, 1, 100] = 1) -> None:
    try:
        f = int(first) if first not in (None, "") else None
        t = int(then) if then not in (None, "") else None
    except ValueError:
        f = t = -1
    if any(v is not None and not 0 <= v < 5 for v in (f, t)):
        await interaction.response.send_message("Pick the pattern bands from the list.", ephemeral=True)
        return
    await _run_chart_command(interaction, "pitcher", name, bot_charts.delta_barcode_fig, "delta_barcode.png",
                              sort=sort, first=f, second=t, highlight=highlight, min_pitches=min_pitches)


@pitcher_group.command(name="cooldown", description="Pitch zone cooldown - overlay and open-cooldowns radial")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), bucket="Bucket size (same as Hot Zone Pitch Matrix)",
                        by_category="Also include one CDF chart per result category")
@app_commands.choices(bucket=_hot_zone_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_cooldown(interaction: discord.Interaction, name: str | None = None,
                            bucket: int = bot_charts.HOT_ZONE_DEFAULT_BUCKET, by_category: bool = False) -> None:
    await _run_multi_chart_command(interaction, "pitcher", name, bot_charts.cooldown_figs,
                                    bucket=bucket, by_category=by_category)


@pitcher_group.command(name="percentiles", description="Career percentile card vs. recent behavioral stats")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"),
                        recent_n="How many recent pitches count as 'recent' for the comparison")
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_percentiles(interaction: discord.Interaction, name: str | None = None,
                               recent_n: int = 50) -> None:
    await interaction.response.defer()

    # percentile_card_fig needs the resolved pitcher's name/player_id (for the
    # title and the stats-table lookup), not just their df, so this resolves
    # the player itself rather than going through _run_chart_command (whose
    # builder only ever receives the df).
    def _resolve_and_build():
        player = name or _last_player["pitcher"]
        gid = _active_game()
        if not name and gid is not None:
            live_name = scouting_data.resolve_game_roles(gid).get("pitcher")
            if live_name:
                player = live_name
        if not player:
            return "no_player", None
        _last_player["pitcher"] = player
        df = scouting_data.fresh_plays("pitcher", player)
        if df.empty:
            return "no_data", player
        pid = scouting_data.player_dir()["name_to_pid"].get(player)
        stats_df = scouting_data.load_pitcher_stats()
        ma_pct = scouting_data.load_ma_percentiles()
        fig = bot_charts.percentile_card_fig(df, player, pid, stats_df, ma_pct, recent_n)
        if fig is None:
            return "no_figs", player
        buf = io.BytesIO()
        _write_png(fig, buf)
        buf.seek(0)
        return "ok", (player, buf)

    status, payload = await asyncio.to_thread(_resolve_and_build)
    if status == "no_player":
        await interaction.followup.send(
            "No pitcher specified yet - include `name:`, or set an active game with `/game set`.", ephemeral=True)
        return
    if status == "no_data":
        await interaction.followup.send(f"No plays found for **{payload}**.", ephemeral=True)
        return
    if status == "no_figs":
        await interaction.followup.send(f"No career stats on file for **{payload}**.", ephemeral=True)
        return
    player, buf = payload
    await interaction.followup.send(content=f"**{player}**", file=discord.File(buf, filename="percentiles.png"))


@pitcher_group.command(name="tendencies-over-time", description="Rolling-average behavioral tendency over the career")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), metric="Which tendency to chart")
@app_commands.choices(metric=[app_commands.Choice(name=bot_charts.MA_METRIC_LABELS[k], value=k)
                               for k in bot_charts.MA_METRIC_CHOICES])
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_tendencies_over_time(interaction: discord.Interaction, name: str | None = None,
                                        metric: str = "avg_delta") -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.tendencies_over_time_fig,
                              "tendencies_over_time.png", metric=metric)


_seq_domain_choices = [app_commands.Choice(name="Pitch #", value="pitch"),
                        app_commands.Choice(name="Delta", value="delta"),
                        app_commands.Choice(name="Delta²", value="delta2")]
_seq_match_choices = [app_commands.Choice(name="Last 1 value", value=1),
                       app_commands.Choice(name="Last 2 values", value=2)]


@pitcher_group.command(name="sequence-viewer", description="Historical paths matching the pitcher's recent sequence")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), domain="Match on pitch value, delta, or delta-squared",
                        match_last="Match on the last 1 or 2 values", bucket="Match bucket width (defaults per domain)")
@app_commands.choices(domain=_seq_domain_choices, match_last=_seq_match_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_sequence_viewer(interaction: discord.Interaction, name: str | None = None,
                                   domain: str = "pitch", match_last: int = 1,
                                   bucket: int | None = None) -> None:
    await _run_chart_command(interaction, "pitcher", name, bot_charts.sequence_viewer_fig,
                              "sequence_viewer.png", domain=domain, match_last=match_last, bucket=bucket)


@pitcher_analysis_group.command(name="swing-analyzer", description="Color-coded result zones for a proposed swing")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), swing_value="Proposed swing value",
                        n="How many recent pitches to overlay", swing_type="Ranges table to use",
                        extend_sacf="Include SacF/DSacF/GORA in the OBR coloring",
                        game_code=_GAME_CODE_RANGES_DESCRIBE)
@app_commands.choices(swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_swing_analyzer(interaction: discord.Interaction, swing_value: int, name: str | None = None,
                                  n: int = 50, swing_type: str = "Normal Swing", extend_sacf: bool = False,
                                  game_code: int | None = None) -> None:
    await interaction.response.defer()
    extra = _SACF_EXTRA if extend_sacf else frozenset()
    ranges = await asyncio.to_thread(_resolve_result_ranges, game_code, swing_type)
    await _run_chart_command(interaction, "pitcher", name, bot_charts.swing_analyzer_fig,
                              "swing_analyzer.png", already_deferred=True, swing_value=swing_value, n=n,
                              result_ranges=ranges, obr_extra=extra)


@pitcher_analysis_group.command(name="optimal-swing", description="Expected OBP/SLG across every possible swing value")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"), metric="Score to optimize",
                        basis="Project from recent pitch values, deltas, or delta-squareds",
                        n="How many recent pitches to base the projection on", swing_type="Ranges table to use",
                        extend_sacf="Include SacF/DSacF/GORA in the OBR",
                        game_code=_GAME_CODE_RANGES_DESCRIBE)
@app_commands.choices(metric=[app_commands.Choice(name="OBP", value="obp"), app_commands.Choice(name="SLG", value="slg")],
                       basis=[app_commands.Choice(name="Recent pitch values", value="values"),
                              app_commands.Choice(name="Recent pitch deltas", value="delta"),
                              app_commands.Choice(name="Recent pitch delta-squareds", value="delta2")],
                       swing_type=_swing_type_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_optimal_swing(interaction: discord.Interaction, name: str | None = None, metric: str = "obp",
                                 basis: str = "values", n: int = 50, swing_type: str = "Normal Swing",
                                 extend_sacf: bool = False, game_code: int | None = None) -> None:
    await interaction.response.defer()
    extra = _SACF_EXTRA if extend_sacf else frozenset()
    ranges = await asyncio.to_thread(_resolve_result_ranges, game_code, swing_type)
    await _run_chart_command(interaction, "pitcher", name, bot_charts.optimal_swing_fig,
                              "optimal_swing.png", already_deferred=True, n=n, metric=metric, basis=basis,
                              result_ranges=ranges, obr_extra=extra)


async def _run_tendencies_command(interaction: discord.Interaction, role: str, name: str | None,
                                   radial_fig_fn, **text_kwargs) -> None:
    """Shared by /pitcher tendencies and /batter tendencies: sends the
    last-2-digit radial chart as an attachment, with the meme/last-2-digit
    text summary as the message content."""
    await interaction.response.defer()

    def _resolve_and_build():
        player = name or _last_player[role]
        gid = _active_game()
        if not name and gid is not None:
            live_name = scouting_data.resolve_game_roles(gid).get(role)
            if live_name:
                player = live_name
        if not player:
            return "no_player", None
        _last_player[role] = player
        df = _LOADERS[role](player)
        if df.empty:
            return "no_data", player
        text = bot_charts.tendencies_text(df, **text_kwargs)
        fig = radial_fig_fn(df)
        buf = io.BytesIO()
        _write_png(fig, buf)
        buf.seek(0)
        return "ok", (_player_header(player, df), text, buf)

    status, payload = await asyncio.to_thread(_resolve_and_build)
    if status == "no_player":
        await interaction.followup.send(
            f"No {role} specified yet - include `name:`, or set an active game with `/game set`.", ephemeral=True)
        return
    if status == "no_data":
        await interaction.followup.send(f"No plays found for **{payload}**.", ephemeral=True)
        return
    player, text, buf = payload
    await interaction.followup.send(content=f"**{player}**\n{text}",
                                     file=discord.File(buf, filename="last2_digits.png"))


@pitcher_group.command(name="tendencies", description="Meme pitches, last-2-digit radial, and most common digits")
@app_commands.describe(name=_NAME_HELP.format(role="pitcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def pitcher_tendencies(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_tendencies_command(interaction, "pitcher", name, bot_charts.last2_digit_radial_fig,
                                   value_col="pitch", last2_col="pitch_last2", label="Pitches")


# ── batter ───────────────────────────────────────────────────────────────────

@batter_group.command(name="hotzone", description="Hot zone swing matrix")
@app_commands.describe(name=_NAME_HELP.format(role="batter"),
                        init_bucket="Initial swing bucket size (defaults to the last one used)",
                        follow_bucket="Following swing bucket size (defaults to the last one used)")
@app_commands.choices(init_bucket=_hot_zone_choices, follow_bucket=_hot_zone_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_hotzone(interaction: discord.Interaction, name: str | None = None,
                          init_bucket: int | None = None, follow_bucket: int | None = None) -> None:
    if init_bucket is not None:
        _last_hot_zone["init_bucket"] = init_bucket
    if follow_bucket is not None:
        _last_hot_zone["follow_bucket"] = follow_bucket
    await _run_chart_command(interaction, "batter", name, bot_charts.batter_hot_zone_fig,
                              "hotzone.png", **_last_hot_zone)


@batter_group.command(name="zones", description="Swing zone frequency")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_zones(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "batter", name, bot_charts.batter_zone_polar_fig, "zones.png")


@batter_group.command(name="lastn", description="Last N swings, combined chart")
@app_commands.describe(name=_NAME_HELP.format(role="batter"), n="How many recent swings to show",
                        show_pitch="Also show the pitch values (default: swings only)",
                        swing_offset="Shift swing markers right by one AB")
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_lastn(interaction: discord.Interaction, name: str | None = None,
                        n: int = bot_charts.RADIAL_DEFAULT_N, show_pitch: bool = False,
                        swing_offset: bool = False) -> None:
    await _run_chart_command(interaction, "batter", name, bot_charts.batter_last_n_fig, "last_n.png",
                              n=n, show_pitch=show_pitch, swing_offset=swing_offset)


@batter_group.command(name="delta-heatmap", description="Next swing delta vs prior swing delta")
@app_commands.describe(name=_NAME_HELP.format(role="batter"), bucket="Bucket size")
@app_commands.choices(bucket=_delta_bucket_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_delta_heatmap(interaction: discord.Interaction, name: str | None = None,
                                bucket: int = bot_charts.DELTA_DEFAULT_BUCKET) -> None:
    await _run_chart_command(interaction, "batter", name, bot_charts.batter_delta_heatmap_fig,
                              "delta_heatmap.png", bucket=bucket)


@batter_group.command(name="diff-delta-heatmap", description="Next swing delta vs prior diff")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_diff_delta_heatmap(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "batter", name, bot_charts.batter_diff_delta_heatmap_fig, "diff_delta.png")


@batter_group.command(name="first-pitch", description="Swing zone on the first pitch of the appearance/inning")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_first_pitch(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "batter", name, bot_charts.batter_first_pitch_figs)


@batter_group.command(name="zone-by-outs", description="Swing zone frequency split by out count")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_zone_by_outs(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "batter", name, bot_charts.zone_by_outs_figs, zone_col="swing_zone")


@batter_group.command(name="zone-by-base", description="Swing zone frequency split by base state")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_zone_by_base(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_multi_chart_command(interaction, "batter", name, bot_charts.zone_by_base_figs, zone_col="swing_zone")


@batter_group.command(name="delta-distributions", description="Between-inning/game/AB swing delta histograms")
@app_commands.describe(name=_NAME_HELP.format(role="batter"), signed="Show signed (+/-) deltas vs. magnitude only")
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_delta_distributions(interaction: discord.Interaction, name: str | None = None,
                                      signed: bool = True) -> None:
    await _run_multi_chart_command(interaction, "batter", name, bot_charts.batter_delta_distributions_figs,
                                    signed=signed)


@batter_group.command(name="tendencies", description="Meme swings, last-2-digit radial, and most common digits")
@app_commands.describe(name=_NAME_HELP.format(role="batter"))
@app_commands.autocomplete(name=_player_autocomplete)
async def batter_tendencies(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_tendencies_command(interaction, "batter", name, bot_charts.batter_last2_digit_radial_fig,
                                   value_col="swing", last2_col=None, label="Swings")


# ── catcher ──────────────────────────────────────────────────────────────────

@catcher_group.command(name="hotzone", description="Hot zone throw matrix")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"),
                        init_bucket="Initial throw bucket size (defaults to the last one used)",
                        follow_bucket="Following throw bucket size (defaults to the last one used)")
@app_commands.choices(init_bucket=_hot_zone_choices, follow_bucket=_hot_zone_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_hotzone(interaction: discord.Interaction, name: str | None = None,
                           init_bucket: int | None = None, follow_bucket: int | None = None) -> None:
    if init_bucket is not None:
        _last_hot_zone["init_bucket"] = init_bucket
    if follow_bucket is not None:
        _last_hot_zone["follow_bucket"] = follow_bucket
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_hot_zone_fig,
                              "hotzone.png", **_last_hot_zone)


@catcher_group.command(name="zones", description="Throw zone frequency")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"))
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_zones(interaction: discord.Interaction, name: str | None = None) -> None:
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_zone_polar_fig, "zones.png")


@catcher_radial_group.command(name="throws", description="Recent throws, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), n="How many recent throws to show", **_CONTEXT_DESCRIBE)
@app_commands.choices(value_width=_value_bucket_choices, result_cat=_steal_result_choices, leverage=_leverage_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_radial_throws(interaction: discord.Interaction, name: str | None = None,
                                 n: int = bot_charts.RADIAL_DEFAULT_N, prev_value: int | None = None,
                                 value_width: int | None = None, result_cat: str | None = None,
                                 leverage: str | None = None, leverage_threshold: float = 1.5,
                                 first_pitch_appearance: bool = False, first_pitch_inning: bool = False) -> None:
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.VALUE_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning)
    await _run_chart_command(interaction, "catcher", name, bot_charts.throws_radial_fig,
                              "throws_radial.png", n=n, **ctx)


@catcher_radial_group.command(name="deltas", description="Recent throw deltas, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), n="How many recent deltas to show",
                        center_on_prev="Map each delta onto the last actual throw (implied next throw)",
                        **_CONTEXT_DESCRIBE)
@app_commands.choices(value_width=_delta_bucket_choices, result_cat=_steal_result_choices, leverage=_leverage_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_radial_deltas(interaction: discord.Interaction, name: str | None = None,
                                 n: int = bot_charts.RADIAL_DEFAULT_N, center_on_prev: bool = False,
                                 prev_value: int | None = None, value_width: int | None = None,
                                 result_cat: str | None = None, leverage: str | None = None,
                                 leverage_threshold: float = 1.5, first_pitch_appearance: bool = False,
                                 first_pitch_inning: bool = False) -> None:
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.DELTA_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning)
    await _run_chart_command(interaction, "catcher", name, bot_charts.throw_deltas_radial_fig,
                              "deltas_radial.png", n=n, center_on_prev=center_on_prev, **ctx)


@catcher_radial_group.command(name="combined", description="Throws + deltas overlaid, radial view")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), n="How many recent points to show", **_CONTEXT_DESCRIBE)
@app_commands.choices(value_width=_value_bucket_choices, result_cat=_steal_result_choices, leverage=_leverage_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_radial_combined(interaction: discord.Interaction, name: str | None = None,
                                   n: int = bot_charts.RADIAL_DEFAULT_N, prev_value: int | None = None,
                                   value_width: int | None = None, result_cat: str | None = None,
                                   leverage: str | None = None, leverage_threshold: float = 1.5,
                                   first_pitch_appearance: bool = False, first_pitch_inning: bool = False) -> None:
    ctx = _radial_context_kwargs(prev_value, value_width, bot_charts.VALUE_DEFAULT_BUCKET, result_cat, leverage,
                                  leverage_threshold, first_pitch_appearance, first_pitch_inning)
    await _run_chart_command(interaction, "catcher", name, bot_charts.throw_combined_radial_fig,
                              "combined_radial.png", n=n, **ctx)


@catcher_group.command(name="lastn", description="Last N throws, combined chart")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), n="How many recent throws to show",
                        show_steals="Also show the runner's steal values (default: throws only)",
                        swing_offset="Shift steal markers right by one attempt",
                        est_delta_overlay="Overlay the runner's estimated delta vs. prior throw")
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_lastn(interaction: discord.Interaction, name: str | None = None,
                         n: int = bot_charts.RADIAL_DEFAULT_N, show_steals: bool = False,
                         swing_offset: bool = False, est_delta_overlay: bool = False) -> None:
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_last_n_fig, "last_n.png",
                              n=n, show_steals=show_steals, swing_offset=swing_offset,
                              est_delta_overlay=est_delta_overlay)


@catcher_group.command(name="delta-heatmap", description="Next throw delta vs prior throw delta")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), bucket="Bucket size")
@app_commands.choices(bucket=_delta_bucket_choices)
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_delta_heatmap(interaction: discord.Interaction, name: str | None = None,
                                 bucket: int = bot_charts.DELTA_DEFAULT_BUCKET) -> None:
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_delta_heatmap_fig,
                              "delta_heatmap.png", bucket=bucket)


@catcher_group.command(name="safe-range-gauge", description="Throw frequency across a steal safe range")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), low="Range low bound (1-1000)",
                        high="Range high bound (1-1000)", steal_value="A specific value to mark on the gauge",
                        bucket="Throw bucket size", padding="Padding outside the range shown")
async def catcher_safe_range_gauge(interaction: discord.Interaction, low: int, high: int, steal_value: int,
                                    name: str | None = None, bucket: int = 10, padding: int = 100) -> None:
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_safe_range_gauge_fig,
                              "safe_range_gauge.png", safe_lo=low, safe_hi=high, steal_val=steal_value,
                              bucket=bucket, padding=padding)


@catcher_group.command(name="delta-distribution", description="Consecutive steal-attempt throw delta histogram")
@app_commands.describe(name=_NAME_HELP.format(role="catcher"), signed="Show signed (+/-) deltas vs. magnitude only")
@app_commands.autocomplete(name=_player_autocomplete)
async def catcher_delta_distribution(interaction: discord.Interaction, name: str | None = None,
                                      signed: bool = True) -> None:
    await _run_chart_command(interaction, "catcher", name, bot_charts.catcher_delta_distribution_fig,
                              "delta_distribution.png", signed=signed)


# ── game (drives the three roles above) ─────────────────────────────────────

@game_group.command(name="set", description="Set the active game - scouting commands default to its current players")
@app_commands.describe(game_code="Numberball game code (e.g. 130820)")
async def game_set(interaction: discord.Interaction, game_code: int) -> None:
    global _active_game_code
    await interaction.response.defer(ephemeral=True)
    roles = await asyncio.to_thread(scouting_data.resolve_game_roles, game_code)
    if not roles or not any(roles.values()):
        await interaction.followup.send(
            f"Couldn't read live player state for game `{game_code}` (no sheet on file, or its cells didn't "
            "match a known player). Active game not changed.", ephemeral=True)
        return
    _active_game_code = game_code
    lines = "\n".join(f"**{role.capitalize()}:** {n}" for role, n in roles.items() if n)
    await interaction.followup.send(
        f"Active game set to `{game_code}`. Scouting commands now default to:\n{lines}", ephemeral=True)


@game_group.command(name="clear", description="Stop tying scouting commands to a live game")
async def game_clear(interaction: discord.Interaction) -> None:
    global _active_game_code
    _active_game_code = None
    await interaction.response.send_message("Pinned game cleared - following the live Pioneers game again.", ephemeral=True)


@game_group.command(name="status", description="Show the active game and its current players")
async def game_status(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True)
    gid = await asyncio.to_thread(_active_game)
    if gid is None:
        await interaction.followup.send("No active game set and no live Pioneers game found.", ephemeral=True)
        return
    roles = await asyncio.to_thread(scouting_data.resolve_game_roles, gid)
    lines = "\n".join(f"**{role.capitalize()}:** {n or '(unresolved)'}" for role, n in roles.items())
    how = "set with /game set" if _active_game_code is not None else "auto-detected live game"
    await interaction.followup.send(f"Active game: `{gid}` ({how})\n{lines}", ephemeral=True)


_RANGES_SWING_HELP = ("Optional swing value (1-1000): show each result's cutoffs as the actual pitch values on "
                      "each side of that swing instead of diffs")
_obc_choices = [app_commands.Choice(name=utils.obc_display(c), value=c)
                for c in ("000", "001", "010", "100", "011", "101", "110", "111")]


async def _send_table_png(interaction: discord.Interaction, fig, filename: str, content: str | None = None) -> None:
    def _png():
        buf = io.BytesIO()
        _write_png(fig, buf)
        buf.seek(0)
        return buf
    buf = await asyncio.to_thread(_png)
    await interaction.followup.send(content=content, file=discord.File(buf, filename=filename))


@game_group.command(name="ranges", description="Current result ranges for a game, optionally laid out around a swing")
@app_commands.describe(game_code="Numberball game code (defaults to the active game set via /game set)",
                        swing_type="Which ranges table to show (default: Normal Swing)",
                        swing=_RANGES_SWING_HELP)
@app_commands.choices(swing_type=_swing_type_choices)
async def game_ranges(interaction: discord.Interaction, game_code: int | None = None,
                       swing_type: str = "Normal Swing", swing: app_commands.Range[int, 1, 1000] | None = None) -> None:
    gid = game_code if game_code is not None else await asyncio.to_thread(_active_game)
    if gid is None:
        await interaction.response.send_message(
            "No game code given and no active game set - pass `game_code:` or run `/game set` first.", ephemeral=True)
        return
    await interaction.response.defer()
    state = await asyncio.to_thread(scouting_data.resolve_game_state, gid)
    if not state or not state.get("result_ranges"):
        await interaction.followup.send(f"Couldn't read ranges for `{gid}` (no sheet on file).", ephemeral=True)
        return
    ranges = (state.get("bunt_ranges") or state["result_ranges"]) if swing_type == "Bunt" else state["result_ranges"]
    pitcher, batter = state.get("pitcher") or "?", state.get("batter") or "?"
    sub = [swing_type, f"Outs: {state.get('outs', 0)}", f"OBC: {utils.obc_display(state.get('obc', '000'))}"]
    if swing is not None:
        sub.append(f"Swing: {swing}")
    fig = bot_charts.ranges_table_fig(ranges, f"{pitcher} vs {batter}", "  ·  ".join(sub), swing=swing)
    await _send_table_png(interaction, fig, "game_ranges.png")


def _player_row_by_name(name: str) -> dict:
    rows = [p for p in scouting_data.load_all_players() if p.get("name") == name]
    return max(rows, key=lambda p: p.get("season") or 0) if rows else {}


@matchup_group.command(name="ranges", description="Result ranges for any pitcher vs batter, from their ratings")
@app_commands.describe(pitcher="Pitcher (defaults to the active game's current pitcher)",
                        batter="Batter (defaults to the active game's current batter)",
                        swing_type="Which ranges table to show (default: Normal Swing)",
                        swing=_RANGES_SWING_HELP, outs="Outs (0-2) - affects some ranges",
                        obc="Runners on base", hit_and_run="Hit and run (batter CON -1)",
                        infield_in="Infield in (only matters with a runner on 3rd and under 2 outs)")
@app_commands.choices(swing_type=_swing_type_choices, obc=_obc_choices)
@app_commands.autocomplete(pitcher=_player_autocomplete, batter=_player_autocomplete)
async def matchup_ranges(interaction: discord.Interaction, pitcher: str | None = None, batter: str | None = None,
                          swing_type: str = "Normal Swing", swing: app_commands.Range[int, 1, 1000] | None = None,
                          outs: app_commands.Range[int, 0, 2] = 0, obc: str = "000", hit_and_run: bool = False,
                          infield_in: bool = False) -> None:
    await interaction.response.defer()

    def _build():
        p_name, b_name = pitcher, batter
        gid = _active_game()
        if (not p_name or not b_name) and gid is not None:
            roles = scouting_data.resolve_game_roles(gid)
            p_name = p_name or roles.get("pitcher")
            b_name = b_name or roles.get("batter")
        p_name = p_name or _last_player["pitcher"]
        b_name = b_name or _last_player["batter"]
        if not p_name or not b_name:
            return None, "Give a `pitcher:` and `batter:` (or set an active game with `/game set`)."
        p_row, b_row = _player_row_by_name(p_name), _player_row_by_name(b_name)
        if not p_row or not b_row:
            return None, f"Couldn't find ratings for {p_name if not p_row else b_name}."
        res = utils.compute_at_bat_ranges(
            pitcher_hand=p_row.get("hand"), pitcher_mov=p_row.get("mov"), pitcher_cmd=p_row.get("cmd"),
            pitcher_vel=p_row.get("vel"), pitcher_awr=p_row.get("awr"),
            batter_hand=b_row.get("hand"), batter_con=b_row.get("con"), batter_eye=b_row.get("eye"),
            batter_pow=b_row.get("pow"), batter_spd=b_row.get("spd"),
            bunt=(swing_type == "Bunt"), hit_and_run=hit_and_run, infield_in=infield_in, outs=outs, obc=obc)
        ranges = [(r["result"], int(r["low"]), int(r["high"])) for r in res]
        flags = [swing_type, f"Outs: {outs}", f"OBC: {utils.obc_display(obc)}"]
        if hit_and_run:
            flags.append("Hit and run")
        if infield_in:
            flags.append("Infield in")
        if swing is not None:
            flags.append(f"Swing: {swing}")
        return bot_charts.ranges_table_fig(ranges, f"{p_name} vs {b_name}", "  ·  ".join(flags), swing=swing), None

    fig, err = await asyncio.to_thread(_build)
    if err:
        await interaction.followup.send(err, ephemeral=True)
        return
    await _send_table_png(interaction, fig, "matchup_ranges.png")


@manager_group.command(name="strategy", description="Expected value / win probability by strategy for a game")
@app_commands.describe(game_code="Numberball game code (defaults to the active game set via /game set)",
                        infield_in="Evaluate Hit-and-Run assuming the defense currently has infield in",
                        subs="Also check every legal substitution (pinch hitter / runner, reliever, better-EYE catcher)")
async def manager_strategy(interaction: discord.Interaction, game_code: int | None = None,
                            infield_in: bool = False, subs: bool = True) -> None:
    gid = game_code if game_code is not None else await asyncio.to_thread(_active_game)
    if gid is None:
        await interaction.response.send_message(
            "No game code given and no active game set - pass `game_code:` or run `/game set` first.", ephemeral=True)
        return
    await interaction.response.defer()

    def _png(fig):
        buf = io.BytesIO()
        _write_png(fig, buf)
        buf.seek(0)
        return buf

    def _build():
        state = scouting_data.resolve_game_state(gid)
        if not state:
            return None, None, None
        run_lookup = scouting_data.load_run_lookup()
        result = manager_calc.build_strategy_table(state, run_lookup, if_in_checked=infield_in)
        strat_buf = _png(bot_charts.strategy_table_fig(result))
        if not subs:
            return strat_buf, None, None
        try:
            sub_result = substitutions.analyze_game(gid, if_in_checked=infield_in)
        except Exception as e:  # the strategy table is still worth sending if the substitution read fails
            return strat_buf, None, f"Substitution check failed: {type(e).__name__}: {str(e)[:150]}"
        if sub_result.get("error"):
            return strat_buf, None, f"Substitution check skipped: {sub_result['error']}"
        return strat_buf, _png(bot_charts.substitution_table_fig(sub_result)), None

    strat_buf, sub_buf, sub_note = await asyncio.to_thread(_build)
    if strat_buf is None:
        await interaction.followup.send(f"Couldn't read game state for `{gid}` (no sheet on file).", ephemeral=True)
        return
    files = [discord.File(strat_buf, filename="strategy.png")]
    if sub_buf is not None:
        files.append(discord.File(sub_buf, filename="substitutions.png"))
    await interaction.followup.send(content=sub_note, files=files)


# ── league ───────────────────────────────────────────────────────────────────

# MLN archive sheet: the Teams and Games tabs for seasons 1-12 (the live sheet only holds the current season)
_MLN_ARCHIVE_SHEET_ID = "1H9ES_TL9nC0x-Q3auM6jtLcb6bII--eu4MtcAPoFcqg"


@league_group.command(name="postseason",
                      description="Playoff bracket, standings, projected draft order and how every tie was broken")
@app_commands.describe(season="Season to show (default: the current season, from live standings)",
                       basis="Current season only. Finished games (default), the end of the last fully finished session, "
                             "or live (also counts the current score of games in progress)")
@app_commands.choices(basis=[app_commands.Choice(name="Finished games", value="finished"),
                             app_commands.Choice(name="End of last full session", value="session"),
                             app_commands.Choice(name="Live scores", value="live")])
async def league_postseason(interaction: discord.Interaction, season: int | None = None,
                            basis: app_commands.Choice[str] | None = None) -> None:
    current = sync_plays._CURRENT_MLN_SEASON
    if season is not None and not 1 <= season <= current:
        await interaction.response.send_message(f"Pick a season from 1 to {current}.", ephemeral=True)
        return
    await interaction.response.defer()
    season = season or current
    live = season == current

    def _build():
        # Reads the MLN Teams and Games tabs straight off the sheet (the live Export Tables sheet for the current season,
        # the archive sheet for past ones) - no Supabase sync/round-trip, so this is always current as of whenever the
        # sheet itself last updated, and doesn't need a bot restart to pick up code changes elsewhere in the sync path.
        sheet = sync_plays._MLN_SHEET_ID if live else _MLN_ARCHIVE_SHEET_ID
        teams = utils.read_mln_teams_from_sheet(sheet)
        games = utils.read_mln_games_from_sheet(sheet)
        if not live:
            teams = [t for t in teams if t.get("season") == season]
            games = [g for g in games if g.get("season") == season]
        if len(teams) != draft_order.TEAMS_PER_ROUND:
            return "bad_team_count", len(teams)

        finals = [g for g in games if utils.game_is_final(g)]
        regular = [g for g in finals if g.get("type") != "Post"]
        # basis (current season only): "finished" = every finished game (the default); "session" = only sessions whose
        # regular-season games are ALL finished; "live" = finished games plus the running score of games in progress (a
        # tied game counts as no win or loss and adds nothing to run differential). Chg compares against the standings
        # one step back: before the latest session, or - for live - the finished games alone.
        mode = basis.value if (basis and live) else "finished"
        basis_label, basis_note = "", None
        prev_regular = None
        if mode == "session":
            open_sessions = {g["session_number"] for g in games if g.get("type") != "Post" and not utils.game_is_final(g)}
            regular = [g for g in regular if g["session_number"] not in open_sessions]
            last_full = max((g["session_number"] for g in regular), default=None)
            basis_label = f" (through session {last_full})" if last_full is not None else " (no full session yet)"
        elif mode == "live":
            in_progress = [g for g in games if g.get("type") != "Post" and not utils.game_is_final(g)
                           and g.get("away_score") is not None and g.get("home_score") is not None and g.get("last_play")]
            prev_regular = regular
            regular = regular + in_progress
            basis_label = " (live scores)"
            basis_note = (f"Live: counts the current score of {len(in_progress)} game(s) in progress; a tie is no win or loss. "
                          "Chg is vs finished games only.")
        # Chg = picks each slot moved since the standings before the latest finished session; pick trades are for the
        # draft being run now, so a past season shows the untraded order
        playoff_games = [g for g in finals if g.get("type") == "Post"]
        if live:     # show the same W-L and runs the order is built from, not the Teams tab's mix of finished W-L and live RS/RA
            totals = draft_order.team_totals(teams, regular)
            teams = [{**t, **totals[t["abbrev"]]} for t in teams]
        result = draft_order.compute_draft_order(
            teams, regular, prev_regular if prev_regular is not None else draft_order.games_before_last_session(regular),
            trades=live, playoffs=playoff_games)
        rows = result["rows"]
        teams_by_abbrev = {t["abbrev"]: t for t in teams}
        footnotes = ([draft_order.conditional_legend()] if live else []) + ([basis_note] if basis_note else []) + draft_order.TIEBREAK_LEGEND
        fig = bot_charts.draft_order_fig(rows, teams_by_abbrev, footnotes=footnotes,
                                         title=f"Season {season + 1} Draft Order" + basis_label + ("" if live else " (no pick trades applied)"))
        bot_charts.apply_dark_theme(fig)
        w, h = fig.layout.width, fig.layout.height
        raw_buf = io.BytesIO()
        fig.write_image(raw_buf, format="png", scale=bot_charts.DRAFT_ORDER_SCALE, width=w, height=h)
        png = bot_charts.composite_draft_order_logos(raw_buf.getvalue(), rows, teams_by_abbrev)
        buf = io.BytesIO(png)
        buf.seek(0)
        # a second image (or a few) walking through every tie that set a pick, a division title or a seed
        import pioball_render
        pages = (pioball_render.render_draft_tiebreaks(
            result["ties"], f"Season {season} Playoff Seeding - Tiebreaker Resolution") if result["ties"] else [])
        by_seed = {lg: [{"seed": i, "abbrev": a, "logo_path": bot_charts._local_logo_path(teams_by_abbrev[a].get("logo_url")),
                         "record": f"{teams_by_abbrev[a].get('wins') or 0}-{teams_by_abbrev[a].get('losses') or 0}"}
                        for i, a in enumerate(abbrevs, start=1)] for lg, abbrevs in result["bracket"].items()}
        played = draft_order.bracket_results(result["bracket"], finals)
        any_played = any(g for k in ("wc", "lcr") for v in played[k].values() for g in (v if isinstance(v, list) else [v]))             or played["toos"]
        subtitle = ("Seeds from the regular season; playoff results as played" if any_played else
                    "Projected from current standings" if live else "Seeds from the final regular-season standings")
        if played["unmatched"]:
            subtitle += f" ({played['unmatched']} playoff game(s) don't fit the projected field)"
        bracket_buf = pioball_render.render_bracket(by_seed, f"Season {season} Playoff Bracket", subtitle, results=played)
        info = pioball_render.team_info(teams, result)
        names = {"GL": "Galactic League", "LL": "Liberty League"}
        standings_buf = pioball_render.render_standings(result["layout"], info, names, f"Season {season} Standings{basis_label}")
        wildcard_buf = pioball_render.render_wildcard(result["layout"], info, names, f"Season {season} Wild Card Standings{basis_label}")
        by_team_buf = pioball_render.render_draft_by_team(
            rows, info, f"Season {season + 1} Draft Picks by Team{basis_label}" + ("" if live else " (no pick trades applied)"))
        return "ok", (buf, by_team_buf, pages, [bracket_buf, standings_buf, wildcard_buf])

    status, payload = await asyncio.to_thread(_build)
    if status == "bad_team_count":
        await interaction.followup.send(
            f"Expected {draft_order.TEAMS_PER_ROUND} teams for season {season}, found {payload}.", ephemeral=True)
        return
    buf, by_team_buf, pages, leading = payload
    files = [discord.File(f, filename=n) for f, n in zip(leading, ("playoff_bracket.png", "standings.png", "wildcard.png"))]
    files.append(discord.File(buf, filename="draft_order.png"))
    files.append(discord.File(by_team_buf, filename="draft_by_team.png"))
    files += [discord.File(p, filename=f"tiebreaks_{i}.png") for i, p in enumerate(pages[:5], start=1)]   # Discord takes 10 files a message
    await interaction.followup.send(files=files)


bot.tree.add_command(pitcher_group)
bot.tree.add_command(pitcher_radial_group)
bot.tree.add_command(pitcher_radial_adv_group)
bot.tree.add_command(pitcher_analysis_group)
bot.tree.add_command(pitcher_likelihood_group)
bot.tree.add_command(batter_group)
bot.tree.add_command(catcher_group)
bot.tree.add_command(catcher_radial_group)
bot.tree.add_command(game_group)
bot.tree.add_command(manager_group)
bot.tree.add_command(matchup_group)
bot.tree.add_command(league_group)


@bot.event
async def on_ready() -> None:
    # Always sync globally so every server the bot is in eventually gets
    # commands (can take up to an hour to propagate). If DISCORD_GUILD_ID is
    # also set (for fast local iteration), additionally push to that one
    # guild for instant feedback - but global sync never gets skipped just
    # because a dev happened to have that var set in their shell.
    await bot.tree.sync()
    print("Synced commands globally (may take up to an hour to appear)")
    if TEST_GUILD_ID:
        guild = discord.Object(id=int(TEST_GUILD_ID))
        bot.tree.copy_global_to(guild=guild)
        await bot.tree.sync(guild=guild)
        print(f"Also synced commands to test guild {TEST_GUILD_ID} for instant testing")
    print(f"Logged in as {bot.user}")


if __name__ == "__main__":
    bot.run(TOKEN)
