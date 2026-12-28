/* MLN Gameday - career, records and search extras.
 *
 * Everything here reads the derived files career_build.py writes next to the
 * per-season data (data/career/*, data/records.json, data/search/*), each
 * fetched only when the view that needs it is opened:
 *
 *   Stats tab Career / Season scopes  -> data/career/totals.json   (one small file, all players)
 *   Player career panel (game log)    -> data/career/p/<id>.json   (one player's games)
 *   Records tab                       -> data/records.json
 *   Search tab                        -> data/search/sNN.json      (only the seasons in range, on Apply)
 *
 * app.js hands this file a small bridge (MLNExtras.init) for the few things
 * only it knows: the live build version, which season is active, and how to
 * jump to a season/session/game in the existing Plays and Stats views.
 */
(function () {
  "use strict";

  var B = null;           // bridge from app.js
  var cache = {};

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  // "&f=" is the data-file format; bump it when a derived file gains fields, so a browser's cached older copy is skipped.
  function getJ(url) {
    if (!cache[url]) {
      cache[url] = fetch(url + "?v=" + encodeURIComponent((B && B.version()) || "") + "&f=3").then(function (r) {
        if (!r.ok) throw new Error(url + ": " + r.status);
        return r.json();
      }).catch(function (e) { delete cache[url]; throw e; });
    }
    return cache[url];
  }
  function pad2(n) { return n < 10 ? "0" + n : String(n); }

  // Game type filter shared by every view here: all | reg (regular season) | post (postseason).
  var GT_LABELS = [["all", "All games"], ["reg", "Regular season"], ["post", "Postseason"]];
  function gtOk(gt, isPost) { return gt === "all" || (gt === "post" ? !!isPost : !isPost); }
  function gtPills(gt, attr) {
    return '<div class="stats-subtabs">' + GT_LABELS.map(function (g) {
      return '<button type="button" class="stats-subtab' + (gt === g[0] ? " active" : "") + '" ' + attr + '="' + g[0] + '">' + g[1] + "</button>";
    }).join("") + "</div>";
  }

  // ── stat math (shared by the Stats tab's aggregate scopes, total rows and the player panel) ──

  var BAT_SUM = ["pa", "ab", "r", "h", "2b", "3b", "hr", "rbi", "bb", "k", "sb", "cs", "gidp", "lob", "sf", "ds", "dn"];
  var DEC_KEY = { W: "w", L: "l", SV: "sv", H: "hd" };
  var PIT_SUM = ["outs", "h", "hr", "bb", "k", "dp", "er", "lob", "w", "l", "sv", "hd", "ds", "dn"];
  var RATE_KEYS = { avg: 1, obp: 1, slg: 1, ops: 1 };

  function ipToOuts(ip) {
    var p = String(ip).split(".");
    return Number(p[0]) * 3 + Number(p[1] || 0);
  }
  function fmtIP(outs) { return Math.floor(outs / 3) + "." + (outs % 3); }
  function r1(x) { return Math.round(x * 10) / 10; }

  function addInto(sum, src, keys) {
    keys.forEach(function (k) { if (src[k]) sum[k] = (sum[k] || 0) + src[k]; });
    if (src.wpa) sum.wpa = r1((sum.wpa || 0) + src.wpa);
  }

  function withBatRates(s) {
    var ab = s.ab || 0, h = s.h || 0, bb = s.bb || 0, sf = s.sf || 0;
    var tb = h + (s["2b"] || 0) + 2 * (s["3b"] || 0) + 3 * (s.hr || 0);
    s.avg = ab ? h / ab : null;
    s.obp = (ab + bb + sf) ? (h + bb) / (ab + bb + sf) : null;
    s.slg = ab ? tb / ab : null;
    s.ops = s.obp != null && s.slg != null ? s.obp + s.slg : null;
    s.dpa = s.dn ? (s.ds || 0) / s.dn : null;   // addInto skips zeros, so ds is undefined when every diff was 0
    return withGaps(s);
  }
  /* Runs / WPA against the calculator model's expectation (absent where a season has no modelled swings). */
  function withGaps(s) {
    var has = s.xr != null || s.rv != null;
    s.rvx = has ? (s.rv || 0) - (s.xr || 0) : null;
    s.wvx = has ? (s.wp || 0) - (s.xw || 0) : null;
    return s;
  }
  function withPitRates(s) {
    var outs = s.outs || 0;
    s.ip = fmtIP(outs);
    s.era = outs ? (s.er || 0) * 6 / (outs / 3) : null;       // per 6 innings: the league's game length
    s.whip = outs ? ((s.bb || 0) + (s.h || 0)) / (outs / 3) : null;
    s.dpa = s.dn ? (s.ds || 0) / s.dn : null;
    return withGaps(s);
  }

  // The swing-value columns (build-time model: diff_metrics.py). Pitchers get the same numbers negated, so they read as saved.
  function swingCols() { return []; }

  /* Sum a set of Stats-tab rows into one Total line. Works on session rows
     (ip string, no outs) and on aggregate rows (outs) alike. */
  function totalLine(rows, isBatting) {
    var s = {};
    rows.forEach(function (r) {
      var src = r;
      if (!isBatting && r.outs == null && r.ip != null) src = Object.assign({}, r, { outs: ipToOuts(r.ip) });
      addInto(s, src, isBatting ? BAT_SUM : PIT_SUM);
    });
    return isBatting ? withBatRates(s) : withPitRates(s);
  }

  // ── Stats tab: Season / Career scopes from career/totals.json ──────────────────

  var totals = null;      // loaded totals.json
  var totalsLoading = null;

  function loadTotals() {
    if (totals) return Promise.resolve(totals);
    if (!totalsLoading) {
      totalsLoading = getJ("data/career/totals.json").then(function (t) { totals = t; return t; });
      totalsLoading.catch(function () { totalsLoading = null; });
    }
    return totalsLoading;
  }

  var AGG_BAT_COLS = [
    ["team", "Team"], ["g", "G"], ["pa", "PA"], ["ab", "AB"], ["r", "R"], ["h", "H"], ["2b", "2B"], ["3b", "3B"],
    ["hr", "HR"], ["rbi", "RBI"], ["bb", "BB"], ["k", "K"], ["sb", "SB"], ["cs", "CS"], ["gidp", "GIDP"], ["lob", "LOB"],
    ["avg", "AVG", 3], ["obp", "OBP", 3], ["slg", "SLG", 3], ["ops", "OPS", 3], ["dpa", "DPA", 1], ["wpa", "WPA", 1],
  ].concat(swingCols("bat"));
  var AGG_PIT_COLS = [
    ["team", "Team"], ["g", "G"], ["w", "W"], ["l", "L"], ["sv", "SV"], ["hd", "HD"], ["ip", "IP"], ["h", "H"],
    ["er", "ER"], ["bb", "BB"], ["k", "K"], ["hr", "HR"], ["dp", "DP"], ["lob", "LOB"], ["era", "ER6", 2], ["whip", "WHIP", 2],
    ["dpa", "DBF", 1], ["wpa", "WPA", 1],
  ].concat(swingCols("pit"));

  /* Rows for the Stats table: season = one season's totals, else the career
     (optionally from..to). null while totals.json is still loading. */
  function statsAggregate(isBatting, onlySeason, from, to, gt) {
    gt = gt || "all";
    if (!totals) { loadTotals().then(function () { if (B) B.rerenderStats(); }); return null; }
    var lo = onlySeason != null ? onlySeason : (from || 0);
    var hi = onlySeason != null ? onlySeason : (to || 99);
    var side = isBatting ? "b" : "p";
    var rows = [];
    Object.keys(totals.players).forEach(function (pid) {
      var ent = totals.players[pid];
      var sum = {}, g = 0, lastS = -1, team = "";
      Object.keys(ent.s).forEach(function (sn) {
        var n = parseInt(sn, 10);
        if (n < lo || n > hi) return;
        if (!gtOk(gt, sn.charAt(sn.length - 1) === "p")) return;
        var line = ent.s[sn][side];
        if (!line) return;
        addInto(sum, line, isBatting ? BAT_SUM : PIT_SUM);
        g += line.g || 0;
        if (n > lastS) { lastS = n; team = ent.s[sn].t; }
      });
      if (lastS < 0) return;
      if (isBatting && !(sum.pa || sum.sb || sum.cs || sum.r)) return;
      sum.g = g;
      sum.player_id = Number(pid);
      sum.name = ent.n;
      sum.team = team;
      sum.session = "all";
      rows.push(isBatting ? withBatRates(sum) : withPitRates(sum));
    });
    return { rows: rows, cols: isBatting ? AGG_BAT_COLS : AGG_PIT_COLS };
  }

  // ── player career panel ────────────────────────────────────────────────────────

  var PBAT = [["pa", "PA"], ["ab", "AB"], ["r", "R"], ["h", "H"], ["2b", "2B"], ["3b", "3B"], ["hr", "HR"],
    ["rbi", "RBI"], ["bb", "BB"], ["k", "K"], ["sb", "SB"], ["cs", "CS"], ["lob", "LOB"]];
  var PPIT = [["ip", "IP"], ["h", "H"], ["er", "ER"], ["bb", "BB"], ["k", "K"], ["hr", "HR"], ["dp", "DP"], ["lob", "LOB"]];

  var pm = { data: null, side: "bat", season: "all", gt: "all", loading: false, view: "stats", sortSeason: { key: "s", dir: "asc" }, sortLog: { key: "sn", dir: "desc" } };

  // Prev / next through the list the player was opened from (a Stats table, the header search results), and whether
  // opening pushed a history entry (so Back closes the panel) or the page was landed on a player link.
  var pnav = { list: null, idx: -1 }, pushed = false;

  function ensureModal() {
    if ($("career-modal")) return;
    var m = document.createElement("div");
    m.className = "modal";
    m.id = "career-modal";
    m.hidden = true;
    m.innerHTML = '<div class="modal-card wide"><div class="modal-head" id="career-head"><img class="ph-logo" id="career-logo" alt="" hidden>' +
      '<div class="ph-left"><div class="ph-name"><strong id="career-title">Player</strong>' +
      '<span class="ph-pos" id="career-pos"></span></div><div class="ph-build" id="career-build"></div></div>' +
      '<button type="button" class="ph-nav ph-prev" id="career-prev" title="Previous player" aria-label="Previous player" hidden>&#8249;</button>' +
      '<button type="button" class="ph-nav ph-next" id="career-next" title="Next player" aria-label="Next player" hidden>&#8250;</button>' +
      '<button type="button" class="ph-x" id="career-close" aria-label="Close">&times;</button></div>' +
      '<div class="modal-body" id="career-body"></div>' +
      '<div class="pm-foot"><button type="button" class="link-btn" data-feedback>Send Feedback</button></div></div>';
    document.body.appendChild(m);
    $("career-close").addEventListener("click", closePlayer);
    m.addEventListener("click", function (e) { if (e.target === m) closePlayer(); });
    $("career-prev").addEventListener("click", function () { stepPlayer(-1); });
    $("career-next").addEventListener("click", function () { stepPlayer(1); });
    document.addEventListener("keydown", function (e) {
      var rm = $("replay-modal");
      if (m.hidden || (rm && !rm.hidden)) return;   // the replay sits on top of this panel and owns the keys first
      if (e.key === "Escape") closePlayer();
      else if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && !/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName || "") && !e.altKey && !e.ctrlKey && !e.metaKey) stepPlayer(e.key === "ArrowLeft" ? -1 : 1);
    });
    // Back / Forward: the panel is its own history entry, so Back closes it and Forward brings it back.
    window.addEventListener("popstate", function () {
      var q = new URLSearchParams(location.search), pid = Number(q.get("player"));
      if (pid) {
        if (m.hidden || pm.id !== pid) openPlayer(pid, null, { side: q.get("side"), view: q.get("pview"), season: q.get("season"), gt: q.get("gt"), fromPop: true });
      } else if (!m.hidden) closePlayer(true);
    });
    m.addEventListener("click", function (e) {
      if (e.target.closest("#career-copy")) { if (pm.id) B.copyLink(playerLinkUrl()); return; }
      var sub = e.target.closest("[data-pside]");
      if (sub) { pm.side = sub.getAttribute("data-pside"); pm.season = "all"; pm.sortSeason = { key: "s", dir: "asc" }; pm.sortLog = { key: "sn", dir: "desc" }; renderPlayer(); return; }
      var gtb = e.target.closest("[data-pgt]");
      if (gtb) { pm.gt = gtb.getAttribute("data-pgt"); pm.season = "all"; renderPlayer(); return; }
      var psk = e.target.closest("[data-psk]");
      if (psk) { pm.sortSeason = nextSort(pm.sortSeason, psk.getAttribute("data-psk")); renderPlayer(); return; }
      var plk = e.target.closest("[data-plk]");
      if (plk) { pm.sortLog = nextSort(pm.sortLog, plk.getAttribute("data-plk")); renderPlayer(); return; }
      var pv = e.target.closest("[data-pview]");
      if (pv) { pm.view = pv.getAttribute("data-pview"); renderPlayer(); return; }
      var rlb = e.target.closest("[data-prole]");
      if (rlb) { pm.role = rlb.getAttribute("data-prole"); pm.season = "all"; pm.sg = ""; renderPlayer(); return; }
      var svb = e.target.closest("[data-psv]");
      if (svb) { pm.sv = svb.getAttribute("data-psv"); pm.sg = ""; renderPlayer(); return; }
      var sgb = e.target.closest("[data-psg]");
      if (sgb) {
        if (pm.sv === "all" && sgb.getAttribute("data-s")) pm.sv = sgb.getAttribute("data-s");   // a line on the all-seasons chart opens that game in its own season
        pm.sg = sgb.getAttribute("data-psg"); renderPlayer(); return;
      }
      var ssn = e.target.closest("[data-pseason]");
      if (ssn) { var sv = ssn.getAttribute("data-pseason"); pm.season = pm.season === sv ? "all" : sv; renderPlayer(); return; }
      var dxb = e.target.closest("[data-pdx]");
      if (dxb) { openDiffModal(dxb.getAttribute("data-pdx"), dxb.getAttribute("data-s")); return; }
      var who = e.target.closest("[data-pacc]");
      if (who) { e.preventDefault(); e.stopPropagation(); openAcc(who.getAttribute("data-pacc")); return; }
      var sl = e.target.closest("[data-pslide]");
      if (sl && sl.getAttribute("data-pslide")) { playAccSlides(sl, stacked() ? "over-stack" : "over-player"); return; }
      var g = e.target.closest("[data-pgame]");
      if (g) {
        // the game replays on top of this panel, so the player's log is still here when it closes; the player modal
        // normally sits above the replay (a player opened from one), so lift the replay for this open only
        var rp = $("replay-modal");
        if (rp) rp.classList.add(stacked() ? "over-stack" : "over-player");
        B.openPlay({ s: Number(g.getAttribute("data-s")), n: Number(g.getAttribute("data-n")), g: g.getAttribute("data-pgame"),
          pn: g.getAttribute("data-pn") ? Number(g.getAttribute("data-pn")) : undefined });
      }
    });
  }

  // ── Diffs view: where a player's diffs land (20-wide buckets) ──

  // The results the model separates (1B, 1BWH, 2B, GO, DP21 ...), each in the Streamlit scouting colour for it -
  // both come from model.json (gc), so the chart stays in step with the model.
  var modelData = null;
  function DX() { return modelData.gc; }
  // Stack / legend order, bottom to top: the model's order, except the doubles and singles lead with their
  // "with hold-up" variants (2BWH before 2B, 1BWH and 1BWH2 before 1B).
  var DX_FIRST = ["HR", "3B", "2BWH", "2B", "1BWH", "1BWH2", "1B"];
  function dxOrder() {
    var names = DX().map(function (x) { return x[0]; }), out = [];
    DX_FIRST.forEach(function (n) { var i = names.indexOf(n); if (i >= 0) out.push(i); });
    names.forEach(function (n, i) { if (out.indexOf(i) < 0) out.push(i); });
    return out;
  }

  function dxBins(d, side) {
    var tot = [], nc = DX().length;
    for (var c = 0; c < nc; c++) tot.push(new Array(25).fill(0));
    var dist = (d.dist || {})[side] || {};
    Object.keys(dist).forEach(function (sk) {
      var post = sk.charAt(sk.length - 1) === "p", sn = parseInt(sk, 10);
      if (!gtOk(pm.gt, post) || (pm.season !== "all" && String(sn) !== pm.season)) return;
      var arr = dist[sk];
      for (var sc = 0; sc < nc; sc++) for (var b = 0; b < 25; b++) tot[sc][b] += arr[sc * 25 + b] || 0;
    });
    return tot;
  }

  // A y axis that lands on round, equally spaced gridlines: a 1 / 2 / 5 step (times a power of ten) that needs at most
  // four intervals, with the top gridline at the first multiple of the step at or above the data (3 -> 0 1 2 3, 7 -> 0 2 4 6 8).
  function niceScale(max) {
    var mag = Math.max(1, Math.pow(10, Math.floor(Math.log(Math.max(max, 1) / 4) / Math.LN10))), step = mag;   // counts: whole steps only
    [1, 2, 5, 10].some(function (m) { step = m * mag; return Math.ceil(max / step) <= 4; });
    var top = Math.max(step, Math.ceil(max / step) * step), ticks = [];
    for (var v = 0; v <= top + step / 1e6; v += step) ticks.push(Math.round(v * 1e6) / 1e6);
    return { top: top, ticks: ticks };
  }

  // Marker labels along the band above a plot. The lower value's label sits left of its line and the higher one's right;
  // a label that would run off an edge flips sides, and one that would still touch its neighbour drops to a second row.
  // marks: [[value, class, text], ...] sorted ascending; xOf maps a value to its x.
  function markLabels(marks, xOf, W, L) {
    var cw = window.innerWidth <= 700 ? 5.8 : 7.2, boxes = [], out = "";
    marks.forEach(function (m, idx) {
      var mx = xOf(m[0]), wd = m[2].length * cw;
      var left = marks.length > 1 ? idx === 0 : mx > W - wd - 10;
      if (left && mx - 5 - wd < 4) left = false;
      if (!left && mx + 5 + wd > W - 2) left = true;
      var x0 = left ? mx - 5 - wd : mx + 5, row = 0;
      boxes.forEach(function (b) { if (b.row === row && x0 < b.x1 + 6 && x0 + wd > b.x0 - 6) row = 1; });
      boxes.push({ x0: x0, x1: x0 + wd, row: row });
      out += '<text x="' + (mx + (left ? -5 : 5)).toFixed(1) + '" y="' + (11 + row * 12) + '" text-anchor="' + (left ? "end" : "start") +
        '" class="' + m[1] + '-t">' + m[2] + "</text>";
    });
    return out;
  }

  function dxChart(kind, bins, lg, dpa, lgdpa, mkLabel, opts) {
    opts = opts || {};   // bw: bucket width (20 default; 25 for one game's few swings), w: drawing width, hr: height as a share of the width (0.34 default)
    // Sized to the panel (so the labels stay a readable size at any width): up to 1000px wide on a big screen.
    var W = opts.w || Math.max(320, Math.min(1000, ($("career-body").clientWidth || 700) - 36)), BW = opts.bw || 20, NB = Math.round(500 / BW);
    // The DPA / League labels get their own band above the plot (two rows when they have to stack), so they
    // never sit on top of the bars.
    var withMk = kind === "count" && (dpa != null || lgdpa != null);
    var T = withMk ? 30 : 12;
    var H = Math.round(W * (opts.hr || 0.34)) + (withMk ? 18 : 0), L = 40, R = 18, Bm = 26, pw = W - L - R, ph = H - T - Bm, bw = pw / NB;
    var n = [];
    var NC = bins.length;
    for (var b = 0; b < NB; b++) { var t = 0; for (var c = 0; c < NC; c++) t += bins[c][b]; n.push(t); }
    var sc = kind === "count" ? niceScale(Math.max.apply(null, n.concat([1]))) : null;
    var max = kind === "count" ? sc.top : 1;
    var yOf = function (v) { return T + ph - (v / max) * ph; };
    var svg = '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + (kind === "count" ? "Swings by diff" : "Results by diff") + '">';
    var ticks = kind === "count" ? sc.ticks : [0, 0.5, 1];
    ticks.forEach(function (v) {
      svg += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + yOf(v) + '" y2="' + yOf(v) + '" class="dx-grid"/><text x="' + (L - 4) + '" y="' + (yOf(v) + 3) + '" text-anchor="end">' +
        (kind === "count" ? v : Math.round(v * 100) + "%") + "</text>";
    });
    for (var i = 0; i < NB; i++) {
      var x = L + i * bw + 1, w = bw - 2, base = 0, lo = i * BW, hi = i === NB - 1 ? 500 : lo + BW - 1;
      var tip = "Diff " + lo + "-" + hi;
      var y0 = T + ph;
      // the whole column (for the space above the stack); each segment below carries its own tip on top of it
      svg += '<rect x="' + x.toFixed(1) + '" y="' + T + '" width="' + w.toFixed(1) + '" height="' + ph + '" fill="transparent"><title>' + tip + "\n" + n[i] + " swing" + (n[i] === 1 ? "" : "s") + "</title></rect>";
      if (n[i]) {
        var ord = dxOrder();
        for (var o2 = 0; o2 < NC; o2++) {
          var c2 = ord[o2];
          var v2 = kind === "count" ? bins[c2][i] : bins[c2][i] / n[i];
          if (!v2) continue;
          var h = (v2 / max) * ph;
          y0 -= h;
          svg += '<rect x="' + x.toFixed(1) + '" y="' + y0.toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + Math.max(h - 0.6, 0.5).toFixed(1) + '" fill="' + DX()[c2][1] + '"' +
            (kind === "share" && n[i] < 5 ? ' opacity="0.4"' : "") + "><title>" + tip + "\n" + bins[c2][i] + " " + DX()[c2][0] + (kind === "share" ? " (" + Math.round(100 * bins[c2][i] / n[i]) + "%)" : "") + "</title></rect>";
        }
      }
    }
    if (kind === "share" && lg) {
      var pts = [];
      for (var j = 0; j < NB; j++) {
        var reach = lg[0][j] + lg[1][j] + lg[2][j] + lg[3][j] + lg[4][j];
        pts.push((L + j * bw + bw / 2).toFixed(1) + "," + yOf(reach).toFixed(1));
      }
      svg += '<polyline points="' + pts.join(" ") + '" class="dx-lg"/>';
    }
    // The two markers: the league's (dotted, grey) and the player's DPA.
    var marks = [[lgdpa, "dx-mk-lg", "League " + (lgdpa == null ? "" : Math.round(lgdpa))],
      [dpa, "dx-mk", (mkLabel || "DPA") + " " + (dpa == null ? "" : Math.round(dpa))]].filter(function (m) { return m[0] != null; });
    marks.sort(function (a, b) { return a[0] - b[0]; });
    var xOfD = function (v) { return L + (v / 500) * pw; };
    marks.forEach(function (m) {
      var mx = xOfD(m[0]);
      svg += '<line x1="' + mx.toFixed(1) + '" x2="' + mx.toFixed(1) + '" y1="' + T + '" y2="' + (T + ph) + '" class="' + m[1] + '"/>';
    });
    if (kind === "count") svg += markLabels(marks, xOfD, W, L);
    for (var tk = 0; tk <= 5; tk++) {
      svg += '<text x="' + (L + (tk * 100 / 500) * pw).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle">' + tk * 100 + "</text>";
    }
    return svg + "</svg>";
  }

  // The league's average diff for what the chart is showing: the selected season (or all of them), regular
  // season and/or postseason as filtered - the same slice as the player's own line.
  // League average over the seasons the player actually has swings in (so "All" matches a one-season player's S-view).
  function leagueDpa(d, side) {
    var lg = modelData.lg_s;
    if (!lg) return modelData.lgdpa;
    var mine = {};
    Object.keys(((d && d.dist) || {})[side] || {}).forEach(function (k) { mine[parseInt(k, 10)] = 1; });
    var ds = 0, dn = 0;
    Object.keys(lg).forEach(function (k) {
      var post = k.charAt(k.length - 1) === "p", sn = parseInt(k, 10);
      if (!gtOk(pm.gt, post) || (pm.season !== "all" && String(sn) !== pm.season) || !mine[sn]) return;
      ds += lg[k][0]; dn += lg[k][1];
    });
    return dn ? ds / dn : modelData.lgdpa;
  }

  // Three centred rows: HR-BB, SacF-GO, K-DPH1.
  function dxLegend() {
    var legend = '<div class="dx-legend">', rowStart = { SacF: 1, K: 1 };
    dxOrder().forEach(function (i) {
      var x = DX()[i];
      if (rowStart[x[0]]) legend += '<div class="dx-legend-break"></div>';
      legend += '<span><i style="background:' + x[1] + '"></i>' + x[0] + "</span>";
    });
    return legend + "</div>";
  }

  // A scorecard's Diffs tab: each team's hitting swings in one game, in 25-wide buckets (a game only has a few dozen swings
  // a side). Resolves to { a, h, legend } html, or null when the game has no modelled swings. Packed swings come from
  // career_build (diff * 32 + result class).
  function gameDiffs(season, session, code) {
    var mp = modelData ? Promise.resolve(modelData) : getJ("data/career/model.json").then(function (m) { modelData = m; return m; });
    return Promise.all([mp, getJ("data/career/gd/" + season + "_" + session + ".json").catch(function () { return null; })]).then(function (r) {
      var game = r[1] && r[1][code];
      if (!game) return null;
      var BW = 25, NB = 20, nc = DX().length, w = Math.max(320, Math.min(640, window.innerWidth - 56)), out = { legend: dxLegend() };
      ["a", "h"].forEach(function (side) {
        var swings = game[side] || [], bins = [], sum = 0, c;
        for (c = 0; c < nc; c++) bins.push(new Array(NB).fill(0));
        swings.forEach(function (v) {
          var d = v >> 5;
          bins[v & 31][Math.min(Math.floor(d / BW), NB - 1)]++;
          sum += d;
        });
        out[side] = swings.length
          ? '<div class="xt-sub">Diff Distribution <span class="xt-hint">' + swings.length + " swings</span></div>" +
            '<div class="dx-chart">' + dxChart("count", bins, null, sum / swings.length, modelData.lgdpa, "DPA", { bw: BW, w: w, hr: 0.24 }) + "</div>"
          : '<div class="stats-empty">No modelled swings.</div>';
      });
      return out;
    });
  }

  function renderDiffs(d, tabs, all) {
    var side = pm.side;
    var seasons = {};
    all.forEach(function (r) { seasons[r.s] = 1; });
    var snums = Object.keys(seasons).map(Number).filter(function (n) { return n >= 1; }).sort(function (a, b) { return a - b; });
    var pills = '<div class="stats-subtabs"><button type="button" class="stats-subtab' + (pm.season === "all" ? " active" : "") + '" data-pseason="all">All</button>' +
      snums.map(function (sn) {
        return '<button type="button" class="stats-subtab' + (String(sn) === pm.season ? " active" : "") + '" data-pseason="' + sn + '">S' + sn + "</button>";
      }).join("") + "</div>";
    if (!modelData) {
      $("career-body").innerHTML = tabs + '<div class="stats-empty">Loading diffs...</div>';
      getJ("data/career/model.json").then(function (m) { modelData = m; renderPlayer(); }).catch(function () {
        $("career-body").innerHTML = tabs + '<div class="stats-empty">Could not load the diff model.</div>';
      });
      return;
    }
    var bins = dxBins(d, side);
    var n = 0;
    for (var c = 0; c < bins.length; c++) for (var b = 0; b < 25; b++) n += bins[c][b];
    var rows = all.filter(function (r) { return (pm.season === "all" || String(r.s) === pm.season); });
    var line = lineFrom(rows, side);
    var legend = dxLegend();
    var body;
    if (!n) body = '<div class="stats-empty">No modelled swings here.</div>';
    else {
      body = '<div class="xt-sub">Diff Distribution <span class="xt-hint">' + n.toLocaleString() + " swings, 20-wide buckets</span></div>" +
        '<div class="dx-chart">' + dxChart("count", bins, null, line.dpa, leagueDpa(d, side), side === "pit" ? "DBF" : "DPA") + "</div>" + legend;
    }
    $("career-body").innerHTML = tabs + '<div class="xt-sub">Season</div>' + pills + '<div class="xt-diffs">' + body + "</div>";
  }

  // Game Score distribution: how many of the player's games landed in each 10-point GSc band (batters 0-100+,
  // pitchers -30 to 100), for the chosen season / game type, with the player's average marked.
  function renderGsc(tabs, all) {
    var side = pm.side, lo = side === "bat" ? 0 : -30, hi = side === "bat" ? 100 : 100, nb = (hi - lo) / 10;
    var seasons = {};
    all.forEach(function (r) { seasons[r.s] = 1; });
    var pills = '<div class="stats-subtabs"><button type="button" class="stats-subtab' + (pm.season === "all" ? " active" : "") + '" data-pseason="all">All</button>' +
      Object.keys(seasons).map(Number).sort(function (a, b) { return a - b; }).map(function (sn) {
        return '<button type="button" class="stats-subtab' + (String(sn) === pm.season ? " active" : "") + '" data-pseason="' + sn + '">S' + sn + "</button>";
      }).join("") + "</div>";
    if (!modelData) {
      $("career-body").innerHTML = tabs + '<div class="stats-empty">Loading game scores...</div>';
      getJ("data/career/model.json").then(function (m) { modelData = m; renderPlayer(); }).catch(function () {
        $("career-body").innerHTML = tabs + '<div class="stats-empty">Could not load the league data.</div>';
      });
      return;
    }
    // League average Game Score for what the chart shows: the same season / game type, over the seasons this
    // player actually has scores in (so "All" lines up with a one-season player's S-view), on this side.
    var mine = {}, lgS = 0, lgN = 0;
    all.forEach(function (r) { if (r.gsc != null) mine[r.s] = 1; });
    var lgg = (modelData.lg_gsc || {})[side] || {};
    Object.keys(lgg).forEach(function (k) {
      var post = k.charAt(k.length - 1) === "p", sn = parseInt(k, 10);
      if (!gtOk(pm.gt, post) || (pm.season !== "all" && String(sn) !== pm.season) || !mine[sn]) return;
      lgS += lgg[k][0]; lgN += lgg[k][1];
    });
    var lgAvg = lgN ? lgS / lgN : null;
    var vals = all.filter(function (r) { return r.gsc != null && (pm.season === "all" || String(r.s) === pm.season); })
      .map(function (r) { return r.gsc; }).sort(function (a, b) { return a - b; });
    var body;
    if (!vals.length) body = '<div class="stats-empty">No Game Scores here.</div>';
    else {
      var counts = new Array(nb).fill(0);
      vals.forEach(function (v) { counts[Math.max(0, Math.min(nb - 1, Math.floor((v - lo) / 10)))]++; });
      var mean = vals.reduce(function (a, v) { return a + v; }, 0) / vals.length;
      var med = vals.length % 2 ? vals[(vals.length - 1) / 2] : (vals[vals.length / 2 - 1] + vals[vals.length / 2]) / 2;
      var W = Math.max(320, Math.min(1000, ($("career-body").clientWidth || 700) - 36));
      var H = Math.round(W * 0.34) + 18, L = 40, R = 18, T = 30, Bm = 26, pw = W - L - R, ph = H - T - Bm, bw = pw / nb;
      var sc = niceScale(Math.max.apply(null, counts.concat([1]))), max = sc.top;
      var yOf = function (v) { return T + ph - (v / max) * ph; };
      var svg = '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Games by Game Score">';
      sc.ticks.forEach(function (v) {
        svg += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + yOf(v) + '" y2="' + yOf(v) + '" class="dx-grid"/><text x="' + (L - 4) + '" y="' + (yOf(v) + 3) + '" text-anchor="end">' + v + "</text>";
      });
      for (var i = 0; i < nb; i++) {
        var x = L + i * bw + 1, w = bw - 2, a = lo + i * 10, tip = "GSc " + a + (i === nb - 1 ? "+" : "-" + (a + 9)) + "\n" + counts[i] + " game" + (counts[i] === 1 ? "" : "s");
        svg += '<rect x="' + x.toFixed(1) + '" y="' + T + '" width="' + w.toFixed(1) + '" height="' + ph + '" fill="transparent"><title>' + tip + "</title></rect>";
        if (counts[i]) svg += '<rect class="gs-bar" x="' + x.toFixed(1) + '" y="' + yOf(counts[i]).toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + (T + ph - yOf(counts[i])).toFixed(1) + '"><title>' + tip + "</title></rect>";
      }
      // The two markers, as on the Diffs chart: the league's (dotted, grey) and the player's average. The lower
      // value's label sits left of its line and the higher one's right, stacking only when an edge leaves no room.
      var xOfV = function (v) { return L + (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo) * pw; };
      var marks = [[lgAvg, "dx-mk-lg", "League " + (lgAvg == null ? "" : lgAvg.toFixed(1))], [mean, "dx-mk", "Avg " + mean.toFixed(1)]]
        .filter(function (m) { return m[0] != null; });
      marks.sort(function (a, b) { return a[0] - b[0]; });
      marks.forEach(function (m) {
        var mx = xOfV(m[0]);
        svg += '<line x1="' + mx.toFixed(1) + '" x2="' + mx.toFixed(1) + '" y1="' + T + '" y2="' + (T + ph) + '" class="' + m[1] + '"/>';
      });
      svg += markLabels(marks, xOfV, W, L);
      for (var tk = 0; tk <= nb; tk++) {
        svg += '<text x="' + (L + tk * bw).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle">' + (lo + tk * 10) + "</text>";
      }
      svg += "</svg>";
      body = '<div class="xt-sub">Game Score Distribution <span class="xt-hint">' + vals.length + " games &middot; avg " + mean.toFixed(1) + (lgAvg == null ? "" : " (league " + lgAvg.toFixed(1) + ")") + " &middot; median " + med.toFixed(1) +
        " &middot; best " + vals[vals.length - 1].toFixed(1) + " &middot; worst " + vals[0].toFixed(1) + "</span></div>" + '<div class="dx-chart">' + svg + "</div>";
    }
    $("career-body").innerHTML = tabs + '<div class="xt-sub">Season</div>' + pills + '<div class="xt-diffs">' + body + "</div>";
  }

  // ── Season view: one season's ups and downs as pictures (WPA game by game, every plate appearance, every batter faced) ──
  // Per-play detail comes from data/career/pa/<id>_<season>.json (career_build.py pa_events), loaded when the tab opens.

  var RES_COL = { HR: "#1a7d35", "3B": "#2ca02c", "2BWH": "#57b857", "2B": "#93d493", "1BWH2": "#aedda2", "1BWH": "#c4e8a4", "1B": "#e5f5c3",
    IF1B: "#fff7bc", BB: "#fee391", GORA: "#fec44f", DSacF: "#fe9929", DFO: "#fd8c15", SacF: "#fd7a1a", FO: "#f56010", PO: "#f03b20",
    FCH: "#d42020", FC: "#c42020", FC3rd: "#b82020", GO: "#aa1020", LO: "#c8102e", K: "#b10026", DPRun: "#920026", DP: "#880026",
    DP21: "#800026", DP31: "#5a001a", DPH1: "#3d0014", LODP: "#2d000f", TP: "#220009", LOTP: "#180006", SB: "#2ca02c", CS: "#b10026" };   // the scouting colours (utils._RESULT_ZONE_COLORS)
  var RES_ALIAS = { B1B: "1B", B1BWH: "1BWH", SacB: "SacF", DSacB: "DSacF", BFC: "FC", BGO: "GO", IBB: "BB", AutoBB: "BB", AutoK: "K", KCS: "K", bAuto: "K" };
  var RES_TXT = { "1BWH": "1B", "1BWH2": "1B", IF1B: "1B", B1B: "1B", B1BWH: "1B", "2BWH": "2B", AutoBB: "BB", AutoK: "K", KCS: "K", bAuto: "K",
    SacF: "SF", DSacF: "SF", SacB: "SH", DFO: "FO", BFC: "FC", BGO: "GO", FC3rd: "FC", FCH: "FC", DPRun: "DP", DP21: "DP", DP31: "DP", DPH1: "DP",
    LODP: "DP", GORA: "GO" };
  var RES_NAME = { HR: "Home run", "3B": "Triple", "2B": "Double", "2BWH": "Double", "1B": "Single", "1BWH": "Single", "1BWH2": "Single", IF1B: "Infield single",
    B1B: "Bunt single", BB: "Walk", IBB: "Intentional walk", K: "Strikeout", GO: "Groundout", FO: "Flyout", PO: "Popout", LO: "Lineout",
    FC: "Fielder's choice", SacF: "Sacrifice fly", DSacF: "Sacrifice fly", SacB: "Sacrifice bunt", GORA: "Groundout, runner advances", DFO: "Deep flyout",
    DP: "Double play", DP21: "Double play", DP31: "Double play", TP: "Triple play", CS: "Caught stealing", SB: "Stolen base" };
  // A pitcher's view of a result, in five groups: green is good for the pitcher, red is bad (the opposite of the batter's scouting colours above).
  var PIT_TIER = [
    ["#1a7d35", /^(K|TP|LOTP|LODP|DP.*)$/],             // great: strikeouts, double and triple plays
    ["#7cc87a", /^(GO|LO|PO|FO|CS\d*)$/],                  // good: plain outs, caught stealing
    ["#fee391", /^(FC.*|DFO|SacF|DSacF|GORA)$/],        // mixed: an out, but the batter is safe or a runner moves up or scores
    ["#fd8c15", /^(BB|1B|1BWH|1BWH2|IF1B|SB\d*|Balk)$/],        // bad: the batter or runner reached
    ["#c8102e", /^(2B|2BWH|3B|HR|)$/]                   // worst: extra bases, a home run, earned runs charged after he left (empty result)
  ];
  function pitCol(r) {
    r = RES_ALIAS[r] || r;
    for (var i = 0; i < PIT_TIER.length; i++) if (PIT_TIER[i][1].test(r)) return PIT_TIER[i][0];
    return "#9aa4b2";
  }
  function resCol(r) { return RES_COL[r] || RES_COL[RES_ALIAS[r]] || "#9aa4b2"; }
  function resTxt(r) { return RES_TXT[r] || (r.length > 3 ? r.slice(0, 3) : r); }
  function inkOn(hex) {
    var l = (0.299 * parseInt(hex.slice(1, 3), 16) + 0.587 * parseInt(hex.slice(3, 5), 16) + 0.114 * parseInt(hex.slice(5, 7), 16)) / 255;
    return l > 0.6 ? "#161715" : "#fff";
  }
  function sgn(v, nd) { return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(nd == null ? 1 : nd); }
  function rate3(v) { return v == null ? "-" : v.toFixed(3).replace(/^0/, ""); }
  function gameLbl(g) { return g.n + (g.po ? " PS" : "") + " " + (g.hm ? "vs " : "@ ") + g.o; }
  function gameAttrs(g, pn) {
    return ' data-pgame="' + esc(g.g) + '" data-s="' + g.s + '" data-n="' + g.n + '"' + (pn ? ' data-pn="' + pn + '"' : "");
  }

  var paCache = {};
  function renderSeason(tabs, all) {
    var side = pm.side, seasons = {};
    all.forEach(function (r) { seasons[r.s] = 1; });
    var list = Object.keys(seasons).map(Number).sort(function (a, b) { return a - b; });
    var isAll = side === "pit" && pm.sv === "all";   // the pitching Season view has an All chip: every season's Game Score lines on one chart
    if (!isAll && (!pm.sv || !seasons[pm.sv])) pm.sv = String(list[list.length - 1]);   // the newest season this player has games in
    var pills = '<div class="stats-subtabs">' + (side === "pit" ? '<button type="button" class="stats-subtab' + (isAll ? " active" : "") + '" data-psv="all">All</button>' : "") + list.map(function (sn) {
      return '<button type="button" class="stats-subtab' + (String(sn) === pm.sv ? " active" : "") + '" data-psv="' + sn + '">S' + sn + "</button>";
    }).join("") + "</div>";
    var head = tabs + pills;
    var keys = (isAll ? list : [pm.sv]).map(function (sn) { return pm.id + "_" + sn; });
    var missing = keys.filter(function (k) { return !paCache[k]; });
    if (missing.length) {
      $("career-body").innerHTML = head + '<div class="stats-empty">Loading ' + (isAll ? "every season" : "the season") + "...</div>";
      var pid = pm.id, sv = pm.sv;
      Promise.all(missing.map(function (k) {
        return getJ("data/career/pa/" + k + ".json").catch(function () { return {}; }).then(function (d) { paCache[k] = d; });
      })).then(function () {
        if (pm.id === pid && pm.sv === sv && pm.view === "season") renderPlayer();
      });
      return;
    }
    var pa = {};
    keys.forEach(function (k) { var d = paCache[k][side === "bat" ? "b" : "p"] || {}; Object.keys(d).forEach(function (g) { pa[g] = d[g]; }); });   // game codes are unique across seasons
    var games = all.filter(function (r) { return isAll || String(r.s) === pm.sv; }).sort(function (a, b) {
      return a.s - b.s || a.n - b.n || (a.d < b.d ? -1 : a.d > b.d ? 1 : 0) || (a.g < b.g ? -1 : a.g > b.g ? 1 : 0);
    });
    var ln = lineFrom(games, side), sum, body = "";
    if (side === "bat") {
      sum = ln.g + " G · " + (ln.pa || 0) + " PA · " + rate3(ln.avg) + "/" + rate3(ln.obp) + "/" + rate3(ln.slg) + " · WPA " + sgn(ln.wpa || 0);
    } else {
      var gs = games.filter(function (r) { return r.gs; }).length;
      sum = ln.g + " G" + (gs ? " (" + gs + " GS)" : "") + " · " + ln.ip + " IP · " + (ln.era == null ? "-" : ln.era.toFixed(2)) + " ER6 · WPA " + sgn(ln.wpa || 0);
    }
    body += '<div class="sv-sum">' + esc(sum) + "</div>";
    body += side === "bat" ? paGrid(games, pa) : gscChart(games, pa, isAll);
    if (!isAll) body += wpaChart(games);
    $("career-body").innerHTML = head + '<div class="xt-diffs sv-wrap">' + body + "</div>";
  }

  // Every plate appearance, one row per game, a coloured block per result (scouting colours). A ring = drove in a run.
  function paGrid(games, pa) {
    var rows = games.filter(function (g) { return pa[g.g] && pa[g.g].length; }).map(function (g) {
      var marks = pa[g.g].map(function (p) {
        var col = resCol(p[0]);
        var tip = (p[5] ? "Inning " + p[5] + " · " : "") + (RES_NAME[p[0]] || p[0]) + " · WPA " + sgn(p[1]) + (p[4] ? " · " + p[4] + " RBI" : "") +
          (p[2] != null ? " · leverage " + Number(p[2]).toFixed(1) : "");
        return '<span class="sv-pa xt-click' + (p[4] ? " sv-rbi" : "") + '" style="background:' + col + ";color:" + inkOn(col) + '"' + gameAttrs(g, p[3]) + ' title="' + esc(tip) + '">' + esc(resTxt(p[0])) + "</span>";
      }).join("");
      return '<div class="sv-row"><div class="sv-lbl xt-click"' + gameAttrs(g) + ' title="Open this game">' + esc(gameLbl(g)) + '</div><div class="sv-marks">' + marks +
        '</div><div class="sv-wpa ' + ((g.wpa || 0) < 0 ? "neg" : "pos") + '">' + sgn(g.wpa || 0) + "</div></div>";
    }).join("");
    if (!rows) return '<div class="stats-empty">No play-by-play for this season.</div>';
    return '<div class="xt-sub">Plate appearances <span class="xt-hint">tap one to watch it &middot; ring = drove in a run &middot; right: game WPA</span></div>' +
      '<div class="sv-grid">' + rows + "</div>";   // no legend: every block names its own result
  }

  // A pitcher's Game Score building up batter by batter, one line per appearance (starts solid, relief dashed), from the 40 every
  // game begins with. The chosen game is drawn on top with a dot per batter faced; below it, the same batters as coloured blocks.
  // allMode (the All chip): every season's appearances as muted lines only, no chosen game, chips or squares; tapping a line opens that game in its season.
  function gscChart(games, pa, allMode) {
    var gl = games.filter(function (g) { return pa[g.g] && pa[g.g].length; });
    if (!gl.length) return '<div class="stats-empty">No play-by-play for this season.</div>';
    if (!allMode && (!pm.sg || !gl.some(function (g) { return g.g === pm.sg; }))) pm.sg = gl[gl.length - 1].g;
    var lines = gl.map(function (g) {
      var run = 40, x = 0, pts = [[0, 40]];
      pa[g.g].forEach(function (p) {
        run += p[1];
        if (p[0] !== "" && !/^(SB|CS|Balk)/.test(p[0])) x++;
        pts.push([x, run, p]);
      });
      return { g: g, pts: pts, end: run };
    });
    var xmax = 6, ymin = 20, ymax = 80;   // a standard 20-80 scale so games and players compare at a glance; it widens only when the data goes past it
    lines.forEach(function (l) { l.pts.forEach(function (q) { xmax = Math.max(xmax, q[0]); ymin = Math.min(ymin, q[1]); ymax = Math.max(ymax, q[1]); }); });
    ymin = Math.min(20, Math.floor((ymin - 2) / 10) * 10); ymax = Math.max(80, Math.ceil((ymax + 2) / 10) * 10);
    var W = Math.max(320, Math.min(1000, ($("career-body").clientWidth || 700) - 36)), H = Math.round(W * 0.42) + 18, L = 36, R = 16, T = 14, Bm = 26;
    var pw = W - L - R, ph = H - T - Bm;
    var X = function (v) { return L + v / xmax * pw; }, Y = function (v) { return T + ph - (v - ymin) / (ymax - ymin) * ph; };
    var svg = '<svg' + (allMode ? ' class="sv-all"' : "") + ' viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Game Score by batter faced">';
    for (var v = ymin; v <= ymax; v += 10) svg += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(v).toFixed(1) + '" y2="' + Y(v).toFixed(1) + '" class="dx-grid"/><text x="' + (L - 4) + '" y="' + (Y(v) + 3).toFixed(1) + '" text-anchor="end">' + v + "</text>";
    for (var bx = 0; bx <= xmax; bx += xmax > 30 ? 10 : 5) svg += '<text x="' + X(bx).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle">' + bx + "</text>";
    svg += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(40).toFixed(1) + '" y2="' + Y(40).toFixed(1) + '" class="dx-mk-lg"/>';
    var path = function (l) {
      return l.pts.map(function (q, i) { return (i ? "L" : "M") + X(q[0]).toFixed(1) + " " + Y(q[1]).toFixed(1); }).join("");
    };
    var chosen = null;
    lines.forEach(function (l) {
      if (!allMode && l.g.g === pm.sg) { chosen = l; return; }
      var tip = (allMode ? "S" + l.g.s + " " : "") + gameLbl(l.g) + "\nGame Score " + Math.round(l.end);
      svg += '<path d="' + path(l) + '" class="sv-ln' + (l.g.gs ? "" : " sv-rel") + '"/><path d="' + path(l) + '" class="sv-hit" data-psg="' + esc(l.g.g) + '"' + (allMode ? ' data-s="' + l.g.s + '"' : "") + '><title>' + esc(tip) + "</title></path>";
    });
    if (chosen) {
      // each stretch of line, from the last point up to a result, and the dot at it, take that result's colour
      chosen.pts.forEach(function (q, i) {
        if (!i || !q[2]) return;
        var pq = chosen.pts[i - 1];
        svg += '<path d="M' + X(pq[0]).toFixed(1) + " " + Y(pq[1]).toFixed(1) + "L" + X(q[0]).toFixed(1) + " " + Y(q[1]).toFixed(1) + '" class="sv-ln-on" style="stroke:' + pitCol(q[2][0]) + '"/>';
      });
      // one dot per batter faced (a result), at the running Game Score (the earned runs on his own play are part of that play's change; the
      // squares below show a white dot for each). Every earned run charged after he left (empty result rows) is ONE hollow dot at the end of
      // the line. Steals get no dot.
      chosen.pts.forEach(function (q) {
        if (!q[2] || q[2][0] === "" || /^(SB|CS|Balk)/.test(q[2][0])) return;
        var d = q[2][1];
        svg += '<circle cx="' + X(q[0]).toFixed(1) + '" cy="' + Y(q[1]).toFixed(1) + '" r="3" class="sv-dot" style="fill:' + pitCol(q[2][0]) + '"><title>' +
          esc((q[2][4] ? q[2][4] + " · " : "") + (RES_NAME[q[2][0]] || q[2][0]) + " · " + sgn(d, 0)) + "</title></circle>";
      });
      var late = chosen.pts.filter(function (q) { return q[2] && q[2][0] === ""; });
      if (late.length) {
        var lsum = late.reduce(function (a, q) { return a + q[2][1]; }, 0), lend = chosen.pts[chosen.pts.length - 1], lruns = Math.max(1, Math.round(-lsum / 3));
        svg += '<circle cx="' + X(lend[0]).toFixed(1) + '" cy="' + Y(lend[1]).toFixed(1) + '" r="3" class="sv-tail"><title>' +
          esc(lruns + (lruns === 1 ? " earned run" : " earned runs") + " charged to him after he left · " + sgn(lsum, 0)) + "</title></circle>";
      }
      var last = chosen.pts[chosen.pts.length - 1];
      svg += '<text x="' + Math.min(W - R, X(last[0]) + 6).toFixed(1) + '" y="' + (Y(last[1]) - 7).toFixed(1) + '" text-anchor="' + (X(last[0]) > W - 60 ? "end" : "start") + '" class="sv-end">' + Math.round(chosen.end) + "</text>";
    }
    svg += "</svg>";
    if (allMode) {
      return '<div class="xt-sub">Game Score by batter faced <span class="xt-hint">' + lines.length + ' appearances &middot; every game starts at 40 &middot; dashed = relief &middot; tap a line to open that game</span></div>' +
        '<div class="dx-chart">' + svg + "</div>";
    }
    var chips = gl.map(function (g) {
      var ln = lines.filter(function (l) { return l.g === g; })[0];
      return '<button type="button" class="stats-subtab' + (g.g === pm.sg ? " active" : "") + (g.gs ? " sv-gs" : "") + '" data-psg="' + esc(g.g) + '" title="' + (g.gs ? "Started · " : "Relief · ") + 'Game Score ' + Math.round(ln.end) + '">' +
        esc(gameLbl(g)) + " · " + Math.round(ln.end) + "</button>";
    }).join("");
    var blocks = "";
    if (chosen) {
      var g = chosen.g;
      blocks = '<div class="xt-sub">' + esc(gameLbl(g)) + (g.gs ? " · started" : " · relief") + ' <span class="xt-hint">tap a batter to watch it</span></div>' +
        (awStatLine({ rows: { bat: [], pit: [g] } }) ? '<div class="sv-stat">' + esc(awStatLine({ rows: { bat: [], pit: [g] } })) + "</div>" : "") + '<div class="sv-marks sv-bf">' +
        pa[g.g].map(function (p) {
          var col = pitCol(p[0]);
          var tip = (p[4] ? "vs " + p[4] + " · " : "") + (p[5] ? "inning " + p[5] + " · " : "") + (RES_NAME[p[0]] || p[0] || "earned run charged to him") + " · Game Score " + sgn(p[1], 0) + (p[6] ? " · " + p[6] + (p[6] === 1 ? " earned run" : " earned runs") : "") + " · WPA " + sgn(p[2]);
          return '<span class="sv-pa xt-click' + (p[6] ? " sv-rbi" : "") + '" style="background:' + col + ";color:" + inkOn(col) + '"' + gameAttrs(g, p[3]) + ' title="' + esc(tip) + '">' + esc(p[0] === "" ? "ER" : resTxt(p[0])) + "<small>" + sgn(p[1], 0) + "</small></span>";   // a ring = earned runs on the play, the same ring the plate appearance grid uses for a run driven in
        }).join("") + "</div>";
    }
    return '<div class="xt-sub">Game Score by batter faced <span class="xt-hint">every game starts at 40 &middot; dashed = relief</span></div>' +
      '<div class="dx-chart">' + svg + '</div><div class="sv-chips">' + chips + "</div>" + blocks;
  }

  // WPA game by game as a waterfall: each bar starts where the last one ended, green for a game that added win probability, red for one that cost it.
  function wpaChart(games) {
    var gl = games.filter(function (g) { return g.wpa != null; });
    if (gl.length < 2) return "";
    var run = 0, bars = gl.map(function (g) { var a = run; run += g.wpa; return { g: g, a: a, b: run }; });
    var lo = 0, hi = 0;
    bars.forEach(function (b) { lo = Math.min(lo, b.a, b.b); hi = Math.max(hi, b.a, b.b); });
    var step = [1, 2, 5, 10, 20, 25, 50, 100].filter(function (s) { return (hi - lo) / s <= 5; })[0] || 100;
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step; if (hi === lo) hi = lo + step;
    var W = Math.max(320, Math.min(1000, ($("career-body").clientWidth || 700) - 36)), H = Math.round(W * 0.38) + 18, L = 40, R = 18, T = 14, Bm = 26;
    var pw = W - L - R, ph = H - T - Bm, n = bars.length, bw = pw / n;
    var Y = function (v) { return T + ph - (v - lo) / (hi - lo) * ph; };
    var svg = '<svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Win probability added by game">';
    for (var v = lo; v <= hi + step / 1e6; v += step) svg += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(v).toFixed(1) + '" y2="' + Y(v).toFixed(1) + '" class="' + (v === 0 ? "sv-zero" : "dx-grid") + '"/><text x="' + (L - 4) + '" y="' + (Y(v) + 3).toFixed(1) + '" text-anchor="end">' + sgn(v, 0).replace(/^\+/, "") + "</text>";
    var every = Math.ceil(n / Math.floor(pw / 26));
    bars.forEach(function (b, i) {
      var x = L + i * bw + Math.min(3, bw * 0.15), w = Math.max(2, bw - 2 * Math.min(3, bw * 0.15)), y1 = Y(Math.max(b.a, b.b)), y2 = Y(Math.min(b.a, b.b));
      var tip = gameLbl(b.g) + "\nWPA " + sgn(b.g.wpa) + " · season so far " + sgn(b.b);
      svg += '<rect x="' + x.toFixed(1) + '" y="' + y1.toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + Math.max(1.5, y2 - y1).toFixed(1) + '" class="' + (b.g.wpa < 0 ? "sv-bar-dn" : "sv-bar-up") + '" rx="1.5"/>';
      if (i < n - 1) svg += '<line x1="' + (x + w).toFixed(1) + '" x2="' + (x + bw).toFixed(1) + '" y1="' + Y(b.b).toFixed(1) + '" y2="' + Y(b.b).toFixed(1) + '" class="sv-link"/>';
      svg += '<rect x="' + (L + i * bw).toFixed(1) + '" y="' + T + '" width="' + bw.toFixed(1) + '" height="' + ph + '" fill="transparent" class="xt-click"' + gameAttrs(b.g) + "><title>" + esc(tip) + "</title></rect>";
      if (i % every === 0) svg += '<text x="' + (L + (i + 0.5) * bw).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="middle">' + b.g.n + "</text>";
    });
    svg += "</svg>";
    return '<div class="xt-sub">WPA by Game</div>' + '<div class="dx-chart">' + svg + "</div>";
  }

  // Closing walks back over the entry opening pushed; a panel that was landed on (shared link) has nothing behind it,
  // so its params are stripped from the address bar instead. fromPop: the browser already moved, only hide.
  // A player opened from the Accomplishments modal sits above it (stack = the player underneath it, if any). The one
  // player modal is reused, so closing the top player puts the one that was under it back, still below the modal.
  var stack = null;
  function stacked() { var m = $("career-modal"); return !!(m && !m.hidden && m.classList.contains("acc-stack")); }

  function closePlayer(fromPop) {
    var m = $("career-modal");
    if (!m || m.hidden) return;
    if (m.classList.contains("acc-stack")) {
      m.classList.remove("acc-stack");
      var under = stack; stack = null;
      if (under && fromPop !== true) { openPlayer(under.id, under.name, under.opts); return; }
    }
    m.hidden = true;
    if (fromPop === true) { pushed = false; return; }
    if (pushed) { pushed = false; try { window.history.back(); } catch (e) { /* ignore */ } return; }
    var u = new URL(location.href);
    if (!u.searchParams.has("player")) return;
    ["player", "side", "pview", "season", "gt", "feat"].forEach(function (k) { u.searchParams.delete(k); });
    try { window.history.replaceState(null, "", u.pathname + u.search + u.hash); } catch (e) { /* ignore */ }
  }

  // Keeps the address bar on the exact view (side, tab, season, game type) without adding history entries.
  function syncPlayerUrl() {
    var m = $("career-modal");
    if (!pm.id || !m || m.hidden) return;
    var u = new URL(playerLinkUrl());
    try { window.history.replaceState({ mlnPlayer: pm.id, landing: !pushed }, "", u.pathname + u.search); } catch (e) { /* ignore */ }
  }

  // Copy-link button: the far right of the top tab row (Batting / Pitching) in the player panel body.
  var LINK_BTN = '<button type="button" class="ph-link" id="career-copy" title="Copy link to this player" aria-label="Copy link to this player">' +
      '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.07 0l3-3a5 5 0 0 0-7.07-7.07l-1.5 1.5"/><path d="M14 11a5 5 0 0 0-7.07 0l-3 3a5 5 0 0 0 7.07 7.07l1.5-1.5"/></svg></button>';

  function updatePlayerNav() {
    var has = pnav.list && pnav.list.length > 1 && pnav.idx >= 0, p = $("career-prev"), n = $("career-next");
    p.hidden = n.hidden = !has;
    $("career-head").classList.toggle("has-nav", !!has);
    if (!has) return;
    p.disabled = pnav.idx <= 0;
    n.disabled = pnav.idx >= pnav.list.length - 1;
    [pnav.idx - 1, pnav.idx + 1].forEach(function (j) {
      var t = pnav.list[j];
      if (t) getJ("data/career/p/" + t.id + ".json").catch(function () {});
    });
    p.title = pnav.idx > 0 ? "Previous: " + pnav.list[pnav.idx - 1].name : "Previous player";
    n.title = pnav.idx < pnav.list.length - 1 ? "Next: " + pnav.list[pnav.idx + 1].name : "Next player";
  }

  // Same side / tab / season / game type carry over to the neighbour where they exist for that player.
  function stepPlayer(dir) {
    var i = pnav.idx + dir;
    if (!pnav.list || i < 0 || i >= pnav.list.length) return;
    var t = pnav.list[i];
    openPlayer(t.id, t.name, { side: pm.side, view: pm.view, season: pm.season === "all" ? null : pm.season, gt: pm.gt, fromNav: true });
    var body = $("career-body");
    if (body) body.scrollTop = 0;
  }

  // Large screens: size the card once, on open, to the widest of the player's Batting / Pitching Stats views
  // (the Diffs chart just fills whatever width that is), so switching tabs never resizes it.
  function fitCard() {
    var card = $("career-modal").querySelector(".modal-card");
    card.style.width = "";
    if (window.innerWidth <= 700 || !pm.data) return;
    var keep = { side: pm.side, view: pm.view, season: pm.season, gt: pm.gt }, widest = 0;
    ["bat", "pit"].forEach(function (s) {
      if (!pm.data[s].length) return;
      pm.side = s; pm.view = "stats"; pm.season = "all"; pm.gt = "all";
      renderPlayer();
      widest = Math.max(widest, card.getBoundingClientRect().width);
    });
    pm.side = keep.side; pm.view = keep.view; pm.season = keep.season; pm.gt = keep.gt;
    if (widest) card.style.width = Math.ceil(widest) + "px";
  }

  // Header: the player's team colour behind the name, team logo at the right, and primary / secondary
  // position next to the name. Colours come from search/names.json (the team's latest season); text flips
  // between white and near-black by the colour's brightness.
  function styleHead(d) {
    var head = $("career-head"), logo = $("career-logo"), pos = $("career-pos");
    var h = d && d.hdr, t = h && at.teams && at.teams[h.t];
    var hex = t && /^[0-9a-f]{6}$/i.test(t.c1 || "") ? t.c1 : "";
    head.style.background = hex ? "#" + hex : "";
    if (hex) {
      var lum = (0.299 * parseInt(hex.slice(0, 2), 16) + 0.587 * parseInt(hex.slice(2, 4), 16) + 0.114 * parseInt(hex.slice(4, 6), 16)) / 255;
      head.style.color = lum > 0.6 ? "#161715" : "#fff";
    } else head.style.color = "";
    head.classList.toggle("ph-colored", !!hex);
    // Accent (tab underline, active pills, slider) follows the team's secondary colour, else its primary.
    // Near-white picks keep the site red; the text on a filled accent flips by luminance.
    var card = $("career-modal").querySelector(".modal-card"), acc = "";
    [t && t.c2, t && t.c1].some(function (c) {
      if (!/^[0-9a-f]{6}$/i.test(c || "")) return false;
      var l = (0.299 * parseInt(c.slice(0, 2), 16) + 0.587 * parseInt(c.slice(2, 4), 16) + 0.114 * parseInt(c.slice(4, 6), 16)) / 255;
      if (l > 0.8) return false;
      acc = c;
      card.style.setProperty("--acc-ink", l > 0.6 ? "#161715" : "#fff");
      return true;
    });
    // --accent is what the site's tabs / pills / sliders read (the Settings colour theme sets it on <html>), and a
    // var() alias resolves where it is declared, so overriding --red here no longer reaches it: set both. --navy
    // (filled badges, selected chips) follows the team's primary the same way, skipped where it would vanish
    // against the card (near-white, or near-black in dark mode).
    var navyHex = t && /^[0-9a-f]{6}$/i.test(t.c1 || "") ? t.c1 : "";
    var nl = navyHex ? (0.299 * parseInt(navyHex.slice(0, 2), 16) + 0.587 * parseInt(navyHex.slice(2, 4), 16) + 0.114 * parseInt(navyHex.slice(4, 6), 16)) / 255 : 1;
    var dark = document.documentElement.getAttribute("data-theme") === "dark";
    ["--navy", "--navy-2", "--on-navy", "--accent", "--on-accent"].forEach(function (k) { card.style.removeProperty(k); });
    if (navyHex && nl <= 0.8 && !(dark && nl < 0.2)) {
      card.style.setProperty("--navy", "#" + navyHex);
      card.style.setProperty("--navy-2", "#" + navyHex);
      card.style.setProperty("--on-navy", nl > 0.6 ? "#161715" : "#fff");
    }
    if (acc) {
      card.style.setProperty("--red", "#" + acc);
      card.style.setProperty("--accent", "#" + acc);
      card.style.setProperty("--on-accent", card.style.getPropertyValue("--acc-ink"));
    } else { card.style.removeProperty("--red"); card.style.removeProperty("--acc-ink"); }
    if (t && t.logo) { logo.src = t.logo; logo.alt = t.name || ""; logo.hidden = false; } else logo.hidden = true;
    var ps = h ? h.pos.filter(Boolean) : [];
    pos.innerHTML = ps.map(function (x) { return '<span class="ph-pill">' + esc(x) + "</span>"; }).join("");
    // Current (or, for a player no longer rostered, most recent) build: hand, then whichever attributes they have.
    var b = (h && h.bld) || {}, parts = [];
    if (b.hand) parts.push("<span>" + esc(b.hand) + "</span>");
    ["con", "eye", "pwr", "spd", "mov", "cmd", "vel", "awr"].forEach(function (k) {
      if (b[k] != null) parts.push("<span><b>" + k.toUpperCase() + "</b> " + b[k] + "</span>");
    });
    $("career-build").innerHTML = parts.join("");
  }

  function openPlayer(id, name, opts) {
    ensureModal();
    opts = opts || {};
    var rpl = $("replay-modal");
    if (rpl) rpl.classList.remove("over-player");   // a player opened from the replay goes above it again
    var wasOpen = !$("career-modal").hidden;
    if (opts.list) pnav.list = opts.list;
    else if (!opts.fromNav && !opts.fromPop) pnav.list = null;
    pnav.idx = pnav.list ? pnav.list.findIndex(function (x) { return x.id === id; }) : -1;
    $("career-modal").hidden = false;
    updatePlayerNav();
    if (!opts.fromPop) {
      // a fresh open is a new history entry; stepping players or landing on a player link just rewrites the current one
      var landed = !wasOpen && new URLSearchParams(location.search).get("player") === String(id);
      try {
        var u = baseUrl(); u.searchParams.set("player", String(id));
        if (wasOpen || landed) window.history.replaceState({ mlnPlayer: id, landing: landed }, "", u.pathname + u.search);
        else { window.history.pushState({ mlnPlayer: id }, "", u.pathname + u.search); pushed = true; }
      } catch (e) { /* ignore */ }
    } else {
      pushed = !!(history.state && history.state.mlnPlayer && !history.state.landing);
    }
    $("career-title").textContent = name || "Player";
    if (!opts.fromNav) styleHead(null);   // stepping keeps the old colours until the new header is ready, rather than flashing unstyled
    $("career-modal").querySelector(".modal-card").style.width = "";
    $("career-body").innerHTML = '<div class="stats-empty">Loading career...</div>';
    pm = { id: id, data: null, side: "bat", season: "all", gt: "all", loading: true, view: "stats", sortSeason: { key: "s", dir: "asc" }, sortLog: { key: "sn", dir: "desc" } };
    // fielding (data/career/f/<id>.json) and the league lines it is measured against are optional: a player with none just has no Fielding tab
    Promise.all([getJ("data/career/p/" + id + ".json"), loadNames(), getJ("data/career/f/" + id + ".json").catch(function () { return null; }),
      getJ("data/career/fielding_lg.json").catch(function () { return null; })]).then(function (res) {
      var d = res[0];
      pm.data = d;
      pm.fld = res[2] && res[2].s && Object.keys(res[2].s).length ? res[2].s : null;
      pm.flg = res[3];
      pm.loading = false;
      // Open on whichever side the player worked more in their most recent season (games on each side; a tie goes to batting
      // when they have any plate appearances there).
      var last = 0;
      d.bat.concat(d.pit).forEach(function (r) { if (r.s > last) last = r.s; });
      var recent = function (rows) { return rows.filter(function (r) { return r.s === last; }); };
      var rb = recent(d.bat), rp = recent(d.pit);
      var rbPA = rb.reduce(function (a, r) { return a + (r.pa || 0); }, 0);
      pm.side = rp.length > rb.length || (!rbPA && rp.length) ? "pit" : "bat";
      // a shared link can ask for a side / view, honoured when this player has rows for it
      if (opts && opts.side && d[opts.side] && d[opts.side].length) pm.side = opts.side;
      if (opts && opts.side === "awd" && awardsFor(d).any) pm.side = "awd";
      if (opts && opts.side === "fld" && pm.fld) pm.side = "fld";
      if (opts && (opts.view === "diffs" || opts.view === "gsc" || opts.view === "season")) pm.view = opts.view;
      if (opts.gt === "reg" || (opts.gt === "post" && (d[pm.side] || []).some(function (r) { return r.po; }))) pm.gt = opts.gt;
      if (opts.season && (d[pm.side] || []).some(function (r) { return String(r.s) === String(opts.season); })) pm.season = String(opts.season);
      $("career-title").textContent = d.name;
      styleHead(d);
      fitCard();
      renderPlayer();
      if (opts.feat) playFeatFromLink(d, opts.feat);
    }).catch(function () {
      $("career-body").innerHTML = '<div class="stats-empty">No career log found for this player.</div>';
    });
  }

  // A feat alert's link (?player=<id>&side=awd&feat=<key>:<season>:<game>) opens that feat's replay over the player's Awards tab, the
  // same replay tapping its row starts. A feat with no plays to replay (a season title) just leaves the Awards tab open.
  function playFeatFromLink(d, feat) {
    var p = String(feat).split(":");
    var row = (d.acc || []).filter(function (a) { return a[0] === p[0] && String(a[1]) === p[1] && String(a[2] || "") === (p[2] || ""); })[0];
    if (!row || !row[5] || !row[5].length || !row[2]) return;
    var s = Number(row[1]), n = Number(String(row[2]).slice(2, 4));
    var rp = $("replay-modal");
    if (rp) { rp.classList.remove("over-player", "over-acc", "over-stack"); rp.classList.add("over-player"); }
    B.playSlideshow(row[5].map(function (pn) { return { s: s, n: n, g: row[2], pn: pn }; }));
  }

  function cell(v, dec, key) {
    if (v == null) return "-";
    if (dec != null) {
      var s = Number(v).toFixed(dec);
      return RATE_KEYS[key] ? s.replace(/^0\./, ".") : s;
    }
    return String(v);
  }

  function lineFrom(rows, side) {
    var s = {};
    rows.forEach(function (r) {
      addInto(s, r, side === "bat" ? BAT_SUM : PIT_SUM);
      // A pitcher's game row carries its decision as "dec" (W / L / SV / H), not as w / l / sv / hd counts.
      var dk = side === "pit" && DEC_KEY[r.dec];
      if (dk) s[dk] = (s[dk] || 0) + 1;
      if (side === "pit" && r.gs) s.gs = (s.gs || 0) + 1;   // began the game on the mound
    });
    s.g = rows.length;
    return side === "bat" ? withBatRates(s) : withPitRates(s);
  }

  // Shared sortable-header helpers. A column is [key, label, decimals]; text
  // keys sort A-Z first, everything else high-to-low first.
  var TXT_KEYS = { team: 1, t: 1, o: 1, dec: 1, name: 1, d: 1, bases: 1 };
  function sortRows(rows, st) {
    var dir = st.dir === "asc" ? 1 : -1;
    return rows.slice().sort(function (a, b) {
      var av = a[st.key], bv = b[st.key];
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      var c = typeof av === "string" ? av.localeCompare(bv) : av - bv;
      return c * dir;
    });
  }
  function nextSort(st, key) {
    if (st.key === key) return { key: key, dir: st.dir === "asc" ? "desc" : "asc" };
    return { key: key, dir: TXT_KEYS[key] ? "asc" : "desc" };
  }
  function sortHead(attr, cols, st) {
    return cols.map(function (c) {
      var on = st.key === c[0];
      return '<th class="xt-sortable' + (on ? " active" : "") + (c[0] === "name" ? " stats-col-name" : "") + '" ' + attr + '="' + c[0] + '">' + esc(c[1]) +
        (on ? (st.dir === "asc" ? " \u25B2" : " \u25BC") : "") + "</th>";
    }).join("");
  }
  function fmtDate(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    return m ? m[2] + "/" + m[3] + "/" + m[1] : (iso || "");
  }

  var NULLABLE = { wpa: 1, gsc: 1, dpa: 1, rv: 1, xr: 1, rvx: 1, wp: 1, xw: 1, wvx: 1 };

  // ── Awards tab: the player's trophy case ──────────────────────────────────
  // Season-long awards come from the player file's "awd" ([season, award, league, team, pos, detail], from the awards
  // sheet); session awards (aw) and Player of the Game / Honorable Mention (ga) ride on the game rows already here.
  var AW_SEASON = [  // [key, title, shape, tone]
    ["mvp", "MVP", "cup", "gold"], ["cy_young", "Cy Young", "cup", "gold"],
    ["roy", "Rookie", "cup", "silver"], ["reliever_of_year", "Reliever", "cup", "silver"],
    ["most_improved", "Most Improved", "cup", "bronze"], ["gm_of_year", "GM", "cup", "gold"],
    ["person_of_year", "MLN Person", "cup", "gold"]
  ];
  var AW_LEAGUE = { GL: "Galactic League", LL: "Liberty League" };
  var AW_TONE = { gold: ["#e6b93a", "#9a6f0c"], silver: ["#c3ccd6", "#6b7886"], bronze: ["#cf9460", "#7a4a1d"] };
  var AW_POS = { C: "Catcher", "1B": "First base", "2B": "Second base", "3B": "Third base", SS: "Shortstop", OF: "Outfield",
    LF: "Left field", CF: "Center field", RF: "Right field", DH: "Designated hitter", P: "Pitcher", SP: "Starting pitcher", RP: "Relief pitcher" };
  var AW_SESSION = [["player", "Player of the Session", "gold"], ["hitter", "Hitter of the Session", "silver"], ["pitcher", "Pitcher of the Session", "silver"]];
  var AW_GAME = [["potg", "Player of the Game", "gold"], ["hm", "Honorable Mention", "bronze"]];
  // Accomplishments (accomplishments_build.py), in the order set in the editor: [key, title, group, tooltip, side].
  // Groups: season (league leader titles), game (a feat across a whole game: stat line shown), play (one act: the
  // play is shown). side "pit" = the stat line comes from the pitching row, otherwise the batting row.
  var AW_ACC_GROUPS = [["season", "Season"], ["game", "Game"], ["play", "Moments"]];
  var AW_ACC = [
    ["lead_dpa", "DPA Leader", "season", "Lowest average diff per PA in MLN for the season (qualified)"],
    ["lead_dbf", "DBF Leader", "season", "Highest average diff per batter faced in MLN for the season (qualified)"],
    ["lead_wpa_bat", "Batting WPA Leader", "season", "Most batting WPA in MLN for the season"],
    ["lead_wpa_pit", "Pitching WPA Leader", "season", "Most pitching WPA in MLN for the season"],
    ["lead_er6", "ER6 Leader", "season", "Lowest earned runs per 6 innings in MLN for the season (qualified: 1.25 IP per team game)"],
    ["lead_whip", "WHIP Leader", "season", "Lowest WHIP in MLN for the season (qualified: 1.25 IP per team game)"],
    ["lead_k", "K Leader", "season", "Most strikeouts by a pitcher in MLN for the season"],
    ["lead_h", "Hits Leader", "season", "Most hits in MLN for the season"],
    ["lead_hr", "HR Leader", "season", "Most home runs in MLN for the season"],
    ["lead_rbi", "RBI Leader", "season", "Most RBI in MLN for the season"],
    ["lead_sb", "SB Leader", "season", "Most stolen bases in MLN for the season"],
    ["perfect_game", "Perfect Game", "game", "Complete game, nobody reached base", "pit"],
    ["no_hitter", "No-hitter", "game", "Complete game, no hits allowed", "pit"],
    ["cycle", "Cycle", "game", "Single, double, triple and home run in one game"],
    ["multi_hr_2plus", "Multi-HR Game", "game", "Two or more home runs in a game"],
    ["cg_shutout", "Complete Game Shutout", "game", "Pitched the whole game, no runs allowed", "pit"],
    ["reached_5plus", "5+ Hit+BB Game", "game", "Hits plus walks, five or more in a game"],
    ["hits_4plus", "4+ Hit Game", "game", "Four or more hits in a game"],
    ["rbi_5plus", "5+ RBI Game", "game", "Five or more RBI in a game"],
    ["k_10plus", "10+ K Game", "game", "Ten or more strikeouts by a pitcher in a game (auto strikeouts count)", "pit"],
    ["sb_3plus", "3+ SB Game", "game", "Three or more steals in a game"],
    ["golden_sombrero", "Golden Sombrero", "game", "Four or more strikeouts in a game (auto strikeouts count)"],
    ["grand_slam", "Grand Slam", "play", "Home run with the bases loaded"],
    ["walk_off", "Walk-off", "play", "The plate appearance that won the game in the last at-bat (hit, walk, sacrifice, GORA, anything that scored the winning run)"],
    ["immaculate_inning", "Immaculate Inning", "play", "Struck out the side with all three strikeouts a diff of 450 or more"],
    ["struck_out_side", "Struck Out the Side", "play", "Three batters faced, three strikeouts, no auto strikeouts"],
    ["noble_tiger", "NOBLETIGER", "play", "Bases loaded with no outs, and the half inning ended without a run (No Outs, Bases Loaded, Ending with Team Incapable of Getting Easy Run)"],
    ["zero_diff_bat", "0 Diff (Batter)", "play", "Swing exactly matched the pitch"],
    ["five_hundred_pit", "500 Diff (Pitcher)", "play", "Pitch landed the maximum 500 away from the swing"],
    ["five_hundred_bat", "500 Diff Against (Batter)", "play", "Swing was the maximum 500 from the pitch"],
    ["zero_diff_pit", "0 Diff Allowed (Pitcher)", "play", "Gave up a 0-diff"]
  ];

  function awardsFor(d) {
    var sess = {}, game = {};
    ["bat", "pit"].forEach(function (side) {
      d[side].forEach(function (r) {
        if (r.aw) {
          var sk = r.aw + "|" + r.s + "|" + r.n;
          var e = sess[sk] || (sess[sk] = { k: r.aw, s: r.s, n: r.n, rows: { bat: [], pit: [] } });
          e.rows[side].push(r);
        }
        if (r.ga) game[r.ga + "|" + r.g] = { k: r.ga, s: r.s, n: r.n, g: r.g, d: r.d, o: r.o, pr: r.pr, pl: r.pl, rows: { bat: side === "bat" ? [r] : [], pit: side === "pit" ? [r] : [] } };
      });
    });
    var seasonal = (d.awd || []).map(function (a) { return { s: a[0], k: a[1], lg: a[2], t: a[3], pos: a[4], x: a[5] }; });
    var sl = Object.keys(sess).map(function (k) { return sess[k]; }), gl = Object.keys(game).map(function (k) { return game[k]; });
    // [key, season, game, detail, opponent, play numbers to replay]; the build writes each game feat's stat line as its detail
    var acc = (d.acc || []).map(function (a) { return { k: a[0], s: a[1], g: a[2], x: a[3], o: a[4], pns: a[5] || [] }; });
    return { season: seasonal, sess: sl, game: gl, acc: acc, any: !!(seasonal.length || sl.length || gl.length || acc.length) };
  }

  // The stat line the slideshow shows beside a player in a matchup: a batter's H-AB plus whichever of HR / 3B / 2B / BB /
  // RBI / SB / CS / K / DP are nonzero; a pitcher's IP, then H / ER / K / BB / DP when nonzero. A count of one is bare.
  function awStatLine(item) {
    return ["bat", "pit"].map(function (side) {
      var rows = item.rows[side];
      if (!rows.length) return "";
      var t = {};
      rows.forEach(function (r) {
        ["ab", "h", "2b", "3b", "hr", "bb", "rbi", "sb", "cs", "k", "gidp", "outs", "er", "dp"].forEach(function (k) { t[k] = (t[k] || 0) + (r[k] || 0); });
      });
      var parts = [];
      var cnt = function (n, label) { if (n > 0) parts.push(n === 1 ? label : n + " " + label); };
      if (side === "bat") {
        parts.push(t.h + "-" + t.ab);
        cnt(t.hr, "HR"); cnt(t["3b"], "3B"); cnt(t["2b"], "2B"); cnt(t.bb, "BB"); cnt(t.rbi, "RBI");
        cnt(t.sb, "SB"); cnt(t.cs, "CS"); cnt(t.k, "K"); cnt(t.gidp, "DP");
      } else {
        parts.push(Math.floor(t.outs / 3) + "." + (t.outs % 3) + " IP");
        cnt(t.h, "H"); cnt(t.er, "ER"); cnt(t.k, "K"); cnt(t.bb, "BB"); cnt(t.dp, "DP");
      }
      return parts.join(", ");
    }).filter(Boolean).join(" | ");
  }

  // Inline SVG: a cup (the big awards), a ribbon medal, or a star, in gold / silver / bronze with the team accent on ribbons.
  function awSvg(shape, tone, size, etch) {
    var c = AW_TONE[tone] || AW_TONE.gold;
    // the season, engraved in the darker tone of the metal
    var cut = function (y, fs) {
      return etch ? '<text x="32" y="' + y + '" text-anchor="middle" font-size="' + fs + '" font-weight="800" fill="' + c[1] + '" opacity="0.85" font-family="inherit">' + etch + "</text>" : "";
    };
    var open = '<svg class="aw-svg" viewBox="0 0 64 64" width="' + size + '" height="' + size + '" aria-hidden="true">';
    if (shape === "cup") {
      return open + '<path d="M17 12H8c0 9 4 14 11 15M47 12h9c0 9-4 14-11 15" fill="none" stroke="' + c[1] + '" stroke-width="3.2" stroke-linecap="round"/>' +
        '<path d="M16 7h32v15c0 10-7 17-16 17S16 32 16 22z" fill="' + c[0] + '" stroke="' + c[1] + '" stroke-width="2.4"/>' +
        '<rect x="28" y="39" width="8" height="9" fill="' + c[0] + '" stroke="' + c[1] + '" stroke-width="2"/>' +
        '<path d="M19 48h26l3 6H16z" fill="' + c[0] + '" stroke="' + c[1] + '" stroke-width="2.2" stroke-linejoin="round"/>' +
        '<rect x="14" y="54" width="36" height="5" rx="1.5" fill="' + c[1] + '"/>' + cut(27, etch && etch.length > 2 ? 11 : 13) + "</svg>";
    }
    if (shape === "star") {
      // the stem runs up behind the star and down into the base, so neither joint shows a gap
      return open + '<rect x="29" y="36" width="6" height="18" fill="' + c[1] + '"/><g transform="translate(5.12 3) scale(0.84)"><path d="M32 5l7.6 16 17.4 2.3-12.8 12.2 3.2 17.3L32 44l-15.4 8.8 3.2-17.3L7 23.3 24.4 21z" fill="' + c[0] + '" stroke="' + c[1] + '" stroke-width="2.6" stroke-linejoin="round"/>' + cut(36, 15) + "</g>" +
        '<path d="M19 52h26l3 7H16z" fill="' + c[1] + '"/></svg>';
    }
    return open + '<path d="M18 3h12l6 22H24zM46 3H34l-6 22h12z" fill="var(--accent)"/>' +
      '<circle cx="32" cy="40" r="19" fill="' + c[0] + '" stroke="' + c[1] + '" stroke-width="2.6"/>' +
      '<circle cx="32" cy="40" r="14.5" fill="none" stroke="' + c[1] + '" stroke-width="1.2" opacity="0.7"/>' + cut(44, etch && etch.length > 2 ? 11 : 13) + "</svg>";
  }

  // One trophy / medal / star per award instance (no grouping). Trophies stand on a shelf with their label above them
  // (bottom-aligned so every trophy in a row stands level); the All-Star stars have no shelf and keep it below.
  function awItem(shape, tone, caption, line2, title, size, etch) {
    return '<div class="aw-item"' + (title ? ' title="' + esc(title) + '"' : "") + '><div class="aw-lab">' +
      (caption ? '<div class="aw-cap">' + esc(caption) + "</div>" : "") + (line2 ? '<div class="aw-cap2">' + esc(line2) + "</div>" : "") +
      '</div><div class="aw-cell">' + awSvg(shape, tone, size, etch) + "</div></div>";
  }

  // opts: cell = shelf height in px; mixed = keep the title's casing.
  function awShelf(title, cards, opts) {
    opts = opts || {};
    return '<div class="xt-sub aw-head' + (opts.mixed ? " aw-mixed" : "") + '">' + esc(title) + "</div>" +
      '<div class="aw-shelf"' + (opts.cell ? ' style="--cell:' + opts.cell + 'px"' : "") + ">" + cards + "</div>";
  }

  // Session / game honours: one row per award with the total; open it for each session / game and the stat line from it.
  function awTally(kinds, items, rowFn) {
    return kinds.map(function (k) {
      var mine = items.filter(function (i) { return i.k === k[0]; });
      if (!mine.length) return "";
      mine.sort(function (a, b) { return a.s - b.s || a.n - b.n; });
      return '<details class="aw-det"><summary><span class="aw-ico aw-sm">' + awSvg("medal", k[2], 30) + "</span>" +
        '<span class="aw-dname">' + esc(k[1]) + '</span><span class="aw-total">&times;' + mine.length + "</span></summary>" +
        '<div class="aw-list">' + mine.map(rowFn).join("") + "</div></details>";
    }).join("");
  }

  // Two people, filled, to sit in the same round badge as the replay play button (.play-jump-btn / .play-profile-btn)
  var AW_WHO_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8.5" r="3.2"></circle><path d="M2.5 19c0-3.6 2.9-5.6 6.5-5.6s6.5 2 6.5 5.6z"></path>' +
    '<circle cx="17" cy="9.5" r="2.5"></circle><path d="M16.6 13.6c2.9-.2 5 1.5 5 4.4h-4.2c0-1.8-.3-3.2-.8-4.4z"></path></svg>';

  // One expanded line. A season title is a plain row (season + value). A game feat or a one-act accomplishment opens a
  // replay of just the plays involved: the player's plays in that game, or the single play (an inning's three strikeouts).
  function accRow(i, group) {
    if (group === "season") {
      // DPA / DBF titles open that season's diff distribution in a modal on top of this one, so the Awards tab keeps its place
      var dx = i.k === "lead_dpa" ? "bat" : i.k === "lead_dbf" ? "pit" : "";
      var inner = '<span class="aw-lbl">S' + i.s + '</span><span class="aw-stats">' + esc(i.x || "") + "</span>";
      return dx ? '<button type="button" class="aw-row" data-pdx="' + dx + '" data-s="' + i.s + '">' + inner + "</button>" : '<div class="aw-row">' + inner + "</div>";
    }
    var n = Number(String(i.g).slice(2, 4));
    var lbl = "S" + i.s + " &middot; SN" + n + (i.o ? " vs " + esc(i.o) : "");
    var stat = i.x || "";
    return '<button type="button" class="aw-row" data-pslide="' + i.pns.join(",") + '" data-pgame="' + esc(i.g) + '" data-s="' + i.s + '" data-n="' + n + '"><span class="aw-lbl">' + lbl +
      '</span><span class="aw-stats">' + esc(stat) + "</span></button>";
  }

  function awardsCase(aw) {
    var html = "", hToos = "", hSeason = "", hStars = "", hSeries = "";
    var byYear = function (x, y) { return x.s - y.s; };
    var champs = aw.season.filter(function (a) { return a.k === "toos"; }).sort(byYear);
    if (champs.length) {
      hToos += awShelf("ToOS", champs.map(function (a) {
        return awItem("cup", "gold", a.t || "", "", "", 56, "S" + a.s);
      }).join(""), { cell: 56, mixed: true });
    }
    var cards = "";
    AW_SEASON.forEach(function (m) {
      aw.season.filter(function (a) { return a.k === m[0]; }).sort(byYear).forEach(function (a) {
        cards += awItem(m[2], m[3], m[1], (a.lg || "") + (a.lg && a.t ? " \u00b7 " : "") + (a.t || ""), "", 56, "S" + a.s);
      });
    });
    if (cards) hSeason += awShelf("Season awards", cards, { cell: 56 });
    var stars = aw.season.filter(function (a) { return a.k === "all_star"; }).sort(byYear);
    if (stars.length) {
      var TONE = { starter: "gold", reserve: "silver", replacement: "bronze" };
      var ROLE = { starter: "Starter", reserve: "Reserve", replacement: "Replacement" };
      hStars += awShelf("All-Stars", stars.map(function (a) {
        var role = ROLE[a.x] || "Reserve";
        return awItem("star", TONE[a.x] || "silver", role, "S" + a.s + " \u00b7 " + a.pos,
          "All-Star, Season " + a.s + " \u00b7 " + (AW_POS[a.pos] || a.pos) + " \u00b7 " + role.toLowerCase() + (a.x === "replacement" ? " (championship game)" : "") +
          (a.lg ? " (" + AW_LEAGUE[a.lg] + ")" : ""), 56, a.lg || "");
      }).join(""), { cell: 56 });
    }
    // Player of the Game in a championship game (ToOS MVP, gold) or a semifinal (LCS MVP, silver, with its league)
    var series = aw.game.filter(function (i) { return i.k === "potg" && i.pr; }).sort(function (x, y) { return x.s - y.s || (x.pr === "lcs" ? -1 : 1); });
    if (series.length) {
      hSeries += awShelf("Postseason MVP", series.map(function (i) {
        return i.pr === "toos" ? awItem("cup", "gold", "ToOS MVP", "", "", 56, "S" + i.s)
          : awItem("cup", "silver", (i.pl || "L") + "CS MVP", "", "", 56, "S" + i.s);   // GLCS / LLCS: the league's championship series
      }).join(""), { cell: 56 });
    }
    // every shelf sits in the one case, the All-Stars last (that bottom shelf is the case's base)
    var shelves = hSeason + hToos + hSeries + hStars;
    html += shelves ? '<div class="aw-vitrine">' + shelves + "</div>" : "";
    if (aw.sess.length) {
      html += '<div class="xt-sub aw-head">Session awards</div><div class="aw-dets">' +
        awTally(AW_SESSION, aw.sess, function (i) {
          return '<div class="aw-row"><span class="aw-lbl">S' + i.s + " &middot; SN" + i.n + '</span><span class="aw-stats">' + esc(awStatLine(i)) + "</span></div>";
        }) + "</div>";
    }
    if (aw.game.length) {
      html += '<div class="xt-sub aw-head">Game honors</div><div class="aw-dets">' +
        awTally(AW_GAME, aw.game, function (i) {
          return '<button type="button" class="aw-row' + (i.pr === "toos" ? " aw-gold" : i.pr === "lcs" ? " aw-silver" : "") + '" data-pgame="' + esc(i.g) + '" data-s="' + i.s + '" data-n="' + i.n + '"><span class="aw-lbl">S' + i.s +
            " &middot; SN" + i.n + (i.o ? " vs " + esc(i.o) : "") + '</span><span class="aw-stats">' + esc(awStatLine(i)) + "</span></button>";
        }) + "</div>";
    }
    if (aw.acc.length) {
      var grp = AW_ACC_GROUPS.map(function (G) {
        var kinds = AW_ACC.filter(function (m) { return m[2] === G[0]; }).map(function (m) {
          var mine = aw.acc.filter(function (i) { return i.k === m[0]; });
          if (!mine.length) return "";
          mine.sort(function (a, b) { return a.s - b.s || String(a.g).localeCompare(String(b.g)); });
          return '<details class="aw-det"><summary title="' + esc(m[3]) + '"><span class="aw-dname">' + esc(m[1]) + '</span><span class="aw-total">&times;' + mine.length + "</span>" +
            '<button type="button" class="play-jump-btn play-profile-btn aw-who" data-pacc="' + m[0] + '" title="Everyone with this feat" aria-label="Everyone with ' + esc(m[1]) + '">' + AW_WHO_SVG + "</button></summary>" +
            '<div class="aw-list">' + mine.map(function (i) { return accRow(i, G[0]); }).join("") + "</div></details>";
        }).join("");
        return kinds ? '<div class="aw-subgroup">' + esc(G[1]) + "</div>" + kinds : "";
      }).join("");
      html += '<div class="xt-sub aw-head">Feats</div><div class="aw-dets">' + grp + "</div>";
    }
    return '<div class="aw-case">' + html + "</div>";
  }


  // ── Fielding tab: games / starts / innings, putouts, assists and double plays at each position, with catchers' stolen bases and
  // caught stealings. Built by fielding_build.py from the Gameday animation's own fielding chain (see its docstring), so there are no
  // errors or fielding percentage; range factor (plays per nine innings / per game) is the measure, set beside the league's at the position.
  var FLD_POS = ["P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"];   // DH: games, starts and innings only, no chances
  function fldAdd(into, row, n) { for (var i = 0; i < n; i++) into[i] = (into[i] || 0) + (row[i] || 0); return into; }
  function fldPick(src, gt) {   // {"13": {...}, "12p": {...}} -> {13: {pos: row}} for the games shown
    var out = {};
    Object.keys(src || {}).forEach(function (k) {
      var post = /p$/.test(k), sn = parseInt(k, 10);
      if (!gtOk(gt, post)) return;
      var o = out[sn] = out[sn] || {};
      Object.keys(src[k]).forEach(function (pos) { o[pos] = fldAdd(o[pos] || [], src[k][pos], 8); });
    });
    return out;
  }
  function fldRate(v, dec) { return v == null || !isFinite(v) ? "-" : v.toFixed(dec); }
  function fieldingCase(d) {
    var gt = pm.gt, mine = fldPick(pm.fld, gt), lg = fldPick(pm.flg, gt);
    var hasPost = Object.keys(pm.fld).some(function (k) { return /p$/.test(k); });
    var seasons = Object.keys(mine).map(Number).sort(function (a, b) { return a - b; });
    if (!seasons.length) return gtPills(gt, "data-pgt") + '<div class="stats-empty">No fielding games.</div>';
    var hasC = seasons.some(function (sn) { return mine[sn].C; });
    var head = ["Season", "Pos", "G", "GS", "Inn", "PO", "A", "DP"].concat(hasC ? ["SB", "CS", "CS%", "lg CS%"] : []);
    function line(label, pos, r, l, cls) {
      var cells = pos === "DH" ? [label, pos, r[0], r[1], fmtIP(r[2]), "-", "-", "-"]
        : [label, pos, r[0], r[1], fmtIP(r[2]), r[3], r[4], r[5]];
      if (hasC) {
        var att = r[6] + r[7], lat = l ? l[4] + l[5] : 0;
        cells = cells.concat(pos === "C" || pos === "Total" ? [r[6], r[7], att ? fldRate(100 * r[7] / att, 1) + "%" : "-", pos === "C" && lat ? fldRate(100 * l[5] / lat, 1) + "%" : "-"] : ["", "", "", ""]);
      }
      return "<tr" + (cls ? ' class="' + cls + '"' : "") + ">" + cells.map(function (c, i) { return "<td>" + (i < 2 ? esc(c) : c) + "</td>"; }).join("") + "</tr>";
    }
    function block(rowsBySeason, label) {   // one group of lines per season (or one for the career), positions by innings then a Total when more than one
      var html = "";
      rowsBySeason.forEach(function (g) {
        var pos = FLD_POS.filter(function (p) { return g.rows[p]; }).sort(function (a, b) { return g.rows[b][2] - g.rows[a][2] || g.rows[b][0] - g.rows[a][0] || FLD_POS.indexOf(a) - FLD_POS.indexOf(b); });   // most innings first
        pos.forEach(function (p, i) { html += line(i ? "" : g.label, p, g.rows[p], g.lg && g.lg[p], ""); });
        if (pos.length > 1 && g.rows.TOT && g.rows.TOT.length) html += line("", "Total", g.rows.TOT, null, "fld-tot");
      });
      return html;
    }
    var perSeason = seasons.map(function (sn) {
      var rows = {}, tot = [];
      Object.keys(mine[sn]).forEach(function (p) {
        if (p === "TOT") { tot = mine[sn][p]; } else rows[p] = mine[sn][p];
      });
      rows.TOT = mine[sn].TOT || tot;
      return { label: "S" + sn, rows: rows, lg: lg[sn] };
    });
    var career = { label: "Career", rows: {}, lg: null };
    perSeason.forEach(function (g) {
      Object.keys(g.rows).forEach(function (p) { career.rows[p] = fldAdd(career.rows[p] || [], g.rows[p], 8); });
    });
    var thead = "<tr>" + head.map(function (h) { return "<th>" + h + "</th>"; }).join("") + "</tr>";
    function table(body) { return '<div class="stats-table-wrap xt-table xt-fld"><table class="stats-table xt-plain"><thead>' + thead + "</thead><tbody>" + body + "</tbody></table></div>"; }
    return (hasPost ? gtPills(gt, "data-pgt") : "") +
      '<div class="xt-sub">By season <span class="xt-hint">putouts and assists come from the Gameday animation\'s fielding chain; there are no errors</span></div>' +
      table(block(perSeason)) +
      '<div class="xt-sub">Career <span class="xt-hint">lg = league average at the position \u00B7 DH: games and innings only \u00B7 Total includes the DH games and innings</span></div>' +
      table(block([career]));
  }

  function renderPlayer() {
    renderPlayerBody();
    syncPlayerUrl();
  }

  function renderPlayerBody() {
    var d = pm.data;
    if (!d) return;
    var side = pm.side;
    var aw = awardsFor(d);
    // Batting / Pitching / Awards are the top-level tabs (only what this player has); Stats / Diffs sit under the first two.
    var sideTabs = ["bat", "pit"].filter(function (s) { return d[s].length; }).concat(pm.fld ? ["fld"] : []).concat(aw.any ? ["awd"] : []);
    var topTabs = sideTabs.length ? '<div class="view-tabs xt-ptop">' + sideTabs.map(function (s) {
      return '<button type="button" class="view-tab' + (side === s ? " active" : "") + '" data-pside="' + s + '">' +
        (s === "bat" ? "Batting" : s === "pit" ? "Pitching" : s === "fld" ? "Fielding" : "Awards") + "</button>";
    }).join("") + LINK_BTN + "</div>" : "";
    $("career-body").classList.toggle("aw-on", side === "awd");
    $("career-body").classList.toggle("fld-on", side === "fld");   // the Fielding tables are as tall as their rows: the body scrolls
    $("career-body").classList.remove("pm-stats");   // set again below, only for the Stats view
    if (side === "awd") { $("career-body").innerHTML = topTabs + awardsCase(aw); return; }
    if (side === "fld") { $("career-body").innerHTML = topTabs + fieldingCase(d); return; }
    var everything = d[side];
    // pitchers: All / Starts / Relief narrows every view (a start = the pitcher took the mound to begin the game, r.gs)
    var role = side === "pit" && (pm.role === "gs" || pm.role === "rp") ? pm.role : "all";
    var all = everything.filter(function (r) { return gtOk(pm.gt, r.po) && (role === "all" || (role === "gs") === !!r.gs); });
    var cols = side === "bat" ? PBAT : PPIT;
    var hasPost = d.bat.concat(d.pit).some(function (r) { return r.po; });

    var tabs = topTabs +
      '<div class="view-tabs xt-ptabs">' + [["stats", "Career"], ["season", "Season"], ["diffs", "Diffs"], ["gsc", "Game Scores"]].map(function (v) {
        return '<button type="button" class="view-tab' + (pm.view === v[0] ? " active" : "") + '" data-pview="' + v[0] + '">' + v[1] + "</button>";
      }).join("") + (sideTabs.length ? "" : LINK_BTN) + "</div>" + (hasPost ? gtPills(pm.gt, "data-pgt") : "") + (side === "pit" && everything.some(function (r) { return r.gs; }) && everything.some(function (r) { return !r.gs; })
        ? '<div class="stats-subtabs">' + [["all", "All outings"], ["gs", "Starts"], ["rp", "Relief"]].map(function (x) {
          return '<button type="button" class="stats-subtab' + (role === x[0] ? " active" : "") + '" data-prole="' + x[0] + '">' + x[1] + "</button>";
        }).join("") + "</div>" : "");

    if (all.length && pm.view === "diffs") { renderDiffs(d, tabs, all); return; }
    if (all.length && pm.view === "gsc") { renderGsc(tabs, all); return; }
    if (all.length && pm.view === "season") { renderSeason(tabs, all); return; }

    if (!all.length) {
      $("career-body").innerHTML = tabs + '<div class="stats-empty">No ' + (side === "bat" ? "batting" : "pitching") + " games.</div>";
      return;
    }

    // by-season table (click a season to filter the log; click it again to clear)
    var seasons = {};
    all.forEach(function (r) { (seasons[r.s] = seasons[r.s] || []).push(r); });
    var snums = Object.keys(seasons).map(Number).sort(function (a, b) { return a - b; });
    var seasonCols = side === "bat"
      ? cols.concat([["avg", "AVG", 3], ["obp", "OBP", 3], ["slg", "SLG", 3], ["ops", "OPS", 3], ["dpa", "DPA", 1], ["wpa", "WPA", 1]].concat(swingCols("bat")))
      : [["gs", "GS"], ["w", "W"], ["l", "L"], ["sv", "SV"], ["hd", "HD"]].concat(cols).concat([["era", "ER6", 2], ["whip", "WHIP", 2], ["dpa", "DBF", 1], ["wpa", "WPA", 1]]).concat(swingCols("pit"));
    var allSeasonCols = [["s", "Season"], ["team", "Team"], ["g", "G"]].concat(seasonCols);
    var srows = snums.map(function (sn) {
      var rows = seasons[sn], line = lineFrom(rows, side);
      var teams = [];
      rows.forEach(function (r) { if (teams.indexOf(r.t) === -1) teams.push(r.t); });
      line.s = sn;
      line.team = teams.join("/");
      return line;
    });
    srows = sortRows(srows, pm.sortSeason);
    var body = srows.map(function (line) {
      return '<tr class="xt-click' + (String(line.s) === pm.season ? " xt-on" : "") + '" data-pseason="' + line.s + '">' +
        allSeasonCols.map(function (c) {
          return "<td>" + (c[0] === "s" ? "S" + line.s : c[0] === "team" ? esc(line.team) : cell(line[c[0]], c[2], c[0])) + "</td>";
        }).join("") + "</tr>";
    }).join("");
    var career = lineFrom(all, side);
    var foot = '<tr><td>' + (pm.gt === "post" ? "Postseason" : pm.gt === "reg" ? "Regular season" : "Career") + '</td><td></td><td>' + career.g + "</td>" +
      seasonCols.map(function (c) { return "<td>" + cell(career[c[0]], c[2], c[0]) + "</td>"; }).join("") + "</tr>";
    var seasonTable = '<div class="stats-table-wrap xt-table xt-season"><table class="stats-table xt-plain"><thead><tr>' +
      sortHead("data-psk", allSeasonCols, pm.sortSeason) + "</tr></thead><tbody>" + body + "</tbody><tfoot>" + foot + "</tfoot></table></div>";

    // game log
    var shown = all.filter(function (r) { return pm.season === "all" || String(r.s) === pm.season; });
    // GSc and WPA sit right after Opp, then the decision (pitchers), the counting stats, DPA and the swing columns.
    var gcols = [["sn", "Sn"], ["awr", "Awards"], ["o", "Opp"], ["gsc", "GSc", side === "bat" ? 1 : null], ["wpa", "WPA", 1]]
      .concat(side === "pit" ? [["dec", "Dec"]] : []).concat(cols).concat([["dpa", side === "pit" ? "DBF" : "DPA", 1]]).concat(swingCols(side));
    var grows = shown.map(function (r) {
      var rr = withGaps(Object.assign({}, r, { sn: r.s * 100 + r.n, dpa: r.dn ? (r.ds || 0) / r.dn : null,
        awr: (r.aw === "player" ? 40 : r.aw ? 30 : 0) + (r.ga === "potg" ? 2 : r.ga ? 1 : 0) }));
      if (side === "pit") rr.ipv = r.outs || 0;
      return rr;
    });
    var sortKey = pm.sortLog.key === "ip" ? "ipv" : pm.sortLog.key;
    grows.sort(function (a, b) { return b.sn - a.sn; });   // ties (and games with no recorded date) fall back to newest first
    grows = sortRows(grows, { key: sortKey, dir: pm.sortLog.dir });
    var ghead = sortHead("data-plk", gcols, pm.sortLog);
    var gbody = grows.map(function (r) {
      var rr = side === "pit" ? Object.assign({}, r, { ip: fmtIP(r.outs || 0) }) : r;
      return '<tr class="xt-click' + (r.gs ? " xt-gs" : "") + '" data-pgame="' + esc(r.g) + '" data-s="' + r.s + '" data-n="' + r.n + '" title="Open this game' + (r.gs ? " (started)" : "") + '">' +
        gcols.map(function (c) {
          var k = c[0];
          if (k === "sn") return "<td>S" + r.s + " \u00B7 " + r.n + (r.po ? " (PS)" : "") + "</td>";
          if (k === "awr") return "<td>" + B.awardBadges(r.aw, r.ga) + "</td>";
          if (k === "o") return "<td>" + (r.hm ? "vs " : "@ ") + esc(r.o) + "</td>";
          if (k === "dec") return "<td>" + esc(r.dec || "") + "</td>";
          var v = rr[k];
          return "<td>" + cell(v == null ? (NULLABLE[k] ? null : 0) : v, c[2], k) + "</td>";
        }).join("") + "</tr>";
    }).join("");
    var tl = lineFrom(shown, side);
    var gfoot = "<tr>" + gcols.map(function (c) {
      var k = c[0];
      if (k === "sn") return "<td>Total</td>";
      if (k === "o") return "<td>" + shown.length + " G</td>";
      if (k === "awr" || k === "dec" || k === "gsc") return "<td></td>";
      return "<td>" + cell(tl[k] == null ? (NULLABLE[k] ? null : 0) : tl[k], c[2], k) + "</td>";
    }).join("") + "</tr>";

    $("career-body").classList.add("pm-stats");
    $("career-body").innerHTML = tabs +
      '<div class="xt-sub">By season <span class="xt-hint">click a season to filter the game log, click it again to clear</span></div>' + seasonTable +
      '<div class="xt-sub">Game log' + (pm.season === "all" ? "" : " \u00B7 S" + esc(pm.season)) + '<span class="xt-hint">click a game to open it' + (side === "pit" ? " &middot; a bar on the left marks a start" : "") + '</span></div>' +
      '<div class="stats-table-wrap xt-table xt-scroll"><table class="stats-table xt-plain"><thead><tr>' + ghead +
      "</tr></thead><tbody>" + gbody + "</tbody><tfoot>" + gfoot + "</tfoot></table></div>";
    capGameLog();
  }

  // The Game log shows 10 rows (the header and the Total row come on top) and scrolls past that; with fewer games the
  // table is just as tall as its rows, so its bottom border sits right under them.
  var GAME_LOG_ROWS = 10;
  function capGameLog() {
    var wrap = $("career-body").querySelector(".xt-scroll");
    if (!wrap) return;
    wrap.style.maxHeight = "";
    var rows = wrap.querySelectorAll("tbody tr");
    if (rows.length <= GAME_LOG_ROWS) return;
    var h = 0, i;
    for (i = 0; i < GAME_LOG_ROWS; i++) h += rows[i].offsetHeight;
    var head = wrap.querySelector("thead"), foot = wrap.querySelector("tfoot");
    h += (head ? head.offsetHeight : 0) + (foot ? foot.offsetHeight : 0) + 2;   // + the wrapper's own border
    wrap.style.maxHeight = h + "px";
  }

  // ── Stats tab: team / game / league lines, and every player-session line All-Time ──────────────
  // The Stats tab's own Player table covers one session or a whole season (app.js). Over every season
  // it uses stats_sessions.json (below), and the Team / Game / League granularities are drawn from the
  // records data here: one row per team-session, per game (both teams together) or per league-session.

  var rec = { data: null, games: null, tab: "team", side: "bat", gt: "all", season: "all", session: null, team: "", allTime: false, rookies: false, leagueBy: "session",
    sort: { key: "ops", dir: "desc" }, sorts: {}, shown: 100, el: null, token: 0 };
  // Team, Game and League all open on OPS (batting, best first) or ER6 (pitching, lowest first); a sort the user
  // picks is remembered for that granularity and side.
  function defaultRecSort(side) { return side === "bat" ? { key: "ops", dir: "desc" } : { key: "era", dir: "asc" }; }
  var REC_PAGE = 100;

  var REC_BAT = [["g", "G"], ["pa", "PA"], ["ab", "AB"], ["r", "R"], ["h", "H"], ["2b", "2B"], ["3b", "3B"], ["hr", "HR"], ["rbi", "RBI"],
    ["bb", "BB"], ["k", "K"], ["sb", "SB"], ["cs", "CS"], ["gidp", "GIDP"], ["lob", "LOB"], ["avg", "AVG", 3], ["obp", "OBP", 3], ["slg", "SLG", 3],
    ["ops", "OPS", 3], ["dpa", "DPA", 1], ["wpa", "WPA", 1]].concat(swingCols("bat"));
  var REC_PIT = [["g", "G"], ["ip", "IP"], ["h", "H"], ["er", "ER"], ["bb", "BB"], ["k", "K"], ["hr", "HR"], ["dp", "DP"], ["lob", "LOB"],
    ["era", "ER6", 2], ["whip", "WHIP", 2], ["dpa", "DBF", 1], ["wpa", "WPA", 1]].concat(swingCols("pit"));

  function teamName(season, abbr) {
    if (rec.allTime && at.fr && at.fr[abbr]) return at.fr[abbr].name;      // All-Time shows a team as it is called today
    var s = (rec.data.seasons || []).filter(function (x) { return x.season === season; })[0];
    return (s && s.teams[abbr]) || abbr;
  }

  // bat / pit are the stat lines to add: the whole team's, or just its rookies' when the Rookies filter is on.
  // c = the games / W-L counts to add; bat / pit = the stat lines to add. With Rookies on, c is only the games
  // a rookie played in (this team's own rookies for a team row, either team's for a league row) and the lines are
  // just the rookies'.
  function sumInto(e, c, bat, pit) {
    e.g += c.g; e.rs += c.rs || 0; e.ra += c.ra || 0; e.w += c.w; e.l += c.l;
    Object.keys(bat).forEach(function (k) { e.bat[k] = (e.bat[k] || 0) + bat[k]; });
    Object.keys(pit).forEach(function (k) { e.pit[k] = (e.pit[k] || 0) + pit[k]; });
  }
  function recLines(x) {
    return rec.rookies ? { bat: x.rb || {}, pit: x.rp || {} } : { bat: x.bat, pit: x.pit };
  }
  function recCounts(t, league) {
    if (!rec.rookies) return t;
    return t[(league ? "x" : "o") + (rec.side === "bat" ? "b" : "p")] || null;
  }

  // All-Time League and Team: one row per session (default) or per season, with every filter applied either way.
  // Per season on Team is one row per team per season, e.g. to compare every team's rookies in a season.
  function byYear() { return (rec.tab === "league" || rec.tab === "team") && rec.allTime && rec.leagueBy === "season"; }

  function recSeasonOk(s) {
    if (rec.allTime && rec.sRange && (s < rec.sRange[0] || s > rec.sRange[1])) return false;      // All-Time Seasons slider
    return rec.season === "all" || String(s) === String(rec.season);
  }
  function recSessionOk(n) { return rec.session == null || n === rec.session; }
  // Team filter: a plain abbreviation inside one season, a franchise (current abbreviation) All-Time.
  function recTeamOk(abbr) { return !rec.team || (rec.allTime ? franchiseAbbr(abbr) === rec.team : abbr === rec.team); }

  /* Team / league rows from records.json's team-sessions. A game appears once
     under each team, so a league row's game count is half the sum. */
  function teamRows() {
    var d = rec.data, league = rec.tab === "league";
    var groups = {}, order = [];
    d.teams.forEach(function (t) {
      if (!gtOk(rec.gt, t.po) || !recSeasonOk(t.s) || !recSessionOk(t.n)) return;
      if (!league && !recTeamOk(t.t)) return;
      var ln = recLines(t), cnt = recCounts(t, league);
      if (!cnt) return;                                     // Rookies on and none played in this team's games
      var key = (league ? "L" : t.t) + "|" + t.s + "|" + (byYear() ? 0 : t.n);
      var e = groups[key];
      if (!e) { e = groups[key] = { s: t.s, n: t.n, abbr: t.t, g: 0, w: 0, l: 0, rs: 0, ra: 0, bat: {}, pit: {} }; order.push(e); }
      sumInto(e, cnt, ln.bat, ln.pit);
    });
    return order.map(function (e) {
      var out = { s: e.s, n: e.n, g: league ? e.g / 2 : e.g, w: e.w, l: e.l, rs: e.rs, ra: e.ra };
      // Rookies on: RS / RA are the rookies' own output - runs they scored, earned runs their pitchers allowed.
      if (rec.rookies) { out.rs = e.bat.r || 0; out.ra = e.pit.er || 0; }
      out.name = league ? "League" : teamName(e.s, e.abbr);
      out.team = league ? "League" : e.abbr;
      var src = rec.side === "bat" ? e.bat : e.pit;
      Object.keys(src).forEach(function (k) { if (k !== "w" && k !== "l") out[k] = src[k]; });
      if (rec.side === "pit") { out.sv = e.pit.sv; out.hd = e.pit.hd; }
      return out;
    });
  }

  /* Game rows from records_games.json: both teams' stats in a game added together. */
  function gameRows() {
    var out = [];
    rec.games.forEach(function (g) {
      if (!gtOk(rec.gt, g.po) || !recSeasonOk(g.s) || !recSessionOk(g.n)) return;
      if (rec.team && !recTeamOk(g.a) && !recTeamOk(g.h)) return;
      var ln = recLines(g);
      var src = rec.side === "bat" ? ln.bat : ln.pit;
      if (rec.rookies && !Object.keys(src).length) return;
      var e = { s: g.s, n: g.n, gc: g.g, g: 1, name: g.a + " " + g.as + " @ " + g.h + " " + g.hs, team: g.a + "/" + g.h };
      Object.keys(src).forEach(function (k) { e[k] = src[k]; });
      out.push(e);
    });
    return out;
  }

  function recColumns() {
    var game = rec.tab === "game", league = rec.tab === "league";
    // The league is the whole entity, so it gets no name column at all.
    var who = league ? [] : [["name", game ? "Game" : "Team"]];
    if (rec.season === "all" || byYear()) who.push(["s", "Season"]);
    if (!byYear()) who.push(["n", "SN"]);
    var stats = rec.side === "bat" ? REC_BAT.slice() : REC_PIT.slice();
    var extra = [];
    if (rec.tab === "team") extra = [["w", "W"], ["l", "L"]].concat(rec.side === "bat" ? [["rs", "RS"]] : [["ra", "RA"]]);
    if (league) extra = [rec.side === "bat" ? ["rs", "RS"] : ["ra", "RA"]];
    if (game) stats = stats.filter(function (c) { return c[0] !== "g" && c[0] !== "wpa"; });
    else stats = [stats[0]].concat(extra, stats.slice(1));
    return who.concat(stats);
  }

  function recRows() {
    var rows = rec.tab === "game" ? gameRows() : teamRows();
    rows.forEach(function (r) { rec.side === "bat" ? withBatRates(r) : withPitRates(r); });
    return rows;
  }

  function renderRecTable() {
    var box = rec.el;
    if (!box) return;
    var cols = recColumns();
    if (!cols.some(function (c) { return c[0] === rec.sort.key; })) rec.sort = defaultRecSort(rec.side);
    var rows = recRows();
    var skey = rec.sort.key === "ip" ? "outs" : rec.sort.key;
    rows = sortRows(rows, { key: skey, dir: rec.sort.dir });
    var shown = rows.slice(0, rec.shown);
    var head = '<th class="stats-rk">RK</th>' + sortHead("data-rsk", cols, rec.sort);
    var ranks = [], prev;
    rows.forEach(function (r, i) {
      var v = skey === "name" ? String(r.name || "") : r[skey];
      if (i === 0 || v !== prev) { ranks.push(String(i + 1)); prev = v; } else ranks.push("");
    });
    var body = shown.map(function (r, ri) {
      var nav = ' class="xt-click" data-rseason="' + r.s + '"' + (byYear() ? "" : ' data-rsession="' + r.n + '"') + (r.gc ? ' data-rgame="' + esc(r.gc) + '"' : "");
      return "<tr" + nav + '><td class="stats-rk">' + ranks[ri] + "</td>" + cols.map(function (c) {
        var k = c[0];
        if (k === "name") return '<td class="stats-col-name">' + esc(r.name) + "</td>";
        if (k === "s") return "<td>S" + r.s + "</td>";
        if (k === "n") return "<td>" + r.n + "</td>";
        var v = r[k];
        if (k === "ip") return "<td>" + fmtIP(r.outs || 0) + "</td>";
        if (v == null) return "<td>" + (c[2] != null ? "-" : "0") + "</td>";
        return "<td>" + (k === "wpa" && v > 0 ? "+" : "") + cell(v, c[2], k) + "</td>";
      }).join("") + "</tr>";
    }).join("");
    var more = rows.length > shown.length
      ? '<div class="xt-bar"><button type="button" class="chip" id="rec-more">Show ' + Math.min(REC_PAGE, rows.length - shown.length) + " more (" +
        shown.length + " of " + rows.length.toLocaleString() + ")</button></div>" : "";
    var drawn = rows.length;
    var by = (rec.tab === "league" || rec.tab === "team") && rec.allTime
      ? '<div class="xt-bar rec-by">' + chip("Per session", 'data-rby="session"', rec.leagueBy !== "season") + chip("Per season", 'data-rby="season"', rec.leagueBy === "season") + "</div>" : "";
    box.innerHTML = by + (rows.length
      ? '<div class="stats-table-wrap stats-agg xt-table"><table class="stats-table xt-plain"><thead><tr>' + head +
        "</tr></thead><tbody>" + body + "</tbody></table></div>" + more
      : '<div class="stats-empty">No ' + (rec.tab === "game" ? "games" : rec.tab === "league" ? "league lines" : "team lines") + " match.</div>");
    // the name column (Team / Game) sticks just right of RK on a phone; RK's width is its offset
    var rk = box.querySelector("th.stats-rk");
    if (rk) document.documentElement.style.setProperty("--stats-rk-w", rk.getBoundingClientRect().width + "px");
  }

  /* Called by the Stats tab for the Team / Game / League granularities. ctx: {gran, side, allTime, season,
     session, gt, team}. Fetches the records data on first use, then draws the table into el. */
  function renderGran(el, ctx) {
    var sig = rec.tab + rec.side + rec.gt + rec.season + rec.session + rec.team + rec.allTime + rec.rookies + rec.sRange + rec.leagueBy;
    rec.tab = ctx.gran; rec.rookies = !!ctx.rookies; rec.sRange = ctx.allTime && ctx.seasons ? ctx.seasons : null; rec.side = ctx.side;
    rec.sort = rec.sorts[rec.tab + rec.side] || defaultRecSort(rec.side); rec.gt = ctx.gt || "all"; rec.allTime = !!ctx.allTime;
    rec.season = ctx.allTime ? "all" : String(ctx.season); rec.session = ctx.allTime ? null : ctx.session;
    rec.team = ctx.team || "";
    if (sig !== rec.tab + rec.side + rec.gt + rec.season + rec.session + rec.team + rec.allTime + rec.rookies + rec.sRange + rec.leagueBy) rec.shown = REC_PAGE;
    rec.el = el;
    var needGames = rec.tab === "game";
    if (!rec.data || (needGames && !rec.games) || (rec.allTime && !at.fr)) {
      var tok = ++rec.token;
      var jobs = [rec.data ? 0 : getJ("data/records.json").then(function (d) { rec.data = d; })];
      if (needGames && !rec.games) jobs.push(getJ("data/records_games.json").then(function (d) { rec.games = d.games; }));
      if (rec.allTime) jobs.push(loadNames());
      Promise.all(jobs).then(function () { if (tok === rec.token && document.body.contains(el)) renderRecTable(); })
        .catch(function () { el.innerHTML = '<div class="stats-empty">Could not load these stats.</div>'; });
      return;
    }
    renderRecTable();
  }

  function wireRecords() {
    var el = $("stats-view");
    el.addEventListener("click", function (e) {
      if (!rec.el || !rec.el.contains(e.target)) return;
      var t = e.target.closest("[data-rsk]");
      if (t) {
        rec.sort = nextSort(rec.sort, t.getAttribute("data-rsk"));
        rec.sorts[rec.tab + rec.side] = rec.sort;
        rec.shown = REC_PAGE; renderRecTable(); return;
      }
      if (e.target.closest("#rec-more")) { rec.shown += REC_PAGE; renderRecTable(); return; }
      t = e.target.closest("[data-rby]");
      if (t) {
        rec.leagueBy = t.getAttribute("data-rby");
        // per season, newest first; per session, back to the usual best-first sort
        rec.sort = rec.leagueBy === "season" ? { key: "s", dir: "desc" } : defaultRecSort(rec.side);
        rec.sorts[rec.tab + rec.side] = rec.sort;
        rec.shown = REC_PAGE; renderRecTable(); return;
      }
      t = e.target.closest("tr[data-rseason]");
      if (t) {
        var s = Number(t.getAttribute("data-rseason")), n = t.hasAttribute("data-rsession") ? Number(t.getAttribute("data-rsession")) : null, g = t.getAttribute("data-rgame");
        if (g) B.goTo(s, n, { gameCode: g });
        else B.goTo(s, n, { view: "stats" });
      }
    });
  }

  // ── every session line, as the Stats tab shows it (the All-Time Player view) ──
  var sa = null, saLoading = null;

  function loadStatsAllTime() {
    if (sa) return Promise.resolve(sa);
    if (!saLoading) {
      saLoading = Promise.all([getJ("data/career/stats_sessions.json"), loadNames()]).then(function (res) {
        var d = res[0];
        var build = function (list, keys) {
          return list.map(function (r) {
            var o = { player_id: r[0], name: d.n[r[0]], season: r[1], session: r[2], po: r[3], team: r[4] };
            for (var i = 0; i < keys.length; i++) if (r[5 + i] != null) o[keys[i]] = r[5 + i];
            o.award = r[5 + keys.length];
            o.game_award = r[6 + keys.length];
            if (r[7 + keys.length]) o.rookie = 1;
            return o;
          });
        };
        sa = { bat: build(d.bat, d.keys.bat), pit: build(d.pit, d.keys.pit) };
        return sa;
      }).catch(function (e) { saLoading = null; throw e; });
    }
    return saLoading;
  }

  function statsAllTime(isBatting, gt) {
    if (!sa) return null;
    var list = isBatting ? sa.bat : sa.pit;
    return gt === "all" ? list : list.filter(function (r) { return gtOk(gt, r.po); });
  }

  function franchiseAbbr(abbr) { return at.fr && at.fr[abbr] ? at.fr[abbr].abbr : abbr; }
  function franchiseList() { return (at.franchises || []).map(function (f) { return { abbr: f.abbr, name: f.name }; }); }

  // ── All-Time (Plays tab, "All-Time" in the season/session dropdown) ──────────────
  // The same filters as the normal feed, but over every play of every season. The
  // panel fetches nothing until Apply; a play index per season (data/search/sNN.json)
  // is then scanned in the browser and the matches listed in a compact sortable table.

  var RESULT_GROUPS = [
    ["g:hit", "All hits", ["1B", "1BWH", "1BWH2", "2B", "2BWH", "3B", "B1B", "B1BWH", "HR", "IF1B"]],
    ["g:hr", "Home runs", ["HR"]],
    ["g:k", "Strikeouts", ["K", "AutoK", "KCS"]],
    ["g:bb", "Walks", ["BB", "IBB", "AutoBB"]],
    ["g:dp", "Double plays", ["DP", "DP21", "DP31", "DPH1", "DPRun", "LODP"]],
    ["g:sb", "Stolen bases", ["SB", "SB2", "SB3", "SB4", "SB32", "SB42", "SB43", "SB432"]],
    ["g:cs", "Caught stealing", ["CS", "CS2", "CS3", "CS4"]],
  ];
  // Same 0-7 order as the Plays tab's on-base chips (app.js OBC_ORDER).
  var OBC_ORDER = ["000", "001", "010", "100", "011", "101", "110", "111"];
  var OBC_LABELS = {
    "000": "Bases empty", "001": "Runner on 1st", "010": "Runner on 2nd", "100": "Runner on 3rd",
    "011": "1st & 2nd", "101": "1st & 3rd", "110": "2nd & 3rd", "111": "Bases loaded",
  };

  var SEARCH_PAGE = 100;
  var SEARCH_CAP = 30000;     // matches above this ask the user to narrow first
  var SLIDESHOW_MAX = 30;     // plays in the slideshow, taken from the top of the sorted results

  // The range sliders: [min, max, step, whether the top end means "and up"].
  var SLIDERS = {
    seasons: { label: "Seasons", step: 1 },
    inning: { label: "Inning", min: 1, max: 9, step: 1, plus: true },
    diff: { label: "Diff", min: 0, max: 500, step: 5 },
    lev: { label: "Leverage", min: 0, max: 6, step: 0.1, plus: true },
    wpa: { label: "WPA", min: 0, max: 100, step: 1, unit: "%" },
  };

  var at = { names: null, form: null, results: null, shown: 0, sortKey: "season", sortDir: "desc", loading: false, note: "", total: 0, capped: false, el: null };

  function allSeasons() { return B.seasonList(); }

  function sliderBounds(k) {
    if (k === "seasons") { var s = allSeasons(); return [s[s.length - 1], s[0]]; }
    return [SLIDERS[k].min, SLIDERS[k].max];
  }

  function defaultForm() {
    var f = {
      side: "all", type: "", km: true, rookies: false, favs: false, team: "", batter: "", pitcher: "", result: "",
      outs: null, obc: null, tags: [], gt: "all",
    };
    Object.keys(SLIDERS).forEach(function (k) { f[k] = sliderBounds(k).slice(); });
    return f;
  }

  // ── shareable links: ?search=<filters> (All-Time) and ?player=<id>[&side=pit][&pview=diffs] ──
  function b64enc(o) {
    return btoa(unescape(encodeURIComponent(JSON.stringify(o)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function b64dec(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return JSON.parse(decodeURIComponent(escape(atob(s))));
  }
  function baseUrl() { var u = new URL(location.href); u.search = ""; u.hash = ""; return u; }

  // Only the filters that differ from a fresh form go in the link, so a default search is a short link and a new
  // season later doesn't pin the Seasons slider.
  function searchLinkUrl() {
    var def = defaultForm(), diff = {};
    Object.keys(at.form).forEach(function (k) {
      if (JSON.stringify(at.form[k]) !== JSON.stringify(def[k])) diff[k] = at.form[k];
    });
    var u = baseUrl();
    u.searchParams.set("search", b64enc(diff));
    return u.toString();
  }

  // Called by the app when it opens with ?search=...: load those filters, and run the search once the form is drawn.
  function setSearchFromLink(code) {
    var parsed;
    try { parsed = b64dec(code); } catch (e) { return false; }
    if (!parsed || typeof parsed !== "object") return false;
    var f = defaultForm();
    Object.keys(f).forEach(function (k) { if (parsed[k] !== undefined && (f[k] === null || typeof parsed[k] === typeof f[k])) f[k] = parsed[k]; });
    if (!Array.isArray(f.tags)) f.tags = [];
    at.form = f;
    at.autoRun = true;
    return true;
  }

  function playerLinkUrl() {
    var u = baseUrl();
    u.searchParams.set("player", String(pm.id));
    if (pm.side === "pit" || pm.side === "awd" || pm.side === "fld") u.searchParams.set("side", pm.side);
    if (pm.view !== "stats") u.searchParams.set("pview", pm.view);
    if (pm.season !== "all") u.searchParams.set("season", pm.season);
    if (pm.gt !== "all") u.searchParams.set("gt", pm.gt);
    return u.toString();
  }

  function loadNames() {
    if (at.names) return Promise.resolve(at.names);
    return getJ("data/search/names.json").then(function (n) {
      // A copy cached from before the franchise list existed: fetch it fresh once.
      if (n.franchises && n.c) return n;
      return fetch("data/search/names.json?v=" + Date.now(), { cache: "no-store" }).then(function (r) { return r.json(); });
    }).then(function (n) {
      at.names = n.n; at.cx = n.c || null; at.teams = n.teams; at.franchises = n.franchises || [];
      // abbreviation -> its franchise (the team it is today), for the filter and the results table
      at.fr = {};
      at.franchises.forEach(function (fr) { fr.abbrs.forEach(function (a) { at.fr[a] = fr; }); });
      return n;
    });
  }

  function chip(label, attrs, on, extra) {
    return '<button type="button" class="chip' + (extra ? " " + extra : "") + (on ? " active" : "") + '" ' + attrs + ">" + label + "</button>";
  }

  function sliderLabel(k, lo, hi) {
    var d = SLIDERS[k], b = sliderBounds(k);
    if (k === "seasons") return "S" + lo + " - S" + hi;
    var top = d.plus && hi >= b[1] ? hi + "+" : hi + (d.unit || "");
    return lo + (d.unit || "") + " - " + top;
  }

  function sliderHtml(k, f) {
    var d = SLIDERS[k], b = sliderBounds(k), v = f[k];
    var step = d.step;
    return '<div class="filter-group dr-group"><label class="group-label">' + d.label +
      ' <span class="dr-val" id="dr-val-' + k + '">' + sliderLabel(k, v[0], v[1]) + "</span></label>" +
      '<div class="dr" data-dr="' + k + '"><div class="dr-track"><div class="dr-fill"></div></div>' +
      '<input type="range" class="dr-a" min="' + b[0] + '" max="' + b[1] + '" step="' + step + '" value="' + v[0] + '" aria-label="' + d.label + ' from">' +
      '<input type="range" class="dr-b" min="' + b[0] + '" max="' + b[1] + '" step="' + step + '" value="' + v[1] + '" aria-label="' + d.label + ' to"></div></div>';
  }

  function allTimeHtml() {
    var f = at.form;
    var labels = B.resultLabels();
    var groupOpts = RESULT_GROUPS.map(function (g) {
      return '<option value="' + g[0] + '"' + (f.result === g[0] ? " selected" : "") + ">" + g[1] + "</option>";
    }).join("");
    var codeOpts = Object.keys(labels).sort().map(function (c) {
      return '<option value="c:' + esc(c) + '"' + (f.result === "c:" + c ? " selected" : "") + ">" + esc(c) + " - " + esc(labels[c]) + "</option>";
    }).join("");
    var teamOpts = '<option value="">All teams</option>' + at.franchises.map(function (fr) {
      return '<option value="' + esc(fr.abbr) + '"' + (f.team === fr.abbr ? " selected" : "") + ">" + esc(fr.name) + "</option>";
    }).join("");
    var svgs = B.basesSvg();
    var obc = OBC_ORDER.map(function (o) {
      return '<button type="button" class="chip obc-chip' + (f.obc === o ? " active" : "") + '" data-obc="' + o + '" title="' + esc(OBC_LABELS[o]) + '">' + (svgs[o] || o) + "</button>";
    }).join("");
    var tagLabels = B.tagLabels();
    var tags = Object.keys(tagLabels).map(function (slug) {
      return chip(esc(tagLabels[slug]), 'data-tag="' + esc(slug) + '"', f.tags.indexOf(slug) !== -1, "multi");
    }).join("");
    var textf = function (id, ph, val) {
      return '<div class="search-input-wrap"><input type="text" id="' + id + '" placeholder="' + ph + '" autocomplete="off" value="' + esc(val || "") + '"></div>';
    };
    return '<div class="filters-card alltime-card" id="at-card"><div class="filters-body">' +
      // side / type / show
      '<div class="filter-row">' +
        '<div class="filter-group"><label class="group-label">Side</label><div class="chip-row" id="at-side">' +
          [["all", "All"], ["for", "For"], ["against", "Against"]].map(function (s) {
            return chip(s[1], 'data-side="' + s[0] + '"', f.side === s[0]);
          }).join("") + "</div></div>" +
        '<div class="filter-group"><label class="group-label">Type</label><div class="chip-row" id="at-type">' +
          chip("Hitting", 'data-type="hitting"', f.type === "hitting") + chip("Pitching", 'data-type="pitching"', f.type === "pitching") + "</div></div>" +
        '<div class="filter-group"><label class="group-label">Show</label><div class="chip-row" id="at-show">' +
          chip("Key Moments", 'data-show="km"', f.km, "toggle") + chip("Rookies", 'data-show="rookies"', f.rookies, "toggle") +
          chip("Favorites", 'data-show="favs"', f.favs, "toggle") + "</div></div>" +
        '<div class="filter-group"><label class="group-label">Game type</label><div class="chip-row" id="at-gt">' +
        [["all", "All"], ["reg", "Regular"], ["post", "Postseason"]].map(function (g) { return chip(g[1], 'data-gt="' + g[0] + '"', f.gt === g[0]); }).join("") + "</div></div>" +
      "</div>" +
      // team / players
      '<div class="filter-row fields-row">' +
        '<div class="filter-group"><label class="group-label">Team</label><select id="at-team">' + teamOpts + "</select></div>" +
        '<div class="filter-group player-search-group"><label class="group-label">Batter</label>' + textf("at-batter", "Player name", f.batter) + "</div>" +
        '<div class="filter-group player-search-group"><label class="group-label">Pitcher</label>' + textf("at-pitcher", "Player name", f.pitcher) + "</div>" +
      "</div>" +
      // result / outs / bases
      '<div class="filter-row fields-row">' +
        '<div class="filter-group"><label class="group-label">Result</label><select id="at-result"><option value="">Any result</option>' +
          '<optgroup label="Groups">' + groupOpts + '</optgroup><optgroup label="Exact result">' + codeOpts + "</optgroup></select></div>" +
        '<div class="filter-group compact"><label class="group-label">Outs (before)</label><div class="chip-row" id="at-outs">' +
          [0, 1, 2].map(function (o) { return chip(o, 'data-outs="' + o + '"', f.outs === o); }).join("") + "</div></div>" +
        '<div class="filter-group compact"><label class="group-label">On base (before)</label><div class="chip-row obc-chip-row" id="at-obc">' + obc + "</div></div>" +
      "</div>" +
      '<div class="filter-row"><div class="filter-group wide"><label class="group-label">Tags <span class="group-hint">any selected tag matches</span></label>' +
        '<div class="chip-row wrap" id="at-tags">' + tags + "</div></div></div>" +
      // game type + sliders
      '<div class="filter-row dr-row">' + ["seasons", "inning", "diff", "lev", "wpa"].map(function (k) { return sliderHtml(k, f); }).join("") + "</div>" +
      '<div class="filters-footer"><div class="count-text" id="at-count">Set your filters, then press Apply.</div>' +
        '<div class="footer-actions"><button type="button" class="chip active" id="at-apply">Apply</button>' +
        '<button type="button" class="link-btn" id="at-copy" title="Copy a link that applies these filters">Copy link</button>' +
        '<button type="button" class="link-btn" id="at-reset">&#8635; Reset filters</button></div></div>' +
      "</div></div>" +
      '<div id="at-out"></div>';
  }

  function renderAllTime(el) {
    at.el = el;
    if (!at.form) at.form = defaultForm();
    loadNames().then(function () {
      if (!$("at-card")) {
        el.innerHTML = allTimeHtml();
        wireAllTime();
        renderAllTimeOut();
        if (at.autoRun) { at.autoRun = false; applyAllTime(); }
      }
    }).catch(function () { el.innerHTML = '<div class="stats-empty">Could not load the play index.</div>'; });
  }

  function drPaint(dr) {
    var a = dr.querySelector(".dr-a"), b = dr.querySelector(".dr-b");
    var min = Number(a.min), max = Number(a.max);
    var fill = dr.querySelector(".dr-fill");
    fill.style.left = ((Number(a.value) - min) / (max - min) * 100) + "%";
    fill.style.right = (100 - (Number(b.value) - min) / (max - min) * 100) + "%";
  }

  function wireAllTime() {
    var f = at.form;
    var group = function (id, attr, set) {
      $(id).addEventListener("click", function (e) {
        var c = e.target.closest("[" + attr + "]");
        if (!c) return;
        set(c.getAttribute(attr), c);
        Array.prototype.forEach.call($(id).querySelectorAll("[" + attr + "]"), function (x) {
          x.classList.toggle("active", isOn(x));
        });
      });
    };
    var isOn = function (x) {
      if (x.hasAttribute("data-side")) return f.side === x.getAttribute("data-side");
      if (x.hasAttribute("data-type")) return f.type === x.getAttribute("data-type");
      if (x.hasAttribute("data-show")) return !!f[x.getAttribute("data-show")];
      if (x.hasAttribute("data-outs")) return f.outs === Number(x.getAttribute("data-outs"));
      if (x.hasAttribute("data-obc")) return f.obc === x.getAttribute("data-obc");
      if (x.hasAttribute("data-tag")) return f.tags.indexOf(x.getAttribute("data-tag")) !== -1;
      if (x.hasAttribute("data-gt")) return f.gt === x.getAttribute("data-gt");
      return false;
    };
    group("at-side", "data-side", function (v) { if (!$("at-side").classList.contains("off")) f.side = v; });
    group("at-type", "data-type", function (v) { f.type = f.type === v ? "" : v; });
    group("at-show", "data-show", function (v) { f[v] = !f[v]; syncSide(); });
    group("at-outs", "data-outs", function (v) { v = Number(v); f.outs = f.outs === v ? null : v; });
    group("at-obc", "data-obc", function (v) { f.obc = f.obc === v ? null : v; });
    group("at-tags", "data-tag", function (v) {
      var i = f.tags.indexOf(v);
      if (i === -1) f.tags.push(v); else f.tags.splice(i, 1);
    });
    group("at-gt", "data-gt", function (v) { f.gt = v; });
    $("at-team").addEventListener("change", function () { f.team = this.value; syncSide(); });
    $("at-result").addEventListener("change", function () { f.result = this.value; });
    // For / Against only means something once a side-sensitive filter (team, rookies, favorites) is on,
    // exactly like the Plays tab - otherwise it is disabled and reads as All.
    function sideActive() { return !!(f.team || f.rookies || f.favs); }
    function syncSide() {
      var on = sideActive();
      if (!on) f.side = "all";
      Array.prototype.forEach.call($("at-side").querySelectorAll(".chip"), function (c) {
        c.disabled = !on;
        c.classList.toggle("active", f.side === c.getAttribute("data-side"));
      });
      $("at-side").classList.toggle("off", !on);
    }
    syncSide();
    // range sliders
    Array.prototype.forEach.call(at.el.querySelectorAll(".dr"), function (dr) {
      var k = dr.getAttribute("data-dr"), a = dr.querySelector(".dr-a"), b = dr.querySelector(".dr-b");
      drPaint(dr);
      var on = function (which) {
        return function () {
          var lo = Number(a.value), hi = Number(b.value);
          if (lo > hi) { if (which === "a") { lo = hi; a.value = lo; } else { hi = lo; b.value = hi; } }
          f[k] = [lo, hi];
          $("dr-val-" + k).textContent = sliderLabel(k, lo, hi);
          drPaint(dr);
        };
      };
      a.addEventListener("input", on("a"));
      b.addEventListener("input", on("b"));
    });
    // batter / pitcher text + name suggestions
    [["at-batter", "batter"], ["at-pitcher", "pitcher"]].forEach(function (pair) {
      var input = $(pair[0]);
      var box = document.createElement("div");
      box.className = "player-suggest";
      box.hidden = true;
      input.parentNode.parentNode.appendChild(box);
      input.addEventListener("input", function () {
        f[pair[1]] = input.value.trim();
        var needle = input.value.trim().toLowerCase();
        if (needle.length < 2) { box.hidden = true; return; }
        var hits = Object.keys(at.names).filter(function (k) { return at.names[k].toLowerCase().indexOf(needle) !== -1; }).slice(0, 8);
        box.innerHTML = hits.length ? hits.map(function (k) {
          return '<div class="player-suggest-row" data-name="' + esc(at.names[k]) + '">' + esc(at.names[k]) + "</div>";
        }).join("") : '<div class="player-suggest-empty">No players match.</div>';
        box.hidden = false;
      });
      box.addEventListener("mousedown", function (e) {
        var row = e.target.closest(".player-suggest-row");
        if (row) { e.preventDefault(); input.value = row.getAttribute("data-name"); f[pair[1]] = input.value; box.hidden = true; }
      });
      input.addEventListener("blur", function () { setTimeout(function () { box.hidden = true; }, 120); });
    });
    $("at-apply").addEventListener("click", applyAllTime);
    $("at-copy").addEventListener("click", function () { B.copyLink(searchLinkUrl()); });
    $("at-card").addEventListener("keydown", function (e) { if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.type === "text") { e.preventDefault(); applyAllTime(); } });
    $("at-reset").addEventListener("click", function () {
      at.form = defaultForm(); at.results = null; at.note = ""; at.capped = false;
      at.el.innerHTML = allTimeHtml();
      wireAllTime();
      renderAllTimeOut();
    });
  }

  function idsMatching(text) {
    if (!text) return null;
    var needle = text.toLowerCase(), ids = {};
    Object.keys(at.names).forEach(function (id) {
      if (at.names[id].toLowerCase().indexOf(needle) !== -1) ids[id] = 1;
    });
    return ids;
  }

  function setCount(msg) { at.note = msg; var n = $("at-count"); if (n) n.textContent = msg; }

  function applyAllTime() {
    if (at.loading) return;
    var f = at.form;
    var seasons = allSeasons().filter(function (s) { return s >= f.seasons[0] && s <= f.seasons[1]; });
    var batterIds = idsMatching(f.batter), pitcherIds = idsMatching(f.pitcher);
    var resSet = null;
    if (f.result) {
      resSet = f.result.indexOf("g:") === 0 ? RESULT_GROUPS.filter(function (g) { return g[0] === f.result; })[0][2] : [f.result.slice(2)];
    }
    var fr = f.team ? at.franchises.filter(function (x) { return x.abbr === f.team; })[0] : null;
    var rng = function (k) {
      var b = sliderBounds(k), v = f[k];
      // a slider left at its end means "no limit" on that side (the top end of Inning/Leverage/Runs is "and up")
      return { lo: v[0] > b[0] ? v[0] : null, hi: v[1] < b[1] ? v[1] : null };
    };
    var inn = rng("inning"), dif = rng("diff"), lev = rng("lev"), wpa = rng("wpa");
    var sideSens = [];
    if (fr) sideSens.push("team");
    if (f.rookies) sideSens.push("rk");
    if (f.favs) sideSens.push("fav");

    at.loading = true;
    $("at-apply").disabled = true;
    at.results = null; at.capped = false;
    renderAllTimeOut();
    setCount("Loading " + seasons.length + " season" + (seasons.length === 1 ? "" : "s") + "...");

    Promise.all(seasons.map(function (s) { return getJ("data/search/s" + pad2(s) + ".json"); })).then(function (files) {
      var hits = [], total = 0;
      files.forEach(function (file) {
        var c = file.cols, D = file.dict, n = file.n;
        var rIdx = null, bIdx = -2, tIdx = null, tagMask = 0;
        if (resSet) { rIdx = {}; D.r.forEach(function (code, i) { if (resSet.indexOf(code) !== -1) rIdx[i] = 1; }); }
        if (f.obc) bIdx = D.b.indexOf(f.obc);
        if (fr) { tIdx = {}; D.ot.forEach(function (a, i) { if (fr.abbrs.indexOf(a) !== -1) tIdx[i] = 1; }); }
        f.tags.forEach(function (t) { var i = (D.tg || []).indexOf(t); if (i !== -1) tagMask |= (1 << i); });
        if (bIdx === -1) return;
        if (f.tags.length && !tagMask) return;
        if (fr && !Object.keys(tIdx).length) return;
        for (var i = 0; i < n; i++) {
          if (f.km && !c.km[i]) continue;
          if (f.gt !== "all" && (f.gt === "post") !== !!c.po[i]) continue;
          if (f.type && (f.type === "hitting") !== !!c.ca[i]) continue;
          if (rIdx && !rIdx[c.r[i]]) continue;
          if (batterIds && !batterIds[c.bi[i]]) continue;
          if (pitcherIds && !pitcherIds[c.pi[i]]) continue;
          if (f.outs != null && c.o[i] !== f.outs) continue;
          if (bIdx >= 0 && c.b[i] !== bIdx) continue;
          if (tagMask && !(c.tg[i] & tagMask)) continue;
          if (inn.lo != null && c.in[i] < inn.lo) continue;
          if (inn.hi != null && c.in[i] > inn.hi) continue;
          if (dif.lo != null || dif.hi != null) {
            if (c.d[i] < 0) continue;
            if (dif.lo != null && c.d[i] < dif.lo) continue;
            if (dif.hi != null && c.d[i] > dif.hi) continue;
          }
          if (lev.lo != null && c.lv[i] < lev.lo * 100) continue;
          if (lev.hi != null && c.lv[i] > lev.hi * 100) continue;
          var aw = Math.abs(c.w[i]);
          if (wpa.lo != null && aw < wpa.lo * 10) continue;
          if (wpa.hi != null && aw > wpa.hi * 10) continue;
          if (sideSens.length) {
            // Which side of the play each filter matches: F = the featured player's side, C = the other one.
            var okF = true, okC = true, okAny = true;
            for (var q = 0; q < sideSens.length; q++) {
              var F, C, kind = sideSens[q];
              if (kind === "team") {
                var ft = c.fo[i] ? c.ot[i] : c.dt[i], ct = c.fo[i] ? c.dt[i] : c.ot[i];
                F = !!tIdx[ft]; C = !!tIdx[ct];
              } else if (kind === "rk") { F = !!(c.rk[i] & 1); C = !!(c.rk[i] & 2); }
              else { F = B.isFavorite(c.fi[i]); C = B.isFavorite(c.ci[i]); }
              okF = okF && F; okC = okC && C; okAny = okAny && (F || C);
            }
            if (f.side === "for" ? !okF : f.side === "against" ? !okC : !okAny) continue;
          }
          total++;
          if (hits.length >= SEARCH_CAP) continue;
          hits.push({
            po: c.po[i], s: file.season, n: c.n[i], g: D.g[c.g[i]], pn: c.pn[i], inn: c.in[i], half: c.hf[i], o: c.o[i], b: D.b[c.b[i]],
            r: D.r[c.r[i]], d: c.d[i], bi: c.bi[i], pi: c.pi[i], ot: D.ot[c.ot[i]], dt: D.ot[c.dt[i]],
            w: c.w[i] / 10, lv: c.lv[i] / 100,
          });
        }
      });
      at.total = total;
      at.capped = total > SEARCH_CAP;
      at.results = at.capped ? null : hits;
      at.shown = SEARCH_PAGE;
      at.sortKey = "season";
      at.sortDir = "desc";
      at.loading = false;
      $("at-apply").disabled = false;
      setCount(at.capped ? total.toLocaleString() + " plays match" : total.toLocaleString() + " play" + (total === 1 ? "" : "s"));
      renderAllTimeOut();
    }).catch(function () {
      at.loading = false;
      $("at-apply").disabled = false;
      setCount("Could not load one of the season files.");
    });
  }

  // Column headers sort the results (click again to flip). Numeric columns
  // start high-to-low, text columns A-Z.
  var SR_COLS = [
    ["season", "Season", "num"], ["n", "Sn", "num"], ["inn", "Inn", "num"], ["o", "Outs", "num"], ["b", "Bases", "txt"],
    ["batter", "Batter", "txt"], ["pitcher", "Pitcher", "txt"], ["r", "Result", "txt"], ["d", "Diff", "num"],
    ["w", "WPA", "num"], ["lv", "Lev", "num"],
  ];

  function sortResults() {
    var key = at.sortKey, dir = at.sortDir === "asc" ? 1 : -1;
    var val = function (r) {
      switch (key) {
        case "batter": return nameOf(r.bi);
        case "pitcher": return nameOf(r.pi);
        case "inn": return r.inn * 2 + r.half;
        default: return r[key];
      }
    };
    at.results.sort(function (a, b) {
      var c;
      if (key === "season") c = a.s - b.s || a.n - b.n || a.pn - b.pn;
      else {
        var av = val(a), bv = val(b);
        c = typeof av === "string" ? av.localeCompare(bv) : av - bv;
        if (!c) c = a.s - b.s || a.n - b.n || a.pn - b.pn;
      }
      return c * dir;
    });
  }

  function nameOf(id) { return (at.names && at.names[id]) || (id ? "Player " + id : ""); }

  // A team as it is today: an old abbreviation (CIN, KYM, ...) is shown as its franchise's current one,
  // with the current full name on hover.
  function teamTag(abbr) {
    var fr = at.fr && at.fr[abbr];
    return '<span class="xt-tm" title="' + esc(fr ? fr.name : abbr) + '">' + esc(fr ? fr.abbr : abbr) + "</span>";
  }

  function renderAllTimeOut() {
    var out = $("at-out");
    if (!out) return;
    if (at.loading) { out.innerHTML = ""; return; }
    if (at.capped) {
      out.innerHTML = '<div class="stats-empty">More than ' + (SEARCH_CAP / 1000) + "K rows match. Narrow the filters and press Apply again.</div>";
      return;
    }
    if (!at.results) {
      out.innerHTML = "";
      return;
    }
    var rows = at.results;
    if (!rows.length) { out.innerHTML = '<div class="stats-empty">No plays match these filters.</div>'; return; }
    sortResults();
    var labels = B.resultLabels();
    var svgs = B.basesSvg();
    var mix = {};
    rows.forEach(function (r) { mix[r.r] = (mix[r.r] || 0) + 1; });
    var top = Object.keys(mix).sort(function (a, b) { return mix[b] - mix[a]; }).slice(0, 6).map(function (k) { return esc(k) + " " + mix[k]; }).join(" &middot; ");
    var shown = rows.slice(0, at.shown);
    var playN = Math.min(SLIDESHOW_MAX, rows.length);
    var html = '<div class="xt-bar"><button type="button" class="tile-replay-btn play-filtered-btn" id="at-play" title="Play these plays" aria-label="Play these plays">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><polygon points="8 5 19 12 8 19 8 5"></polygon></svg></button>' +
      "<b>" + rows.length.toLocaleString() + " plays</b>" +
      (rows.length > playN ? '<span class="xt-hint">slideshow plays the first ' + playN + " as sorted</span>" : "") +
      '<span class="xt-hint">' + top + "</span></div>";
    html += '<div class="stats-table-wrap xt-table"><table class="stats-table xt-plain"><thead><tr>' + SR_COLS.map(function (c) {
      var on = at.sortKey === c[0];
      return '<th class="xt-sortable' + (on ? " active" : "") + '" data-sk="' + c[0] + '">' + c[1] + (on ? (at.sortDir === "asc" ? " &#9650;" : " &#9660;") : "") + "</th>";
    }).join("") + "</tr></thead><tbody>" +
      shown.map(function (r, i) {
        return '<tr class="xt-click" data-i="' + i + '" title="Open this play"><td>S' + r.s + "</td><td>" + r.n + (r.po ? " PS" : "") + "</td><td>" + (r.half ? "&#9660;" : "&#9650;") + r.inn + "</td><td>" + r.o +
          "</td><td class=\"xt-obc\" title=\"" + esc(OBC_LABELS[r.b] || r.b) + "\">" + (svgs[r.b] || esc(r.b)) + '</td><td><button type="button" class="xt-link" data-sp="' + r.bi + '">' + esc(nameOf(r.bi)) + "</button> " + teamTag(r.ot) + "</td>" +
          '<td><button type="button" class="xt-link" data-sp="' + r.pi + '">' + esc(nameOf(r.pi)) + "</button> " + teamTag(r.dt) + "</td>" +
          '<td title="' + esc(labels[r.r] || "") + '">' + esc(r.r) + "</td><td>" + (r.d < 0 ? "-" : r.d) + "</td><td>" +
          (r.w > 0 ? "+" : "") + r.w.toFixed(1) + "</td><td>" + r.lv.toFixed(2) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
    if (rows.length > shown.length) {
      html += '<div class="xt-bar"><button type="button" class="chip" id="at-more">Show ' + Math.min(SEARCH_PAGE, rows.length - shown.length) + " more (" +
        shown.length + " of " + rows.length.toLocaleString() + ")</button></div>";
    }
    out.innerHTML = html;
    var more = $("at-more");
    if (more) more.addEventListener("click", function () { at.shown += SEARCH_PAGE; renderAllTimeOut(); });
    $("at-play").addEventListener("click", function () {
      B.playSlideshow(rows.slice(0, SLIDESHOW_MAX).map(function (r) { return { s: r.s, n: r.n, g: r.g, pn: r.pn }; }));
    });
    out.querySelector("table").addEventListener("click", function (e) {
      var th = e.target.closest("th[data-sk]");
      if (th) {
        var k = th.getAttribute("data-sk");
        if (at.sortKey === k) at.sortDir = at.sortDir === "asc" ? "desc" : "asc";
        else {
          at.sortKey = k;
          at.sortDir = SR_COLS.filter(function (c) { return c[0] === k; })[0][2] === "txt" ? "asc" : "desc";
        }
        at.shown = SEARCH_PAGE;
        renderAllTimeOut();
        return;
      }
      var pl = e.target.closest("[data-sp]");
      if (pl) { var id = Number(pl.getAttribute("data-sp")); if (id) openPlayer(id, nameOf(id)); return; }
      var tr = e.target.closest("tr[data-i]");
      if (tr) {
        var r = shown[Number(tr.getAttribute("data-i"))];
        B.openPlay({ s: r.s, n: r.n, g: r.g, pn: r.pn });
      }
    });
  }

  // ── header player search: the magnifier swaps the session picker for a text box; its dropdown lists matching
  // players A-Z (only those with a career file) and picking one opens the player panel ──
  function initHeaderSearch() {
    var btn = $("header-search-btn"), box = $("header-search"), input = $("header-search-input"), list = $("header-search-list");
    if (!btn || !box || !input || !list) return;
    var sel = $("session-select"), row = box.closest(".title-row"), people = null, hits = [], cur = -1;
    function setOpen(on) {
      box.hidden = !on;
      if (sel) sel.hidden = on;
      if (row) row.classList.toggle("searching", on);
      btn.setAttribute("aria-expanded", on ? "true" : "false");
      btn.classList.toggle("active", on);
      if (!on) { list.hidden = true; input.value = ""; }
      else { input.focus(); loadNames().then(function () { buildPeople(); show(); }); }
    }
    // names with a career file, A-Z; the team beside each tells apart players who share a name
    function buildPeople() {
      if (people || !at.names) return;
      var ids = at.cx ? Object.keys(at.cx) : Object.keys(at.names);
      people = ids.filter(function (id) { return at.names[id]; }).map(function (id) {
        return { id: Number(id), name: at.names[id], key: at.names[id].toLowerCase(), team: at.cx ? at.cx[id] : "" };
      }).sort(function (x, y) { return x.name.localeCompare(y.name); });
    }
    function show() {
      if (!people) return;
      var q = input.value.trim().toLowerCase();
      hits = q ? people.filter(function (p) { return p.key.indexOf(q) !== -1; }) : people;
      cur = -1;
      if (!hits.length) { list.innerHTML = '<div class="hs-empty">No players found</div>'; list.hidden = !q; return; }
      list.innerHTML = hits.slice(0, 60).map(function (p, i) {
        return '<button type="button" class="hs-item" role="option" data-i="' + i + '">' + esc(p.name) + (p.team ? '<span class="hs-team">' + esc(p.team) + "</span>" : "") + "</button>";
      }).join("") + (hits.length > 60 ? '<div class="hs-empty">' + (hits.length - 60) + " more - keep typing</div>" : "");
      list.hidden = false;
      // left edge flush with the text box; keep the right edge on screen
      list.style.width = Math.max(200, Math.min(320, window.innerWidth - box.getBoundingClientRect().left - 12)) + "px";
    }
    function pick(i) {
      var p = hits[i];
      if (!p) return;
      setOpen(false);
      openPlayer(p.id, p.name, { list: hits.slice(0, 60).map(function (h) { return { id: h.id, name: h.name }; }) });
    }
    function mark(d) {
      var items = list.querySelectorAll(".hs-item");
      if (!items.length) return;
      cur = (cur + d + items.length) % items.length;
      items.forEach(function (el, i) { el.classList.toggle("on", i === cur); });
      items[cur].scrollIntoView({ block: "nearest" });
    }
    btn.addEventListener("click", function () { setOpen(box.hidden); });
    // dice: a random player with a career file
    var dice = $("header-search-dice");
    if (dice) dice.addEventListener("click", function () {
      loadNames().then(function () {
        buildPeople();
        if (!people || !people.length) return;
        var p = people[Math.floor(Math.random() * people.length)];
        setOpen(false);
        openPlayer(p.id, p.name);
      });
    });
    input.addEventListener("input", show);
    input.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { setOpen(false); btn.focus(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); mark(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); mark(-1); }
      else if (e.key === "Enter") { e.preventDefault(); pick(cur >= 0 ? cur : 0); }
    });
    list.addEventListener("mousedown", function (e) { e.preventDefault(); });   // keep focus in the box until the pick lands
    list.addEventListener("click", function (e) {
      var it = e.target.closest(".hs-item");
      if (it) pick(Number(it.getAttribute("data-i")));
    });
    document.addEventListener("click", function (e) {
      if (!box.hidden && !box.contains(e.target) && !btn.contains(e.target)) setOpen(false);
    });
  }

  // ── Diff distribution modal: one season's chart for the player whose Awards tab is open ───
  // Stacks above the player modal (the same chart as the Diffs tab, with the season and game type pinned), so
  // the player modal underneath keeps its place. The chart helpers read pm.season / pm.gt, so those are set for the
  // draw and put back straight after.
  function ensureDiffModal() {
    if ($("dx-modal")) return;
    var m = document.createElement("div");
    m.className = "modal"; m.id = "dx-modal"; m.hidden = true;
    m.innerHTML = '<div class="modal-card"><div class="modal-head"><strong id="dx-title">Diff distribution</strong>' +
      '<button type="button" class="ph-x" id="dx-close" aria-label="Close">&times;</button></div><div class="modal-body" id="dx-body"></div></div>';
    document.body.appendChild(m);
    var close = function () { m.hidden = true; };
    $("dx-close").addEventListener("click", close);
    m.addEventListener("click", function (e) { if (e.target === m) close(); });
    document.addEventListener("keydown", function (e) {
      var rm = $("replay-modal");
      if (e.key === "Escape" && !m.hidden && !(rm && !rm.hidden)) { close(); e.stopImmediatePropagation(); }
    }, true);
  }

  function openDiffModal(side, season) {
    var d = pm.data;
    if (!d) return;
    ensureDiffModal();
    $("dx-modal").classList.toggle("over-stack", stacked());
    $("dx-title").textContent = d.name + " · S" + season + " " + (side === "pit" ? "DBF" : "DPA") + " · diff distribution";
    $("dx-body").innerHTML = '<p class="modal-note">Loading&hellip;</p>';
    $("dx-modal").hidden = false;
    var draw = function () {
      var keepS = pm.season, keepG = pm.gt, html;
      pm.season = String(season); pm.gt = "reg";
      try {
        var bins = dxBins(d, side), n = 0, c, b;
        for (c = 0; c < bins.length; c++) for (b = 0; b < 25; b++) n += bins[c][b];
        var rows = d[side].filter(function (r) { return String(r.s) === String(season) && !r.po; });
        var line = lineFrom(rows, side);
        html = n ? '<div class="xt-sub">Diff Distribution <span class="xt-hint">' + n.toLocaleString() + " swings, 20-wide buckets</span></div>" +
          '<div class="dx-chart">' + dxChart("count", bins, null, line.dpa, leagueDpa(d, side), side === "pit" ? "DBF" : "DPA", { w: Math.max(300, Math.min(600, window.innerWidth - 80)) }) + "</div>" + dxLegend()
          : '<div class="stats-empty">No modelled swings here.</div>';
      } finally { pm.season = keepS; pm.gt = keepG; }
      $("dx-body").innerHTML = html;
    };
    if (modelData) draw();
    else getJ("data/career/model.json").then(function (m) { modelData = m; draw(); }, function () { $("dx-body").innerHTML = '<p class="modal-note">Could not load the diff model.</p>'; });
  }

  // ── Accomplishments modal: everyone who has one, league wide ────────────────────────────
  // Opened from the little people icon on an accomplishment row in the player's Awards tab. Reads
  // data/accomplishments.json (accomplishments_build.py): [key, player id, season, game, detail, opponent, play numbers].
  var acc = { rows: null, key: null, view: "list" };

  // Replays just the plays an accomplishment row names; `lift` is the class that puts the replay above whichever panel
  // it was opened from (the player modal, or this one).
  function playAccSlides(el, lift) {
    var pns = el.getAttribute("data-pslide").split(",").map(Number), s = Number(el.getAttribute("data-s"));
    var n = Number(el.getAttribute("data-n")), g = el.getAttribute("data-pgame");
    var rp = $("replay-modal");
    if (rp) { rp.classList.remove("over-player", "over-acc", "over-stack"); rp.classList.add(lift); }
    B.playSlideshow(pns.map(function (pn) { return { s: s, n: n, g: g, pn: pn }; }));
  }

  function ensureAccModal() {
    if ($("acc-modal")) return;
    var m = document.createElement("div");
    m.className = "modal"; m.id = "acc-modal"; m.hidden = true;
    m.innerHTML = '<div class="modal-card"><div class="modal-head"><strong>Feats</strong>' +
      '<button type="button" class="ph-x" id="acc-close" aria-label="Close">&times;</button></div>' +
      '<div class="modal-body" id="acc-body"></div></div>';
    document.body.appendChild(m);
    var close = function () { m.hidden = true; m.classList.remove("over-stack"); };
    $("acc-close").addEventListener("click", close);
    m.addEventListener("click", function (e) {
      if (e.target === m) { close(); return; }
      var v = e.target.closest("[data-accview]");
      if (v) { acc.view = v.getAttribute("data-accview"); renderAcc(); return; }
      var p = e.target.closest("[data-accp]");
      if (p) {
        var pid = Number(p.getAttribute("data-accp")), cm = $("career-modal");
        if (cm && !cm.hidden && !stacked() && pm.id) {
          // keep the Accomplishments modal open: the new player goes on top and the current one comes back when it closes
          stack = { id: pm.id, name: pm.data && pm.data.name, opts: { side: pm.side, view: pm.view, season: pm.season === "all" ? null : pm.season, gt: pm.gt, fromNav: true } };
          cm.classList.add("acc-stack");
          openPlayer(pid, nameOf(pid));
        } else { close(); openPlayer(pid, nameOf(pid)); }
        return;
      }
      var sl = e.target.closest("[data-pslide]");
      if (sl && sl.getAttribute("data-pslide")) playAccSlides(sl, "over-acc");
    });
    m.addEventListener("change", function (e) {
      if (e.target.id === "acc-kind") { acc.key = e.target.value; renderAcc(); }
    });
    // capture phase, so the player modal on top (which closes itself on Escape) is still seen as open here
    document.addEventListener("keydown", function (e) {
      var rm = $("replay-modal");
      if (e.key === "Escape" && !m.hidden && !(rm && !rm.hidden) && !stacked()) { close(); e.stopImmediatePropagation(); }   // only the top panel closes
    }, true);
  }

  function openAcc(key) {
    ensureAccModal();
    $("acc-modal").classList.toggle("over-stack", stacked());
    acc.key = key; acc.view = "list";
    $("acc-modal").hidden = false;
    $("acc-body").innerHTML = '<p class="modal-note">Loading&hellip;</p>';
    Promise.all([acc.rows ? acc.rows : getJ("data/accomplishments.json"), loadNames()]).then(function (r) {
      acc.rows = r[0]; renderAcc();
    }, function () { $("acc-body").innerHTML = '<p class="modal-note">Could not load the feats.</p>'; });
  }

  function renderAcc() {
    var meta = {}, sel = AW_ACC_GROUPS.map(function (G) {
      return '<optgroup label="' + esc(G[1]) + '">' + AW_ACC.filter(function (m) { return m[2] === G[0]; }).map(function (m) {
        meta[m[0]] = m;
        return '<option value="' + m[0] + '"' + (m[0] === acc.key ? " selected" : "") + ">" + esc(m[1]) + "</option>";
      }).join("") + "</optgroup>";
    }).join("");
    var m = meta[acc.key];
    var rows = (acc.rows || []).filter(function (r) { return r[0] === acc.key; });
    var per = {};
    rows.forEach(function (r) { per[r[1]] = (per[r[1]] || 0) + 1; });
    var body = "", count;
    // A long name falls back to the last name, then to 15 characters and an ellipsis (the Stats table's rule); the full
    // name stays in the title.
    var shortName = function (id) { var n = nameOf(id); return B && B.nameDisplay ? B.nameDisplay(Number(id), n) : n; };
    var who = function (id) { return '<span class="xt-link" data-accp="' + id + '" role="link" tabindex="0" title="' + esc(nameOf(id)) + '">' + esc(shortName(id)) + "</span>"; };
    if (acc.view === "players") {
      count = Object.keys(per).length + (Object.keys(per).length === 1 ? " player" : " players");
      body = '<table class="acc-table acc-players"><tbody>' + Object.keys(per).sort(function (a, b) { return per[b] - per[a] || nameOf(a).localeCompare(nameOf(b)); }).map(function (id) {
        return '<tr class="acc-click" data-accp="' + id + '"><td class="acc-pl">' + who(id) + '</td><td class="acc-n">&times;' + per[id] + "</td></tr>";
      }).join("") + "</tbody></table>";
    } else {
      count = rows.length + (rows.length === 1 ? " instance" : " instances");
      body = '<div class="acc-scroll"><table class="acc-table"><thead><tr><th>When</th><th>Player</th><th>Context</th></tr></thead><tbody>' +
        rows.slice().sort(function (a, b) { return b[2] - a[2] || String(b[3]).localeCompare(String(a[3])); }).map(function (r) {
          var n = Number(String(r[3]).slice(2, 4));
          var ctx = [r[5] ? "vs " + esc(r[5]) : "", r[4] ? esc(r[4]) : ""].filter(Boolean).join(" &middot; ");
          var click = r[6] && r[6].length ? ' class="acc-click" data-pslide="' + r[6].join(",") + '" data-pgame="' + esc(r[3]) + '" data-s="' + r[2] + '" data-n="' + n + '"' : "";
          if (!r[3]) click += ' class="acc-season"';   // a season title: just a value, so it can share the player's line on a phone
          return "<tr" + click + '><td class="acc-when">S' + r[2] + (r[3] ? " &middot; SN" + n : "") + '</td><td class="acc-pl">' + who(r[1]) + '</td><td class="acc-ctx">' + ctx + "</td></tr>";
        }).join("") + "</tbody></table></div>";
    }
    $("acc-body").innerHTML = '<select id="acc-kind" class="acc-kind" aria-label="Feat">' + sel + "</select>" +
      (m ? '<p class="modal-note">' + esc(m[3]) + "</p>" : "") +
      '<div class="acc-views"><button type="button" class="chip' + (acc.view === "list" ? " active" : "") + '" data-accview="list">Every time</button>' +
      '<button type="button" class="chip' + (acc.view === "players" ? " active" : "") + '" data-accview="players">By player</button></div>' +
      (rows.length ? '<div class="acc-count">' + count + "</div>" + body : '<p class="modal-note">Nobody yet.</p>');
  }

  // ── Feats tab (home page): every accomplishment earned in whatever the season/session picker is on ──────
  // One session, a whole season (its sessions newest first, with the season's league-leader titles on top), or All-Time.
  // Reads the same data/accomplishments.json as the modal above: [key, player id, season, game, detail, opponent, play numbers];
  // the game code is SSNNGG (season, session, game), so the session comes from it. Season titles have no game.
  var feats = { kind: "", favs: false, by: "session", open: {}, shown: 60, wired: null };
  var FEATS_PAGE = 60, FEATS_GROUP = 10;   // by feat: how many rows each group shows before "Show all"

  function featsScopeLabel(sc) {
    if (sc.allTime) return "All-Time";
    return sc.session == null ? "Season " + sc.season : "Season " + sc.season + " · Session " + sc.session;
  }

  function renderFeats(el) {
    if (!el || !B) return;
    if (feats.wired !== el) { feats.wired = el; wireFeats(el); }
    var sc = B.scope();
    if (!acc.rows || !at.names) {
      el.innerHTML = '<p class="modal-note">Loading&hellip;</p>';
      Promise.all([acc.rows ? acc.rows : getJ("data/accomplishments.json"), loadNames()]).then(function (r) {
        acc.rows = r[0]; renderFeats(el);
      }, function () { el.innerHTML = '<p class="modal-note">Could not load the feats.</p>'; });
      return;
    }
    var meta = {}, order = {};
    AW_ACC.forEach(function (m, i) { meta[m[0]] = m; order[m[0]] = i; });
    var sessOf = function (r) { return r[3] ? Number(String(r[3]).slice(2, 4)) : 0; };   // 0 = a season title
    var rows = acc.rows.filter(function (r) {
      if (!meta[r[0]]) return false;
      if (!sc.allTime) {
        if (r[2] !== sc.season) return false;
        if (sc.session != null && sessOf(r) !== sc.session) return false;
      }
      if (feats.kind && r[0] !== feats.kind) return false;
      if (feats.favs && !(B.isFavorite && B.isFavorite(r[1]))) return false;
      return true;
    });
    // one session picked: the by-session grouping would be a single block, so it is always by feat and the switch goes away
    var single = !sc.allTime && sc.session != null;
    var byFeat = single || feats.by === "feat";
    // newest first: season, then session (season titles lead their season). Inside a session: by session lists feats in the editor's
    // feat order, then player name; by feat has one feat per block, so newest play first (game, then the last play id: play ids run in
    // game order, and a game-level feat is dated by its final play). There is no wall-clock time on a feat row, so game id stands in.
    var rank = function (r) { return sessOf(r) || 999; };   // a season's title rows lead its block
    var lastPlay = function (r) { return r[6] && r[6].length ? r[6][r[6].length - 1] : 0; };
    rows.sort(function (a, b) {
      var d = b[2] - a[2] || rank(b) - rank(a);
      if (d) return d;
      if (!byFeat) return order[a[0]] - order[b[0]] || nameOf(a[1]).localeCompare(nameOf(b[1])) || String(b[3]).localeCompare(String(a[3])) || lastPlay(b) - lastPlay(a);
      return String(b[3]).localeCompare(String(a[3])) || lastPlay(b) - lastPlay(a) || order[a[0]] - order[b[0]];
    });
    var kinds = AW_ACC_GROUPS.map(function (G) {
      return '<optgroup label="' + esc(G[1]) + '">' + AW_ACC.filter(function (m) { return m[2] === G[0]; }).map(function (m) {
        return '<option value="' + m[0] + '"' + (m[0] === feats.kind ? " selected" : "") + ">" + esc(m[1]) + "</option>";
      }).join("") + "</optgroup>";
    }).join("");
    var shortName = function (id) { var n = nameOf(id); return B.nameDisplay ? B.nameDisplay(Number(id), n) : n; };
    var who = function (id) { return '<span class="xt-link" data-accp="' + id + '" role="link" tabindex="0" title="' + esc(nameOf(id)) + '">' + esc(shortName(id)) + "</span>"; };
    var rowHtml = function (r) {
      var s = sessOf(r), m = meta[r[0]], ctx = r[4] ? esc(r[4]) : "";
      var click = r[6] && r[6].length ? ' class="acc-click" data-pslide="' + r[6].join(",") + '" data-pgame="' + esc(r[3]) + '" data-s="' + r[2] + '" data-n="' + s + '"' : ' class="acc-season"';
      // by session the left column is the opponent and the feat is named in the line; by feat the group header names the feat,
      // so the left column says when (season and session) and the opponent moves into the line
      // the left column drops what the page header already says: one session picked = just the opponent (season and session are at the
      // top); a whole season = the session only; All-Time = season and session
      var opp = r[5] ? "vs " + esc(r[5]) : "";
      var when = !byFeat ? opp : single ? opp : sc.allTime ? "S" + r[2] + (s ? " &middot; SN" + s : "") : (s ? "SN" + s : "Title");
      var line = byFeat ? (single ? ctx : [opp, ctx].filter(Boolean).join(" &middot; "))
                        : '<strong class="feats-title" title="' + esc(m[3]) + '">' + esc(m[1]) + "</strong>" + (ctx ? " &middot; " + ctx : "");
      var tl = r[7] && at.teams && at.teams[r[7]] && at.teams[r[7]].logo;
      var logo = '<td class="acc-logo">' + (tl ? '<img class="acc-logo-img" src="' + esc(tl) + '" alt="' + esc(r[7]) + '" title="' + esc(r[7]) + '" loading="lazy">' : "") + "</td>";
      return "<tr" + click + ">" + logo + '<td class="acc-when">' + when + '</td><td class="acc-pl">' + who(r[1]) + '</td><td class="acc-ctx">' + line + "</td></tr>";
    };
    var open = '<div class="acc-scroll"><table class="acc-table feats-table"><tbody>', shut = "</tbody></table></div>";
    var html = "", more = "";
    if (byFeat) {
      var groups = {};
      rows.forEach(function (r) { (groups[r[0]] || (groups[r[0]] = [])).push(r); });   // rows are already newest first
      AW_ACC.forEach(function (m) {
        var g = groups[m[0]];
        if (!g) return;
        var all = feats.kind || feats.open[m[0]], list = all ? g : g.slice(0, FEATS_GROUP);
        html += '<h3 class="feats-head" title="' + esc(m[3]) + '">' + esc(m[1]) + ' <span class="feats-n">' + g.length + "</span></h3>" + open + list.map(rowHtml).join("") + shut +
          (g.length > list.length ? '<button type="button" class="chip feats-more" data-featsopen="' + m[0] + '">Show all ' + g.length + "</button>" : "");
      });
    } else {
      var shown = rows.slice(0, feats.shown), groupKey = null;
      shown.forEach(function (r) {
        var s = sessOf(r), key = r[2] + "|" + s;
        if (key !== groupKey) {
          if (groupKey !== null) html += shut;
          groupKey = key;
          html += '<h3 class="feats-head">' + (s ? "Season " + r[2] + " &middot; Session " + s : "Season " + r[2] + " leaders") + "</h3>" + open;
        }
        html += rowHtml(r);
      });
      if (groupKey !== null) html += shut;
      more = rows.length > shown.length ? '<button type="button" class="chip feats-more" data-featsmore="1">Show ' + Math.min(FEATS_PAGE, rows.length - shown.length) + " more</button>" : "";
    }
    var seg = function (v, label) { return '<button type="button" class="chip' + (byFeat === (v === "feat") ? " active" : "") + '" data-featsby="' + v + '">' + label + "</button>"; };
    el.innerHTML = '<div class="feats-bar"><select id="feats-kind" class="acc-kind" aria-label="Feat">' + '<option value="">All feats</option>' + kinds + "</select>" +
      '<button type="button" class="chip' + (feats.favs ? " active" : "") + '" data-featsfav="1">Favorites</button></div>' +
      (single ? "" : '<div class="feats-bar feats-by">' + seg("session", "By session") + seg("feat", "By feat") + "</div>") +
      '<div class="acc-count">' + esc(featsScopeLabel(sc)) + " &middot; " + rows.length + (rows.length === 1 ? " feat" : " feats") + "</div>" +
      (rows.length ? html + more : '<p class="modal-note">No feats here yet.</p>');
  }

  function wireFeats(el) {
    el.addEventListener("change", function (e) {
      if (e.target.id === "feats-kind") { feats.kind = e.target.value; feats.shown = FEATS_PAGE; renderFeats(el); }
    });
    el.addEventListener("click", function (e) {
      if (e.target.closest("[data-featsmore]")) { feats.shown += FEATS_PAGE; renderFeats(el); return; }
      var by = e.target.closest("[data-featsby]");
      if (by) { feats.by = by.getAttribute("data-featsby"); renderFeats(el); return; }
      var op = e.target.closest("[data-featsopen]");
      if (op) { feats.open[op.getAttribute("data-featsopen")] = true; renderFeats(el); return; }
      if (e.target.closest("[data-featsfav]")) { feats.favs = !feats.favs; feats.shown = FEATS_PAGE; renderFeats(el); return; }
      var p = e.target.closest("[data-accp]");
      if (p) { var pid = Number(p.getAttribute("data-accp")); openPlayer(pid, nameOf(pid)); return; }
      var sl = e.target.closest("[data-pslide]");
      if (sl && sl.getAttribute("data-pslide")) {
        var rp = $("replay-modal");
        if (rp) rp.classList.remove("over-player", "over-acc", "over-stack");
        var pns = sl.getAttribute("data-pslide").split(",").map(Number), s = Number(sl.getAttribute("data-s"));
        var n = Number(sl.getAttribute("data-n")), g = sl.getAttribute("data-pgame");
        B.playSlideshow(pns.map(function (pn) { return { s: s, n: n, g: g, pn: pn }; }));
      }
    });
    el.addEventListener("keydown", function (e) {
      if ((e.key === "Enter" || e.key === " ") && e.target.hasAttribute && e.target.hasAttribute("data-accp")) { e.preventDefault(); e.target.click(); }
    });
  }

  // ── public ──────────────────────────────────────────────────────────────────────

  var wired = false;
  window.MLNExtras = {
    init: function (bridge) {
      B = bridge;
      if (!wired) { wireRecords(); initHeaderSearch(); wired = true; }
    },
    render: function (view, el) {
      if (view === "alltime") renderAllTime(el);
      else if (view === "feats") renderFeats(el);
    },
    renderGran: renderGran,
    statsAllTime: statsAllTime,
    loadStatsAllTime: loadStatsAllTime,
    franchiseAbbr: franchiseAbbr,
    teamLogo: function (abbr) { var t = at.teams && at.teams[abbr]; return (t && t.logo) || ""; },
    franchises: franchiseList,
    statsAggregate: statsAggregate,
    aggCols: function (isBatting) { return isBatting ? AGG_BAT_COLS : AGG_PIT_COLS; },
    totalLine: totalLine,
    loadTotals: loadTotals,
    totalsSeasons: function () { return totals ? totals.seasons : null; },
    openPlayer: openPlayer,
    gameDiffs: gameDiffs,
    setSearchFromLink: setSearchFromLink,
  };
})();
