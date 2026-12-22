/* Feedback / bug report modal.
 *
 * Opened by any element carrying a data-feedback attribute (the bug icons in the replay, scorecard and player modals, and the
 * Settings > Feedback chip). app.js registers a provider (MLNFeedback.setProvider) that says what the visitor is looking at, so
 * the report arrives with a link that rebuilds that exact view. Sends to the same Apps Script web app as favorites
 * (config.js FAVORITES_ENDPOINT); the script writes the sheet row, saves the optional screenshot to Drive and posts to Discord.
 * See apps-script/Code.gs (feedbackSubmit_). No accounts: abuse limits live server-side, plus a small device-side cooldown here.
 */
(function () {
  "use strict";

  var MAX_MESSAGE = 1500;
  var MAX_IMG_SIDE = 1280;
  var CLIENT_KEY = "km_feedback_client";
  var SENT_KEY = "km_feedback_sent";   // timestamps of recent sends, for the device-side hourly cap
  var PER_HOUR = 5;

  // [id, label for a bug (null = not offered for bugs), label for an idea (null = not offered for ideas)]
  // The ids are what the Apps Script validates; the order here is the order shown.
  var CATEGORIES = [
    ["stat", "Stat inaccuracy", "Stats"],
    ["replay", "Play animation", "Play animation"],
    ["player", null, "Player page"],
    ["winprob", null, null],
    ["search", null, null],
    ["favpush", "Push notifications", "Push notifications"],
    ["mobile", "Display", "Display"],
    ["other", "Other", "Other"],
  ];
  // The order each list is shown in.
  var BUG_ORDER = ["stat", "replay", "favpush", "mobile", "other"];
  var IDEA_ORDER = ["stat", "player", "replay", "favpush", "mobile", "other"];
  // The category filled in when someone sends without choosing one, by where the report was started.
  var DEFAULT_CAT = { replay: "replay", scorecard: "stat", player: "stat" };

  var provider = null;
  var modal = null, els = {};
  var ctx = null;          // what the provider said at open time
  var imageB64 = "";       // downscaled JPEG data URL, or ""
  var sending = false;
  var reportType = "bug";

  function endpoint() { return window.KM_CONFIG && window.KM_CONFIG.FAVORITES_ENDPOINT; }
  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  function clientId() {
    try {
      var id = window.localStorage.getItem(CLIENT_KEY);
      if (!id) {
        id = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
        window.localStorage.setItem(CLIENT_KEY, id);
      }
      return id;
    } catch (e) { return "anon"; }
  }

  function recentSends() {
    try {
      var cut = Date.now() - 3600 * 1000;
      return (JSON.parse(window.localStorage.getItem(SENT_KEY) || "[]") || []).filter(function (t) { return t > cut; });
    } catch (e) { return []; }
  }
  function noteSend() {
    try { var a = recentSends(); a.push(Date.now()); window.localStorage.setItem(SENT_KEY, JSON.stringify(a)); } catch (e) { /* ignore */ }
  }

  function deviceInfo() {
    var standalone = (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone === true;
    var theme = document.documentElement.getAttribute("data-theme") || "light";
    return window.innerWidth + "x" + window.innerHeight + " @" + (window.devicePixelRatio || 1) + "x, " + theme +
      (standalone ? ", installed app" : "") + ", " + String(navigator.userAgent || "").slice(0, 140);
  }

  function favName() {
    try { return window.localStorage.getItem("km_display_name") || ""; } catch (e) { return ""; }
  }

  function build() {
    if (modal) return;
    modal = document.createElement("div");
    modal.className = "modal fb-modal";
    modal.id = "feedback-modal";
    modal.hidden = true;
    modal.innerHTML =
      '<div class="modal-card">' +
        '<div class="modal-head"><strong>Send Feedback</strong>' +
        '<button type="button" class="link-btn" id="fb-close">Close</button></div>' +
        '<div class="modal-body">' +
          '<div id="fb-form">' +
            '<div class="fb-type" role="radiogroup" aria-label="Type of report">' +
              '<button type="button" class="fb-type-btn on" data-type="bug" role="radio" aria-checked="true">Bug</button>' +
              '<button type="button" class="fb-type-btn" data-type="idea" role="radio" aria-checked="false">Idea</button></div>' +
            '<label class="fb-field"><span>Your player name <em>(so we can follow up)</em></span>' +
              '<input type="text" id="fb-contact" maxlength="80" autocomplete="off" spellcheck="false"></label>' +
            '<label class="fb-field"><span>Category</span>' +
              '<select id="fb-category"></select></label>' +
            '<label class="fb-field"><span>Details</span>' +
              '<textarea id="fb-message" rows="5" maxlength="' + MAX_MESSAGE + '" placeholder="What went wrong?"></textarea>' +
              '<span class="fb-count" id="fb-count"></span></label>' +
            '<div class="fb-field"><span>Screenshot</span>' +
              '<div class="fb-shot">' +
                '<button type="button" class="chip" id="fb-shot-btn">Attach screenshot</button>' +
                '<input type="file" id="fb-file" accept="image/*" hidden>' +
                '<span class="fb-thumb" id="fb-thumb" hidden>Attached ' +
                  '<button type="button" class="link-btn" id="fb-shot-remove">Remove</button></span>' +
              "</div></div>" +
            // Honeypot: off-screen, not focusable. Bots fill it in, people never see it.
            '<div class="fb-hp" aria-hidden="true"><label>Website<input type="text" id="fb-website" tabindex="-1" autocomplete="off"></label></div>' +
            '<div class="fb-actions"><span class="fb-status" id="fb-status" role="status"></span>' +
              '<button type="button" class="chip fb-send" id="fb-send">Send</button></div>' +
          "</div>" +
          '<div id="fb-done" hidden><p class="methodology-text"><strong>Feedback submission successful.</strong></p>' +
            '<div class="fb-actions"><span></span><button type="button" class="chip" id="fb-done-close">Close</button></div></div>' +
        "</div>" +
      "</div>";
    document.body.appendChild(modal);
    ["category", "message", "count", "contact", "file", "shot-btn", "thumb", "shot-remove", "website", "status", "send", "form", "done"]
      .forEach(function (k) { els[k] = $("fb-" + k); });

    Array.prototype.forEach.call(modal.querySelectorAll(".fb-type-btn"), function (b) {
      b.addEventListener("click", function () { setType(b.getAttribute("data-type")); });
    });
    $("fb-close").addEventListener("click", close);
    $("fb-done-close").addEventListener("click", close);
    modal.addEventListener("click", function (e) { if (e.target === modal) close(); });
    // The replay (space = pause, arrows = step, Escape = close) and other modals listen for keys on the document; stop typing
    // here from reaching them.
    modal.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.key === "Escape") close();
    });
    els.message.addEventListener("input", updateCount);
    els["shot-btn"].addEventListener("click", function () { els.file.click(); });
    els.file.addEventListener("change", onFile);
    els["shot-remove"].addEventListener("click", clearImage);
    els.send.addEventListener("click", send);
  }

  // The area list follows the type: ideas drop the bug-only entries and use neutral wording.
  function fillCategories() {
    var idea = reportType === "idea", keep = els.category.value;
    els.category.innerHTML = '<option value="">Choose one</option>' + (idea ? IDEA_ORDER : BUG_ORDER).map(function (id) {
      var c = CATEGORIES.filter(function (x) { return x[0] === id; })[0];
      return '<option value="' + c[0] + '">' + esc(idea ? c[2] : c[1]) + "</option>";
    }).join("");
    if (keep && els.category.querySelector('option[value="' + keep + '"]')) els.category.value = keep;
  }

  function setType(t) {
    reportType = t === "idea" ? "idea" : "bug";
    Array.prototype.forEach.call(modal.querySelectorAll(".fb-type-btn"), function (b) {
      var on = b.getAttribute("data-type") === reportType;
      b.classList.toggle("on", on);
      b.setAttribute("aria-checked", on ? "true" : "false");
    });
    fillCategories();
    els.message.placeholder = reportType === "idea"
      ? "What would you like to see?"
      : "What went wrong?";
  }

  function updateCount() {
    var n = els.message.value.length;
    els.count.textContent = n + " / " + MAX_MESSAGE;
  }

  function setStatus(msg, bad) {
    els.status.textContent = msg || "";
    els.status.classList.toggle("fb-bad", !!bad);
  }

  function clearImage() {
    imageB64 = "";
    els.file.value = "";
    els.thumb.hidden = true;
    els["shot-btn"].textContent = "Attach screenshot";
  }

  // Shrink to <=1280px on the long side and re-encode as JPEG so the upload stays a few hundred KB.
  function onFile() {
    var f = els.file.files && els.file.files[0];
    if (!f) return;
    setStatus("");
    if (!/^image\//.test(f.type || "image/")) { setStatus("That file is not an image.", true); clearImage(); return; }
    var url = URL.createObjectURL(f);
    var img = new Image();
    img.onload = function () {
      try {
        var w = img.naturalWidth, h = img.naturalHeight, s = Math.min(1, MAX_IMG_SIDE / Math.max(w, h));
        var cv = document.createElement("canvas");
        cv.width = Math.max(1, Math.round(w * s)); cv.height = Math.max(1, Math.round(h * s));
        var g = cv.getContext("2d");
        g.fillStyle = "#fff"; g.fillRect(0, 0, cv.width, cv.height);   // a transparent PNG would otherwise turn black as a JPEG
        g.drawImage(img, 0, 0, cv.width, cv.height);
        imageB64 = cv.toDataURL("image/jpeg", 0.8);
        els.thumb.hidden = false;
        els["shot-btn"].textContent = "Replace screenshot";
      } catch (e) { setStatus("Could not read that image.", true); clearImage(); }
      URL.revokeObjectURL(url);
    };
    img.onerror = function () { URL.revokeObjectURL(url); setStatus("Could not read that image (try a PNG or JPG).", true); clearImage(); };
    img.src = url;
  }

  function open() {
    build();
    ctx = null;
    try { ctx = provider && provider.context ? provider.context() : null; } catch (e) { ctx = null; }
    ctx = ctx || { modal: "page", link: location.href };
    try { if (provider && provider.onOpen) provider.onOpen(ctx); } catch (e) { /* ignore */ }

    els.form.hidden = false; els.done.hidden = true;
    setType("bug");
    els.category.value = "";
    els.message.value = ""; els.contact.value = favName(); els.website.value = "";
    clearImage(); setStatus(""); updateCount();
    els.send.disabled = false; sending = false;
    if (!endpoint()) setStatus("Feedback is not set up on this copy of the site.", true);
    modal.hidden = false;
    window.setTimeout(function () { els.message.focus(); }, 30);
  }

  function close() { if (modal) modal.hidden = true; }

  // The guess used when "Choose one" is left as is: by where the report was started, else Other.
  function autoCategory() {
    var dc = DEFAULT_CAT[ctx.modal] || "other";
    return els.category.querySelector('option[value="' + dc + '"]') ? dc : "other";
  }

  function send() {
    if (sending) return;
    var msg = els.message.value.trim();
    if (!endpoint()) { setStatus("Feedback is not set up on this copy of the site.", true); return; }
    if (!msg) { setStatus("Write a message first.", true); els.message.focus(); return; }
    if (recentSends().length >= PER_HOUR) { setStatus("You have sent a few reports already - please try again in an hour.", true); return; }
    var body = {
      action: "feedback_submit",
      client_id: clientId(),
      type: reportType,
      category: els.category.value || autoCategory(),
      category_auto: !els.category.value,   // the script marks these with an asterisk
      message: msg,
      contact: els.contact.value.trim(),
      website: els.website.value,
      name: favName(),
      link: ctx.link || "",
      context: Object.assign({}, ctx.extra || {}, { modal: ctx.modal, game: ctx.game, play: ctx.play, player: ctx.player, season: ctx.season, built: ctx.built, device: deviceInfo() }),
      image_b64: imageB64,
    };
    sending = true; els.send.disabled = true; setStatus("Sending...");
    fetch(endpoint(), {
      method: "POST",
      // text/plain dodges the CORS preflight Apps Script cannot answer.
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json(); }).then(function (res) {
      sending = false; els.send.disabled = false;
      if (res && res.ok) {
        noteSend();
        els.form.hidden = true; els.done.hidden = false;
      } else {
        setStatus((res && res.error) || "Could not send - please try again.", true);
      }
    }).catch(function () {
      sending = false; els.send.disabled = false;
      setStatus("Could not reach the server - your message is still here, try again.", true);
    });
  }

  document.addEventListener("click", function (e) {
    var t = e.target && e.target.closest ? e.target.closest("[data-feedback]") : null;
    if (!t) return;
    e.preventDefault();
    open();
  });

  window.MLNFeedback = {
    // provider = { context: () => {modal, link, game, play, player, season, built, extra}, onOpen: (ctx) => void }
    setProvider: function (p) { provider = p; },
    open: open,
  };
})();
