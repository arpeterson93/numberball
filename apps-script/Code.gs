/**
 * Key Moments backend - one Apps Script web app serving two jobs:
 *
 *   1. ?action=trigger_refresh  fires a workflow_dispatch on the
 *      key_moments.yml GitHub Action using a PAT held in Script Properties.
 *      ?action=trigger_odds     does the same for records_odds.yml (the Records tab's simulated
 *      chances), meant for an external cron every 30 minutes; the workflow skips itself when
 *      the sheet has not changed.
 *   2. ?key=<slug>              reads a favorites list; POST writes one.
 *
 * Deploy as a Web App with "Execute as: Me" and "Who has access: Anyone".
 * See DEPLOY.md. The per-user key is the only access control on favorites -
 * that is an accepted tradeoff, not an oversight.
 */

var SHEET_NAME = 'favorites';
// last_seen_iso (column 5) is the Catch Me Up cursor: the moment this key last
// had the page open. Two independent writers touch this row - writeFavorites_
// (stars) and markSeen_ (cursor) - and neither may clobber the other's column.
// See the read-then-preserve note on writeFavorites_.
var HEADERS = ['key', 'player_ids_json', 'updated_at_iso', 'note', 'last_seen_iso'];

// The cursor is stored as a NAIVE Central wall-clock string ("YYYY-MM-DDTHH:mm:ss"),
// deliberately not new Date().toISOString(). The client compares it
// lexicographically against play timestamps, and key_moments_build.py writes
// those as naive Central. A UTC-with-Z cursor would read 5-6 hours ahead of the
// local wall clock and silently swallow that many hours of genuinely new plays.
var CURSOR_TZ = 'America/Chicago';
var CURSOR_FORMAT = "yyyy-MM-dd'T'HH:mm:ss";

var GITHUB_OWNER = 'arpeterson93';
var GITHUB_REPO = 'numberball';
var GITHUB_WORKFLOW = 'key_moments.yml';
var GITHUB_ODDS_WORKFLOW = 'records_odds.yml';
var GITHUB_REF = 'main';

var REFRESH_COOLDOWN_MS = 60 * 1000;

// ── entry points ──────────────────────────────────────────────────────────────

function doGet(e) {
  var params = (e && e.parameter) || {};
  try {
    if (params.action === 'trigger_refresh') {
      return json_(triggerRefresh_());
    }
    if (params.action === 'trigger_odds') {
      return json_(triggerRefresh_(GITHUB_ODDS_WORKFLOW, 'LAST_ODDS_MS', 10 * 60 * 1000));
    }
    if (params.action === 'push_list') {
      return json_(pushList_(params.secret));
    }
    var key = normalizeKey_(params.key);
    if (!key) {
      return json_({ error: 'missing key' });
    }
    return json_(readFavorites_(key));
  } catch (err) {
    return json_({ error: String(err) });
  }
}

function doPost(e) {
  try {
    // Sent as text/plain so the browser skips the CORS preflight Apps Script
    // cannot answer; the body is still JSON.
    var body = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    if (body.action === 'feedback_submit') {
      return json_(feedbackSubmit_(body));
    }
    if (String(body.action || '').indexOf('push_') === 0) {
      return json_(pushAction_(body));
    }
    var key = normalizeKey_(body.key);
    if (!key) {
      return json_({ error: 'missing key' });
    }
    if (body.action === 'mark_seen') {
      return json_(markSeen_(key, body.last_seen || centralNow_()));
    }
    var ids = (body.player_ids || [])
      .map(function (v) { return parseInt(v, 10); })
      .filter(function (v) { return !isNaN(v); });
    return json_(writeFavorites_(key, ids, body.note || ''));
  } catch (err) {
    return json_({ error: String(err) });
  }
}

// ── feedback / bug reports ────────────────────────────────────────────────────
//
// The site's bug icon (replay, scorecard and player modals) and Settings > Feedback
// POST { action: 'feedback_submit', ... } here. Each report becomes:
//   - a row on the 'feedback' sheet tab (the permanent record; status/notes columns are yours to fill in),
//   - an optional screenshot saved to a private Drive folder (FEEDBACK_FOLDER_ID in Script Properties,
//     created on first use if missing),
//   - a Discord post (webhook URL in Script Properties as DISCORD_FEEDBACK_WEBHOOK) with the screenshot attached.
// Anonymous site, so abuse is handled by: a honeypot field, a per-device and a global hourly cap (CacheService),
// size caps, a link allow-list, and no @mentions in the Discord post. Never throws at the page - returns {ok:false,error}.

var FEEDBACK_SHEET = 'feedback';
var FEEDBACK_HEADERS = ['received_at_central', 'id', 'type', 'category', 'message', 'contact', 'display_name', 'link',
                        'context_json', 'screenshot_url', 'status', 'notes'];
// Ids come from docs/js/feedback.js. Bugs use stat/replay/favpush/mobile/other; ideas also use player. The rest are kept
// so older rows and any old cached copy of the page still validate.
var FEEDBACK_CATEGORIES = {
  stat: 'Stats',
  replay: 'Play animation',
  player: 'Player page',
  favpush: 'Push notifications',
  mobile: 'Display',
  other: 'Other',
  play: 'Missing or wrong play or game',
  winprob: 'Win probability or Catch Me Up',
  search: 'Search or All-Time filters',
  slow: "Slow or won't load"
};
var FEEDBACK_TYPES = { bug: 'Bug', idea: 'Idea' };
var FEEDBACK_MAX_MESSAGE = 1500;
var FEEDBACK_MAX_IMAGE_BYTES = 3 * 1024 * 1024;
var FEEDBACK_PER_DEVICE_PER_HOUR = 5;
var FEEDBACK_ALL_PER_HOUR = 60;
var FEEDBACK_LINK_PREFIXES = ['https://mlngameday.com/', 'https://www.mlngameday.com/'];

function feedbackSubmit_(body) {
  try {
    if (body.website) { return { ok: true }; }   // honeypot: real people never fill this in, bots do. Pretend success.

    var type = FEEDBACK_TYPES[body.type] ? String(body.type) : 'bug';
    var category = String(body.category || '');
    if (!FEEDBACK_CATEGORIES[category]) { return { ok: false, error: 'pick a category' }; }
    // '*' = the sender left "Choose one" and the page filled the category in from where they were.
    var mark = body.category_auto === true ? '*' : '';
    var message = String(body.message || '').replace(/\r\n/g, '\n').trim();
    if (!message) { return { ok: false, error: 'write a message first' }; }
    if (message.length > FEEDBACK_MAX_MESSAGE) { message = message.slice(0, FEEDBACK_MAX_MESSAGE); }
    var contact = String(body.contact || '').trim().slice(0, 80);
    var name = String(body.name || '').trim().slice(0, 60);
    var clientId = String(body.client_id || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 40) || 'anon';
    var link = String(body.link || '').trim().slice(0, 600);
    var linkOk = FEEDBACK_LINK_PREFIXES.some(function (p) { return link.indexOf(p) === 0; }) && !/[\s()<>]/.test(link);
    if (!linkOk) { link = ''; }
    var context = body.context && typeof body.context === 'object' ? body.context : {};
    var contextJson = JSON.stringify(context).slice(0, 3000);

    // Hourly caps. CacheService is best-effort (not atomic), which is plenty for a league-sized site.
    var cache = CacheService.getScriptCache();
    var devKey = 'fb_dev_' + clientId;
    var devCount = parseInt(cache.get(devKey) || '0', 10);
    var allCount = parseInt(cache.get('fb_all') || '0', 10);
    if (devCount >= FEEDBACK_PER_DEVICE_PER_HOUR) { return { ok: false, error: 'You have sent a few reports already - please try again in an hour.' }; }
    if (allCount >= FEEDBACK_ALL_PER_HOUR) { return { ok: false, error: 'Feedback is busy right now - please try again later.' }; }
    cache.put(devKey, String(devCount + 1), 3600);
    cache.put('fb_all', String(allCount + 1), 3600);

    var id = Utilities.formatDate(new Date(), CURSOR_TZ, 'yyMMdd-HHmmss') + '-' + Math.floor(Math.random() * 900 + 100);

    var blob = null;
    var shotUrl = '';
    var rawImg = String(body.image_b64 || '');
    if (rawImg) {
      rawImg = rawImg.replace(/^data:image\/[a-z+]+;base64,/i, '');
      if (rawImg.length > FEEDBACK_MAX_IMAGE_BYTES * 1.4) { return { ok: false, error: 'That screenshot is too large.' }; }
      var bytes = Utilities.base64Decode(rawImg);
      if (bytes.length > FEEDBACK_MAX_IMAGE_BYTES) { return { ok: false, error: 'That screenshot is too large.' }; }
      blob = Utilities.newBlob(bytes, 'image/jpeg', 'feedback-' + id + '.jpg');
      try {
        shotUrl = feedbackFolder_().createFile(blob).getUrl();
      } catch (driveErr) {
        shotUrl = 'DRIVE SAVE FAILED: ' + String(driveErr).slice(0, 120);   // still lands in Discord below
      }
    }

    var lock = LockService.getScriptLock();
    lock.waitLock(15000);
    try {
      var sh = feedbackSheet_();
      sh.appendRow([
        Utilities.formatDate(new Date(), CURSOR_TZ, 'yyyy-MM-dd HH:mm:ss'),
        id, type, category + mark, safeCell_(message), safeCell_(contact), safeCell_(name), link, contextJson, shotUrl, 'new', ''
      ]);
    } finally {
      lock.releaseLock();
    }

    try { feedbackToDiscord_(id, type, category, mark, message, contact, name, link, context, blob, shotUrl); } catch (dErr) { /* sheet row is the record */ }
    return { ok: true, id: id };
  } catch (err) {
    return { ok: false, error: 'Could not send right now (' + String(err).slice(0, 80) + ').' };
  }
}

function safeCell_(v) {
  // A cell starting with = + - @ would be evaluated as a formula by Sheets.
  v = String(v || '');
  return /^[=+\-@]/.test(v) ? "'" + v : v;
}

function feedbackSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(FEEDBACK_SHEET);
  if (!sh) {
    sh = ss.insertSheet(FEEDBACK_SHEET);
    sh.appendRow(FEEDBACK_HEADERS);
    sh.setFrozenRows(1);
  }
  return sh;
}

function feedbackFolder_() {
  var props = PropertiesService.getScriptProperties();
  var id = props.getProperty('FEEDBACK_FOLDER_ID');
  if (id) {
    try { return DriveApp.getFolderById(id); } catch (e) { /* deleted - make a new one */ }
  }
  var folder = DriveApp.createFolder('MLN Gameday feedback screenshots');
  props.setProperty('FEEDBACK_FOLDER_ID', folder.getId());
  return folder;
}

function feedbackToDiscord_(id, type, category, mark, message, contact, name, link, context, blob, shotUrl) {
  var hook = PropertiesService.getScriptProperties().getProperty('DISCORD_FEEDBACK_WEBHOOK');
  if (!hook) { return; }
  var where = [];
  if (context.modal) { where.push(String(context.modal)); }
  if (context.season) { where.push('S' + context.season); }
  if (context.game) { where.push('game ' + context.game + (context.play ? ' play ' + context.play : '')); }
  if (context.player) { where.push('player ' + context.player); }
  var fields = [];
  if (link) { fields.push({ name: 'What they were looking at', value: '[Open this view](' + link + ')' + (where.length ? ' - ' + where.join(', ') : ''), inline: false }); }
  else if (where.length) { fields.push({ name: 'Where', value: where.join(', '), inline: false }); }
  if (contact) { fields.push({ name: 'Contact', value: contact, inline: true }); }
  if (name) { fields.push({ name: 'Favorites name', value: name, inline: true }); }
  if (context.device) { fields.push({ name: 'Device', value: String(context.device).slice(0, 200), inline: false }); }
  if (shotUrl && shotUrl.indexOf('http') === 0) { fields.push({ name: 'Screenshot (Drive)', value: '[Open in Drive](' + shotUrl + ')', inline: true }); }
  var embed = {
    title: FEEDBACK_TYPES[type] + ' - ' + FEEDBACK_CATEGORIES[category] + mark,
    description: message.slice(0, 1800),
    color: type === 'idea' ? 0x3b82f6 : 0xc8102e,
    fields: fields,
    footer: { text: id + (context.built ? ' - build ' + context.built : '') }
  };
  if (blob) { embed.image = { url: 'attachment://feedback-' + id + '.jpg' }; }
  var payloadJson = JSON.stringify({ username: 'MLN Gameday Feedback', allowed_mentions: { parse: [] }, embeds: [embed] });
  var options = { method: 'post', muteHttpExceptions: true };
  if (blob) {
    // Passing a Blob in the payload object makes UrlFetchApp send multipart/form-data.
    options.payload = { payload_json: payloadJson, 'files[0]': blob };
  } else {
    options.contentType = 'application/json';
    options.payload = payloadJson;
  }
  UrlFetchApp.fetch(hook, options);
}

/** Run this ONCE from the Apps Script editor (select it in the function dropdown, Run) after pasting this file.
 *  It exists only to trigger Google's one-time permission prompt for Drive and to create the screenshot folder. */
function authorizeFeedbackSetup() {
  var folder = feedbackFolder_();
  feedbackSheet_();
  Logger.log('Screenshot folder: ' + folder.getUrl());
}

// ── refresh trigger ───────────────────────────────────────────────────────────

function triggerRefresh_(workflow, stampKey, cooldownMs) {
  workflow = workflow || GITHUB_WORKFLOW;
  stampKey = stampKey || 'LAST_REFRESH_MS';
  cooldownMs = cooldownMs || REFRESH_COOLDOWN_MS;
  var props = PropertiesService.getScriptProperties();
  var pat = props.getProperty('GITHUB_PAT');
  if (!pat) {
    return { error: 'GITHUB_PAT is not set in Script Properties' };
  }

  var now = Date.now();
  var last = parseInt(props.getProperty(stampKey) || '0', 10);
  if (last && now - last < cooldownMs) {
    var wait = Math.ceil((cooldownMs - (now - last)) / 1000);
    return { triggered: false, error: 'rate limited, try again in ' + wait + 's' };
  }

  var url = 'https://api.github.com/repos/' + GITHUB_OWNER + '/' + GITHUB_REPO +
            '/actions/workflows/' + workflow + '/dispatches';
  var res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: 'Bearer ' + pat,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    payload: JSON.stringify({ ref: GITHUB_REF }),
    muteHttpExceptions: true,
  });

  var code = res.getResponseCode();
  if (code !== 204) {
    return { triggered: false, error: 'GitHub returned ' + code + ': ' + res.getContentText().slice(0, 300) };
  }
  props.setProperty(stampKey, String(now));
  return { triggered: true };
}

// ── favorites store ───────────────────────────────────────────────────────────

function sheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(SHEET_NAME);
  if (!sh) {
    sh = ss.insertSheet(SHEET_NAME);
    sh.appendRow(HEADERS);
  }
  if (sh.getLastRow() === 0) {
    sh.appendRow(HEADERS);
  }
  return sh;
}

function findRow_(sh, key) {
  var last = sh.getLastRow();
  if (last < 2) return -1;
  var keys = sh.getRange(2, 1, last - 1, 1).getValues();
  for (var i = 0; i < keys.length; i++) {
    if (String(keys[i][0]) === key) return i + 2;
  }
  return -1;
}

function readFavorites_(key) {
  var sh = sheet_();
  var row = findRow_(sh, key);
  if (row === -1) {
    return { key: key, player_ids: [], updated_at: null, last_seen_iso: null };
  }
  var vals = sh.getRange(row, 1, 1, HEADERS.length).getValues()[0];
  var ids = [];
  try {
    ids = JSON.parse(vals[1] || '[]');
  } catch (err) {
    ids = [];
  }
  return {
    key: key,
    player_ids: ids,
    updated_at: vals[2] || null,
    last_seen_iso: isoOf_(vals[4]),
  };
}

/**
 * Save a favorites list.
 *
 * This rewrites the whole row, so it MUST carry last_seen_iso through
 * untouched: setValues writes exactly the array it is given, and a 4-element
 * record against a 5-column range would blank the Catch Me Up cursor on every
 * star toggle. Read the existing value first, then put it back.
 */
function writeFavorites_(key, ids, note) {
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    var sh = sheet_();
    var row = findRow_(sh, key);
    var lastSeen = '';
    if (row !== -1) {
      lastSeen = isoOf_(sh.getRange(row, 5, 1, 1).getValue()) || '';
    }
    var record = [key, JSON.stringify(ids), new Date().toISOString(), note, lastSeen];
    if (row === -1) {
      sh.appendRow(record);
    } else {
      sh.getRange(row, 1, 1, HEADERS.length).setValues([record]);
    }
    return { key: key, player_ids: ids, saved: true };
  } finally {
    lock.releaseLock();
  }
}

/**
 * Advance the Catch Me Up cursor.
 *
 * Touches only column 5, which is what keeps this direction safe: the
 * favorites list and note are never in the write range, so they cannot be
 * clobbered here no matter what else is in the row.
 */
function markSeen_(key, iso) {
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    var sh = sheet_();
    var row = findRow_(sh, key);
    if (row === -1) {
      // No favorites row yet - create one with an empty list rather than
      // making the client save a favorite before it can track "seen".
      sh.appendRow([key, '[]', '', '', iso]);
      return { key: key, last_seen_iso: iso };
    }
    sh.getRange(row, 5, 1, 1).setValue(iso);
    return { key: key, last_seen_iso: iso };
  } finally {
    lock.releaseLock();
  }
}


// ── push subscriptions ────────────────────────────────────────────────────────
//
// One row per browser subscription in the 'push' tab, keyed by the endpoint URL (unique per browser and device). `key`
// is the Catch Me Up name slug, so the sender can look up that name's favorites; one name can have several rows (phone
// and laptop). There are no accounts: knowing your own endpoint is what authorizes changing your own row, and the
// endpoint is never returned by a public read - the sender's push_list needs PUSH_SECRET from Script Properties.

var PUSH_SHEET = 'push';
var PUSH_HEADERS = ['key', 'endpoint', 'subscription_json', 'prefs_json', 'created_at_iso', 'last_ok_iso'];

function pushSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(PUSH_SHEET);
  if (!sh) {
    sh = ss.insertSheet(PUSH_SHEET);
  }
  if (sh.getLastRow() === 0) {
    sh.appendRow(PUSH_HEADERS);
  }
  return sh;
}

// Delivery receipts: each phone's service worker reports a push the moment it shows it (docs/sw.js), so a missing alert
// can be told apart: sent by the sender log but no receipt = never reached the phone; receipt but nothing on screen = iOS
// hid it (Focus, notification summary). `id` is the first 6 hex chars of sha1(endpoint), the same id push_send.py logs.
var RECEIPT_SHEET = 'push_receipts';
var RECEIPT_KEEP = 600;

function receiptSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(RECEIPT_SHEET);
  if (!sh) {
    sh = ss.insertSheet(RECEIPT_SHEET);
    sh.appendRow(['received_at_iso', 'device_id', 'title', 'body', 'shown']);
  }
  return sh;
}

function pushFindRow_(sh, endpoint) {
  var last = sh.getLastRow();
  if (last < 2 || !endpoint) return -1;
  var eps = sh.getRange(2, 2, last - 1, 1).getValues();
  for (var i = 0; i < eps.length; i++) {
    if (String(eps[i][0]) === endpoint) return i + 2;
  }
  return -1;
}

function pushSecretOk_(secret) {
  var want = PropertiesService.getScriptProperties().getProperty('PUSH_SECRET');
  return !!want && String(secret || '') === want;
}

function pick_(v, allowed, dflt) { return allowed.indexOf(v) !== -1 ? v : dflt; }

function cleanFmt_(f) {
  // a notification layout (tools/push_format.py): l = up to 5 lines of up to 12 component ids, plus the display options bs nb np wm pv
  if (!(f && Array.isArray(f.l))) return null;
  var out = {
    l: f.l.slice(0, 5).map(function (line) {
      return (Array.isArray(line) ? line : []).slice(0, 12).map(function (s) { return String(s); }).filter(function (s) { return /^[a-z_]{1,12}$/.test(s); });
    }),
    bs: pick_(f.bs, ['glyph', 'words'], 'glyph'),
    nb: pick_(f.nb, ['full', 'last'], 'full'),
    np: pick_(f.np, ['full', 'last'], 'full'),
    wm: pick_(f.wm, ['after', 'change'], 'after'),
    pv: pick_(f.pv, ['hit', 'feat'], 'hit')
  };
  // an older save from a client that has not upgraded yet (b = bases and outs together, r = result wording): the sender upgrades it
  if (['glyph', 'emoji', 'words'].indexOf(f.b) !== -1 && f.bs === undefined) {
    out.b = f.b;
    delete out.bs;
  }
  if (f.r === 'code' || f.r === 'label') out.r = f.r;
  return out;
}

function cleanPrefs_(prefs) {
  // Tiny whitelist so a client cannot stuff arbitrary data into the sheet:
  //   teams: { ABC: { m: 0|1|2 (off / key moments / every play), e: 0|1 (game ends) } }, favs: 0|1|2 (off / key moments / every play from my favorites)
  var out = { teams: {}, favs: Math.max(0, Math.min(2, parseInt(prefs && prefs.favs, 10) || 0)) };
  var feats = Math.max(0, Math.min(2, parseInt(prefs && prefs.feats, 10) || 0));   // new feat alerts: 0 off, 1 my teams and favorites, 2 everyone
  if (feats) out.feats = feats;
  var t = (prefs && prefs.teams) || {};
  Object.keys(t).slice(0, 64).forEach(function (abbr) {
    var a = String(abbr).toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 5);
    if (!a) return;
    var m = Math.max(0, Math.min(2, parseInt(t[abbr] && t[abbr].m, 10) || 0));
    var g = t[abbr] && t[abbr].e ? 1 : 0;
    if (m || g) out.teams[a] = { m: m, e: g };
  });
  // pc: pitching change alerts are on unless this is 0 (absent = on)
  if (prefs && String(prefs.pc) === '0') out.pc = 0;
  // tags: this subscriber's own "key moment" definition, a list of play tag slugs (absent = the site's default). An empty list is valid (nothing counts).
  if (prefs && Array.isArray(prefs.tags)) {
    out.tags = prefs.tags.slice(0, 30).map(function (s) { return String(s); })
      .filter(function (s) { return /^[a-z_]{1,30}$/.test(s); });
  }
  // fmt: this subscriber's own layout for regular plays, fmtk: for key moments (absent = the same as fmt). See cleanFmt_.
  var fmt = cleanFmt_(prefs && prefs.fmt);
  if (fmt) out.fmt = fmt;
  var fmtk = cleanFmt_(prefs && prefs.fmtk);
  if (fmtk) out.fmtk = fmtk;
  // fmtc / fmtkc: the last custom layout of each kind, kept so choosing a preset does not lose it (the sender ignores them)
  var fmtc = cleanFmt_(prefs && prefs.fmtc);
  if (fmtc) out.fmtc = fmtc;
  var fmtkc = cleanFmt_(prefs && prefs.fmtkc);
  if (fmtkc) out.fmtkc = fmtkc;
  return out;
}

function pushAction_(body) {
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    if (body.action === 'push_received') {
      var id = String(body.id || '');
      if (!/^[0-9a-f]{6}$/.test(id)) return { error: 'bad id' };
      var rs = receiptSheet_();
      rs.appendRow([new Date().toISOString(), id, String(body.title || '').slice(0, 120), String(body.body || '').slice(0, 160), body.shown ? 'yes' : 'no']);
      var over = rs.getLastRow() - 1 - RECEIPT_KEEP;
      if (over > 100) rs.deleteRows(2, over);   // keep the newest RECEIPT_KEEP rows, trimmed in batches
      return { ok: true };
    }
    var sh = pushSheet_();
    var sub = body.subscription || {};
    var endpoint = String(body.endpoint || sub.endpoint || '');
    var now = new Date().toISOString();

    if (body.action === 'push_prune') {
      if (!pushSecretOk_(body.secret)) return { error: 'forbidden' };
      var dead = (body.endpoints || []).map(String);
      var removed = 0;
      // bottom-up so row numbers stay valid while deleting
      for (var r = sh.getLastRow(); r >= 2; r--) {
        if (dead.indexOf(String(sh.getRange(r, 2).getValue())) !== -1) {
          sh.deleteRow(r);
          removed++;
        }
      }
      return { removed: removed };
    }
    if (body.action === 'push_ok') {
      if (!pushSecretOk_(body.secret)) return { error: 'forbidden' };
      var okEps = (body.endpoints || []).map(String);
      var lastRow = sh.getLastRow();
      if (lastRow >= 2) {
        var eps = sh.getRange(2, 2, lastRow - 1, 1).getValues();
        for (var i = 0; i < eps.length; i++) {
          if (okEps.indexOf(String(eps[i][0])) !== -1) sh.getRange(i + 2, 6).setValue(now);
        }
      }
      return { ok: true };
    }

    if (endpoint.indexOf('https://') !== 0) return { error: 'missing endpoint' };
    var row = pushFindRow_(sh, endpoint);

    if (body.action === 'push_subscribe') {
      var key = normalizeKey_(body.key);
      var rec = [key, endpoint, JSON.stringify(sub), JSON.stringify(cleanPrefs_(body.prefs)), now, ''];
      if (row === -1) {
        sh.appendRow(rec);
      } else {
        // same browser re-subscribing (or switching name): keep created_at, refresh the rest
        var created = sh.getRange(row, 5).getValue() || now;
        rec[4] = created;
        sh.getRange(row, 1, 1, PUSH_HEADERS.length).setValues([rec]);
      }
      return { subscribed: true };
    }
    if (body.action === 'push_prefs') {
      if (row === -1) return { error: 'not subscribed' };
      sh.getRange(row, 4).setValue(JSON.stringify(cleanPrefs_(body.prefs)));
      return { saved: true };
    }
    if (body.action === 'push_get') {
      if (row === -1) return { subscribed: false };
      var p = {};
      try { p = JSON.parse(sh.getRange(row, 4).getValue() || '{}'); } catch (err) { p = {}; }
      return { subscribed: true, prefs: p, key: String(sh.getRange(row, 1).getValue()) };
    }
    if (body.action === 'push_unsubscribe') {
      if (row !== -1) sh.deleteRow(row);
      return { unsubscribed: true };
    }
    return { error: 'unknown push action' };
  } finally {
    lock.releaseLock();
  }
}

// For the sender only (GitHub Actions): every subscription with its prefs and its name's favorites.
function pushList_(secret) {
  if (!pushSecretOk_(secret)) return { error: 'forbidden' };
  var sh = pushSheet_();
  var last = sh.getLastRow();
  var out = [];
  var favCache = {};
  if (last >= 2) {
    var vals = sh.getRange(2, 1, last - 1, PUSH_HEADERS.length).getValues();
    vals.forEach(function (v) {
      var sub = null, prefs = {};
      try { sub = JSON.parse(v[2]); } catch (err) { return; }
      try { prefs = JSON.parse(v[3] || '{}'); } catch (err) { prefs = {}; }
      var key = String(v[0]);
      if (!(key in favCache)) favCache[key] = key ? readFavorites_(key).player_ids : [];
      out.push({ key: key, endpoint: String(v[1]), subscription: sub, prefs: prefs, player_ids: favCache[key] });
    });
  }
  return { subs: out };
}

// ── util ──────────────────────────────────────────────────────────────────────

function centralNow_() {
  return Utilities.formatDate(new Date(), CURSOR_TZ, CURSOR_FORMAT);
}

/**
 * Read a cursor cell back as a naive Central string.
 *
 * Sheets sometimes coerces a written timestamp into a real Date value, and
 * getValue would then hand back a Date whose JSON form is UTC-with-Z - the
 * exact format that breaks the client's lexicographic comparison. Normalize
 * on the way out so the wire format is always the naive one.
 */
function isoOf_(v) {
  if (v === null || v === undefined || v === '') return null;
  if (v instanceof Date) return Utilities.formatDate(v, CURSOR_TZ, CURSOR_FORMAT);
  return String(v);
}

function normalizeKey_(raw) {
  return String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60);
}

function json_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
