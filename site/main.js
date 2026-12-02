/* WorkLens landing page. No dependencies, no network requests. */
(function () {
  "use strict";

  var root = document.documentElement;
  var STORAGE_KEY = "worklens-lang";
  var LOCALIZED_ATTRS = ["alt", "aria-label", "title"];

  /* Strings that live in attributes or the document head, per language. */
  var META = {
    en: {
      title: "WorkLens: Claude Code work reports on Telegram",
      description: "WorkLens is an open-source CLI for Ubuntu and Windows that turns your Claude Code session history into a PDF work report and sends it to your private Telegram chat every week. Local index, redaction, MIT licensed.",
      copied: "Copied to clipboard",
      copyFailed: "Copy failed. Select the command and copy it by hand.",
      copiedShort: "Copied"
    },
    vi: {
      title: "WorkLens: Báo cáo công việc Claude Code gửi qua Telegram",
      description: "WorkLens là công cụ dòng lệnh mã nguồn mở cho Ubuntu và Windows, biến lịch sử phiên Claude Code thành báo cáo công việc PDF và tự động gửi tới chat Telegram riêng của bạn mỗi tuần. Index trên máy, che dữ liệu nhạy cảm, giấy phép MIT.",
      copied: "Đã chép vào clipboard",
      copyFailed: "Không chép được. Hãy chọn lệnh và chép thủ công.",
      copiedShort: "Đã chép"
    }
  };

  function currentLang() {
    return root.lang === "vi" ? "vi" : "en";
  }

  function setMeta(name, value) {
    var el = document.querySelector('meta[name="' + name + '"]') || document.querySelector('meta[property="' + name + '"]');
    if (el) el.setAttribute("content", value);
  }

  function applyLang(lang, persist) {
    var m = META[lang];
    root.lang = lang;
    document.title = m.title;
    setMeta("description", m.description);
    setMeta("og:title", m.title);
    setMeta("og:description", m.description);
    setMeta("og:locale", lang === "vi" ? "vi_VN" : "en_US");
    /* Translatable attributes: the HTML holds English, data-<attr>-vi holds Vietnamese. */
    LOCALIZED_ATTRS.forEach(function (attr) {
      document.querySelectorAll("[data-" + attr + "-vi]").forEach(function (el) {
        if (!el.hasAttribute("data-" + attr + "-en")) el.setAttribute("data-" + attr + "-en", el.getAttribute(attr) || "");
        el.setAttribute(attr, el.getAttribute("data-" + attr + "-" + lang));
      });
    });
    document.querySelectorAll("[data-set-lang]").forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-set-lang") === lang));
    });
    if (persist) {
      try { localStorage.setItem(STORAGE_KEY, lang); } catch (e) { /* storage blocked: the switch still works for this visit */ }
    }
  }

  document.querySelectorAll("[data-set-lang]").forEach(function (b) {
    b.addEventListener("click", function () { applyLang(b.getAttribute("data-set-lang"), true); });
  });
  applyLang(currentLang(), false);

  /* Install tabs: WAI-ARIA tabs with automatic activation. */
  document.querySelectorAll("[data-tabs]").forEach(function (box) {
    var tabs = Array.prototype.slice.call(box.querySelectorAll('[role="tab"]'));
    function select(tab, focus) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", String(on));
        t.tabIndex = on ? 0 : -1;
        var panel = document.getElementById(t.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      });
      if (focus) tab.focus();
    }
    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () { select(tab, false); });
      tab.addEventListener("keydown", function (e) {
        var next = null;
        if (e.key === "ArrowRight" || e.key === "ArrowDown") next = tabs[(i + 1) % tabs.length];
        else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = tabs[(i - 1 + tabs.length) % tabs.length];
        else if (e.key === "Home") next = tabs[0];
        else if (e.key === "End") next = tabs[tabs.length - 1];
        if (next) { e.preventDefault(); select(next, true); }
      });
    });
    var ua = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
    var initial = /win/i.test(ua) ? box.querySelector("#tab-windows") : tabs[0];
    select(initial || tabs[0], false);
  });

  /* Copy buttons. */
  var status = document.querySelector(".sr-status");
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var text = btn.getAttribute("data-copy");
      var m = META[currentLang()];
      function done(ok) {
        if (status) status.textContent = ok ? m.copied + ": " + text : m.copyFailed;
        if (!ok) return;
        var label = btn.querySelector('[data-lang="' + currentLang() + '"]');
        if (!label) return;
        /* Remember the real label once, so repeated clicks never store "Copied" as the original. */
        if (!label.hasAttribute("data-label")) label.setAttribute("data-label", label.textContent);
        label.textContent = m.copiedShort;
        clearTimeout(btn._copyTimer);
        btn._copyTimer = setTimeout(function () {
          btn.querySelectorAll("[data-label]").forEach(function (l) { l.textContent = l.getAttribute("data-label"); });
        }, 1600);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); });
      } else {
        done(false);
      }
    });
  });

  /* The hero field: session traffic drawn as characters on an 8 by 16 cell.
     Raw transcript glyphs on the left resolve into report rules on the right;
     the centre column stays clear for the text. */
  var canvas = document.querySelector(".hero__field");
  if (!canvas || !canvas.getContext) return;
  var ctx = canvas.getContext("2d");
  var css = getComputedStyle(root);
  var tints = ["--color-glyph-1", "--color-glyph-2", "--color-glyph-3", "--color-glyph-4", "--color-accent-deep"].map(function (v) { return css.getPropertyValue(v).trim(); });
  var mono = css.getPropertyValue("--font-outlier").trim();
  var RAW = " .,:\"{}[]:#%@";
  var DONE = " .-:=+=#=";
  var CW = 8, CH = 16;
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var cols = 0, rows = 0, dpr = 1, running = false, visible = true, last = 0, t = 0;
  var pointer = { x: -1e4, y: -1e4 };

  function resize() {
    var r = canvas.getBoundingClientRect();
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.round(r.width * dpr));
    canvas.height = Math.max(1, Math.round(r.height * dpr));
    cols = Math.ceil(r.width / CW);
    rows = Math.ceil(r.height / CH);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.font = "12px " + mono;
    ctx.textBaseline = "top";
  }

  function hash(x, y) {
    var h = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
    return h - Math.floor(h);
  }

  function noise(x, y, z) {
    var wave = (Math.sin(x * 0.13 + y * 0.05 + z) + Math.sin(y * 0.19 - x * 0.04 - z * 0.7) + Math.sin((x - y) * 0.06 + z * 0.4)) / 3;
    return wave * 0.75 + (hash(x, y) - 0.5) * 0.5;
  }

  function draw() {
    ctx.clearRect(0, 0, cols * CW, rows * CH);
    var mid = cols / 2;
    /* Keep the centre clear for the text: narrow screens push the field out to the gutters. */
    var clear = cols * CW < 640 ? 0.9 : cols * CW < 960 ? 0.6 : 0.38;
    for (var y = 0; y < rows; y++) {
      for (var x = 0; x < cols; x++) {
        var u = (x - mid) / mid; /* -1 left edge, 1 right edge */
        var edge = Math.min(1, Math.max(0, (Math.abs(u) - clear) / (1 - clear)));
        if (edge <= 0) continue;
        var n = (noise(x, y, t) + 1) / 2;
        var d = n * edge;
        if (u > 0) d = d * (y % 3 === 0 ? 1.15 : 0.55); /* resolved side reads as ruled rows */
        var dx = x * CW - pointer.x, dy = y * CH - pointer.y;
        var lens = Math.max(0, 1 - Math.sqrt(dx * dx + dy * dy) / 120);
        d = Math.min(1, d + lens * 0.35);
        if (d < 0.18) continue;
        var ramp = u < 0 ? RAW : DONE;
        var ch = ramp[Math.min(ramp.length - 1, Math.floor(d * ramp.length))];
        if (ch === " ") continue;
        ctx.fillStyle = tints[Math.min(4, Math.floor(d * 5))];
        ctx.fillText(ch, x * CW, y * CH);
      }
    }
  }

  function frame(now) {
    if (!running) return;
    if (now - last >= 33) { t += 0.012; last = now; draw(); }
    requestAnimationFrame(frame);
  }

  function update() {
    var shouldRun = visible && !reduce.matches && !document.hidden;
    if (shouldRun && !running) { running = true; requestAnimationFrame(frame); }
    else if (!shouldRun) { running = false; draw(); }
  }

  resize();
  draw();
  window.addEventListener("resize", function () { resize(); draw(); });
  canvas.parentElement.addEventListener("pointermove", function (e) {
    var r = canvas.getBoundingClientRect();
    pointer.x = e.clientX - r.left; pointer.y = e.clientY - r.top;
    if (!running) draw();
  });
  canvas.parentElement.addEventListener("pointerleave", function () { pointer.x = pointer.y = -1e4; if (!running) draw(); });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(function (entries) { visible = entries[0].isIntersecting; update(); }).observe(canvas);
  }
  document.addEventListener("visibilitychange", update);
  if (reduce.addEventListener) reduce.addEventListener("change", update);
  update();
})();
