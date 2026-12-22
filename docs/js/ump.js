/* Ump suite: type in a pitch, a swing and a result for a live game's plate appearance and watch the real replay animation of it
 * before the play reaches the plays data.
 *
 * Opened with /?ump (docs/tools/ump_suite/ redirects there) or KMUmpSuite.open(). Nothing is sent anywhere: the row is built here and
 * played as a replay slide by app.js (KMUmp.play).
 *
 * Where the row comes from: tools/key_moments_build.py (_ump_templates) builds, for every live game's "Now Batting" placeholder, the
 * row each possible result would produce through the same code that builds recorded plays (data/ump_templates.json: the placeholder,
 * the fields every result shares, and what each result changes). This page only merges those and adds the pitch / swing / diff, so
 * the animation is the one the recorded play will get. tools/ump_parity_test.py checks that against real plays.
 * The suggested result is the sheet calculator (sheet_calculator.js, an exact port) run on the batter and pitcher builds.
 */
(function () {
  "use strict";

  var modal = null, els = {};
  var tpl = null;            // data/ump_templates.json
  var meta = null, players = null, params = null;
  var calcLoaded = null;     // promise for sheet_calculator.js
  var chosenGame = "";

  // The order the results are listed in (anything not named goes last, alphabetically).
  var ORDER = ["HR", "3B", "2B", "2BWH", "1B", "1BWH", "1BWH2", "IF1B", "BB", "IBB", "K", "FO", "DFO", "SacF", "DSacF", "PO", "GO", "GORA", "FC",
    "FC3rd", "FCH", "DP", "DP21", "DP31", "DP32", "DPH1", "DPRun", "LODP", "TP", "LOTP", "B1B", "B1BWH", "SacB", "BGO", "BFC", "BDP",
    "SB", "SB2", "SB3", "SB32", "SB4", "SB42", "SB43", "SB432", "CS", "CS2", "CS3", "CS4", "KCS", "Balk",
    "AutoBB", "AutoK", "AutoSB", "bAuto", "pAuto", "cAuto"];
  var NO_NUMBERS = /^(AutoBB|AutoK|AutoSB|bAuto|pAuto|cAuto|IBB|Balk)$/;   // no pitch, swing or roll to show
  var STEAL = /^(SB|CS|KCS)/;                                              // the runner's roll and the catcher's throw instead of a pitch and swing

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) { if (!r.ok) throw new Error(url + " " + r.status); return r.json(); });
  }
  function circDiff(a, b) { var d = Math.abs(a - b); return Math.min(d, 1000 - d); }
  function intOrNull(v) { v = String(v == null ? "" : v).trim(); return /^\d{1,4}$/.test(v) ? Number(v) : null; }
  function inWheel(n) { return n != null && n >= 1 && n <= 1000; }

  function build() {
    if (modal) return;
    modal = document.createElement("div");
    modal.className = "modal ump-modal";
    modal.id = "ump-modal";
    modal.hidden = true;
    modal.innerHTML =
      '<div class="modal-card">' +
        '<div class="modal-head"><strong>Ump Suite</strong><button type="button" class="link-btn" id="ump-close">Close</button></div>' +
        '<div class="modal-body"><div id="ump-form">' +
          '<div class="fb-field"><span>Game</span><div class="ump-games" id="ump-game" role="radiogroup" aria-label="Live game"></div></div>' +
          '<div class="ump-board" id="ump-situation"></div>' +
          '<label class="fb-field"><span>Strategy</span><select id="ump-strategy">' +
            '<option value="normal">Normal swing</option><option value="hnr">Hit and run</option>' +
            '<option value="infield">Infield in</option><option value="bunt">Bunt</option></select></label>' +
          '<div class="ump-row" id="ump-nums-ps">' +
            '<label class="fb-field"><span>Pitch</span><input type="text" id="ump-pitch" inputmode="numeric" maxlength="4" autocomplete="off" placeholder="1-1000"></label>' +
            '<label class="fb-field"><span>Swing</span><input type="text" id="ump-swing" inputmode="numeric" maxlength="4" autocomplete="off" placeholder="1-1000"></label>' +
          "</div>" +
          '<div class="ump-row" id="ump-nums-ts" hidden>' +
            '<label class="fb-field"><span>Catcher throw</span><input type="text" id="ump-throw" inputmode="numeric" maxlength="4" autocomplete="off" placeholder="1-1000"></label>' +
            '<label class="fb-field"><span>Runner steal</span><input type="text" id="ump-steal" inputmode="numeric" maxlength="4" autocomplete="off" placeholder="1-1000"></label>' +
          "</div>" +
          '<div class="ump-diff" id="ump-diff"></div>' +
          '<label class="fb-field"><span>Result</span><select id="ump-result"></select></label>' +
          '<div class="ump-hint" id="ump-hint"></div>' +
          '<div class="fb-actions"><button type="button" class="link-btn" id="ump-refresh">Refresh game data</button>' +
            '<button type="button" class="chip fb-send" id="ump-play">Play animation</button></div>' +
          '<div class="ump-note" id="ump-note"></div>' +
        "</div></div></div>";
    document.body.appendChild(modal);
    ["game", "situation", "strategy", "pitch", "swing", "throw", "steal", "diff", "result", "hint", "play", "refresh", "note", "nums-ps", "nums-ts"]
      .forEach(function (k) { els[k] = $("ump-" + k); });
    $("ump-close").addEventListener("click", close);
    modal.addEventListener("click", function (e) { if (e.target === modal) close(); });
    // The replay listens for keys on the document (space = pause, arrows = step); typing here must not reach it.
    modal.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.key === "Escape") close();
      else if (e.key === "Enter" && e.target.tagName !== "SELECT") { e.preventDefault(); play(); }
    });
    els.game.addEventListener("click", function (e) {
      var b = e.target.closest("[data-game]");
      if (!b || b.getAttribute("data-game") === chosenGame) return;
      chosenGame = b.getAttribute("data-game");
      resetResult();
      fillGames();
    });
    ["pitch", "swing", "throw", "steal"].forEach(function (k) { els[k].addEventListener("input", refreshAuto); });
    els.strategy.addEventListener("change", refreshAuto);
    els.result.addEventListener("change", refreshAuto);
    els.play.addEventListener("click", play);
    els.refresh.addEventListener("click", function () { load(true); });
  }

  function open() {
    build();
    modal.hidden = false;
    load(false);
  }
  function close() { if (modal) modal.hidden = true; }

  function loadCalc() {
    if (window.SheetCalculator) return Promise.resolve();
    if (!calcLoaded) {
      calcLoaded = new Promise(function (ok) {
        var s = document.createElement("script");
        s.src = "js/sheet_calculator.js";
        s.onload = function () { ok(); };
        s.onerror = function () { ok(); };   // no suggestion, the result stays a manual pick
        document.head.appendChild(s);
      });
    }
    return calcLoaded;
  }

  function load(force) {
    els.note.textContent = "Loading live games...";
    var jobs = [getJSON("data/ump_templates.json")];
    if (force || !meta) jobs.push(getJSON("data/meta.json"), getJSON("data/players.json"), getJSON("data/calculator_params.json"));
    return Promise.all(jobs.concat([loadCalc()])).then(function (r) {
      tpl = r[0];
      if (r.length > 2) { meta = r[1]; players = {}; r[2].forEach(function (p) { players[p.id] = p; }); params = r[3]; }
      fillGames();
      els.note.textContent = "";
    }).catch(function () {
      els.note.textContent = "Could not load the live game data.";
    });
  }

  function teamLogo(abbr, cls) {
    var url = meta && meta.teams && meta.teams[abbr] && meta.teams[abbr].logo_url;
    return url ? '<img class="' + cls + '" src="' + esc(url) + '" alt="" loading="lazy">' : "";
  }
  function inningMark(p) {
    return '<span class="ump-inn"><span class="tri ' + (p.half === "top" ? "up" : "down") + '"></span>' + p.inning + "</span>";
  }

  function fillGames() {
    var codes = Object.keys((tpl && tpl.games) || {}).sort();
    if (!codes.length) {
      els.game.innerHTML = '<div class="ump-empty">No live games right now</div>';
      els.situation.innerHTML = '<div class="ump-empty">A game appears here once its lineups are on the sheet.</div>';
      els.play.disabled = true;
      return;
    }
    if (!chosenGame || codes.indexOf(chosenGame) < 0) chosenGame = codes[0];
    els.game.innerHTML = codes.map(function (c) {
      var p = tpl.games[c].ph, on = c === chosenGame;
      return '<button type="button" class="ump-game' + (on ? " on" : "") + '" data-game="' + c + '" role="radio" aria-checked="' + on + '">' +
        teamLogo(p.away_team_abbr, "ump-glogo") + "<span>" + esc(p.away_team_abbr) + "</span><em>@</em>" +
        teamLogo(p.home_team_abbr, "ump-glogo") + "<span>" + esc(p.home_team_abbr) + "</span>" + inningMark(p) + "</button>";
    }).join("");
    els.play.disabled = false;
    renderGame();
  }

  function rank(r) { var i = ORDER.indexOf(r); return i < 0 ? 1000 : i; }

  function resultLabel(r) {
    var name = meta && meta.result_labels && meta.result_labels[r];
    return name && name !== r ? name + " (" + r + ")" : r;
  }

  function renderGame() {
    var g = tpl.games[chosenGame];
    if (!g) return;
    var p = g.ph;
    var ago = tpl.built_at ? Math.max(0, Math.round((Date.now() - Date.parse(tpl.built_at)) / 60000)) : null;
    var bat = players && players[p.batter_id], pit = players && players[p.pitcher_id];
    function line(role, name, who, keys) {
      var bits = [];
      if (who && who.hand) bits.push(who.hand);
      if (who && who.bld) keys.forEach(function (k) { if (who.bld[k[0]] != null) bits.push(k[1] + " " + who.bld[k[0]]); });
      return '<div class="ump-person"><span class="ump-role">' + role + '</span><span class="ump-pname">' + esc(name) + '</span>' +
        '<span class="ump-pmeta">' + esc(bits.join("  ")) + "</span></div>";
    }
    var runners = ["1B", "2B", "3B"].filter(function (b) { return p.on_base_runners && p.on_base_runners[b]; }).map(function (b) {
      var r = p.on_base_runners[b];
      return '<div class="ump-person"><span class="ump-role">ON ' + b + '</span><span class="ump-pname">' + esc(r[0]) + '</span>' +
        '<span class="ump-pmeta">' + (r[2] != null ? "SPD " + r[2] : "") + "</span></div>";
    }).join("");
    var svg = (meta && meta.bases_svg && meta.bases_svg[p.obc_before]) || "";
    var dots = [0, 1].map(function (i) { return '<span class="dot' + (i < p.outs_before ? " on" : "") + '"></span>'; }).join("");
    els.situation.innerHTML =
      '<div class="sb-body"><div class="sb-teams">' +
        '<div class="sb-row' + (p.half === "top" ? " batting" : "") + '">' + teamLogo(p.away_team_abbr, "sb-logo") + '<span class="sb-abbr">' + esc(p.away_team_abbr) + '</span><span class="sb-score">' + p.away_score + "</span></div>" +
        '<div class="sb-row' + (p.half === "bottom" ? " batting" : "") + '">' + teamLogo(p.home_team_abbr, "sb-logo") + '<span class="sb-abbr">' + esc(p.home_team_abbr) + '</span><span class="sb-score">' + p.home_score + "</span></div>" +
      '</div><div class="sb-state"><div class="inning-indicator"><div class="tri ' + (p.half === "top" ? "up" : "down") + '"></div><div class="inning-num">' + p.inning + "</div></div>" +
        '<div class="state-stack">' + svg + '<div class="outs-dots">' + dots + "</div></div></div></div>" +
      '<div class="ump-people">' +
        line("PITCHING", p.pitcher_name, pit, [["mov", "MOV"], ["cmd", "CMD"], ["vel", "VEL"], ["awr", "AWR"]]) +
        line("AT BAT", p.batter_name, bat, [["con", "CON"], ["eye", "EYE"], ["pwr", "POW"], ["spd", "SPD"]]) +
        runners + "</div>" +
      '<div class="ump-age">Game data from ' + (ago == null ? "the last build" : ago + (ago === 1 ? " minute" : " minutes") + " ago") +
      ". If a pitcher, batter or runner changed since, the animation will not match.</div>";
    var keep = els.result.value;
    var list = g.results.slice().sort(function (a, b) { return rank(a) - rank(b) || (a < b ? -1 : 1); });
    els.result.innerHTML = '<option value="">Suggested from pitch and swing</option>' +
      list.map(function (r) { return '<option value="' + r + '">' + esc(resultLabel(r)) + "</option>"; }).join("");
    if (keep && list.indexOf(keep) >= 0) els.result.value = keep;
    refreshAuto();
  }

  function resetResult() { els.result.value = ""; }

  /* The result the sheet calculator gives for this matchup and diff, or null when it cannot say. */
  function suggested(g, diff) {
    if (!window.SheetCalculator || !params || diff == null) return null;
    var p = g.ph, b = players && players[p.batter_id], q = players && players[p.pitcher_id];
    if (!b || !q || !b.bld || !q.bld || !b.hand || !q.hand) return null;
    var speeds = ["1B", "2B", "3B"].map(function (base) {
      var r = p.on_base_runners && p.on_base_runners[base];
      return r ? (r[2] == null ? 3 : r[2]) : null;
    });
    var strat = els.strategy.value;
    var calc;
    try {
      calc = new window.SheetCalculator(params).compute({
        pit_hand: q.hand, pit_mov: q.bld.mov, pit_cmd: q.bld.cmd, pit_vel: q.bld.vel, pit_awr: q.bld.awr,
        bat_hand: b.hand, bat_con: b.bld.con, bat_eye: b.bld.eye, bat_pow: b.bld.pwr, bat_spd: b.bld.spd,
        runner_speeds: speeds, outs: p.outs_before, hit_and_run: strat === "hnr", infield_in: strat === "infield",
      });
    } catch (e) { return null; }
    var ranges = strat === "bunt" ? calc.bunt_ranges : calc.swing_ranges;
    for (var i = 0; i < ranges.length; i++) if (diff >= ranges[i][2] && diff <= ranges[i][3]) return ranges[i][0];
    return null;
  }

  /* What the form currently says: {result, auto, diff, pitch, swing, thr, stl, ok, message}. */
  function read() {
    var g = tpl && tpl.games[chosenGame];
    var out = { g: g, ok: false, message: "" };
    if (!g) { out.message = "Pick a game."; return out; }
    var manual = els.result.value;
    var pitch = intOrNull(els.pitch.value), swing = intOrNull(els.swing.value);
    var thr = intOrNull(els.throw.value), stl = intOrNull(els.steal.value);
    var needsSteal = manual && STEAL.test(manual);
    var noNums = manual && NO_NUMBERS.test(manual);
    els["nums-ps"].hidden = !!(needsSteal || noNums);
    els["nums-ts"].hidden = !needsSteal;
    var diff = null;
    if (needsSteal) { if (inWheel(thr) && inWheel(stl)) diff = circDiff(thr, stl); }
    else if (!noNums && inWheel(pitch) && inWheel(swing)) diff = circDiff(pitch, swing);
    var result = manual, auto = false;
    if (!manual && diff != null) { result = suggested(g, diff); auto = true; }
    Object.assign(out, { result: result, auto: auto, diff: diff, pitch: pitch, swing: swing, thr: thr, stl: stl, needsSteal: needsSteal, noNums: noNums });
    if (!noNums && !needsSteal && !manual && (!inWheel(pitch) || !inWheel(swing))) { out.message = "Enter a pitch and a swing (1-1000), or pick a result."; return out; }
    if (needsSteal && diff == null) { out.message = "Enter the catcher throw and the runner steal (1-1000)."; return out; }
    if (!result) { out.message = "The calculator could not give a result for this matchup. Pick one from the list."; return out; }
    if (g.results.indexOf(result) < 0) { out.message = (resultLabel(result)) + " is not possible with " + g.ph.outs_before + (g.ph.outs_before === 1 ? " out" : " outs") + " and these runners. Pick another result."; return out; }
    if (manual && !noNums && !needsSteal && diff == null) { out.message = "Enter a pitch and a swing (1-1000)."; return out; }
    out.ok = true;
    return out;
  }

  function refreshAuto() {
    var s = read();
    els.diff.textContent = s.diff == null ? "" : "Diff " + s.diff;
    els.hint.className = "ump-hint";
    if (s.ok && s.auto) els.hint.textContent = "Result from the sheet calculator: " + resultLabel(s.result) + ". Pick one from the list to override.";
    else if (s.ok) els.hint.textContent = "";
    else els.hint.textContent = s.message;
    els.play.disabled = !s.ok;
  }

  function mergedRow(s) {
    var g = s.g, row = Object.assign({}, g.ph, g.common, g.t[s.result]);
    g.drop.forEach(function (k) { delete row[k]; });
    if (s.needsSteal) { row.throw_num = s.thr; row.steal_num = s.stl; row.pitch = null; row.swing = null; }
    else { row.pitch = s.noNums ? null : s.pitch; row.swing = s.noNums ? null : s.swing; }
    row.diff = s.diff;
    // the two tags a recorded row gets from its diff
    var tags = (row.tags || []).filter(function (t) { return t !== "zero_diff" && t !== "five_hundred_diff"; });
    if (s.diff === 0) tags.push("zero_diff");
    if (s.diff === 500) tags.push("five_hundred_diff");
    if (tags.length !== (row.tags || []).length) row.is_key_moment = true;
    row.tags = tags;
    return row;
  }

  function play() {
    var s = read();
    refreshAuto();
    if (!s.ok) return;
    if (!window.KMUmp) { els.hint.textContent = "The replay is still loading. Try again in a moment."; return; }
    var row = mergedRow(s);
    els.play.disabled = true;
    window.KMUmp.play(s.g.ph.game_code, s.g.ph.session_number, row).then(function () {
      els.play.disabled = false;
    }, function () {
      els.play.disabled = false;
      els.hint.textContent = "Could not start the replay.";
    });
  }

  /* The same thing the form does, without the form: used by the PioBall bot's /preview (it loads this page in a headless browser and
   * films the replay). o = {game, pitch, swing, throw, steal, result, strategy}. Resolves {ok, message, result, auto, diff}. */
  function headless(o) {
    build();
    return load(false).then(function () {
      var g = tpl && tpl.games && tpl.games[String(o.game)];
      if (!g) return { ok: false, message: "That game is not live right now." };
      chosenGame = String(o.game);
      resetResult();
      fillGames();
      els.strategy.value = o.strategy || "normal";
      els.pitch.value = o.pitch == null ? "" : o.pitch;
      els.swing.value = o.swing == null ? "" : o.swing;
      els.throw.value = o["throw"] == null ? "" : o["throw"];
      els.steal.value = o.steal == null ? "" : o.steal;
      if (o.result) {
        els.result.value = o.result;
        if (els.result.value !== o.result) return { ok: false, message: resultLabel(o.result) + " is not possible with " + g.ph.outs_before + (g.ph.outs_before === 1 ? " out" : " outs") + " and these runners." };
      }
      var s = read();
      if (!s.ok) return { ok: false, message: s.message };
      var row = mergedRow(s);
      return window.KMUmp.play(g.ph.game_code, g.ph.session_number, row).then(function () {
        return { ok: true, result: s.result, auto: s.auto, diff: s.diff, batter: row.batter_name, pitcher: row.pitcher_name };
      });
    });
  }

  window.KMUmpSuite = { open: open, headless: headless };
  if (/(^|[?&])ump(=|&|$)/.test(location.search)) {
    var start = function () { window.setTimeout(open, 400); };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  }
})();
