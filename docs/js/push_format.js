/* Custom notification layouts: the JS half of tools/push_format.py (same text, see tools/push_format_parity_test.py). Change both together.
 * Used by push.js for the layout editor's live preview; the real alerts are rendered by the sender in Python.
 *
 * A layout is { l: [[component, ...], ...], bs, nb, np, wm, pv } - the options are described in push_format.py. */
(function () {
  "use strict";
  var COMPONENTS = [
    ["score", "Score"], ["inning", "Inning"], ["batter", "Batter"], ["batter_last", "Batter (last name)"], ["result", "Result (1B)"], ["result_full", "Result (Single)"],
    ["pitcher", "vs Pitcher"], ["pitcher_last", "vs Pitcher (last name)"], ["scoring", "Who scored"],
    ["bases", "Bases ◇ ◆ ◇"], ["bases_words", "Bases (words)"], ["outs", "Outs"], ["wpa", "WPA"], ["lev", "Leverage"],
    ["wp", "Win prob"], ["wp_change", "Win prob (before → after)"], ["diff", "Pitch · swing · diff"], ["diff_short", "P · S · D (short)"], ["tags", "Key moment tags"],
    ["la", "Launch angle"], ["ev", "Exit velocity"], ["dist", "Distance"], ["flight", "Exit velo · angle · distance"],
    ["or", "or"]   // not a component: splits a line into alternatives, the first with any text is shown (see render)
  ];
  var MAX_LINES = 5;
  // the one option left: whose side WPA and win probability are from. Bases, names and the win probability wording are components now
  // (bases / bases_words, batter / batter_last, pitcher / pitcher_last, wp / wp_change); the old option values are turned into them by upgrade()
  var DEFAULTS = { pv: "hit" };
  var CHOICES = { pv: ["hit", "feat"] };
  var OPTION_KEYS = ["pv"];
  var SWAPS = [["bs", "words", "bases", "bases_words"], ["nb", "last", "batter", "batter_last"], ["np", "last", "pitcher", "pitcher_last"], ["wm", "change", "wp", "wp_change"]];
  // the title of an alert: see title() below and tools/push_format.py (SCORE_PHRASE, BARE_PHRASE, OUT_WORD, title) - keep them the same
  var SCORE_PHRASE = {
    "1B": "SINGLE", "1BWH": "SINGLE", "1BWH2": "SINGLE", "IF1B": "SINGLE", "B1B": "SINGLE", "2B": "DOUBLE", "2BWH": "DOUBLE", "3B": "TRIPLE",
    "SacF": "SAC FLY", "DSacF": "SAC FLY", "BB": "WALK", "IBB": "WALK", "AutoBB": "WALK",
    "GO": "RBI GROUNDOUT", "GORA": "RBI GROUNDOUT", "FO": "RBI FLYOUT", "DFO": "RBI FLYOUT",
    "FC": "RBI FIELDER'S CHOICE", "FC3rd": "RBI FIELDER'S CHOICE", "FCH": "RBI FIELDER'S CHOICE", "BFC": "RBI FIELDER'S CHOICE",
    "DP": "RBI DOUBLE PLAY", "DP21": "RBI DOUBLE PLAY", "DP31": "RBI DOUBLE PLAY", "DPRun": "RBI DOUBLE PLAY", "DPH1": "RBI DOUBLE PLAY",
    "LODP": "RBI DOUBLE PLAY", "cAuto": "STOLEN BASE"
  };
  var BARE_PHRASE = ["SINGLE", "DOUBLE", "TRIPLE"];
  var LAST_INNING = 6;   // MLN games are six innings; the home team batting in the last inning or later is playing for the win
  var STEAL_TITLE = { SB3: "STEAL OF THIRD", SB4: "STEAL OF HOME" };   // a stolen base with no call: any other is STOLEN BASE; a caught stealing with no call is CAUGHT STEALING
  var STEAL_BASE = { SB: "2ND", SB2: "2ND", SB3: "3RD", SB4: "HOME", CS: "2ND", CS2: "2ND", CS3: "3RD", CS4: "HOME" };   // the base stolen / the base he was thrown out at
  var STEAL_CALL_PERIOD = { SB: 3, SB2: 3, CS: 2, CS2: 2 };   // a steal of 2nd draws a call 1 time in 3, a caught stealing at 2nd 1 in 2; the rarer bases always do
  var BASE_NAME = ["3RD", "2ND", "1ST"];   // the obc string is 3rd, 2nd, 1st
  var OUT_WORD = { K: ["K", "STRIKEOUT"], GO: ["GROUNDOUT", "GROUNDOUT"], FO: ["FLYOUT", "FLYOUT"], DFO: ["FLYOUT", "FLYOUT"], PO: ["POPOUT", "POPOUT"] };
  // custom calls: famous broadcast lines that replace the title of a few important plays (see callTitle and call_title in tools/push_format.py - keep them the same)
  var TITLE_MAX = 23;   // iOS cuts a title at about 23 characters
  var HOMER_CALLS = ["PUT IT ON THE BOARD!", "IT IS OUTTA HERE!", "GOING, GOING, GONE!", "BACK, BACK, BACK!", "ADIÓS, BÉISBOL!", "SANTA MARIA!", "BYE BYE BABY!",
    "SEE YA!", "SWUNG ON AND BELTED", "HOLY TOLEDO!", "[NAME] GOES YARD", "GOT A CHANCE... GONE!", "TOUCH 'EM ALL!", "KISS IT GOODBYE!"];
  var WALK_OFF_CALLS = ["GO CRAZY, FOLKS!"];
  var GRAND_SLAM_CALL = "GRAND SALAMI";
  var DAGGER_CALL = "IS THIS THE DAGGER?";
  var STRIKEOUT_CALLS = ["HE GONE!", "GRAB SOME PINE, MEAT", "STRIIIIKE THREE!", "RUNG 'EM UP", "PUNCHED OUT"];
  var DOUBLE_PLAY_CALLS = ["2 FOR THE PRICE OF 1", "PITCHER'S BEST FRIEND", "[TEAM] TURN 2"];
  // Batted-ball descriptions, from a play's flight summary (tools/flight_summary.py, the same numbers the animation draws; m.flight = {la, ev, dist, zone, over}).
  // They reword the headline of a hit or home run when the new wording fits a title (see flight_title in tools/push_format.py - keep them the same).
  var BLOOP_LA = 12, BLOOP_DIST = 170, BLOOP_EV = 90, SEEING_EYE_LA = 0, WALL_FT = 355, GAP_FT = 335;
  var HR_NO_DOUBT_FT = 436, HR_MOONSHOT_LA = 31, HR_LASER_LA = 24, HR_LASER_EV = 100, HR_SCRAPER_FT = 395;
  var HIT_NOUN = { "1B": "SINGLE", "2B": "DOUBLE", "2BWH": "DOUBLE", "3B": "TRIPLE" };
  var HR_WORD = { inside_park: "INSIDE-THE-PARK HR", no_doubter: "NO-DOUBTER", moonshot: "MOONSHOT", laser: "LASER", scraper: "WALL-SCRAPER" };
  var CAUGHT_STEALING_CALLS = ["GUNNED DOWN", "CUT DOWN AT [BASE]", "NOT TODAY", "NO SOUP FOR YOU", "NOT IN MY HOUSE", "YOU SHALL NOT PASS", "TOO SLOW"];   // every caught stealing draws one ([BASE] is 2ND, 3RD or HOME)
  var STOLEN_BASE_CALLS = ["SWIPES [BASE]", "OFF TO THE RACES", "RUNNING WILD!"];   // every stolen base (not a double steal) draws one
  var PLAIN_HOMERS = ["SOLO HOMER", "2-RUN HOMER", "3-RUN HOMER"];
  // the first run of the game: it replaces the GO-AHEAD title every time, unless a call above (the homer tiers) already took the play; [OFF] is the batting team's abbreviation
  var FIRST_RUN_CALLS = ["[OFF] DRAWS 1ST BLOOD", "[OFF] STRIKES FIRST", "[OFF] PUSHES 1ST ACROSS", "[OFF] OPENS THE SCORING", "[OFF] SCORES FIRST", "[OFF] ON THE BOARD 1ST"];
  var HIGH_PERIOD = 3, MEANINGFUL_PERIOD = 10, STRIKEOUT_PERIOD = 3, STRIKEOUT_LEVERAGE = 2.0, DOUBLE_PLAY_PERIOD = 2, DOUBLE_PLAY_LEVERAGE = 1.5;
  var TEAMS = {};   // abbreviation -> nickname, set by setTeams() for [TEAM]
  var CLASSIC = { l: [["score", "inning"], ["batter"], ["pitcher"], ["scoring", "or", "diff_short"], ["result", "bases", "outs"]] };   // line 4: who scored, else P · S · D
  var SPOTLIGHT = { l: [["tags"], ["score", "inning"], ["batter_last", "pitcher_last"], ["scoring", "or", "diff_short"], ["result_full", "bases", "outs"]] };   // the default for key moments (tools/push_format.py SPOTLIGHT)

  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  // an older save: see upgrade() in push_format.py
  function upgrade(fmt) {
    var out = {};
    Object.keys(fmt).forEach(function (k) { if (k !== "r" && k !== "b") out[k] = fmt[k]; });
    if (has(fmt, "r")) {
      var res = fmt.r === "label" ? "result_full" : "result";
      out.l = (fmt.l || []).map(function (line) {
        var n = [];
        (Array.isArray(line) ? line : []).forEach(function (cid) { if (cid === "result") n.push("batter", res); else n.push(cid); });
        return n;
      });
    }
    if (has(fmt, "b") && !has(out, "bs")) out.bs = fmt.b;
    SWAPS.forEach(function (s) {   // an old option value becomes the matching component
      if (out[s[0]] === s[1]) out.l = (out.l || []).map(function (line) { return Array.isArray(line) ? line.map(function (cid) { return cid === s[2] ? s[3] : cid; }) : line; });
    });
    SWAPS.forEach(function (s) { delete out[s[0]]; });
    return out;
  }
  // every option present and valid, keys in a fixed order (push.js compares these to find the active preset)
  function normalize(fmt) {
    fmt = upgrade(fmt || {});
    var out = { l: (fmt.l || []).map(function (line) { return Array.isArray(line) ? line.slice() : []; }).slice(0, MAX_LINES) };   // the lines are copied: a caller that edits them must not change the layout it passed in
    OPTION_KEYS.forEach(function (k) { out[k] = CHOICES[k].indexOf(fmt[k]) !== -1 ? fmt[k] : DEFAULTS[k]; });
    return out;
  }
  function P(l, opts) { var f = { l: l }; Object.keys(opts || {}).forEach(function (k) { f[k] = opts[k]; }); return normalize(f); }
  var PRESETS = [
    ["Classic", P(CLASSIC.l)],
    ["Spotlight", P(SPOTLIGHT.l)],
    ["Headline", P([["batter_last", "result_full"], ["score", "inning"], ["pitcher_last"], ["scoring", "or", "diff_short"], ["bases", "outs"]])],
    ["Slim", P([["score", "inning", "outs"], ["batter", "result"]])],
    ["Analytics", P([["score", "inning"], ["batter", "pitcher_last"], ["result", "scoring"], ["wp", "wpa", "lev"], ["bases", "outs"]])],
    ["Detailed", P([["score", "inning"], ["batter", "pitcher_last"], ["diff"], ["result", "scoring"], ["bases", "outs"]])]
  ];

  // Sample plays for the preview (the fields the renderer reads, as in plays_NN.json; the win probability fields are the batting team's)
  var SAMPLES = [
    { name: "Single", m: { result: "1B", half: "top", inning: 2, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 1, home_score: 0,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_after: "001", outs_after: 0,
      featured_name: "Orb Hayes", featured_last: "Hayes", featured_side: "batting", featured_team_abbr: "SUN", off_team_abbr: "SUN",
      wpa: 0.042, win_prob_before: 0.578, win_prob_after: 0.62, featured_wpa: 0.042, featured_wp_after: 0.62,
      leverage_after: 1.3, pitch: 612, swing: 398, diff: 214, tags: [] } },
    { name: "Go-ahead double", m: { result: "2B", half: "bottom", inning: 5, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 3, home_score: 4,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: ["Hayes", "Kerrigan"], scoring_full: ["Orb Hayes", "Milo Kerrigan"],
      obc_after: "010", outs_after: 1, featured_name: "Copernicus Hel", featured_last: "Hel", featured_side: "batting", featured_team_abbr: "RLY", off_team_abbr: "RLY",
      wpa: 0.187, win_prob_before: 0.523, win_prob_after: 0.71, featured_wpa: 0.187, featured_wp_after: 0.71,
      leverage_after: 2.6, pitch: 477, swing: 382, diff: 95, tags: ["risp", "run_scored", "lead_change", "high_leverage"],
      flight: { la: 21.4, ev: 102.4, dist: 352, zone: "RF_GAP", over: false } } },
    { name: "Strikeout", m: { result: "K", half: "top", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 2, home_score: 3,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_after: "011", outs_after: 3,
      featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "RLY", off_team_abbr: "SUN",
      counterpart_name: "Orb Hayes", counterpart_last: "Hayes",
      wpa: -0.064, win_prob_before: 0.41, win_prob_after: 0.346, featured_wpa: 0.064, featured_wp_after: 0.654,
      leverage_after: 0.9, pitch: 301, swing: 118, diff: 183, tags: ["risp"] } },
    { name: "Steal", m: { result: "SB2", half: "top", inning: 5, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 2, home_score: 2,
      batter_name: "Glorp Banner", batter_last: "Banner", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_after: "010", outs_after: 2,
      runner_name: "Copernicus Hel", runner_last: "Hel", featured_name: "Copernicus Hel", featured_last: "Hel", featured_side: "batting",
      counterpart_name: "Milo Kerrigan", counterpart_last: "Kerrigan", featured_team_abbr: "SUN", off_team_abbr: "SUN",
      wpa: -0.031, win_prob_before: 0.511, win_prob_after: 0.48, featured_wpa: -0.031, featured_wp_after: 0.48,
      leverage_after: 1.1, pitch: null, swing: null, throw_num: 599, steal_num: 640, diff: 41, tags: ["steal"] } },
    { name: "Walk-off HR", m: { result: "HR", half: "bottom", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 3, home_score: 4,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: ["Hel"], scoring_full: ["Copernicus Hel"],
      obc_after: "000", outs_after: 2, featured_name: "Orb Hayes", featured_last: "Hayes", featured_side: "batting", featured_team_abbr: "RLY", off_team_abbr: "RLY",
      wpa: 0.512, win_prob_before: 0.488, win_prob_after: 1, featured_wpa: 0.512, featured_wp_after: 1,
      leverage_after: null, pitch: 500, swing: 500, diff: 0, tags: ["run_scored", "walk_off", "game_winning", "zero_diff"] } },
    { name: "Grand slam", m: { result: "HR", half: "top", inning: 4, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 6, home_score: 2, runs: 4,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: ["Hel", "Kerrigan", "Banner", "Hayes"],
      scoring_full: ["Copernicus Hel", "Milo Kerrigan", "Glorp Banner", "Orb Hayes"], obc_before: "111", obc_after: "000", outs_after: 1,
      featured_name: "Orb Hayes", featured_last: "Hayes", featured_side: "batting", featured_team_abbr: "SUN", off_team_abbr: "SUN",
      wpa: 0.31, win_prob_before: 0.46, win_prob_after: 0.77, featured_wpa: 0.31, featured_wp_after: 0.77,
      leverage_after: 1.4, pitch: 733, swing: 702, diff: 31, tags: ["risp", "run_scored", "bases_loaded", "high_leverage", "wpa"] } },
    { name: "Bases-loaded K", m: { result: "K", half: "bottom", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 3, home_score: 2, runs: 0, is_key_moment: true,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "111", obc_after: "000", outs_after: 3, featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "SUN", off_team_abbr: "RLY",
      counterpart_name: "Copernicus Hel", counterpart_last: "Hel",
      wpa: -0.21, win_prob_before: 0.3, win_prob_after: 0.09, featured_wpa: 0.21, featured_wp_after: 0.91,
      leverage_after: null, pitch: 410, swing: 112, diff: 298, tags: ["risp", "bases_loaded", "high_leverage", "wpa"] } },
    { name: "Stranded", m: { result: "GO", half: "top", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 2, home_score: 2, runs: 0,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "011", obc_after: "000", outs_after: 3, featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "RLY", off_team_abbr: "SUN",
      counterpart_name: "Orb Hayes", counterpart_last: "Hayes",
      wpa: -0.12, win_prob_before: 0.55, win_prob_after: 0.43, featured_wpa: 0.12, featured_wp_after: 0.57,
      leverage_after: 2.1, pitch: 388, swing: 244, diff: 144, tags: ["risp", "high_leverage"] } },
    { name: "Tying run on 3rd", m: { result: "1B", half: "top", inning: 5, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 2, home_score: 3, runs: 0,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "010", obc_after: "101", outs_after: 1, featured_name: "Orb Hayes", featured_last: "Hayes", featured_side: "batting", featured_team_abbr: "SUN", off_team_abbr: "SUN",
      wpa: 0.07, win_prob_before: 0.31, win_prob_after: 0.38, featured_wpa: 0.07, featured_wp_after: 0.38,
      leverage_after: 2.2, pitch: 640, swing: 512, diff: 128, tags: ["risp", "high_leverage"] } },
    { name: "Winning run at the plate", m: { result: "BB", half: "bottom", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 4, home_score: 3, runs: 0,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "010", obc_after: "011", outs_after: 1, featured_name: "Copernicus Hel", featured_last: "Hel", featured_side: "batting", featured_team_abbr: "RLY", off_team_abbr: "RLY",
      wpa: 0.05, win_prob_before: 0.4, win_prob_after: 0.45, featured_wpa: 0.05, featured_wp_after: 0.45,
      leverage_after: 3.4, pitch: 300, swing: null, diff: null, tags: ["risp", "high_leverage"] } },
    { name: "Stranded tying run", m: { result: "K", half: "bottom", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 3, home_score: 2, runs: 0,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "101", obc_after: "000", outs_after: 3, featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "SUN", off_team_abbr: "RLY",
      counterpart_name: "Copernicus Hel", counterpart_last: "Hel",
      wpa: -0.3, win_prob_before: 0.4, win_prob_after: 0.0, featured_wpa: 0.3, featured_wp_after: 1,
      leverage_after: null, pitch: 410, swing: 112, diff: 298, tags: ["risp", "high_leverage", "wpa"] } },
    { name: "Leadoff double", m: { result: "2B", half: "bottom", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", away_score: 4, home_score: 4, runs: 0, is_half_inning_start: true,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [],
      obc_before: "000", obc_after: "010", outs_after: 0, featured_name: "Copernicus Hel", featured_last: "Hel", featured_side: "batting", featured_team_abbr: "RLY", off_team_abbr: "RLY",
      wpa: 0.16, win_prob_before: 0.5, win_prob_after: 0.66, featured_wpa: 0.16, featured_wp_after: 0.66,
      leverage_after: 3.2, pitch: 520, swing: 441, diff: 79, tags: ["wpa", "high_leverage"] } },
    // plays that roll a custom call (the play number decides the roll, see callTitle)
    { name: "Go-ahead HR, custom call", m: { result: "HR", half: "bottom", inning: 5, away_team_abbr: "SUN", home_team_abbr: "RLY", def_team_abbr: "SUN", away_score: 3, home_score: 4, runs: 1, play_num: 3,
      batter_name: "Copernicus Hel", batter_last: "Hel", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_before: "000", obc_after: "000", outs_after: 1,
      featured_name: "Copernicus Hel", featured_last: "Hel", featured_side: "batting", featured_team_abbr: "RLY", off_team_abbr: "RLY", batting_is_home: true,
      wpa: 0.21, win_prob_before: 0.46, win_prob_after: 0.67, featured_wpa: 0.21, featured_wp_after: 0.67,
      leverage: 1.8, leverage_after: 1.4, pitch: 620, swing: 590, diff: 30, tags: ["run_scored", "lead_change", "high_leverage", "wpa"] } },
    { name: "Strikeout, custom call", m: { result: "K", half: "top", inning: 6, away_team_abbr: "SUN", home_team_abbr: "RLY", def_team_abbr: "RLY", away_score: 2, home_score: 3, runs: 0, play_num: 3,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_before: "011", obc_after: "011", outs_after: 2,
      featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "RLY", off_team_abbr: "SUN", batting_is_home: false,
      counterpart_name: "Orb Hayes", counterpart_last: "Hayes",
      wpa: -0.12, win_prob_before: 0.4, win_prob_after: 0.28, featured_wpa: 0.12, featured_wp_after: 0.72,
      leverage: 2.6, leverage_after: 2.9, pitch: 410, swing: 112, diff: 298, tags: ["risp", "high_leverage"] } },
    { name: "Double play, custom call", m: { result: "DP", half: "top", inning: 5, away_team_abbr: "SUN", home_team_abbr: "RLY", def_team_abbr: "RLY", away_score: 2, home_score: 2, runs: 0, play_num: 1,
      batter_name: "Orb Hayes", batter_last: "Hayes", pitcher_name: "Eldritch Dancer", pitcher_last: "Dancer", scoring_names: [], scoring_full: [], obc_before: "001", obc_after: "000", outs_after: 3,
      featured_name: "Eldritch Dancer", featured_last: "Dancer", featured_side: "fielding", featured_team_abbr: "RLY", off_team_abbr: "SUN", batting_is_home: false,
      counterpart_name: "Orb Hayes", counterpart_last: "Hayes",
      wpa: -0.09, win_prob_before: 0.5, win_prob_after: 0.41, featured_wpa: 0.09, featured_wp_after: 0.59,
      leverage: 1.9, leverage_after: 1.2, pitch: 388, swing: 244, diff: 144, tags: ["double_play"] } }
  ];

  function tenths(x) {
    var n = Math.floor(Math.abs(x) * 10 + 0.5);
    return (x < 0 && n ? "-" : "") + Math.floor(n / 10) + "." + (n % 10);
  }
  function signedPct(x) {
    var n = Math.floor(Math.abs(x * 100) * 10 + 0.5);
    return (x < 0 && n ? "-" : "+") + Math.floor(n / 10) + "." + (n % 10) + "%";
  }
  function pct(x) { return Math.floor(Math.min(1, Math.max(0, x)) * 100 + 0.5); }
  function bases(m, style) {
    var obc = m.obc_after || "000", i;
    if (style === "words") {
      var on = [], names = [["1st", 2], ["2nd", 1], ["3rd", 0]];
      for (i = 0; i < 3; i++) if (obc.charAt(names[i][1]) === "1") on.push(names[i][0]);
      if (!on.length) return "Bases empty";
      if (on.length === 3) return "Bases loaded";
      return (on.length === 1 ? "Runner on " : "Runners on ") + (on.length === 1 ? on[0] : on[0] + " and " + on[1]);
    }
    return [0, 1, 2].map(function (k) { return obc.charAt(k) === "1" ? "◆" : "◇"; }).join(" ");
  }
  function outs(m) {
    var n = m.outs_after;
    if (n === null || n === undefined) return "";
    return n + " out" + (n === 1 ? "" : "s");
  }
  function nul(x) { return x === null || x === undefined; }
  // a player's name from the row's <key>_name, or <key>_last for the last-name style (full when the row has no last name)
  function name(m, key, style) {
    var full = m[key + "_name"] || "";
    return style === "last" ? (m[key + "_last"] || full) : full;
  }

  // [batter or runner, "vs pitcher" or "vs catcher"] with both names in one style, "full" or "last"
  function people(m, style) {
    var steal = m.result.slice(0, 2) === "SB" || m.result.slice(0, 2) === "CS" || m.result === "cAuto";
    if (steal) {
      var ckey = m.featured_side === "fielding" ? "featured" : "counterpart";
      return [name(m, m.runner_name ? "runner" : "batter", style), m[ckey + "_name"] ? "vs " + name(m, ckey, style) : ""];
    }
    return [name(m, m.batter_name ? "batter" : "featured", style), m.pitcher_name ? "vs " + name(m, "pitcher", style) : ""];
  }

  function homer(m, count) {
    if (m.obc_before === "111") return "GRAND SLAM";
    if (count === false) return "HOME RUN";
    return { 1: "SOLO HOMER", 2: "2-RUN HOMER", 3: "3-RUN HOMER" }[m.runs] || "HOME RUN";
  }
  // WALK-OFF / GO-AHEAD / GAME-TYING plus what the play was; a result with no phrase gets "GO-AHEAD RUN" (a walk-off just "WALK-OFF")
  function prefixed(prefix, m, count) {
    var what = m.result === "HR" ? homer(m, count) : (has(SCORE_PHRASE, m.result) ? SCORE_PHRASE[m.result] : null);
    if (what === "RBI DOUBLE PLAY" && (prefix === "GO-AHEAD" || prefix === "GAME-TYING")) return (prefix === "GO-AHEAD" ? "GO-AHEAD RUN" : "TYING RUN") + " ON DP";   // GO-AHEAD DOUBLE PLAY reads like a go-ahead double
    if (what) return prefix + " " + what.replace(/^RBI /, "");   // the prefix already says a run scored (iOS cuts a title at about 23 characters)
    return prefix === "WALK-OFF" ? prefix : prefix + " RUN";
  }
  // The run that matters, for a batting team that is tied or trailing after the play: [WINNING RUN / GO-AHEAD RUN / TYING RUN, where] with where =
  // "3RD" / "2ND" / "1ST" for a runner on base or "PLATE" for the batter to come, else null (see _runner_of_note in push_format.py)
  function runnerOfNote(m) {
    if (nul(m.home_score) || nul(m.away_score)) return null;
    var bottom = m.half === "bottom";
    var d = bottom ? m.away_score - m.home_score : m.home_score - m.away_score;   // runs the batting team needs to tie (negative: it leads)
    if (d < 0) return null;
    var ending = m.outs_after === 3;
    var obc = (ending ? m.obc_before : m.obc_after) || "000";
    var runners = [0, 1, 2].filter(function (i) { return obc.charAt(i) === "1"; });
    var r = runners.length;
    var last = bottom && (m.inning || 0) >= LAST_INNING;
    var go = last ? "WINNING RUN" : "GO-AHEAD RUN";
    if (r >= d + 1) return [go, BASE_NAME[runners[d]]];
    if (last && r === d) return !ending ? [go, "PLATE"] : (d > 0 ? ["TYING RUN", BASE_NAME[runners[d - 1]]] : null);
    if (d > 0 && r === d) return ["TYING RUN", BASE_NAME[runners[d - 1]]];
    if (d > 0 && r === d - 1) return ["TYING RUN", "PLATE"];
    return null;
  }
  function backToBack(n) {   // the title for the n-th home run in a row by one team (n >= 2)
    return n === 2 ? "BACK-TO-BACK JACKS" : n === 3 ? "BACK-TO-BACK-TO-BACK" : n + " STRAIGHT HOMERS";
  }

  function heldOutTitle(m) {   // STRIKEOUT, RUNNER HELD / GROUNDOUT, RUNNERS HELD, or just the out with nobody on
    var out = OUT_WORD[m.result], n = (m.obc_before || "000").split("1").length - 1;
    return n === 0 ? out[1] : out[0] + ", RUNNER" + (n > 1 ? "S" : "") + " HELD";
  }

  function situationTitle(m) {
    var note = runnerOfNote(m);
    if (!note) return "";
    var ending = m.outs_after === 3;
    if (note[1] === "PLATE") return ending ? "" : note[0] + " AT PLATE";
    return ending ? note[0] + " STRANDED" : note[0] + " ON " + note[1];
  }
  // the alert's headline, "" when nothing applies; the first rule that fits wins (see title() in push_format.py)
  function title(m) {
    var tags = m.tags || [];
    function tag(t) { return tags.indexOf(t) !== -1; }
    var result = String(m.result || "");
    var scored = (m.runs || 0) > 0 || tag("run_scored");
    if (tag("walk_off")) return prefixed("WALK-OFF", m, false);   // the run count is left off: WALK-OFF 3-RUN HOMER is long for a title
    if (tag("triple_play")) return "TRIPLE PLAY";
    if (tag("noble_tiger")) return "NOBLETIGER";
    if (result === "HR" && m.obc_before === "111") return "GRAND SLAM";
    if (tag("zero_diff")) return "0 DIFF";
    if (tag("five_hundred_diff")) return "500 DIFF";
    if (tag("lead_change")) {
      var tie = m.home_score === m.away_score;   // the score after the play: level means the batting team tied it
      if (scored) return prefixed(tie ? "GAME-TYING" : "GO-AHEAD", m);
      return tie ? "TIED UP" : "LEAD CHANGE";
    }
    if (result === "K" && m.obc_before === "111" && m.is_key_moment) return "BASES-LOADED K";
    if (tag("bases_loaded") && !scored) return "BASES LOADED";   // a run that scores says more than the situation (RBI SINGLE, WALK-IN RUN)
    if (tag("double_play")) return "DOUBLE PLAY";
    if (result.slice(0, 2) === "SB" && tag("steal")) return has(STEAL_TITLE, result) ? STEAL_TITLE[result] : "STOLEN BASE";
    if (result.slice(0, 2) === "CS" && tag("steal")) return "CAUGHT STEALING";
    if (tag("steal")) return "STEAL";
    if (scored) {
      if (result === "HR") return (m.hr_streak || 0) >= 2 ? backToBack(m.hr_streak) : homer(m);   // the plain homer titles only: GO-AHEAD, GAME-TYING, GRAND SLAM and WALK-OFF say more
      var what = has(SCORE_PHRASE, result) ? SCORE_PHRASE[result] : null;
      if (!what) return "RUN SCORES";
      return BARE_PHRASE.indexOf(what) !== -1 ? "RBI " + what : what === "WALK" ? "WALK-IN RUN" : what;
    }
    var hl = tag("high_leverage"), wp = tag("wpa");
    if (hl || wp) {
      if (m.is_half_inning_start && (result === "2B" || result === "2BWH" || result === "3B")) return "LEADOFF " + SCORE_PHRASE[result];   // the first batter of the half inning
      if (has(OUT_WORD, result)) {
        var risp = (m.obc_before || "000").slice(0, 2) !== "00";   // a runner on 2nd or 3rd
        if (m.outs_after === 3) {
          var gameOver = !!m.batting_is_home && (m.inning || 0) >= LAST_INNING && (m.home_score || 0) <= (m.away_score || 0);
          if (risp && !gameOver) return OUT_WORD[result][1] + " STRANDS " + ((m.obc_before || "").split("1").length - 1);   // the inning ends with them on base
        } else if (risp && m.obc_after === m.obc_before) {
          return OUT_WORD[result][0] + " W/RISP";   // the runners did not move, so the change is the out, not the situation
        }
      }
      var situation = situationTitle(m);   // the tying / go-ahead / winning run: on base, at the plate, or stranded
      if (situation && m.situation_repeat) {   // the same run of note as the play before: say what happened instead
        if (has(OUT_WORD, result) && m.obc_after === m.obc_before) return heldOutTitle(m);
        situation = "";
      }
      if (situation) return situation;
      if (has(OUT_WORD, result) && m.outs_after === 3) return "INNING-ENDING " + OUT_WORD[result][1];
      if (has(OUT_WORD, result) && (m.obc_before || "000").slice(0, 2) !== "00") return OUT_WORD[result][0] + " W/RISP";
    }
    if (hl) return "HIGH LEVERAGE";
    if (wp) return "BIG WPA";
    return "";
  }

  function setTeams(teams) {   // meta.json teams ({abbr: {nickname, ...}}): the nicknames the [TEAM] calls use
    TEAMS = {};
    Object.keys(teams || {}).forEach(function (a) { TEAMS[a] = (teams[a] && teams[a].nickname) || ""; });
  }
  function mix(n) {   // a 32-bit hash of a play number (the same arithmetic as _mix in push_format.py), so the same play always rolls the same
    var h = Math.imul(n || 0, 2654435761) >>> 0;
    h = (h ^ (h >>> 15)) >>> 0;
    h = Math.imul(h, 2246822519) >>> 0;
    return (h ^ (h >>> 13)) >>> 0;
  }
  function expand(call, m) {   // the call with [NAME] / [TEAM] filled in, "" when it cannot be or does not fit in a title
    if (call.indexOf("[NAME]") !== -1) {
      var nm = name(m, m.batter_name ? "batter" : "featured", "last");
      if (!nm) return "";
      call = call.replace("[NAME]", nm.toUpperCase());
    }
    if (call.indexOf("[TEAM]") !== -1) {
      var nick = TEAMS[m.def_team_abbr || ""] || "";
      if (!nick) return "";
      call = call.replace("[TEAM]", nick.toUpperCase());
    }
    if (call.indexOf("[BASE]") !== -1) {
      var bs = STEAL_BASE[String(m.result || "")] || "";
      if (!bs) return "";
      call = call.replace("[BASE]", bs);
    }
    if (call.indexOf("[OFF]") !== -1) {
      var ab = m.off_team_abbr || "";
      if (!ab) return "";
      call = call.replace("[OFF]", ab.toUpperCase());
    }
    return call.length <= TITLE_MAX ? call : "";
  }
  function pick(pool, h, m) {   // one call from the pool for this roll; the next one when it does not fit
    var start = Math.floor(h / 64) % pool.length;
    for (var i = 0; i < pool.length; i++) {
      var text = expand(pool[(start + i) % pool.length], m);
      if (text) return text;
    }
    return "";
  }
  // a custom call for an important play, "" for most plays (see call_title in push_format.py)
  function callTitle(m) { return playCall(m) || firstRunCall(m); }
  function flightKind(m) {
    var fl = m.flight, result = m.result;
    if (!fl) return "";
    var la = fl.la, ev = fl.ev, dist = fl.dist, zone = fl.zone || "";
    if (result === "HR") {
      if (!fl.over) return "inside_park";
      if (dist >= HR_NO_DOUBT_FT) return "no_doubter";
      if (la >= HR_MOONSHOT_LA) return "moonshot";
      if (la <= HR_LASER_LA && ev >= HR_LASER_EV) return "laser";
      return dist <= HR_SCRAPER_FT ? "scraper" : "";
    }
    if (result === "1B") {
      if (la >= BLOOP_LA && dist <= BLOOP_DIST && ev <= BLOOP_EV) return "bloop";
      return la <= SEEING_EYE_LA ? "seeing_eye" : "";
    }
    if (has(HIT_NOUN, result)) {
      if (dist >= WALL_FT) return "wall";
      if (zone.indexOf("LINE") !== -1) return "line";
      return zone.indexOf("GAP") !== -1 && dist >= GAP_FT ? "gap" : "";
    }
    return "";
  }
  function flightTails(kind, noun) {
    if (kind === "bloop") return ["BLOOP {N}", "TEXAS LEAGUER"];
    if (kind === "seeing_eye") return ["SEEING-EYE {N}"];
    if (kind === "wall") return ["{N} OFF THE WALL", "OFF THE WALL"];
    if (kind === "line") return noun === "TRIPLE" ? ["{N} INTO THE CORNER", "INTO THE CORNER"] : ["{N} DOWN THE LINE", "DOWN THE LINE"];
    return noun === "TRIPLE" ? ["{N} IN THE GAP"] : ["GAPPER", "{N} IN THE GAP"];
  }
  function endsWith(s, t) { return s.length >= t.length && s.slice(s.length - t.length) === t; }
  function flightTitle(m, base) {
    var kind = flightKind(m);
    if (!kind) return base;
    var result = m.result, nn, prefix;
    if (result === "HR") {
      var nouns = ["HOMER", "HOME RUN"];
      for (var i = 0; i < nouns.length; i++) {
        nn = nouns[i];
        if (base === nn || endsWith(base, " " + nn)) {
          prefix = base.slice(0, base.length - nn.length).trim();
          var nw = (prefix + " " + HR_WORD[kind]).trim();
          return nw.length <= TITLE_MAX ? nw : base;
        }
      }
      return base;
    }
    var noun = HIT_NOUN[result];
    if (base && base !== noun && !endsWith(base, " " + noun)) return base;
    prefix = !base || base === noun ? "" : base.slice(0, base.length - noun.length).trim();
    var tails = flightTails(kind, noun), start = Math.floor(mix(m.play_num) / 64) % tails.length;
    for (var k = 0; k < tails.length; k++) {
      var t = (prefix + " " + tails[(start + k) % tails.length].replace("{N}", noun)).trim();
      if (t.length <= TITLE_MAX) return t;
    }
    return base;
  }
  function headline(m) { return callTitle(m) || flightTitle(m, title(m)); }
  // the first run of the game, 0-0 before the play: its GO-AHEAD title is replaced every time (a rarer title, such as NOBLETIGER or WALK-OFF, stays)
  function firstRunCall(m) {
    if ((m.runs || 0) <= 0 || (m.home_score || 0) + (m.away_score || 0) !== m.runs) return "";
    if (title(m).indexOf("GO-AHEAD") !== 0) return "";
    return pick(FIRST_RUN_CALLS, mix(m.play_num), m);
  }
  function playCall(m) {
    var result = m.result, tags = m.tags || [];
    function tag(t) { return tags.indexOf(t) !== -1; }
    if (result === null || result === undefined) return "";
    var h = mix(m.play_num), lev = m.leverage || 0;
    var stealPeriod = has(STEAL_CALL_PERIOD, result) ? STEAL_CALL_PERIOD[result] : 1;
    if (String(result).slice(0, 2) === "CS" && tag("steal")) return h % stealPeriod === 0 ? pick(CAUGHT_STEALING_CALLS, h, m) : "";
    if ((result === "SB" || result === "SB2" || result === "SB3" || result === "SB4") && tag("steal")) return h % stealPeriod === 0 ? pick(STOLEN_BASE_CALLS, h, m) : "";
    if (result === "HR") {
      var base = title(m), home = m.home_score || 0, away = m.away_score || 0;
      if ((m.batting_is_home ? home - away : away - home) <= -5) return DAGGER_CALL;
      if (tag("walk_off")) return pick(h % 2 === 0 ? WALK_OFF_CALLS : HOMER_CALLS, h, m);
      if (base.indexOf("BACK-TO-BACK") === 0 || / STRAIGHT HOMERS$/.test(base)) return "";
      if (m.obc_before === "111" && tag("lead_change")) return GRAND_SLAM_CALL;
      var period;
      if ((tag("lead_change") && (m.inning || 0) >= 5) || lev >= 1.5) period = HIGH_PERIOD;
      else if (PLAIN_HOMERS.indexOf(base) === -1) period = MEANINGFUL_PERIOD;
      else return "";
      return h % period === 0 ? pick(HOMER_CALLS, h, m) : "";
    }
    if (result === "K" && lev >= STRIKEOUT_LEVERAGE && !["zero_diff", "five_hundred_diff", "triple_play", "noble_tiger", "walk_off"].some(tag)) {
      return h % STRIKEOUT_PERIOD === 0 ? pick(STRIKEOUT_CALLS, h, m) : "";
    }
    if (lev >= DOUBLE_PLAY_LEVERAGE && title(m) === "DOUBLE PLAY") return h % DOUBLE_PLAY_PERIOD === 0 ? pick(DOUBLE_PLAY_CALLS, h, m) : "";
    return "";
  }

  function parts(m, labels, short, f) {
    var full = people(m, "full"), last = people(m, "last");
    var nm = m.scoring_names || [];
    var scoring = !nm.length ? "" : (nm.length === 1 ? nm[0] + " scores" : nm.join(", ") + " score");
    var lev = m.leverage_after;   // leverage of the situation the play leaves behind
    var abbr, wpa, after, before;
    if (f.pv === "feat") {
      abbr = m.featured_team_abbr; wpa = m.featured_wpa; after = m.featured_wp_after;
      before = nul(after) || nul(wpa) ? null : after - wpa;
    } else {
      abbr = m.off_team_abbr; wpa = m.wpa; after = m.win_prob_after; before = nul(m.win_prob_before) ? null : m.win_prob_before;
    }
    var wp = nul(after) || !abbr ? "" : abbr + " WP " + pct(after) + "%";
    var wpChange = nul(after) || !abbr ? "" : before !== null ? abbr + " WP " + pct(before) + "% → " + pct(after) + "%" : wp;
    return {
      score: m.away_team_abbr + " " + m.away_score + " - " + m.home_team_abbr + " " + m.home_score,
      inning: (m.half === "top" ? "▲" : "▼") + " " + m.inning,
      batter: full[0],
      batter_last: last[0],
      result: (short || {})[m.result] || m.result,
      result_full: (labels || {})[m.result] || m.result,
      pitcher: full[1],
      pitcher_last: last[1],
      scoring: scoring,
      bases: m.outs_after === 3 || m.result === "HR" ? "" : bases(m, "glyph"),   // the third out and a home run clear the bases: an empty diamond says nothing
      bases_words: m.outs_after === 3 || m.result === "HR" ? "" : bases(m, "words"),
      outs: outs(m),
      wpa: nul(wpa) ? "" : "WPA " + signedPct(wpa),
      lev: nul(lev) ? "" : "LI " + tenths(lev),
      wp: wp,
      wp_change: wpChange,
      diff: m.pitch && m.swing && !nul(m.diff) ? "Pitch " + m.pitch + " · Swing " + m.swing + " · Diff " + m.diff :
        m.throw_num && m.steal_num && !nul(m.diff) ? "Throw " + m.throw_num + " · Steal " + m.steal_num + " · Diff " + m.diff : "",   // a steal's diff is the throw against the steal roll
      diff_short: m.pitch && m.swing && !nul(m.diff) ? "P " + m.pitch + " · S " + m.swing + " · D " + m.diff :
        m.throw_num && m.steal_num && !nul(m.diff) ? "T " + m.throw_num + " · S " + m.steal_num + " · D " + m.diff : "",
      tags: headline(m),
      la: m.flight ? Math.floor(m.flight.la + 0.5) + "°" : "",
      ev: m.flight ? Math.floor(m.flight.ev + 0.5) + " mph" : "",
      dist: m.flight ? Math.floor(m.flight.dist + 0.5) + " ft" : "",
      flight: m.flight ? Math.floor(m.flight.ev + 0.5) + " mph · " + Math.floor(m.flight.la + 0.5) + "° · " + Math.floor(m.flight.dist + 0.5) + " ft" : ""
    };
  }
  var ALIASES = [["GRAND SLAM", "HOME RUN"], ["HOMER", "HOME RUN"], ["SAC", "SACRIFICE"], ["K", "STRIKEOUT"]];
  function words(text) {
    text = text.toUpperCase().replace(/\([^)]*\)/g, " ");   // "Double Play (Run Scores)" is a double play
    ALIASES.forEach(function (a) { text = text.replace(new RegExp("\\b" + a[0] + "\\b", "g"), a[1]); });
    return text.match(/[A-Z0-9]+/g) || [];
  }
  // whether the title already tells what the result label does, so a layout that shows the title can leave the result out (see title_says_result)
  function titleSaysResult(t, label) {
    if (!t || !label) return false;
    var tw = words(t);
    return words(label).every(function (w) { return tw.indexOf(w) !== -1; });
  }
  function sep(prev, cur) {
    if (prev === "score" && cur === "inning") return " ";
    if ((prev === "batter" || prev === "batter_last") && (cur === "result" || cur === "result_full" || cur === "pitcher" || cur === "pitcher_last")) return " ";
    return " · ";
  }
  function render(m, fmt, labels, short) {
    var f = normalize(fmt), p = parts(m, labels, short, f), lines = [];
    if (p.tags && f.l.some(function (line) { return line.indexOf("tags") !== -1; }) && titleSaysResult(p.tags, p.result_full)) { p.result = ""; p.result_full = ""; }   // the layout shows the title and the title already says the result
    f.l.forEach(function (line) {
      var groups = [[]];   // an "or" splits the line into alternatives
      line.forEach(function (cid) { if (cid === "or") groups.push([]); else groups[groups.length - 1].push(cid); });
      for (var g = 0; g < groups.length; g++) {   // the first alternative with any text is the line; later ones are only a fallback
        var out = "", prev = "";
        groups[g].forEach(function (cid) {
          var text = typeof cid === "string" && has(p, cid) ? p[cid] : "";
          if (!text) return;
          out += (out ? sep(prev, cid) : "") + text;
          prev = cid;
        });
        if (out) { lines.push(out); break; }
      }
    });
    if (!lines.length) return null;
    return { title: lines[0], body: lines.slice(1) };
  }

  window.MLNPushFmt = { headline: headline, COMPONENTS: COMPONENTS, PRESETS: PRESETS, SAMPLES: SAMPLES, CLASSIC: CLASSIC, SPOTLIGHT: SPOTLIGHT, normalize: normalize, render: render, setTeams: setTeams, callTitle: callTitle };
})();
