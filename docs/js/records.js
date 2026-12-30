/* Record watch: single-season marks (individual, rookie, team, franchise; batting and pitching; counting and rate) that the current
   regular season could still tie or break, and who could still reach each. Data: data/records_watch.json (records_watch_build.py).
   Used by the home page's Records tab (index.html) and by tools/records/. window.MLNRecords.render(el, {base, params, syncUrl}):
   base = path back to the site root ("" on the home page, "../../" from tools/records/); params = URLSearchParams to start from
   (scope, side, show, from, to, fr); syncUrl = keep those in the address bar (only the stand-alone page does). */
(function () {
  "use strict";
  var TEMPLATE = "<p class=\"sub\" id=\"rw-sub\">Loading&hellip;</p>\n  <details class=\"howd\"><summary>How this works</summary><p class=\"how\">Regular-season single-season marks only. A rookie is a player in their first season with a game line (season 1 counts for individual rookie marks, but is left out of the rookie team marks, since every founding player was a rookie and the team totals are sky-high). Rookie team marks add up every rookie on one team for the season. Rate stats need the MLN Reference qualifiers at the end of the season (2.067 PA or 1.25 IP per team game, rounded up); for rookie teams the rookies together need twice that, from at least 3 hitters or 2 pitchers who played. A mark is <b>in range</b> when one more game like one the player (or team) has had recently, or like a typical league game, would reach it; those come first. The percentage beside a chaser is the simulated chance to finish past the mark: the rest of the season is played out thousands of times (re-run about every 30 minutes, so the time beside the data tells you how fresh it is. &ldquo;Tie&rdquo; is the chance of finishing level with the mark or better, &ldquo;beat&rdquo; the chance of going past it) with the schedule's matchups, the lineups posted for games in progress or about to start, each team's own lineups from this season for games not yet set, and the real pitchers, and the share of those seasons that end past the mark is the chance. A mark that is already set or tied this season but could still slip (a rate, a fewest mark, run differential) shows how likely it is to still be standing at the end. Wins, losses, saves and holds follow the league's own decision rules as far as they can be worked out from past games, so read those as rougher. Until the lineup for a player's next game is set, the chance is worked out as if they play in it (the tooltip says how often they did in the simulation); once lineups are posted or a game is on, it counts whether they play at all. Long shots run a little higher than the simulation says, so read anything under about 5% as a rough floor. Marks are ordered by their best chaser's chance (anything already set or tied this season first), and the Min chance slider hides marks whose best chaser is below it; marks with no simulated chance are hidden while it is on. The rest show the closest player this season. The season slider limits which past seasons count toward a record (for example, S3 and later for the 14-game era), and everything is re-worked against what is left. For rate marks the page works out what the final game would have to be: a game as big as their biggest recent one (most PA, or longest outing) for a player, an average game for a team.</p></details>\n\n  <div class=\"bar\" id=\"rw-bar\">\n    <span class=\"lbl\">Records</span>\n    <span class=\"seg\" id=\"rw-segScope\"><button data-v=\"all\">Individual</button><button data-v=\"rookie\">Rookie</button><button data-v=\"team\">Team</button><button data-v=\"rookieteam\">Rookie Team</button><button data-v=\"franchise\">Franchise</button><button data-v=\"league\">League</button></span>\n    <span class=\"seg\" id=\"rw-frWrap\" hidden><select id=\"rw-selFr\" aria-label=\"Franchise\"></select></span>\n    <button type=\"button\" class=\"rw-copy\" id=\"rw-copy\" title=\"Copy a link to this view\" aria-label=\"Copy a link to this view\"><svg viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\"><rect x=\"9\" y=\"9\" width=\"12\" height=\"12\" rx=\"2\"></rect><path d=\"M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1\"></path></svg></button>\n    <div class=\"slrow\">\n      <span class=\"sl pm\" id=\"rw-pwrap\" hidden><span class=\"lbl\">Min chance</span><span class=\"val\" id=\"rw-pv\">Off</span><div class=\"dr\" id=\"rw-pd\"><div class=\"dr-track\"><div class=\"dr-fill\"></div></div><input type=\"range\" id=\"rw-pm\" min=\"0\" max=\"50\" step=\"1\" value=\"0\" aria-label=\"Minimum simulated chance of a record\"></div></span>\n      <span class=\"sl\"><span class=\"lbl\">Records set</span><span class=\"val\" id=\"rw-drv\"></span><div class=\"dr\" id=\"rw-dr\"><div class=\"dr-track\"><div class=\"dr-fill\"></div></div><input type=\"range\" class=\"dr-a\" min=\"1\" max=\"12\" step=\"1\" value=\"1\" aria-label=\"Records set from season\"><input type=\"range\" class=\"dr-b\" min=\"1\" max=\"12\" step=\"1\" value=\"12\" aria-label=\"Records set to season\"></div></span>\n    </div>\n    <span class=\"built\" id=\"rw-built\"></span>\n  </div>\n\n  <details class=\"notes\" id=\"rw-notes\"><summary>Notes</summary><div class=\"qnote\" id=\"rw-qnote\"></div><div class=\"rtnote\" id=\"rw-lgnote\" hidden>League marks are whole-league season totals and rates, regular season only. Totals depend on how many teams and games a season had, so S1 (12 teams) and S2 (14 teams) are starred as well as any season of a different length; use the Records set slider to leave them out.</div><div class=\"rtnote\" id=\"rw-rtnote\" hidden>Number in parentheses is how many rookies played for that team that season. S1: all players were rookies. S3: expanded to 16 teams.</div></details><div class=\"hero\" id=\"rw-hero\"></div>\n  <div id=\"rw-out\"></div>\n  <div class=\"mod\" id=\"rw-mod\"><div class=\"mdl\" id=\"rw-mdl\" role=\"dialog\" aria-modal=\"true\"></div></div>\n  <p class=\"foot\">Source: MLN Gameday game data (regular season only). Records through the last finished season are compared with this season's lines as they stand; marks already tied or broken this year are tagged. <b class=\"ast\">*</b> on a rate mark: qualified on the games played so far, but would fall short of the full-season minimum (2.067 PA or 1.25 IP per team game, over 14 games: 29 PA or 17.2 IP) if their playing time stopped now. Some marks come from the 12- and 16-game seasons (S1, S2) and are noted where they matter.</p>";

  function mount(root, opts) {
    var BASE = opts.base || "";
    // Title Case for stat names: "Sacrifice flies" -> "Sacrifice Flies", "Extra-base hits" -> "Extra-Base Hits", "(earned runs per 6 IP)" -> "(Earned Runs per 6 IP)".
    // Words already in capitals (ER6, OPS, RBI, K/BB, DP) are left alone, and a few small words stay lower case.
    var SMALL = { per: 1, of: 1, vs: 1, and: 1, the: 1, a: 1 };
    function tc(t) {
      return String(t == null ? "" : t).split(" ").map(function (w, i) {
        if (i > 0 && SMALL[w.toLowerCase()]) return w.toLowerCase();
        return w.replace(/(^|[(\-])([a-z])/g, function (m, pre, c) { return pre + c.toUpperCase(); });
      }).join(" ");
    }
    root.classList.add("rw");
    if (opts.compact) root.classList.add("rw-compact");      // the home page tab leaves out the season line and the "How this works" note
    root.innerHTML = TEMPLATE;
    // a player name opens the site's player modal when it is there (the plain link still works on its own)
    root.addEventListener("click", function (e) {
      var a = e.target.closest("[data-open-player]");
      if (a && window.MLNExtras && window.MLNExtras.openPlayer) { e.preventDefault(); window.MLNExtras.openPlayer(Number(a.getAttribute("data-open-player")), a.getAttribute("data-open-player-name")); }
    });

    var $ = function (id) { return root.querySelector("#rw-" + id); };
  var Q = opts.params || new URLSearchParams("");
  var P = opts.prefix || "";      // the home page tab prefixes its link parameters (rscope, rside...) because ?side= and ?view= mean other things there
    var DEF_MINP = 1;      // opens hiding the marks with essentially no chance; slide to Off for every record
  var state = { scope: Q.get(P + "scope") || "*", side: "*", lo: +Q.get(P + "from") || 0, hi: +Q.get(P + "to") || 0, fr: Q.get(P + "fr") || "", minp: Math.max(0, Math.min(50, Q.get(P + "minp") === null ? DEF_MINP : +Q.get(P + "minp") || 0)) };
  var D = null, sliderReady = false, REG = [];

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function fix3(v) { return (v < 0 ? "-" : "") + Math.abs(v).toFixed(3).replace(/^0/, ""); }
  var R3 = { avg: 1, obp: 1, slg: 1, ops: 1, wpct: 1 }, R2 = { er6: 1, whip: 1, k6: 1, bb6: 1, h6: 1, hr6: 1, kbb: 1 }, PCT = { kpct: 1, bbpct: 1 }, R1 = { dpa: 1, dbf: 1 };
  function ipStr(v) { var w = Math.floor(v + 1e-9), r = Math.round((v - w) * 3); if (r === 3) { w++; r = 0; } return w + "." + r; }
  function fmt(key, v) {
    if (v == null) return "-";
    if (R3[key]) return Math.abs(v) < 1 ? fix3(v) : v.toFixed(3);
    if (R1[key]) return v.toFixed(1);
    if (R2[key]) return v.toFixed(2);
    if (PCT[key]) return (v * 100).toFixed(1) + "%";
    if (key === "ip") return ipStr(v);
    if (key === "diff") return (v > 0 ? "+" : "") + v;
    return String(Math.round(v * 1000) / 1000);
  }
  function gapStr(key, g) {
    if (g == null) return "";
    var a = Math.abs(g);
    return R3[key] ? fix3(a) : R1[key] ? a.toFixed(1) : R2[key] ? a.toFixed(2) : PCT[key] ? (a * 100).toFixed(1) + " pts" : key === "ip" ? ipStr(a) : String(Math.round(a * 1000) / 1000);
  }
  var EPS = 1e-9;
  function beats(v, rec, dr) { return dr === "hi" ? v > rec + EPS : v < rec - EPS; }
  function same(a, b) { return Math.abs(a - b) <= EPS; }
  /* how a section's rows read: franchise sections are team-style on the team side, player-style otherwise */
  function kindOf(sc, sd) { return sc.id === "franchise" ? (sd.id === "t" ? "fteam" : "all") : sc.id; }
  function isTeam(sc) { return sc === "team" || sc === "rookieteam" || sc === "fteam"; }
  var COUNT = function (st) { return !st.rate && st.key !== "ip" && st.key !== "diff"; };

  /* How rare is a value among every qualifying season on record? Returns the share of seasons that did better (0 = it would be the record).
     Exact from the top rows where the value reaches them, otherwise placed on the quantiles the builder ships - so a counting stat and a
     rate stat land on the same 0-1 scale. */
  function fracBetter(st, v) {
    var hi = st.dir === "hi", top = st.top || [], tn = Math.max(1, st.tn || 1);
    if (top.length) {
      var worst = top[top.length - 1][0];
      if (hi ? v >= worst - EPS : v <= worst + EPS) return top.filter(function (r) { return hi ? r[0] > v + EPS : r[0] < v - EPS; }).length / tn;
    }
    var P = [0, .1, .2, .3, .4, .5, .6, .7, .8, .9, .95, .98], D = st.dist || [], pts = [];
    D.forEach(function (x, i) { if (x != null) pts.push([x, P[i]]); });
    if (top.length) pts.push([top[top.length - 1][0], hi ? 1 - top.length / tn : top.length / tn]);
    pts.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
    if (!pts.length) return 0.5;
    var F;                                                  // share of seasons at or below v
    if (v <= pts[0][0]) F = pts[0][1];
    else if (v >= pts[pts.length - 1][0]) F = pts[pts.length - 1][1];
    else for (var i = 1; i < pts.length; i++) if (v <= pts[i][0]) { var a = pts[i - 1], b = pts[i]; F = b[0] === a[0] ? b[1] : a[1] + (b[1] - a[1]) * (v - a[0]) / (b[0] - a[0]); break; }
    return hi ? 1 - F : F;
  }
  /* how special the run is: "nines" of the best chaser's value (0.99 = 2, 0.999 = 3), plus a nudge for headline stats and against shame stats */
  function markScore(st, ch, lead) {
    var tn = Math.max(1, st.tn || 1), best = -1;
    (ch.length ? ch : lead ? [lead] : []).forEach(function (c) {
      if (c.now == null) return;
      var z = -Math.log(Math.max(fracBetter(st, c.now), 0.5 / tn)) / Math.LN10;
      if (z > best) best = z;
    });
    return (best < 0 ? 0 : best) + 0.6 * (st.tier || 0);
  }

  /* one mark for the chosen run of seasons: the record, who holds it, and who is chasing it */
  /* What it takes to beat the mark: for every number of extra opportunities (AB / PA / outs) from the fewest that could do it up a few more, the
     fewest successes (or most allowed) that still beats it. Built from the season components shipped with each rate mark; a player short of the
     qualifying minimum can only reach it at a volume that also qualifies him. */
  var NEED = {
    avg: { sn: "AVG", u: "AB", num: function (k) { return k.h; }, den: function (k) { return k.ab; }, max: 1, w: "H" },
    obp: { sn: "OBP", u: "PA", num: function (k) { return k.h + k.bb; }, den: function (k) { return k.ab + k.bb + k.sf; }, max: 1, w: "on base" },
    slg: { sn: "SLG", u: "AB", num: function (k) { return k.tb; }, den: function (k) { return k.ab; }, max: 4, w: "TB" },
    kpct: { sn: "K%", u: "PA", num: function (k) { return k.k; }, den: function (k) { return k.pa; }, max: 1, w: "K" },
    bbpct: { sn: "BB%", u: "PA", num: function (k) { return k.bb; }, den: function (k) { return k.pa; }, max: 1, w: "BB" },
    wpct: { sn: "W%", u: "G", num: function (k) { return k.w; }, den: function (k) { return k.w + k.l; }, max: 1, w: "W", g: 1 },
    er6: { sn: "ER6", p: 1, scale: 18, num: function (k) { return k.er; }, w: "ER" },
    k6: { sn: "K/6", p: 1, scale: 18, num: function (k) { return k.k; }, max: 1, w: "K" },
    bb6: { sn: "BB/6", p: 1, scale: 18, num: function (k) { return k.bb; }, w: "BB" },
    hr6: { sn: "HR/6", p: 1, scale: 18, num: function (k) { return k.hr; }, w: "HR" },
    whip: { sn: "WHIP", p: 1, scale: 3, num: function (k) { return k.h + k.bb; }, w: "baserunners" },
    ops: { sn: "OPS", ops: 1, u: "PA", w: "TB+OB" },
    dpa: { avgd: 1, u: "PA", nm: "DPA" },
    dbf: { avgd: 1, u: "BF", pit: 1, nm: "DBF" },
    kbb: { kbb: 1 }
  };
  function ipText(o) { return Math.floor(o / 3) + "." + (o % 3) + " IP"; }
  /* mode "beat": what it takes to go past rec. mode "hold": the least a player who holds the mark can do and still keep it (strictly past rec for a new
     record, level with it for a tie). Rows run over extra opportunities; one row is the expected volume for the rest of the season (the median of the
     simulated finishes where he plays, else his pace per team game times the games left). */
  function needFor(st, c, rec, mode) {
    var d = NEED[st.key], k = c.comp, hold = mode === "hold";
    if (!d || !k || rec == null || D.remaining <= 0) return null;
    var lo = st.dir === "lo", scale = d.scale || 1, team = c.id == null, num = 0, den = 0, have = d.p ? k.outs : (k.pa || k.g || 0), strict = !hold || c.status === "set";
    if (d.num) { num = d.num(k); den = d.p ? k.outs : d.den(k); }
    var qmin = hold ? 0 : Math.max(0, (c.nq || 0) - have);
    if (d.pit && !hold) qmin = Math.ceil(Math.max(0, (c.nq || 0) - (k.outs || 0)) * 1.35);       // a pitcher's batters faced run about a third above his outs
    var cap = d.g ? D.remaining : team ? (d.p ? 700 : 320) : d.p ? 90 : d.avgd ? 40 : 30 * Math.max(1, D.remaining), n0 = Math.max(1, qmin);
    if (d.kbb) {                                                   // K/BB: no fixed volume, so by how many walks he may still allow
      var rows0 = [], qo = Math.max(0, (c.nq || 0) - (k.outs || 0)), firstY = null;
      for (var y = 0; y <= 4; y++) {
        var x0 = Math.max(0, Math.floor(rec * (k.bb + y) - k.k + (strict ? 1e-9 : -1e-9)) + (strict ? 1 : 1));
        if (!strict) x0 = Math.max(0, Math.ceil(rec * (k.bb + y) - k.k - 1e-9));
        if (firstY == null && x0 >= 1) firstY = y;
        rows0.push({ x: x0, u: y + " BB", t: x0 + " K" + (hold ? "" : " (needs " + ipText(Math.max(x0, qo)) + " or more)"), rate: "" });
      }
      var o0 = { mode: mode, rows: rows0, h1: "BB allowed", h2: hold ? "Needs at least" : "Needs", h3: "" };
      if (hold) { if (firstY == null) return null; o0.line = "To lose: " + firstY + " BB, 0 K"; o0.note = "Safe through " + Math.max(0, firstY - 1) + " BB"; }
      else o0.line = "To beat: " + rows0[0].x + " K, no walks";
      return o0;
    }
    var bpf = k.h > 0 && k.tb != null ? k.tb / k.h : 1.5, wr = k.pa ? (k.bb || 0) / k.pa : 0;      // OPS stretch: his own walk rate and bases per hit
    function opsAt(x, n) { var bbn = wr * n, abn = n - bbn; return (k.h + k.bb + x + bbn) / (k.ab + k.bb + k.sf + n) + (k.tb + bpf * x) / (k.ab + abn); }
    function at(n) {                                   // the successes needed (hi) / allowed (lo) over n more opportunities, or null when it cannot be done
      var x;
      if (d.ops) {                                     // hits needed at his usual walk rate and power
        var maxh = Math.floor(n * (1 - wr) + 1e-9);
        for (x = 0; x <= maxh; x++) { var v = opsAt(x, n); if (strict ? v > rec + 1e-9 : v >= rec - 1e-9) return x; }
        return null;
      }
      if (d.avgd) {                                    // average pitch-swing difference over the next n, as a whole-number line
        var yy = (rec * (k.dn + n) - k.ds) / n;
        if (lo) { var T = Math.floor(yy + 1e-9); return T >= 1 ? T : null; }
        var T2 = Math.ceil(yy - 1e-9); return T2 < 500 ? Math.max(0, T2) : null;
      }
      var t = rec * (den + n) / scale - num;
      if (hold) {                                      // fewest he can get (hi) / most he can allow (lo) and still hold it
        if (lo) { x = strict ? Math.ceil(t - 1e-9) - 1 : Math.floor(t + 1e-9); return x >= 0 ? x : null; }
        x = strict ? Math.floor(t + 1e-9) + 1 : Math.ceil(t - 1e-9);
        return Math.max(0, x);
      }
      x = lo ? Math.ceil(t - 1e-9) - 1 : Math.floor(t + 1e-9) + 1;
      if (!lo) x = Math.max(0, x);
      return (lo ? x >= 0 : x <= n * (d.max || 99)) ? x : null;
    }
    var ev = c.ev || null, vol = d.g ? 1 : d.p ? k.outs : d.avgd ? k.dn : d.u === "AB" ? k.ab : k.pa, tg = Math.max(1, D.regular_games - D.remaining);
    var nExp = ev ? (d.g ? ev.g : d.p ? ev.outs : d.avgd ? ev.dn : d.u === "AB" ? ev.ab : ev.pa) : null;
    if (!nExp) nExp = (d.g ? 1 : (vol || 0) / tg) * D.remaining;
    nExp = Math.max(1, Math.round(nExp));
    var first = null, n;
    if (hold) {
      if (lo && !d.avgd) { for (n = 1; n <= cap; n++) { var la = at(n); if (la == null) break; if (la === 0) first = n; } }      // the longest stretch in which one is enough to lose it
      else { for (n = 1; n <= cap; n++) { var hx = at(n); if (hx != null && (d.avgd ? true : hx >= 1)) { first = n; break; } } }
      if (first == null) return null;                                   // nothing in the rest of the season can take it from him
    } else {
      for (n = n0; n <= cap; n++) { if (at(n) != null) { first = n; break; } }
      if (first == null) return null;
    }
    var ns = [], step = team ? (d.p ? 9 : d.g ? 1 : 10) : 1, from = first;
    if (hold && lo && !d.avgd) from = first + 1;
    if (d.p) { for (var m = Math.ceil(from / 3) * 3; ns.length < 5 && m <= cap + 24; m += (team ? 9 : 3)) ns.push(m); }
    else { for (var jx = from; ns.length < 5 && jx <= cap; jx += step) ns.push(jx); }
    if (ns.indexOf(nExp) < 0 && (hold || nExp >= n0)) ns.push(nExp);      // an expected volume that would leave him short of the qualifying minimum is not a way to the record
    ns.sort(function (a, b) { return a - b; });
    var sgn = lo ? "<" : ">";
    function sOf(n, x) { return Math.ceil(x * (1 + bpf) + wr * n - 1e-9); }      // OPS as one number: total bases plus times on base over the stretch, at his usual mix
    function txt(n, x) {
      if (d.ops) return sOf(n, x) + " TB+OB in " + n + " PA";
      if (d.avgd) return d.nm + " " + sgn + " " + x;
      if (d.p) return (lo ? (x === 0 ? "no " : "at most " + x + " ") : x + " ") + (x === 1 && d.w === "baserunners" ? "baserunner" : d.w) + " in " + ipText(n);
      return (lo ? "at most " + x + " " : x + " ") + d.w + " in " + n + " " + d.u;
    }
    function rate(n, x) {
      if (d.ops) { var bbn = wr * n, abn = n - bbn; return abn > 0 ? fmt("ops", (x + bbn) / n + bpf * x / abn) : ""; }
      if (!d.num) return "";
      return fmt(st.key, d.p ? x * scale / n : x / n);
    }
    var rows = ns.map(function (n) { var x = at(n); return { n: n, x: x, t: txt(n, x), u: d.p ? ipText(n) : n + " " + d.u, e: n === nExp, rate: x == null ? "" : rate(n, x) }; }).filter(function (r) { return r.x != null; });
    if (!rows.length) return null;
    var f0 = rows[0], short = qmin > 0 && first === n0, uw = d.p ? ipText(f0.n) : f0.n + " " + d.u;
    var o = { mode: mode, rows: rows, h1: "More " + (d.p ? "IP" : d.u), h2: d.avgd ? (hold ? "Must stay" : "Needs") : hold ? (lo ? "Can allow" : "Needs at least") : lo ? "Can allow" : "Needs", h3: d.num || d.ops ? d.sn : "" };
    if (d.ops) o.note = "total bases plus times on base, at his usual mix";
    if (hold) {
      var tw = d.p ? ipText(first) : first + " " + d.u, who = d.avgd ? null : d.w.replace(/s$/, "");
      if (d.avgd) { var fx = rows[0].x; o.line = "To lose: " + d.nm + " " + (lo ? ">" : "<") + " " + fx + " over " + tw; o.note = (first > 1 ? "Safe through " + (first - 1) + " " + d.u + ". " : "") + "Keep " + d.nm + " " + sgn + " the line shown"; }
      else if (lo) { o.line = "To lose: 1 " + who + " in " + tw; o.note = "Any one " + who + " in the first " + tw + " loses it"; }
      else if (d.ops) { o.line = "To lose: under " + sOf(first, rows[0].x) + " TB+OB in " + tw; if (first > 1) o.note = "Safe through " + (first - 1) + " " + d.u; }
      else { o.line = "To lose: 0 " + d.w + " in " + tw; if (first > 1) o.note = "Safe through " + (first - 1) + " " + d.u; }
    } else if (d.avgd) o.line = "To beat: " + d.nm + " " + sgn + " " + f0.x + " over " + uw + (short ? " (to qualify)" : "");
    else o.line = "To beat: " + f0.t + (short ? " (to qualify)" : "");
    return o;
  }
  function derive(st) {
    var hist = st.hist.filter(function (h) { return h[0] >= state.lo && h[0] <= state.hi; });
    if (!hist.length) return null;
    var best = hist[0][1];
    hist.forEach(function (h) { if (st.dir === "hi" ? h[1] > best : h[1] < best) best = h[1]; });
    if ((st.dir === "lo" && best === 0) || (st.dir === "hi" && !st.rate && best <= 1)) return null;
    var seas = hist.filter(function (h) { return same(h[1], best); }).sort(function (a, b) { return a[0] - b[0]; });      // oldest season first: whoever got there first heads the list
    var holders = [], n = 0;
    seas.forEach(function (h) { n += h[2]; h[3].slice().sort(function (a, b) { return String(a[1]).toLowerCase() < String(b[1]).toLowerCase() ? -1 : 1; }).forEach(function (x) { holders.push({ s: h[0], x: x }); }); });
    var lead = null;
    st.cands.forEach(function (c) { if (c.now != null && (!lead || (st.dir === "hi" ? c.now > lead.now : c.now < lead.now))) lead = c; });
    var eff = best, set = [];
    if (lead && beats(lead.now, best, st.dir)) {                     // this season already holds the mark
      eff = lead.now;
      set = st.cands.filter(function (c) { return c.now != null && same(c.now, eff); }).map(function (c) {
        var o = Object.assign({}, c, { status: "set", ch: chance(st, c, best), prev: best });
        o.need = st.rate && pending(st) ? needFor(st, o, best, "hold") : null;
        return o;
      });
    }
    var ch = [], leadO = null, all = [];
    st.cands.forEach(function (c) {
      if (set.some(function (x) { return (x.id != null ? x.id === c.id : x.team === c.team) && x.now === c.now; })) return;
      var status = c.now != null && same(c.now, eff) ? "tied" : null;
      var rb = c.rv != null && beats(c.rv, eff, st.dir), rt = c.rv != null && (rb || same(c.rv, eff));
      var gap = c.now == null ? null : (st.dir === "hi" ? eff - c.now : c.now - eff);
      var need = !st.rate ? null : status === "tied" ? (pending(st) ? needFor(st, Object.assign({ status: "tied" }, c), eff, "hold") : null) : !(c.now != null && beats(c.now, eff, st.dir)) ? needFor(st, c, eff, "beat") : null;      // a table by volume, not one guess at how many AB/PA are left
      var chn = chance(st, c, eff);
      var calc = st.rate ? (c.block || (need && (!chn || chn.brk >= 0.01) && need.line) || null) : null;      // the row's line only when it is a real chance; the pop-up always has the full table
      var o = Object.assign({}, c, { status: status, rb: rb, rt: rt, gap: gap, calc: calc, need: need });
      o.ch = chn;
      all.push(o);
      if (c.now != null && (!leadO || (st.dir === "hi" ? c.now > leadO.now : c.now < leadO.now))) leadO = o;
      if (status || rb || rt || (o.ch && (o.ch.brk >= 0.01 || o.ch.tie >= 0.01))) ch.push(o);
    });
    var nameOf = function (c) { return String(c.name || "").toLowerCase(); };
    ch.sort(function (a, b) { return nameOf(a) < nameOf(b) ? -1 : nameOf(a) > nameOf(b) ? 1 : 0; });      // names A-Z within a tie (the later sorts are stable, so the order carries into each group)
    ch.sort(function (a, b) {
      var ra = a.status === "tied" ? 0 : 1, rb2 = b.status === "tied" ? 0 : 1;
      var pa = a.ch ? a.ch.brk + a.ch.tie : -1, pb = b.ch ? b.ch.brk + b.ch.tie : -1;
      return ra - rb2 || (pa >= 0 && pb >= 0 ? pb - pa : 0) || (a.rb ? 0 : 1) - (b.rb ? 0 : 1) || (a.gap == null ? 1e9 : a.gap) - (b.gap == null ? 1e9 : b.gap);
    });
    var pbest = set.length ? 1 : null;                                  // the best chaser's simulated chance to break or tie (set or tied this season = 1)
    all.forEach(function (c) {
      var v = c.status === "tied" ? 1 : c.ch ? c.ch.brk + c.ch.tie : null;
      if (v != null && (pbest == null || v > pbest)) pbest = v;
    });
    var leads = leadO ? st.cands.filter(function (c) { return c.now != null && same(c.now, leadO.now); }).map(function (c) { return Object.assign({}, c, { ch: chance(st, c, eff) }); }).sort(function (a, b) { return nameOf(a) < nameOf(b) ? -1 : 1; }) : [];
    return { st: st, record: best, eff: eff, set: set, holders: holders, n: n, chasers: ch, all: all, lead: leadO, leads: leads, pbest: pbest, score: markScore(st, ch, leadO) };
  }

  /* chances: c.od is [[v, P(the final value is at least as good as v)], ...] from the rest of the season played out many times (records_odds.py) */
  function pAt(od, v, hi) {
    if (!od || !od.length) return null;
    var n = od.length;
    if (hi) {
      if (v <= od[0][0]) return od[0][1];
      if (v > od[n - 1][0]) return 0;
    } else {
      if (v < od[0][0]) return 0;
      if (v >= od[n - 1][0]) return od[n - 1][1];
    }
    for (var i = 1; i < n; i++) {
      if (v <= od[i][0] + 1e-9) {
        var a = od[i - 1], b = od[i], f = b[0] === a[0] ? 1 : (v - a[0]) / (b[0] - a[0]);
        return a[1] + (b[1] - a[1]) * Math.max(0, Math.min(1, f));
      }
    }
    return 0;
  }
  /* {brk, tie}: the chance this chaser finishes past the mark, and exactly on it */
  function chance(st, c, eff) {
    if (!c.od || eff == null) return null;
    var hi = st.dir === "hi", step = st.rate ? 0 : (st.key === "ip" ? 1 / 3 : 1);
    var atEff = pAt(c.od, eff, hi), brk = st.rate ? atEff : pAt(c.od, hi ? eff + step : eff - step, hi);
    if (atEff == null || brk == null) return null;
    return { brk: Math.max(0, brk), tie: st.rate ? 0 : Math.max(0, atEff - brk) };
  }
  function pct(p) { return p >= 0.995 ? ">99%" : p < 0.01 ? "<1%" : Math.round(p * 100) + "%"; }
  function chanceHtml(c) {
    var h = c.ch;
    if (!h) return "";
    var reach = Math.min(1, h.brk + h.tie);       // to tie = to reach the mark at all (tie or better); to beat = to go past it. A tie only means something on a counting mark, and only when it is a real chance
    var txt = h.tie >= 0.02 ? pct(reach) + " tie" + (h.brk >= 0.01 ? " \u00b7 " + pct(h.brk) + " beat" : "") : pct(h.brk) + " beat";
    var tip = "Simulated chance to finish past the mark: " + pct(h.brk) + (h.tie >= 0.02 ? "; to finish level with it or better: " + pct(reach) : "") + ". From the rest of the season played out " + (D.odds ? D.odds.n.toLocaleString() : "many") + " times with the real lineups and pitchers." + (c.pu != null ? " Lineups for the next game are not set, so this is the chance if they play: about " + Math.round(c.pu * 100) + "% of the simulated finishes have them playing." : "");
    return '<span class="chance" title="' + esc(tip) + '">' + esc(txt) + "</span>";
  }

  /* a mark already set or tied this season that can still slip (a rate, a fewest-type mark, run differential): the simulated chance it is still there at the end */
  function holdHtml(st, c, word) {
    if (!c || !c.ch || D.remaining <= 0) return "";
    var set = c.status === "set";
    if (!set && !pending(st)) {                              // a tied counting mark cannot be lost; the question is whether it gets beaten
      var pb0 = c.ch.brk;                                     // like every other chance on the page: if he plays, until the lineups are set
      return '<span class="chance hold" title="' + esc("Simulated chance of finishing past the record, from the rest of the season played out " + (D.odds ? D.odds.n.toLocaleString() : "many") + " times.") + '">' + esc(pct(pb0)) + " beat</span>";
    }
    if (!pending(st)) return "";
    var p = Math.min(1, set ? c.ch.brk : c.ch.brk + c.ch.tie);      // a new mark: still better than the old record at the end; a tie: still at least level with it
    if (c.pu != null) p = 1 - c.pu + c.pu * p;                // the chance is read "if he plays"; if he does not, the mark just stays
    var tip = "Simulated chance this is " + (set ? "still a record (better than the previous mark of " + fmt(st.key, c.prev) + ")" : "still at least tied with the record") + " when the season ends, from the rest of the season played out " + (D.odds ? D.odds.n.toLocaleString() : "many") + " times: " + pct(p) + ".";
    var txt = pct(p) + " hold";
    if (!set) {                                              // tied right now: also the chance of going past the record by the end
      var pb = c.ch.brk;                                      // the beat figure is "if he plays" like the other chips; the hold figure above already allows for him not playing
      if (st.dir === "lo" && !st.rate) pb = 0;                // a fewest-of count already level with the record can only go up from here, never below it
      txt += " \u00b7 " + pct(pb) + " beat";
      tip += " The second figure is the chance of finishing past the record.";
    }
    return '<span class="chance hold" title="' + esc(tip) + '">' + esc(txt) + "</span>";
  }

  var LO_DEFAULT = { er6: 1, whip: 1, bb6: 1, h6: 1, hr6: 1, dpa: 1 };
  function label(st) { var dflt = LO_DEFAULT[st.key] ? "lo" : "hi"; return esc(tc(st.label.replace(/ \((batting|pitching)\)$/i, ""))) + (st.dir !== dflt ? " <small>" + esc(tc(st.dw)) + "</small>" : ""); }
  function logo(ab) {
    var u = D.logos && D.logos[ab];
    return u ? '<img class="lg" src="' + BASE + esc(u) + '" alt="' + esc(ab) + '" title="' + esc(ab) + '">' : '<span class="ab">' + esc(ab) + "</span>";
  }
  /* a player or team on one line: logo, name, and (for past holders) the season */
  function whoLine(scope, x, season, o) {
    o = o || {};
    var tm = isTeam(scope), nm, ab, extra = "";
    if (scope === "fteam" && season == null) return "";            // this season's team is the franchise already named in the heading
    if (season != null) {                      // [id, name, team] or [team, name, players] from the history
      if (tm) { ab = x[0]; nm = esc(x[1]); if (scope === "rookieteam" && x[2]) extra = " (" + x[2] + ")"; }
      else { ab = x[2]; nm = '<a href="' + BASE + '?player=' + x[0] + '" data-open-player="' + x[0] + '" data-open-player-name="' + esc(x[1]) + '">' + esc(x[1]) + "</a>"; }
    } else if (tm) { ab = x.team; nm = esc(x.name); if (scope === "rookieteam" && x.players) extra = " (" + x.players + ")"; }
    else { ab = x.team; nm = '<a href="' + BASE + '?player=' + x.id + '" data-open-player="' + x.id + '" data-open-player-name="' + esc(x.name) + '">' + esc(x.name) + "</a>"; }
    var tail = o.tail != null ? o.tail : season != null && !o.notail ? seasonTag(season) : "";
    var ast = season == null && x.qf === false ? '<span class="ast" title="Qualifies on the games played so far, but would fall short of the ' + D.regular_games + '-game minimum if ' + (tm ? "the team's rookies" : "they") + ' stopped playing">&dagger;</span>' : "";
    var nqm = season == null && !tm && x.q === false && x.raw != null ? '<sup class="nq" title="Not qualified yet: the value is shown as it stands, not ranked">NQ</sup>' : "";
    return '<div class="who">' + logo(ab) + '<span class="nmx">' + nm + esc(extra) + ast + nqm + "</span>" + tail + "</div>";
  }
  /* "S7", or "S2*" when that season was not the usual length */
  function oddSeason(season) {          // why a season is starred: a different number of games, or (League marks only) of teams
    var g = D.season_games[String(season)], t = (D.season_teams || {})[String(season)], bits = [];
    if (g && g !== D.regular_games) bits.push(g + "-game season");
    if (state.scope === "league" && t && t !== (D.season_teams || {})[String(D.season)]) bits.push(t + "-team league");
    return bits.join(", ");
  }
  function seasonTag(season, cls) {
    var odd = oddSeason(season);
    return '<span class="s' + (cls ? " " + cls : "") + '"' + (odd ? ' title="' + odd + '"' : "") + ">S" + season + (odd ? "*" : "") + "</span>";
  }
  /* record holders: every season that shares the mark, plus anyone who has tied or set it this season */
  /* "Loses it with 0 H in the next 12 AB": under the holder of a pending rate mark, unless it is all but safe anyway */
  function holdLine(st, c) {
    if (!c.need || !c.need.line || !c.ch) return "";
    var p = Math.min(1, c.status === "set" ? c.ch.brk : c.ch.brk + c.ch.tie);
    if (c.pu != null) p = 1 - c.pu + c.pu * p;
    return p >= 0.99 ? "" : '<div class="calc">' + esc(c.need.line) + "</div>";
  }
  function holdersHtml(m, scope) {
    var st = m.st, sc2 = scope === "fteam" ? "team" : scope, cur = seasonTag(D.season, "cur"), h = "";
    if (m.set.length) {
      // the new mark first, then the one it replaced, listed the same way (logo, name, season)
      h = m.set.map(function (c) { return whoLine(sc2, c, null, { tail: holdHtml(st, c, "record") + cur }); }).join("") +
        '<div class="prevh">Previous record &middot; ' + esc(fmt(st.key, m.record)) + "</div>" +
        '<div class="prevrows">' + m.holders.map(function (x) { return whoLine(scope, x.x, x.s); }).join("") + "</div>";
      return h + m.set.map(function (c) { return holdLine(st, c); }).join("");
    }
    h = m.holders.map(function (x) { return whoLine(scope, x.x, x.s); }).join("");
    m.chasers.filter(function (c) { return c.status === "tied"; }).forEach(function (c) { h += whoLine(sc2, c, null, { tail: holdHtml(st, c, "tie") + cur }) + holdLine(st, c); });
    return h;
  }
  function needText(st, c) { return st.rate && c.calc ? esc(c.calc) : ""; }
  /* chasers on the same current mark share one line: the mark on the left, the players to its right */
  function groupChasers(m) {
    var groups = [], idx = {};
    m.chasers.forEach(function (c) {
      if (c.status === "tied") return;                       // already listed with the holders
      var k = [c.now, c.raw, c.q, needText(m.st, c)].join("|");
      if (idx[k] == null) { idx[k] = groups.length; groups.push({ c: c, all: [] }); }
      groups[idx[k]].all.push(c);
    });
    return groups;
  }
  function groupHtml(m, g, scope) {
    var st = m.st, c = g.c, need = needText(st, c);
    return '<div class="cg"><div class="cv">' + (c.now != null ? esc(fmt(st.key, c.now)) : c.raw != null ? '<span class="rawv">' + esc(fmt(st.key, c.raw)) + "</span>" : "-") + "</div><div class=\"cn\">" +
      g.all.slice(0, 6).map(function (x) { return whoLine(scope, x, null, x.ch ? { tail: chanceHtml(x) } : null); }).join("") +
      (g.all.length > 6 ? '<div class="none">+' + (g.all.length - 6) + " more</div>" : "") +
      (need ? '<div class="calc">' + need + "</div>" : "") + "</div></div>";
  }
  /* A franchise's own team-season mark: the franchise is known, so the row is the record, the season(s) it was set, and where this season stands among the franchise's own */
  /* A mark is only locked in when it can't be undone: a counting stat where more is better only goes up (run differential is the exception: a loss lowers it). Fewest-type marks and rates can still move on the last game. */
  function pending(st) { return D.remaining > 0 && !(st.dir === "hi" && !st.rate && st.key !== "diff"); }
  function frKey() { return state.scope === "league" ? "LG" : state.fr; }
  function frInfo() { return state.scope === "league" ? { abbr: "LG", name: "League" } : (D.franchises.filter(function (f) { return f.abbr === state.fr; })[0] || {}); }
  function fteamRank(m) {
    var st = m.st, c = st.cands[0] || null, now = c && c.now != null ? c.now : null;
    var rows = st.top.filter(function (r) { return r[1] >= state.lo && r[1] <= state.hi; });
    var rank = null, total = rows.length + (now != null ? 1 : 0);
    if (now != null) rank = 1 + rows.filter(function (r) { return beats(r[0], now, st.dir); }).length;
    return { now: now, rank: rank, total: total };
  }
  function fteamRow(m) {
    var st = m.st, fr = fteamRank(m), cur = frInfo();
    function sin(x) {
      var odd = oddSeason(x.s), nm = x.x[1];
      return '<div class="who"><span class="sin"' + (odd ? ' title="' + odd + '"' : "") + ">S" + x.s + (odd ? "*" : "") + "</span>" + (nm && nm !== cur.name ? '<span class="was">' + esc(nm) + "</span>" : "") + "</div>";
    }
    var tied = m.chasers.some(function (c) { return c.status === "tied"; }), curSin = '<div class="who"><span class="sin cur">S' + D.season + "</span></div>", held;
    var hl0 = m.set.length ? holdLine(st, m.set[0]) : "";
    if (m.set.length) held = curSin + hl0 + '<div class="prevh">Previous record &middot; ' + esc(fmt(st.key, m.record)) + '</div><div class="prevrows">' + m.holders.map(sin).join("") + "</div>";
    else held = m.holders.map(sin).join("") + (tied ? curSin : "");
    if (tied && !m.set.length) held += holdLine(st, m.chasers.filter(function (c) { return c.status === "tied"; })[0]);
    var hc = m.set.length ? holdHtml(st, m.set[0], "record") : tied ? holdHtml(st, m.chasers.filter(function (c) { return c.status === "tied"; })[0], "tie") : "";
    var fc = st.cands[0] && !m.set.length && !tied ? chance(st, st.cands[0], m.eff) : null;
    if (fc) hc = chanceHtml({ ch: fc });
    var status = m.set.length || tied ? hc : (fr.rank != null ? '<span class="rk">#' + fr.rank + " of " + fr.total + "</span>" : "") + hc;
    var now = '<div class="cg"><div class="cv">' + (fr.now != null ? esc(fmt(st.key, fr.now)) : "-") + '</div><div class="cn"><div class="calc">' + status + "</div></div></div>";
    REG.push(m); m.kind = "fteam";
    return '<div class="rec ft' + (m.set.length || tied ? " hot" : "") + '" tabindex="0" role="button" data-i="' + (REG.length - 1) + '"><div class="st"><div class="stn">' + label(st) + '</div>' +
      (m.set.length ? '<div class="hotag">' + (pending(st) ? "Pending record" : "New record") + "</div>" : tied ? '<div class="hotag">' + (pending(st) ? "Pending tie" : "Tied") + "</div>" : "") + '<div class="rv' + (m.set.length ? (pending(st) ? " pend" : " new") : "") + '">' + esc(fmt(st.key, m.eff)) + '</div></div><div class="hd">' + held + '</div><div class="ch">' + now + "</div></div>";
  }
  function recHtml(m, scope) {
    if (scope === "fteam") return fteamRow(m);
    var st = m.st, ch;
    var gs = m.chasers.length ? groupChasers(m) : [];
    if (gs.length) ch = gs.slice(0, 5).map(function (g) { return groupHtml(m, g, scope); }).join("");
    else if (m.chasers.length) ch = '<span class="none">Tied this season</span>';
    else if (m.lead) ch = '<div class="cg"><div class="cv">' + esc(fmt(st.key, m.lead.now)) + '</div><div class="cn">' + m.leads.slice(0, 6).map(function (x) { return whoLine(scope, x, null, x.ch ? { tail: chanceHtml(x) } : null); }).join("") + (m.leads.length > 6 ? '<div class="none">+' + (m.leads.length - 6) + " more</div>" : "") + "</div></div>";
    else ch = '<span class="none">No qualifier yet.</span>';
    REG.push(m); m.kind = scope;
    var hot = m.set.length ? "set" : m.chasers.some(function (c) { return c.status === "tied"; }) ? "tied" : "";
    return '<div class="rec' + (hot ? " hot" : "") + '" tabindex="0" role="button" data-i="' + (REG.length - 1) + '"><div class="st"><div class="stn">' + label(st) + '</div>' + (hot ? '<div class="hotag">' + (hot === "set" ? (pending(st) ? "Pending record" : "New record") : (pending(st) ? "Pending tie" : "Tied")) + "</div>" : "") + '<div class="rv' + (m.set.length ? (pending(st) ? " pend" : " new") : "") + '">' + esc(fmt(st.key, m.eff)) +
      '</div></div><div class="hd">' + holdersHtml(m, scope) + '</div><div class="ch">' + ch + "</div></div>";
  }

  function titleOf(e) {
    var scl = e.kind === "rookie" ? "Rookie " : e.kind === "fteam" && e.st.fr === "LG" ? "League " : (e.kind === "team" || e.kind === "fteam") && !/^Team /.test(e.st.label) ? "Team " : e.kind === "rookieteam" ? "Rookie Team " : "";
    var dflt = LO_DEFAULT[e.st.key] ? "lo" : "hi";
    return scl + tc(e.st.label) + (e.st.dir !== dflt ? " (" + tc(e.st.dw) + ")" : "");
  }
  /* [entry, chaser] pairs -> one item per mark and current value */
  function bundle(items) {
    var out = [], idx = {};
    items.forEach(function (x) {
      var k = x[0].kind + "|" + x[0].sd.id + "|" + x[0].st.key + "|" + x[0].st.dir + "|" + x[1].now;
      if (idx[k] == null) { idx[k] = out.length; out.push([x[0], []]); }
      out[idx[k]][1].push(x[1]);
    });
    return out;
  }
  function renderHero(ents) {
    var set = [], tie = [];
    ents.forEach(function (e) {
      e.m.set.forEach(function (c) { set.push([e, c]); });
      e.m.chasers.forEach(function (c) { if (c.status === "tied") tie.push([e, c]); });
    });
    function chips(items, cls) {
      return bundle(items).map(function (x) {
        var e = x[0], l = x[1];
        return '<span class="chip ' + cls + '"><b>' + esc(titleOf(e)) + "</b> " + esc(fmt(e.st.key, l[0].now)) + ' <span class="cw">' +
          l.slice(0, 3).map(function (c) { return esc(c.name); }).join(", ") + (l.length > 3 ? " +" + (l.length - 3) : "") + "</span></span>";
      }).join("");
    }
    $("hero").innerHTML = (set.length ? '<div class="hrow"><span class="hl2">Broken this season</span>' + chips(set, "set") + "</div>" : "") +
      (tie.length ? '<div class="hrow"><span class="hl2">Tied this season</span>' + chips(tie, "tie") + "</div>" : "");
  }

  /* 2 = set or tied this season, 1 = someone in range, 0 = the rest (the sort is stable, so within a group the more special run comes first - see markScore) */
  function heat(m) { return m.set.length || m.chasers.some(function (c) { return c.status === "tied"; }) ? 2 : m.chasers.length ? 1 : 0; }
  /* the single Team list, split by what the mark measures */
  var TEAM_PIT = { csc: 1, ra: 1, pk: 1, pbb: 1, ph: 1, phr: 1, per: 1, pdp: 1, er6: 1, whip: 1, sho_p: 1 }, TEAM_RES = { w: 1, l: 1, wpct: 1, diff: 1 };
  function splitTeam(sd, pre) {
    return [["Batting", function (k) { return !TEAM_PIT[k] && !TEAM_RES[k]; }], ["Pitching", function (k) { return !!TEAM_PIT[k]; }], ["Results", function (k) { return !!TEAM_RES[k]; }]].map(function (g) {
      return { id: "t", label: (pre || "") + g[0], stats: sd.stats.filter(function (st) { return g[1](st.key); }) };
    });
  }
  function render() {
    [].forEach.call($("segScope").children, function (b) { b.classList.toggle("on", b.dataset.v === state.scope); });
    $("frWrap").hidden = state.scope !== "franchise";
    $("rtnote").hidden = state.scope !== "rookieteam" && state.scope !== "*";
    $("lgnote").hidden = state.scope !== "league";
    var html = "", ents = [];
    REG = [];
    D.scopes.forEach(function (sc) {
      var lg = state.scope === "league";
      if (sc.id === "franchise" ? state.scope !== "franchise" && !lg : (state.scope !== "*" && sc.id !== state.scope)) return;
      (sc.id === "team" ? splitTeam(sc.sides[0]) : sc.id === "franchise" ? splitTeam(sc.sides[0], lg ? "League " : "Team ").concat(lg ? [] : sc.sides.slice(1)) : sc.sides).forEach(function (sd) {
        if (lg && !sd.stats.some(function (st) { return st.fr === "LG"; })) return;
        if (sc.id === "franchise") { if (state.side !== "*" && sd.id !== state.side) return; }
        else if (state.side !== "*" && sd.id !== state.side && sc.id !== "team") return;
        var kind = kindOf(sc, sd), ms = [];
        sd.stats.forEach(function (st) {
          if (sc.id === "franchise" && st.fr !== frKey()) return;
          var m = derive(st); if (m) { ms.push(m); ents.push({ sc: sc, sd: sd, st: st, m: m, kind: kind }); }
        });
        var head = sc.id === "franchise" ? frInfo().name : sc.label;
        var indiv = (sc.id === "all" || sc.id === "rookie" || sc.id === "team" || sc.id === "rookieteam" || sc.id === "franchise") && state.scope !== "*";      // Individual / Rookie on their own: Batting / Pitching are the section headers themselves (under "All" the scope names stay, or the sections would be indistinguishable)
        var h2 = indiv ? sd.label : head, h3 = indiv ? "" : sd.label;
        var show = ms.filter(function (m) { return (D.odds ? (!state.minp || (m.pbest != null && m.pbest >= state.minp / 100 - 1e-9)) : heat(m) > 0); }).sort(function (a, b) {
          if (kind === "fteam") { var fa = fteamRank(a), fb = fteamRank(b), ra = fa.rank != null ? (fa.rank - 1) / fa.total : 9, rb = fb.rank != null ? (fb.rank - 1) / fb.total : 9; return heat(b) - heat(a) || ra - rb; }      // franchise team marks: where this season ranks among the franchise's own, best first
          return heat(b) - heat(a) || (b.pbest == null ? -1 : b.pbest) - (a.pbest == null ? -1 : a.pbest) || b.score - a.score;      // set or tied first, then by the best chaser's simulated chance, then how special the run is
        });
        if (!show.length) {
          html += '<section class="sc"><h2>' + esc(h2) + "</h2><h3>" + esc(h3 + (h3 ? " &middot; " : "") + "none in range").replace(/&amp;middot;/g, "&middot;") + "</h3></section>";
          return;
        }
        html += '<section class="sc"><h2>' + esc(h2) + "</h2>" + (h3 ? "<h3>" + esc(h3) + "</h3>" : "") + '<div class="rhd"><span>Record</span><span>' + (kind === "fteam" ? "Set in" : "Held by") + "</span><span>" + (kind === "fteam" ? "This season" : "In the hunt") + "</span></div>" +
          show.map(function (m) { return recHtml(m, kind); }).join("") + "</section>";
      });
    });
    $("out").innerHTML = html;
    $("hero").innerHTML = "";
  }

  /* the pop-up's "what it takes": one small table per chaser, volumes from the fewest that could do it */
  function nbGap(st, eff, c) { var v = c.now != null ? c.now : c.raw; return v == null ? 1e9 : Math.abs(v - eff); }
  function needTable(st, c) {
    var nd = c.need, nq = c.now == null && c.raw != null ? '<sup class="nq" title="Not qualified yet: the value is shown as it stands, not ranked">NQ</sup>' : "";
    var val = c.now != null ? esc(fmt(st.key, c.now)) : c.raw != null ? '<span class="rawv">' + esc(fmt(st.key, c.raw)) + "</span>" : "";
    var trim = nd.mode === "hold" ? function (t) { return t; } : function (t) { return t; };
    return '<div class="nb"><div class="nbh">' + esc(c.name || c.team) + nq + (val ? " &middot; " + val : "") + '</div><div class="nbr nbhd' + (nd.h3 ? "" : " n2") + '"><span>' + nd.h1 + "</span><span>" + nd.h2 + "</span>" + (nd.h3 ? "<span>" + nd.h3 + "</span>" : "") + "</div>" +
      (nd.note ? '<div class="nbr nbn n2"><span></span><span>' + esc(nd.note) + "</span></div>" : "") +
      nd.rows.map(function (r) {
        return '<div class="nbr' + (r.e ? " nbe" : "") + (nd.h3 ? "" : " n2") + '"><span>' + esc(r.u) + (r.e ? " <i title=\"Expected volume over the rest of the season, at his pace\">exp</i>" : "") + "</span><span>" + esc(trim(r.t).replace(/ in [0-9.]+ [A-Za-z]+$/, "")) + "</span>" + (nd.h3 ? "<span>" + esc(r.rate) + "</span>" : "") + "</div>";
      }).join("") + "</div>";
  }
  /* the pop-up's "what it takes": small tables, one per chaser (to beat) and one per holder of a pending mark (to hold) */
  function needBlock(m) {
    var st = m.st, out = "";
    if (!st.rate) return "";
    var hold = m.set.concat((m.all || []).filter(function (c) { return c.status === "tied"; })).filter(function (c) { return c.need; }).slice(0, 4);
    var list = (m.all || []).filter(function (c) { return c.need && c.status !== "tied"; }).sort(function (a, b) { return (b.ch ? b.ch.brk : -1) - (a.ch ? a.ch.brk : -1) || nbGap(st, m.eff, a) - nbGap(st, m.eff, b); }).slice(0, 4);      // every chaser with a table: best simulated chance first, then nearest to the mark
    if (hold.length) out += '<div class="need"><h4>What it takes to hold ' + esc(fmt(st.key, m.set.length ? m.set[0].now : m.eff)) + '</h4><div class="nbg">' + hold.map(function (c) { return needTable(st, c); }).join("") + "</div></div>";
    if (list.length) out += '<div class="need"><h4>What it takes to beat ' + esc(fmt(st.key, m.eff)) + '</h4><div class="nbg">' + list.map(function (c) { return needTable(st, c); }).join("") + "</div></div>";
    return out;
  }
  /* click a record: the top 10 single seasons ever (every season for a franchise's team marks), this season's runners slotted in */
  function openMod(m) {
    var st = m.st, scope = m.kind, tm = isTeam(scope), all = scope === "fteam", N = 10;
    var rows = st.top.filter(function (r) { return r[1] >= state.lo && r[1] <= state.hi; }).map(function (r) { return { v: r[0], s: r[1], h: r[2] }; });
    st.cands.forEach(function (c) { if (c.now != null) rows.push({ v: c.now, cur: c }); });
    function rowSeason(r) { return r.cur ? D.season : r.s; }
    function rowName(r) { return r.cur ? r.cur.name || "" : (r.h && r.h[1]) || ""; }
    rows.sort(function (a, b) {    // best value first; ties oldest season first (this season last), then alphabetical - same as the list outside the pop-up
      if (!same(a.v, b.v)) return st.dir === "hi" ? b.v - a.v : a.v - b.v;
      return rowSeason(a) - rowSeason(b) || String(rowName(a)).localeCompare(String(rowName(b)));
    });
    var out = [], rank = 0;
    rows.forEach(function (r, i) {
      rank = i > 0 && same(r.v, rows[i - 1].v) ? rank : i + 1; r.rk = rank;
      if (all || rank <= N) out.push(r);
    });
    // Only the best few dozen seasons of all time are stored. The list is provably complete when it is full and its last mark is strictly better
    // than the worst stored season (anything not stored is no better than that); otherwise a season of this range could be missing from the bottom.
    var worst = st.top.length ? st.top[st.top.length - 1][0] : null, lastV = out.length ? out[out.length - 1].v : null;
    var short = !all && st.top.length < st.tn && !(out.length >= N && lastV != null && (st.dir === "hi" ? lastV > worst + EPS : lastV < worst - EPS));
    var chased = {};
    m.chasers.forEach(function (c) { chased[c.id != null ? "i" + c.id : "t" + c.team] = c; });
    var body = out.map(function (r) {
      var who, seas, note = "";
      if (r.cur) {
        var c = r.cur, k = c.id != null ? "i" + c.id : "t" + c.team, ch = chased[k] || null;
        who = whoLine(scope === "fteam" ? "team" : scope, c, null, { tail: "" });
        seas = seasonTag(D.season, "cur");
        if (ch && st.rate && ch.block && ch.status !== "tied") note = esc(ch.block);      // only the "needs 2 rookie pitchers" kind of explanation; this season's row is already highlighted
      } else { who = whoLine(scope, r.h, r.s, { notail: true }); seas = seasonTag(r.s); }
      var tie = rows.filter(function (x) { return x.rk === r.rk; }).length > 1;
      return '<div class="tr' + (r.cur ? " cur" : "") + '"><span class="rk">' + (tie ? "T" : "") + r.rk + '</span><span class="v">' + esc(fmt(st.key, r.v)) + "</span>" + who + seas + (note ? '<span class="nt">' + note + "</span>" : "") + "</div>";
    }).join("");
    var e = { kind: scope, st: st };
    var head = st.fr === "LG" ? "League" : scope === "fteam" || (st.fr && D.franchises) ? ((D.franchises.filter(function (f) { return f.abbr === st.fr; })[0] || {}).name || "") : "";
    $("mdl").innerHTML = '<header><div><h3>' + esc(titleOf(e)) + '</h3><div class="msub">' + (head ? esc(head) + " &middot; " : "") + (all ? "Every season" : "Top " + N + " single seasons") + " &middot; S" + state.lo + " - S" + state.hi + "</div></div><button class=\"x\" id=\"rw-mx\" aria-label=\"Close\">&times;</button></header>" +
      (body || '<div class="empty">No seasons in the selected range.</div>') + needBlock(m) + (short ? '<div class="empty">Only the best ' + st.top.length + ' seasons of all time are stored, so a season or two from this range could be missing from the bottom of this list.</div>' : "");
    var vw = out.reduce(function (n, r) { return Math.max(n, fmt(st.key, r.v).length); }, 1);     // the value column is only as wide as the longest value
    $("mdl").style.setProperty("--vw", (vw * 1.12 + 0.2).toFixed(2) + "ch");
    $("mod").classList.add("on"); $("mx").focus();
  }
  function closeMod() { $("mod").classList.remove("on"); }

  function url() {
    if (!opts.syncUrl) return;
    var u = new URL(location.href), top = D.season - 1;
    if (opts.view) u.searchParams.set("view", opts.view);
    [["scope", "*"]].forEach(function (p) { if (state[p[0]] === p[1]) u.searchParams.delete(P + p[0]); else u.searchParams.set(P + p[0], state[p[0]]); });
    u.searchParams.delete(P + "show");
    if (state.minp === DEF_MINP) u.searchParams.delete(P + "minp"); else u.searchParams.set(P + "minp", state.minp);
    if (state.scope === "franchise" && state.fr) u.searchParams.set(P + "fr", state.fr); else u.searchParams.delete(P + "fr");
    if (state.lo <= 1) u.searchParams.delete(P + "from"); else u.searchParams.set(P + "from", state.lo);
    if (state.hi >= top) u.searchParams.delete(P + "to"); else u.searchParams.set(P + "to", state.hi);
    history.replaceState(null, "", u);
  }
  function paint() {
    var dr = $("dr"), a = dr.querySelector(".dr-a"), b = dr.querySelector(".dr-b"), min = +a.min, max = +a.max, fill = dr.querySelector(".dr-fill");
    // When both knobs sit on the same season, the one on top must be the one that can still move: the left knob at the right end, the right knob at the left end
    var same_ = +a.value === +b.value;
    a.style.zIndex = same_ && +a.value >= (min + max) / 2 ? 3 : 1; b.style.zIndex = 2;
    fill.style.left = ((+a.value - min) / (max - min) * 100) + "%";
    fill.style.right = (100 - (+b.value - min) / (max - min) * 100) + "%";
    $("drv").textContent = "S" + a.value + " - S" + b.value;
  }
  function wire() {
    $("out").addEventListener("click", function (e) {
      if (e.target.closest("a")) return;
      var r = e.target.closest(".rec"); if (r) openMod(REG[+r.dataset.i]);
    });
    $("out").addEventListener("keydown", function (e) {
      if (e.key !== "Enter" && e.key !== " ") return;
      var r = e.target.closest && e.target.closest(".rec"); if (r && e.target === r) { e.preventDefault(); openMod(REG[+r.dataset.i]); }
    });
    $("copy").addEventListener("click", function () {      // the installed app has no address bar, so the view's link has to be copyable
      url();
      var link = location.href, btn = $("copy");
      if (opts.copyLink) { opts.copyLink(link); return; }
      function done(ok) { btn.title = ok ? "Link copied" : "Could not copy the link"; setTimeout(function () { btn.title = "Copy a link to this view"; }, 2000); }
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(link).then(function () { done(true); }, function () { done(false); });
      else done(false);
    });
    $("mod").addEventListener("click", function (e) { if (e.target === $("mod") || e.target.closest("#rw-mx")) closeMod(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeMod(); });
    $("segScope").addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      state.scope = state.scope === b.dataset.v ? "*" : b.dataset.v;      // pressing the lit button again clears it: no scope picked = All
      if (b.dataset.v === "franchise" && !state.fr) state.fr = $("selFr").value;
      url(); render();
    });
    $("selFr").addEventListener("change", function () { state.fr = this.value; url(); render(); });
    $("pm").addEventListener("input", function () { state.minp = +this.value; paintP(); url(); render(); });
    var dr = $("dr"), a = dr.querySelector(".dr-a"), b = dr.querySelector(".dr-b");
    function on(which) {
      return function () {
        var lo = +a.value, hi = +b.value;
        if (lo > hi) { if (which === "a") { lo = hi; a.value = lo; } else { hi = lo; b.value = hi; } }
        state.lo = lo; state.hi = hi; paint(); url(); render();
      };
    }
    a.addEventListener("input", on("a")); b.addEventListener("input", on("b"));
  }
  function paintP() {
    $("pv").textContent = state.minp ? "\u2265 " + state.minp + "%" : "Off"; $("pm").value = state.minp;
    var f = $("pd").querySelector(".dr-fill"); f.style.left = (state.minp / 50 * 100) + "%"; f.style.right = "0%";      // the shaded part is what is kept
  }
  function setup() {
    $("pwrap").hidden = !D.odds;
    if (!D.odds) state.minp = 0;
    paintP();
    $("selFr").innerHTML = D.franchises.map(function (f) { return '<option value="' + esc(f.abbr) + '">' + esc(f.name) + "</option>"; }).join("");
    if (!state.fr || !D.franchises.some(function (f) { return f.abbr === state.fr; })) state.fr = D.franchises[0].abbr;
    $("selFr").value = state.fr;
    var top = D.season - 1, a = $("dr").querySelector(".dr-a"), b = $("dr").querySelector(".dr-b");
    a.max = b.max = top;
    state.lo = Math.min(Math.max(state.lo || 1, 1), top); state.hi = Math.min(Math.max(state.hi || top, state.lo), top);
    a.value = state.lo; b.value = state.hi; paint();
  }

  /* the chances are keyed by player (or team), stat and direction; put them on the marks they belong to */
  function attachOdds(d, o) {
    if (!o || !o.odds || o.season !== d.season) return;
    d.odds = { n: o.n, live: o.live, built_at: o.built_at };
    d.scopes.forEach(function (sc) {
      sc.sides.forEach(function (sd) {
        sd.stats.forEach(function (st) {
          st.cands.forEach(function (c) {
            var k = sc.id === "rookieteam" ? "g" + sd.id + "|" + c.team : isTeam(sc.id) || sd.id === "t" ? "t|" + c.team : sd.id + "|" + c.id;
            var e = o.odds[k + "|" + st.key + "|" + st.dir];
            if (e) { c.od = e.od; if (e.pu != null) c.pu = e.pu; }
          });
        });
      });
    });
  }
  function load() {
    var oddsP = fetch(BASE + "data/records_odds.json", { cache: "no-cache" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });      // the simulated chances: their own file, rebuilt on a slower schedule
    fetch(BASE + "data/records_watch.json?t=" + Date.now()).then(function (r) { return r.json(); }).then(function (d) {
      return oddsP.then(function (o) { attachOdds(d, o); return d; });
    }).then(function (d) {
      D = d;
      $("pwrap").hidden = !D.odds; if (!D.odds) { state.minp = 0; }
      if (!sliderReady) { setup(); wire(); sliderReady = true; }
      var left = d.remaining, G = d.regular_games || 14, odd = Object.keys(d.season_games || {}).filter(function (k) { return d.season_games[k] !== G; }).map(function (k) { return "S" + k + " " + d.season_games[k] + " games"; }), qpa = Math.ceil(2.067 * G), qouts = Math.ceil(3.75 * G);
      $("qnote").innerHTML = "<div>Rate marks need <b>" + qpa + " PA</b> or <b>" + ipStr(qouts / 3) + " IP</b> (2.067 PA / 1.25 IP per team game over " + G + " games, rounded up).</div>" +
        "<div><b class=\"ast\">&dagger;</b> qualified now, but would fall short if playing time stopped.</div>" +
        "<div><sup class=\"nq\">NQ</sup> not qualified yet: the value is shown as it stands but is not ranked.</div>" + (odd.length ? "<div><b class=\"ast\">*</b> " + odd.join(", ") + ".</div>" : "");
      $("sub").innerHTML = "Season <b>" + d.season + "</b> &middot; " + d.games_played + " of " + d.regular_games + " regular-season games played &middot; " +
        (left > 0 ? "<b>" + left + " left</b> (the final session)" : "regular season complete");
      var fmtT = function (x) { return new Date(x).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); };
      $("built").textContent = d.built_at ? "data built " + fmtT(d.built_at) + (d.odds && d.odds.built_at ? " \u00b7 chances simulated " + fmtT(d.odds.built_at) : "") : "";
      $("built").title = d.odds ? "The chances come from " + d.odds.n.toLocaleString() + " simulated finishes to the season, re-run about every 30 minutes (so they can lag a game that is on right now). The records, lines and marks update every few minutes." : "";
      render();
      if (root.offsetParent !== null) url();      // the tab sets its link once it is on screen
    }).catch(function (e) { console.error(e); $("sub").textContent = "The record data is not available yet."; });
  }
  load();
  root._rwLoad = load;
  root._rwUrl = function () { if (D) url(); };
  setInterval(function () { if (root.offsetParent !== null) load(); }, 300000);      // only while the tab is on screen
  }
  window.MLNRecords = {
    render: function (el, opts) {
      if (!el._rwLoad) mount(el, opts || {}); else el._rwLoad();
    }
  };
})();
