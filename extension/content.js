// SpottyTube widget. Injected on every page by the manifest, and it mounts only
// where a playable video exists (findVideo() is the one answer to that, and it
// looks inside open shadow roots too).
//
// The URL is taken from the page; the two time indexes are taken from the
// player's current position. One button drives both: click = in-point,
// second click = out-point, hold = reset.

(() => {
  "use strict";
  if (window.__spottytubeLoaded) return;
  // The manifest injects on every URL, so most pages have nothing to play. A
  // page without a playable video must leave no DOM footprint at all: return
  // before the pair is built or the shadow host is attached. YouTube is exempt
  // because its player element can appear after the document settles. Any other
  // page whose player also arrives late (nfb.ca builds it in a shadow root,
  // x.com inserts it when the post renders) is watched for instead, and the
  // background injects this file again once one shows up.
  if (!findVideo() && !isYouTube()) {
    waitForVideo();
    return;
  }
  window.__spottytubeLoaded = true;

  const pair = window.SpottySelection.createPair();
  const MAX_LOOP = window.SpottySelection.MAX_LOOP;
  const countdown = window.SpottySelection.createCountdown();
  const rate = window.SpottySpeed.create();
  const LONG_PRESS_MS = 550;
  const POLL_MS = 1200;
  const POLL_LIMIT_MS = 16 * 60 * 1000;
  const FOLDER_POLL_MS = 1000;
  const FOLDER_WAIT_MS = 15 * 60 * 1000;   // the bridge gives up on the dialog then
  const RATE_MS = 500;
  // How often the panel asks the bridge what can take a sample: often while
  // nothing can (a cable just plugged in, a card just inserted), less once
  // something can.
  const STATUS_WAIT_MS = 5000;
  const STATUS_READY_MS = 20000;
  const COUNTDOWN_MS = 200;

  // The band a voice lives in: 200 Hz to drop the rumble under it, 3 kHz to
  // drop the hiss above it. A shortcut over four real settings, not a setting
  // of its own, so nothing is posted for it and nothing is hidden when it is
  // used: the four controls show exactly what Save will send.
  const SPEECH_BAND = { highpass_hz: 200, lowpass_hz: 3000 };
  const SPEECH_KEYS = ["highpass", "highpass_hz", "lowpass", "lowpass_hz"];

  const ui = { collapsed: false, left: null, top: null,
             busy: false, timer: null, online: null, ready: false, transport: null,
             notReadyText: null, shown: true, browsing: false, card: null,
             urlStartDone: false, pairKey: null, snapDone: false, carriedDone: false, restored: false,
             cfg: null, cfgLive: false };

  // --- page facts ---------------------------------------------------------

  function isYouTube() {
    return /(^|\.)youtube\.com$/.test(location.hostname);
  }

  // The YouTube video id, parsed from the query or a shorts/live/embed path.
  // Only YouTube has an id; every other page is labelled by its hostname.
  function videoId() {
    const fromQuery = new URLSearchParams(location.search).get("v");
    if (fromQuery) return fromQuery;
    const shorts = location.pathname.match(/^\/(?:shorts|live|embed)\/([A-Za-z0-9_-]{11})/);
    return shorts ? shorts[1] : null;
  }

  // A sharing link can name the second it starts at, and the shape differs by
  // site: YouTube and Facebook write t=, Rumble and YouTube embeds start=,
  // Vimeo puts it in the hash as #t=. Seconds ("90"), "90s", "1m30s" and
  // "1:30" all appear. x.com reuses t= for an opaque share token and TikTok
  // uses _t= for the same, so anything that is not a time has to read as no
  // time at all: a token must never become a seek position.
  function parseLinkTime(raw) {
    const text = String(raw == null ? "" : raw).trim().toLowerCase();
    if (!text || text.length > 16) return null;
    let parts = text.match(/^(\d+):(\d{1,2}):(\d{1,2})$/);
    if (parts) return Number(parts[1]) * 3600 + Number(parts[2]) * 60 + Number(parts[3]);
    parts = text.match(/^(\d+):(\d{1,2})$/);
    if (parts) return Number(parts[1]) * 60 + Number(parts[2]);
    parts = text.match(/^(\d+(?:\.\d+)?)s?$/);
    if (parts) return Number(parts[1]);
    parts = text.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/);
    if (parts && (parts[1] || parts[2] || parts[3])) {
      return Number(parts[1] || 0) * 3600 + Number(parts[2] || 0) * 60 + Number(parts[3] || 0);
    }
    return null;
  }

  // The start second the page's own address names, or null. The hash is read
  // too, because Vimeo and older YouTube links carry #t= there.
  function linkStartSeconds(href) {
    const text = String(href || "");
    const cut = text.indexOf("#");
    const hash = cut >= 0 ? text.slice(cut + 1) : "";
    const asked = text.indexOf("?");
    const query = asked >= 0 ? text.slice(asked + 1).split("#")[0] : "";
    const pools = [new URLSearchParams(query), new URLSearchParams(hash)];
    for (const pool of pools) {
      for (const key of ["t", "start"]) {
        let at = null;
        try { at = parseLinkTime(pool.get(key)); } catch { at = null; }
        if (at !== null && at > 0) return at;
      }
    }
    // Rumble and Twitch also take a bare fragment (#5m30s, #01h00m). A bare
    // fragment is read only when it is written as a time -- letters or a colon
    // -- because a plain number after # is a section id on plenty of pages and
    // must never become a seek position.
    if (hash && hash.indexOf("=") < 0 && /[hms:]/.test(hash)) {
      const bare = parseLinkTime(hash);
      if (bare !== null && bare > 0) return bare;
    }
    return null;
  }

  // Shadow roots hide players from document.querySelector: nfb.ca keeps its
  // <video> in one, 275 roots deep in the widget stack. Walk the open roots,
  // nearest first, and stop at the first hit. Closed roots stay invisible to
  // any script, so a page using one cannot be helped from here.
  function deepQuery(selector) {
    const roots = [document];
    for (let i = 0; i < roots.length; i++) {
      const hit = roots[i].querySelector(selector);
      if (hit) return hit;
      roots[i].querySelectorAll("*").forEach((el) => {
        if (el.shadowRoot) roots.push(el.shadowRoot);
      });
    }
    return null;
  }

  // The first element that can actually play. A video.js player marks its tech
  // element, YouTube has its own, and everything else is a plain <video>. This
  // is the single source of truth for both "is there a video" and "where is
  // playback", so everything goes through deepQuery and nothing repeats it.
  // The hit is kept on the function while it stays in the document: the walk is
  // not free on a page with hundreds of shadow roots, and this runs on every
  // poll. Kept self-contained (no outer binding) so a test can run it alone.
  function findVideo() {
    if (findVideo.el && findVideo.el.isConnected) return findVideo.el;
    findVideo.el = deepQuery("video.vjs-tech")
      || deepQuery("video.html5-main-video")
      || deepQuery("video");
    return findVideo.el;
  }

  // A <dialog open> or an open popover lives in the browser's top layer, and
  // nothing outside that layer can paint above it, whatever its z-index: nfb.ca
  // plays the film in a dialog inside a shadow root, and the panel stayed
  // invisible there while it was attached to the document. So the host follows
  // the video into the same layer. With no layer in play, the document.
  function hostParent() {
    let node = findVideo();
    let top = null;
    while (node) {
      if (node.nodeType === 1 && node.matches("dialog[open], :popover-open")) top = node;
      const parent = node.parentNode;
      node = parent || (node.getRootNode ? node.getRootNode().host : null);
    }
    return top || document.documentElement;
  }

  function isVideoJs() {
    return !!(deepQuery(".video-js") || deepQuery("video.vjs-tech"));
  }

  // A player that streams over HLS or DASH hands the <video> element a blob: or
  // mediasource: address, so the element's src tells a downloader nothing.
  // nfb.ca does exactly this. The playlist request that fed the stream is still
  // visible to the page in its resource timings, and that URL is a real http(s)
  // address a downloader can open, so prefer the newest one.
  function streamUrl() {
    let entries;
    try {
      entries = performance.getEntriesByType("resource");
    } catch (e) {
      return "";
    }
    if (!entries || !entries.length) return "";
    // The first playlist the player asked for is the master; the variants come
    // after it. A media playlist works too, it just pins one quality.
    for (const entry of entries) {
      const url = String((entry && entry.name) || "").split("#")[0];
      if (!/^https?:/i.test(url)) continue;
      if (/\.(m3u8|mpd)(\?|$)/i.test(url)) return url;
    }
    return "";
  }

  // No player yet. Watch for one without building anything, then ask the
  // background to inject these files again: a content script cannot start
  // itself, and the manifest only injects once. Building no DOM here is the
  // whole point, so this adds a listener and an observer and nothing else.
  // A mutation is only a hint: findVideo() still decides whether a video is
  // there, so a page that never plays anything stays untouched.
  function waitForVideo() {
    if (window.__spottytubeWaiting) return;    // one watcher per page
    window.__spottytubeWaiting = true;
    let timer = 0;
    let observer = null;
    const check = () => {
      if (!findVideo()) return;
      if (observer) observer.disconnect();
      document.removeEventListener("play", check, true);
      window.__spottytubeWaiting = false;
      try {
        // The callback swallows lastError: the extension may have been
        // unloaded, and that is not the page's problem.
        chrome.runtime.sendMessage({ type: "videoAppeared" }, () => void chrome.runtime.lastError);
      } catch (_) { /* no runtime: nothing to ask */ }
    };
    // A render inserts a whole subtree, so the check is coalesced rather than
    // walking the page once per mutation record.
    observer = new MutationObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(check, 250);
    });
    observer.observe(document.documentElement, { childList: true, subtree: true });
    // A player restored from the bfcache or started by the user announces
    // itself this way and needs no mutation first.
    document.addEventListener("play", check, true);
  }

  // What the bridge should hand to the downloader: the page the video is on.
  // The downloader's own extractor resolves it, mints a fresh signed URL and
  // sends the headers the CDN checks. A URL lifted out of the player carries
  // none of that: it expires, and its host answers 410 to every byte fetched
  // without the page's Referer. YouTube keeps its canonical watch URL.
  function sourceUrl() {
    if (isYouTube()) {
      const id = videoId();
      return id ? `https://www.youtube.com/watch?v=${id}` : location.href;
    }
    return location.href;
  }

  // The address the player itself was fed, offered as a fallback for a page the
  // downloader cannot extract. A video.js player that already holds a resolved
  // media URL gives that. A streaming player hands its <video> a blob: or
  // mediasource: address that exists only inside this page (the bridge rejects
  // it and no downloader could open it), so the playlist the stream was built
  // from is the answer. Nothing usable means nothing sent.
  function mediaUrl() {
    if (isYouTube()) return "";
    if (isVideoJs()) {
      const el = findVideo();
      const media = (el && (el.currentSrc || el.src)) || "";
      if (/^https?:/i.test(media)) return media;
    }
    return streamUrl();
  }

  function sourceLabel() {
    if (isYouTube()) return videoId() || "no video";
    if (!findVideo()) return "no video";
    return location.hostname || "no video";
  }

  // A coarse player key the gear panel keys its per-player choices off. Only
  // YouTube and Vimeo are named; video.js is feature-detected and every other
  // HTML5 embed player falls through to the generic default.
  function sourceKind() {
    if (isYouTube()) return "youtube";
    if (/(^|\.)vimeo\.com$/.test(location.hostname)) return "vimeo";
    if (isVideoJs()) return "videojs";
    return "generic";
  }

  function position() {
    const el = findVideo();
    return el && isFinite(el.currentTime) ? el.currentTime : null;
  }

  // A live player reports an open-ended duration, so it has no out-point to
  // pick against: the furthest second it can show is its seekable edge, and
  // that edge is the broadcast clock the sample range is picked in. A finished
  // broadcast (or any ordinary video) has a finite duration and returns null.
  // YouTube's and Rumble's DVR players are the exceptions: they report a
  // finite duration that grows with the broadcast, so each site's own live
  // marker is what says it is live.
  function liveBadgeShown() {
    const selectors = [".ytp-live-badge", ".video-header-live-info"];
    if (typeof document === "undefined") return false;
    for (const sel of selectors) {
      const node = document.querySelector(sel);
      if (!node) continue;
      if (typeof getComputedStyle === "function") {
        const st = getComputedStyle(node);
        if (st && (st.display === "none" || st.visibility === "hidden")) continue;
      }
      return true;
    }
    return false;
  }

  function liveEdge() {
    const el = findVideo();
    if (!el) return null;
    const open = !isFinite(el.duration) || el.duration <= 0;
    if (!open && !liveBadgeShown()) return null;
    const ranges = el.seekable;
    if (!ranges || !ranges.length) return null;
    const edge = ranges.end(ranges.length - 1);
    return isFinite(edge) ? edge : null;
  }

  // Real playback only: a paused or finished player is a stopped clock. The
  // countdown freezes while this is false and never picks an out-point then.
  function playerPlaying() {
    const el = findVideo();
    return !!(el && !el.paused && !el.ended);
  }

  function fmt(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
  }

  // --- widget -------------------------------------------------------------

  const host = document.createElement("div");
  host.id = "spottytube-host";
  const root = host.attachShadow({ mode: "open" });

  root.innerHTML = `
    <style>
      :host { all: initial; }
      .panel {
        position: fixed; z-index: 2147483000; width: 268px;
        right: 16px; bottom: 96px;
        background: #16181d; color: #e8e9ec;
        border: 1px solid #2b2f37; border-radius: 12px;
        box-shadow: 0 12px 32px rgba(0,0,0,.5);
        font: 13px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif;
        user-select: none; overflow: hidden;
      }
      .panel.collapsed .body { display: none; }
      .bar {
        display: flex; align-items: center; gap: 8px;
        padding: 9px 10px; background: #1c1f26; cursor: grab;
        border-bottom: 1px solid #262a33;
      }
      .bar.dragging { cursor: grabbing; }
      .dot { width: 8px; height: 8px; border-radius: 50%; background: #6b7280; flex: none; }
      .dot.on { background: #3ecf8e; box-shadow: 0 0 6px #3ecf8e88; }
      .dot.off { background: #e5484d; }
      .name { font-weight: 600; letter-spacing: .02em; }
      .ver { font-size: 10px; opacity: .45; }
      /* The label is the page's hostname off YouTube, and a hostname has no
         upper bound: as a flex item its min-content used to push the gear and
         fold buttons past the panel's right edge, where the panel's
         overflow:hidden clipped them -- and a collapsed panel with no fold
         button can never be opened again. So the label gives way and the two
         buttons never do. */
      .vid {
        margin-left: auto; min-width: 0; overflow: hidden;
        text-overflow: ellipsis; white-space: nowrap;
        font: 11px/1 ui-monospace, monospace; color: #8b93a1;
      }
      .fold {
        all: unset; cursor: pointer; color: #8b93a1; padding: 2px 4px;
        font-size: 15px; line-height: 1; border-radius: 4px;
        flex: none;   /* after all:unset, which resets flex to 0 1 auto */
      }
      .fold:hover { color: #fff; background: #2a2e37; }
      /* minmax(0, 1fr): a long unbroken line (a folder path) wraps instead of
         widening the column past the panel. */
      .body { padding: 10px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 9px; }
      .times { display: grid; grid-template-columns: 1fr 1fr auto; gap: 8px; }
      .cell { background: #0f1115; border: 1px solid #262a33; border-radius: 8px; padding: 6px 8px; }
      .cell label { display: block; font-size: 9px; letter-spacing: .12em; color: #7d8494; }
      .cell output { font: 500 16px/1.25 ui-monospace, SFMono-Regular, monospace; color: #f0f1f4; }
      .cell.empty output { color: #4b5262; }
      .len output { color: #f5c451; }
      .len.over output { color: #ff6b6b; }
      .countdown { display: flex; align-items: baseline; justify-content: center; gap: 6px; margin-top: -3px; }
      .countdown .cdlabel { font-size: 9px; letter-spacing: .12em; color: #7d8494; }
      .countdown output { font: 700 16px/1.2 ui-monospace, SFMono-Regular, monospace; color: #f0f1f4; }
      .countdown.danger .cdlabel { color: #ff5252; }
      .countdown.danger output { color: #ff5252; }
      .countdown.danger.blink-off .cdlabel, .countdown.danger.blink-off output { visibility: hidden; }
      .setrow {
        display: grid; grid-template-columns: 75% minmax(0, 1fr);
        gap: 4px; align-items: stretch;
      }
      .set {
        all: unset; display: block; box-sizing: border-box; width: 100%; text-align: center;
        padding: 11px 8px; border-radius: 8px; cursor: pointer;
        background: #f5c451; color: #16181d; font-weight: 700; letter-spacing: .06em;
        font-size: 12px; transition: filter .1s, background .1s;
      }
      .set:hover { filter: brightness(1.08); }
      .set.armed { background: #3ecf8e; }
      .set.holding { background: #e5484d; color: #fff; }
      /* Two quick toggles beside the set button, each half its height: orange
         when off, green when on, the same green the armed set button uses. */
      .quicks { display: grid; grid-template-rows: 1fr 1fr; gap: 3px; min-width: 0; }
      .quick {
        all: unset; box-sizing: border-box; display: grid; place-items: center;
        cursor: pointer; border-radius: 6px; background: #f08c2e; color: #16181d;
        font-weight: 700; font-size: 10px; letter-spacing: .04em; line-height: 1;
        padding: 0 2px; min-height: 0; transition: filter .1s, background .1s;
      }
      .quick:hover { filter: brightness(1.08); }
      .quick.on { background: #3ecf8e; }
      .quick:disabled { opacity: .45; cursor: default; }
      .hint { font-size: 10.5px; color: #7d8494; text-align: center; margin-top: -3px; }
      .speedrow {
        display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: center;
      }
      .speed {
        -webkit-appearance: none; appearance: none; width: 100%; height: 4px; margin: 0;
        border-radius: 4px; background: #262a33; outline: none; cursor: pointer;
      }
      .speed::-webkit-slider-thumb {
        -webkit-appearance: none; appearance: none; width: 14px; height: 14px;
        border-radius: 50%; background: #f5c451; border: 0; cursor: pointer;
      }
      .speed:disabled { opacity: .45; cursor: default; }
      .speed:disabled::-webkit-slider-thumb { background: #7d8494; cursor: default; }
      .rate {
        min-width: 48px; text-align: right;
        font: 500 12px/1 ui-monospace, SFMono-Regular, monospace; color: #f0f1f4;
      }
      .snap {
        all: unset; box-sizing: border-box; width: 100%; text-align: center; cursor: pointer;
        padding: 6px 0; border-radius: 7px; background: #0f1115;
        border: 1px solid #262a33; color: #98a0b0; font-size: 11px; letter-spacing: .05em;
      }
      .snap.on { background: #24303f; border-color: #3c5070; color: #dfe8f5; font-weight: 600; }
      .snap.on .snapdot { background: #3ecf8e; }
      .snapdot {
        display: inline-block; width: 6px; height: 6px; border-radius: 50%;
        background: #4b5262; margin-right: 5px; vertical-align: 1px;
      }
      .send {
        all: unset; box-sizing: border-box; width: 100%; text-align: center; cursor: pointer;
        padding: 9px; border-radius: 8px; background: #2a2e37; color: #e8e9ec;
        border: 1px solid #363b46; font-weight: 600; font-size: 12px;
      }
      .send:hover:not(:disabled) { background: #333844; }
      .send:disabled { opacity: .45; cursor: default; }
      .status {
        font-size: 11px; line-height: 1.35; color: #98a0b0;
        max-height: 84px; overflow-y: auto; white-space: pre-wrap; overflow-wrap: anywhere;
      }
      .status.ok { color: #3ecf8e; }
      .status.err { color: #ff8a8a; }
      .status.busy { color: #f5c451; }
      .status a { color: #7fb4ff; }
      .cards { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; }
      .card {
        display: grid; grid-template-columns: minmax(0, 1fr); gap: 5px; padding: 6px 8px; border-radius: 8px;
        background: #0f1115; border: 1px solid #262a33;
      }
      .card.inuse { border-color: #2c5b46; }
      .cname { font: 500 12px/1.3 ui-monospace, SFMono-Regular, monospace; color: #f0f1f4;
               overflow-wrap: anywhere; }
      .cinfo { font-size: 10.5px; color: #7d8494; }
      .card.inuse .cinfo { color: #3ecf8e; }
      .cuse {
        all: unset; box-sizing: border-box; text-align: center; cursor: pointer;
        padding: 5px 8px; border-radius: 6px; font-size: 11px; font-weight: 600;
        background: #2a2e37; color: #e8e9ec; border: 1px solid #363b46;
      }
      .cuse:hover:not(:disabled) { background: #333844; }
      .cuse:disabled { opacity: .5; cursor: default; }

      /* --- settings panel (gear button in the bar) ------------------------ */
      .gear {
        all: unset; cursor: pointer; color: #8b93a1; padding: 2px 4px;
        font-size: 14px; line-height: 1; border-radius: 4px;
        flex: none;   /* see .vid: the label shrinks, the buttons do not */
      }
      .gear:hover { color: #fff; background: #2a2e37; }
      .panel.settings {
        width: 330px; max-height: 78vh;
        display: flex; flex-direction: column;
      }
      /* author display beats the UA [hidden] rule: the flex panel needs its
         own hide or the settings sheet would sit open on every page load */
      .panel.settings[hidden] { display: none; }
      .panel.settings .bar { cursor: default; flex: none; }
      .sbody {
        padding: 10px 10px 6px; overflow-y: auto; min-height: 0; flex: 1 1 auto;
        display: grid; gap: 4px; align-content: start;
        /* Expanding Advanced outgrows the 78vh panel, so this body is the one
           and only scroll container: wheel, trackpad, touch and arrow keys all
           reach every row. The scrollbar itself stays hidden -- the panel is a
           sheet, not a scrollbox -- but nothing here clips or shortens rows. */
        scrollbar-width: none;          /* Firefox */
        -ms-overflow-style: none;       /* legacy Edge */
      }
      .sbody::-webkit-scrollbar { width: 0; height: 0; }
      .sfoot {
        flex: none; padding: 8px 10px 10px;
        border-top: 1px solid #262a33; background: #16181d;
      }
      .ssec {
        font-size: 10px; letter-spacing: .12em; text-transform: uppercase;
        color: #7d8494; margin: 8px 0 2px;
      }
      .ssec:first-child { margin-top: 0; }
      /* A collapsible head is a div, not a button, so it carries
         aria-expanded and answers Enter/Space to stay keyboard-reachable. */
      .ssec.toggle {
        display: flex; align-items: center; justify-content: space-between;
        cursor: pointer; user-select: none;
      }
      .ssec.toggle:hover { color: #d6dae2; }
      .ssec.toggle::after { content: "▸"; font-size: 9px; }
      .ssec.toggle[aria-expanded="true"]::after { content: "▾"; }
      /* same trap as the panel: author display beats the UA [hidden] rule */
      .sgroup { display: block; }
      .sgroup[hidden] { display: none; }
      .srow { display: grid; grid-template-columns: 1fr 132px; gap: 8px; align-items: center; padding: 1px 0; }
      .srow label { font-size: 11.5px; color: #d6dae2; cursor: help; }
      .srow select, .srow input[type="number"], .srow input[type="text"] {
        background: #0f1115; border: 1px solid #262a33; border-radius: 6px;
        color: #f0f1f4; font: 12px/1.3 ui-monospace, SFMono-Regular, monospace;
        padding: 4px 6px; box-sizing: border-box; width: 100%;
      }
      .srow select:focus, .srow input:focus { outline: none; border-color: #f5c451; }
      /* A greyed row must look greyed. The row's own background and colour beat
         Brave's default disabled style, so the state needs a rule of its own. */
      .srow select:disabled, .srow input:disabled { opacity: .45; cursor: default; }
      .srow input[type="checkbox"] {
        justify-self: start; width: 16px; height: 16px; accent-color: #3ecf8e; cursor: pointer;
      }
      .smsg { font-size: 11px; color: #98a0b0; white-space: pre-wrap; min-height: 14px; }
      .smsg.ok { color: #3ecf8e; }
      .smsg.err { color: #ff8a8a; }
      .smsg.warn { color: #f5c451; }
      .sactions { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px; }
      .s-save, .s-cancel {
        all: unset; box-sizing: border-box; text-align: center; cursor: pointer;
        padding: 8px; border-radius: 8px; font-weight: 600; font-size: 12px;
      }
      .s-save { background: #f5c451; color: #16181d; }
      .s-save:hover:not(:disabled) { filter: brightness(1.08); }
      .s-save:disabled { opacity: .5; cursor: default; }
      .s-cancel { background: #2a2e37; color: #e8e9ec; border: 1px solid #363b46; }
      .s-cancel:hover:not(:disabled) { background: #333844; }
      .s-cancel:disabled { opacity: .5; cursor: default; }
      .s-restart {
        all: unset; box-sizing: border-box; display: block; width: 100%;
        text-align: center; cursor: pointer; margin-top: 8px; padding: 7px 8px;
        border-radius: 8px; font-weight: 600; font-size: 11px;
        background: #20242c; color: #c9ced8; border: 1px solid #363b46;
      }
      .s-restart:hover:not(:disabled) { background: #2a2f3a; color: #fff; }
      .s-restart:disabled { opacity: .5; cursor: default; }

      [hidden] { display: none !important; }
    </style>
    <div class="panel">
      <div class="bar">
        <span class="dot" title="bridge status"></span>
        <span class="name">SpottyTube</span>
        <span class="ver" title="extension version"></span>
        <span class="vid"></span>
        <button class="gear" title="SpottyTube settings">&#9881;</button>
        <button class="fold" title="collapse">&#8211;</button>
      </div>
      <div class="body">
        <div class="times">
          <div class="cell empty" data-k="start"><label for="spottytube-out-start">START</label><output id="spottytube-out-start">&#8211;&#8211;</output></div>
          <div class="cell empty" data-k="end"><label for="spottytube-out-end">END</label><output id="spottytube-out-end">&#8211;&#8211;</output></div>
          <div class="cell len"><label for="spottytube-out-len">LEN</label><output id="spottytube-out-len">&#8211;&#8211;</output></div>
        </div>
        <div class="countdown" hidden><span class="cdlabel">AUTO-END IN</span><output>42s</output></div>
        <div class="setrow">
          <button class="set">SET START</button>
          <div class="quicks">
            <button class="quick qbpm" aria-pressed="false" title="BPM sync: slice the sample to its detected beat">BPM</button>
            <button class="quick qvox" aria-pressed="false" title="VOX: isolate the speech band (200 Hz to 3 kHz)">VOX</button>
          </div>
        </div>
        <div class="hint">click: start, then end &middot; hold: reset</div>
        <div class="speedrow">
          <input class="speed" type="range" min="0.25" max="2" step="0.05" value="1"
                 aria-label="playback speed">
          <output class="rate">1.00x</output>
        </div>
        <button class="snap" aria-pressed="false"><span class="snapdot"></span><span class="snaptext">SNAP TO PLAYER</span></button>
        <button class="send" disabled>Send to deck</button>
        <div class="status"></div>
        <div class="cards" hidden></div>
      </div>
    </div>
    <div class="panel settings" hidden>
      <div class="bar">
        <span class="dot" hidden></span>
        <span class="name">Settings</span>
        <span class="vid" title="every setting applies on save &#8212; no restart">applies on save</span>
        <button class="fold s-close" title="close settings">&#10005;</button>
      </div>
      <div class="sbody">
        <div class="sfields"></div>
      </div>
      <div class="sfoot">
        <div class="smsg"></div>
        <div class="sactions">
          <button class="s-save" title="validate, store and apply every setting now &#8212; takes effect on the next save, tick and config write, no restart">Save</button>
          <button class="s-cancel" title="discard the changes and close">Cancel</button>
        </div>
        <button class="s-restart" title="restart the local bridge service so it reloads the code on disk &#8212; about 2s downtime; unsaved edits are reloaded from the bridge">Restart bridge service</button>
      </div>
    </div>
  `;

  host.style.display = "none";   // until the popup's switch is read
  hostParent().appendChild(host);

  const el = {
    panel: root.querySelector(".panel"),
    bar: root.querySelector(".bar"),
    dot: root.querySelector(".dot"),
    vid: root.querySelector(".vid"),
    ver: root.querySelector(".ver"),
    fold: root.querySelector(".fold"),
    start: root.querySelector('[data-k="start"]'),
    end: root.querySelector('[data-k="end"]'),
    len: root.querySelector(".len"),
    countdown: root.querySelector(".countdown"),
    set: root.querySelector(".set"),
    qbpm: root.querySelector(".qbpm"),
    qvox: root.querySelector(".qvox"),
    send: root.querySelector(".send"),
    speed: root.querySelector(".speed"),
    rate: root.querySelector(".rate"),
    snap: root.querySelector(".snap"),
    snaptext: root.querySelector(".snaptext"),
    status: root.querySelector(".status"),
    cards: root.querySelector(".cards"),
    gear: root.querySelector(".gear"),
    settings: root.querySelector(".panel.settings"),
    sfields: root.querySelector(".sfields"),
    smsg: root.querySelector(".smsg"),
    ssave: root.querySelector(".s-save"),
    scancel: root.querySelector(".s-cancel"),
    sclose: root.querySelector(".s-close"),
    srestart: root.querySelector(".s-restart")
  };

  // --- rendering ----------------------------------------------------------

  function setStatus(text, kind = "") {
    el.status.textContent = text || "";
    el.status.className = "status" + (kind ? " " + kind : "");
  }

  // The countdown row: visible while an in-point is waiting for its out-point,
  // red and blinking through the model's danger window. The flash phase comes
  // from the model, not from CSS, so what the tests pin is what blinks.
  function renderCountdown(st) {
    const live = Boolean(st && st.running && !st.expired);
    el.countdown.hidden = !live;
    if (!live) return;
    el.countdown.classList.toggle("danger", st.danger);
    el.countdown.classList.toggle("blink-off", st.danger && !st.flashOn);
    el.countdown.querySelector("output").textContent = `${st.remaining}s`;
  }

  // "63s at 1.50x → 42s" when the speed moves the stored length; "63s" at 1x.
  function deckLabel(duration, sp, stored) {
    if (sp.speed === 1 || stored === null) return `${duration}s`;
    return `${duration}s at ${sp.label} \u2192 ${Math.round(stored * 10) / 10}s`;
  }

  function render() {
    const sp = rate.state();
    const s = pair.state();
    // The 42 s ceiling is on what the deck stores: the picked range divided
    // by the speed it was heard at. A 63 s range at 1.5x is a 42 s sample and
    // fits, so the raw-range verdict must not veto it here.
    const stored = window.SpottySpeed.outputSeconds(s.duration, sp.speed);
    const overDeck = stored !== null && stored > MAX_LOOP + 1e-9;

    el.start.classList.toggle("empty", s.start === null);
    el.start.querySelector("output").textContent = s.start === null ? "\u2013\u2013" : fmt(s.start);
    el.end.classList.toggle("empty", s.end === null);
    el.end.querySelector("output").textContent = s.end === null ? "\u2013\u2013" : fmt(s.end);

    el.len.classList.toggle("over", overDeck);
    el.len.querySelector("output").textContent =
      stored === null ? "\u2013\u2013" : `${Math.round(stored * 10) / 10}s`;
    el.len.title = s.duration === null
      ? ""
      : `${s.duration}s of source at ${sp.label} \u2192 ${Math.round(stored * 10) / 10}s on the deck`;

    el.set.textContent = s.complete ? "NEW SELECTION" : (s.start === null ? "SET START" : "SET END");
    el.set.classList.toggle("armed", s.start !== null && !s.complete);

    const bpmOn = quickOnValues(settingsState.values, "slice_to_beat");
    const voxOn = quickOnValues(settingsState.values, "speech");
    el.qbpm.classList.toggle("on", bpmOn);
    el.qbpm.setAttribute("aria-pressed", String(bpmOn));
    el.qbpm.title = `BPM sync (slice the sample to its detected beat): ${bpmOn ? "on" : "off"}`;
    el.qvox.classList.toggle("on", voxOn);
    el.qvox.setAttribute("aria-pressed", String(voxOn));
    el.qvox.title = `VOX (isolate the speech band 200 Hz to 3 kHz): ${voxOn ? "on" : "off"}`;

    el.speed.value = String(sp.speed);
    el.speed.disabled = sp.snap;
    el.rate.textContent = sp.label;
    el.snap.classList.toggle("on", sp.snap);
    el.snap.setAttribute("aria-pressed", sp.snap ? "true" : "false");
    el.snaptext.textContent = sp.snap ? "SNAPPED TO PLAYER" : "SNAP TO PLAYER";
    el.snap.title = sp.snap
      ? "speed follows the player; move the slider to take over"
      : (sp.player === null
          ? "follow the player's speed"
          : `follow the player's speed (now ${window.SpottySpeed.label(sp.player)})`);

    el.send.disabled = !s.complete || overDeck || ui.busy || !ui.ready;
    el.send.textContent = ui.busy ? "Working\u2026" : sendLabel();
    el.send.title = sendTitle();

    const label = sourceLabel();
    el.vid.textContent = label;
    // The bar's label can be ellipsized (a hostname is unbounded), so the full
    // text is still readable on hover.
    el.vid.title = label;
    el.panel.classList.toggle("collapsed", ui.collapsed);
    el.fold.innerHTML = ui.collapsed ? "+" : "&#8211;";
    el.bar.style.cursor = "";
    renderCountdown(countdown.running() ? countdown.tick(Date.now()) : null);
  }

  // The button names where the sample goes now: the deck over USB, the card in
  // a reader, or the folder standing in for it.
  function destination() {
    if (!ui.ready) return null;
    if (ui.transport === "card") return ui.card && ui.card.folder ? "folder" : "card";
    return ui.transport;
  }

  function sendLabel() {
    const where = destination();
    return where === "folder" ? "Save to folder"
      : where === "card" ? "Save to card"
      : "Send to deck";
  }

  function sendTitle() {
    const where = destination();
    if (where === "folder") return `saves to the folder ${ui.card.root}`;
    if (where === "card") return `saves to the card in ${ui.card.root}`;
    if (where === "usb") return "sends to the Spotykach over USB";
    return "";
  }

  function showOffline(message) {
    ui.online = false;
    ui.ready = false;
    ui.transport = null;
    el.dot.className = "dot off";
    el.dot.title = message || "bridge offline";
    setStatus(message || "bridge not running", "err");
    render();
  }

  // The instrument is the thing that can be missing even when the bridge is
  // fine: no USB cable into a powered Spotykach and no card in a reader leaves
  // nothing that can take a sample, and the dot goes red instead of pretending
  // the send button will work.
  function showNotReady(detail) {
    ui.online = true;
    ui.ready = false;
    ui.transport = null;
    el.dot.className = "dot off";
    el.dot.title = detail || "no usb device and no card";
    ui.notReadyText = detail || "no instrument — connect usb or insert the card";
    // While the folder dialog is open, its "choose the folder" line stays.
    if (!ui.browsing) setStatus(ui.notReadyText, "err");
    render();
  }

  function showOnline(transport, card = null) {
    ui.online = true;
    ui.ready = true;
    ui.transport = transport || null;
    ui.card = card;
    el.dot.className = "dot on";
    el.dot.title = transport ? `ready over ${transport}` : "bridge running";
    render();
  }

  // --- time selection -----------------------------------------------------

  // The count follows the in-point: armed whenever a start is picked (moved
  // and restarted included), stopped the moment an out-point exists or
  // everything is cleared.
  function syncCountdown(action) {
    if (action === "start" || action === "restart" || action === "start-moved") {
      countdown.arm(Date.now());
    } else if (action === "end" || action === "end-too-long" || action === "reset") {
      countdown.disarm();
    }
  }

  function tickCountdown() {
    if (!alive()) { teardown(); return; }
    if (!countdown.running()) return;
    const now = Date.now();
    const playing = playerPlaying();
    if (playing) countdown.resume(now);
    else countdown.pause(now);
    const st = countdown.tick(now);
    if (st.expired && playing) { autoEnd(); return; }
    renderCountdown(st);
  }

  // Zero reached with no out-point clicked: the player's position at the
  // elapse becomes the out-point, through the same state machine a manual
  // SET END press goes through. One difference: the countdown is wall-clock
  // while the deck cap is on stored seconds, so at speeds below 1x the
  // position can edge a hair past the cap (32s at 0.75x stores as 42.7s).
  // The clamp trims the source end so the stored length always fits.
  function autoEnd() {
    if (pair.state().complete) { countdown.disarm(); render(); return; }
    const raw = position();
    if (raw === null) {
      countdown.disarm();
      render();
      setStatus(`${MAX_LOOP}s elapsed \u2014 no player position, out-point not set`, "err");
      return;
    }
    const sp = rate.state();
    const at = window.SpottySelection.clampOutPoint(pair.state().start, raw, sp.speed);
    const result = pair.click(at, sp.speed);
    syncCountdown(result.action);
    render();
    const stored = window.SpottySpeed.outputSeconds(result.duration, sp.speed);
    if (result.action === "end") {
      const trimmed = at < raw
        ? ` \u2014 end trimmed from ${fmt(Math.floor(raw))} to fit the ${MAX_LOOP}s deck cap`
        : "";
      setStatus(`${MAX_LOOP}s elapsed \u2014 out-point set automatically: ` +
                `${fmt(result.start)} \u2192 ${fmt(result.end)} (${deckLabel(result.duration, sp, stored)})${trimmed} \u2014 ready`, "");
    } else if (result.action === "end-too-long") {
      setStatus(`${MAX_LOOP}s elapsed \u2014 the auto out-point makes ${deckLabel(result.duration, sp, stored)}, ` +
                `over the ${MAX_LOOP}s deck maximum. Click to start a new pair, hold to clear.`, "err");
    } else if (result.action === "start-moved") {
      setStatus(`${MAX_LOOP}s elapsed \u2014 the player never moved past the in-point; ` +
                "counting down again", "");
    }
  }

  let pressTimer = null;
  let longFired = false;

  // The link's own start second becomes the in-point, once, when the page
  // loads: the click SET START would have made, so the countdown arms and the
  // take ends itself while the player moves. Two guards keep it honest. It
  // decides on the bridge's answer for this page load, so an install cached
  // before the box existed is still served, while a box the user turns on later
  // in the session never fires behind their back on a page already loaded. And
  // it refuses once anything is picked, so a selection the user made is never
  // overridden -- this is a page-load seed, not a mode.
  function autostartFromLink(cfg, fresh) {
    if (!cfg || ui.urlStartDone) return false;
    if (!Object.prototype.hasOwnProperty.call(cfg, "url_autostart")) return false;
    // A remembered payload can be out of date. Only an answer that came from the
    // bridge (or the cache standing in for a bridge that did not reply) decides
    // this page load; anything else leaves the one shot for the live settings.
    if (!fresh) return false;
    ui.urlStartDone = true;
    if (!cfg.url_autostart) return false;
    const at = linkStartSeconds(location.href);
    if (at === null || pair.state().start !== null) return false;
    const video = findVideo();
    if (video) {
      const end = Number(video.duration);
      if (isFinite(end) && end > 0 && at >= end) return false;
      try { video.currentTime = at; } catch { /* metadata not loaded yet */ }
    }
    const result = pair.click(at, rate.state().speed);
    syncCountdown(result.action);
    render();
    if (result.action === "rejected") {
      setStatus(result.reason, "err");
      return false;
    }
    ui.pairKey = pageKey();
    setStatus(`in-point ${fmt(result.start)} from the link \u2014 play on, then click again`, "");
    return true;
  }

  function tap() {
    const at = position();
    if (at === null) {
      setStatus("no player found on this page", "err");
      return;
    }
    const result = pair.click(at, rate.state().speed);
    syncCountdown(result.action);
    render();

    const sp = rate.state();
    const stored = window.SpottySpeed.outputSeconds(result.duration, sp.speed);
    if (result.action === "rejected") {
      setStatus(result.reason, "err");
    } else if (result.action === "end-too-long") {
      setStatus(`${deckLabel(result.duration, sp, stored)} is over the ${MAX_LOOP}s deck maximum. ` +
                "Click to start a new pair, hold to clear.", "err");
    } else if (result.action === "start-moved") {
      setStatus(`in-point moved to ${fmt(result.start)} (was after the out-point)`, "");
    } else if (result.action === "end") {
      setStatus(`${fmt(result.start)} \u2192 ${fmt(result.end)} (${deckLabel(result.duration, sp, stored)}) — ready`, "");
    } else if (result.action === "restart") {
      setStatus(`new pair from ${fmt(result.start)}`, "");
    } else {
      setStatus(`in-point ${fmt(result.start)} — play on, then click again`, "");
    }
  }

  el.set.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    event.stopPropagation();
    longFired = false;
    el.set.classList.add("holding");
    pressTimer = setTimeout(() => {
      longFired = true;
      const result = pair.reset();
      countdown.disarm();
      el.set.classList.remove("holding");
      render();
      setStatus("times cleared — click to set a new in-point", "");
      return result;
    }, LONG_PRESS_MS);
  });

  el.set.addEventListener("pointerup", (event) => {
    event.preventDefault();
    event.stopPropagation();
    clearTimeout(pressTimer);
    el.set.classList.remove("holding");
    if (!longFired) tap();
  });

  ["pointercancel", "pointerleave"].forEach((name) => {
    el.set.addEventListener(name, () => {
      clearTimeout(pressTimer);
      el.set.classList.remove("holding");
    });
  });

  // YouTube listens for space/k/j/l globally; keep typing and holding inside
  // the widget from moving the player.
  ["keydown", "keyup", "keypress"].forEach((name) => {
    host.addEventListener(name, (event) => event.stopPropagation());
  });

  // --- settings panel ------------------------------------------------------
  //
  // One source of truth: the bridge serves the schema (labels, controls,
  // ranges, hover help) next to the current values, and this panel renders
  // straight from it — a setting added in tools/settings.py shows up here
  // with no edit to this file. Values the widget itself consumes (countdown
  // timing, speed envelope, send preferences) are applied the moment a save
  // succeeds, and cached in chrome.storage.local so the page keeps behaving
  // per the last known settings while the bridge is down.

  const settingsState = {
    open: false, busy: false,
    schema: null, sections: [], values: null,
    inputs: new Map(), fields: {},
    collapsed: new Map()          // section key -> bool, for this panel session
  };

  function applySettings(cfg, fresh) {
    if (!cfg) return;
    ui.cfg = cfg;
    ui.cfgLive = Boolean(fresh);
    try {
      window.SpottySelection.setDangerSeconds(cfg.danger_seconds);
      window.SpottySelection.setFlashMs(cfg.flash_ms);
      window.SpottySpeed.setUiEnvelope({
        min: cfg.speed_min, max: cfg.speed_max,
        step: cfg.speed_step, defaultSpeed: cfg.speed_default
      });
      const env = window.SpottySpeed.uiEnvelope();
      el.speed.min = String(env.min);
      el.speed.max = String(env.max);
      el.speed.step = String(env.step);
      rate.set(rate.state().speed);   // re-clamp into the new envelope
      render();
    } catch { /* setters refuse bad values; the widget runs on built-ins */ }
    autosnapFromPlayer(cfg, fresh);
  }

  function cacheSettings(cfg) {
    if (!alive() || !cfg) return;
    try {
      chrome.storage.local.set({ spottytubeSettings: cfg },
        () => { void chrome.runtime.lastError; });
    } catch { /* ignore */ }
  }

  async function syncSettings() {
    const reply = await ask({ type: "settings" });
    if (reply.ok) {
      settingsState.schema = reply.schema || null;
      settingsState.sections = reply.sections || [];
      settingsState.values = reply.settings || null;
      cacheSettings(reply.settings);
      applySettings(reply.settings, true);
      autostartFromLink(reply.settings, true);
    } else if (ui.cfg) {
      // No bridge: the remembered settings are the best answer there is, so they
      // may settle the one shots this page load gets instead of leaving them
      // waiting for a reply that never comes.
      applySettings(ui.cfg, true);
      autostartFromLink(ui.cfg, true);
    }
    return reply;
  }

  function setSMsg(text, kind) {
    el.smsg.textContent = text || "";
    el.smsg.className = "smsg" + (kind ? " " + kind : "");
  }

  // Which selectors to offer for this player. The bridge sends the per-player
  // map; a stale bridge, or a kind the schema has never heard of, falls back to
  // the full list so the select is never empty. The stored value stays even
  // when this player does not offer it, because a <select> whose value matches
  // no option shows the FIRST one and Save would rewrite a working choice.
  function playerChoices(field, keep) {
    const choices = field.choices || [];
    const allowed = (field.choices_by_player || {})[sourceKind()];
    if (!Array.isArray(allowed)) return choices;
    const shown = choices.filter((choice) => allowed.indexOf(String(choice.value)) !== -1);
    const held = choices.find((choice) => String(choice.value) === String(keep));
    if (held && shown.indexOf(held) === -1) shown.push(held);
    return shown.length ? shown : choices;
  }

  // One settings row: the label carries the schema's help text as its hover
  // description, and the control follows the schema's `control` field.
  function fieldRow(field, value) {
    const node = document.createElement("div");
    node.className = "srow";
    const label = document.createElement("label");
    label.textContent = field.label;
    if (field.help) {
      label.title = field.help;   // on-hover description
      node.title = field.help;
    }
    let input;
    if (field.control === "select") {
      input = document.createElement("select");
      playerChoices(field, value).forEach((choice) => {
        const opt = document.createElement("option");
        opt.value = String(choice.value);
        opt.textContent = choice.label || String(choice.value);
        input.appendChild(opt);
      });
      // A <select> whose value matches no option silently shows the FIRST
      // option, so falling back to "" here made the Placement mode row default
      // to bump (and Save then persisted bump), never the schema's append.
      input.value = value == null ? String(field.default ?? "") : String(value);
    } else if (field.control === "checkbox") {
      input = document.createElement("input");
      input.type = "checkbox";
      input.checked = Boolean(value);
    } else if (field.control === "number") {
      input = document.createElement("input");
      input.type = "number";
      if (field.min != null) input.min = String(field.min);
      if (field.max != null) input.max = String(field.max);
      if (field.step != null) input.step = String(field.step);
      input.value = value == null ? "" : String(value);
    } else {
      input = document.createElement("input");
      input.type = "text";
      input.value = value == null ? "" : String(value);
    }
    // Brave logs "<label> isn't associated with a form field" for a label with
    // no control; htmlFor/id also makes the label a click target for the input.
    input.id = `spottytube-set-${field.key}`;
    label.htmlFor = input.id;
    node.appendChild(label);
    node.appendChild(input);
    return { node, input };
  }

  function sectionOrder(schema) {
    // The bridge sends {key, label, collapsible, collapsed}; an older bridge,
    // or the schema-only fallback below, may still send [key, label] pairs.
    // Both shapes are accepted so a stale bridge cannot blank the panel.
    const raw = settingsState.sections.length ? settingsState.sections : null;
    const entries = raw || (() => {
      const seen = [];
      schema.forEach((field) => {
        if (!seen.some((entry) => entry.key === field.section)) {
          seen.push({ key: field.section, label: field.section });
        }
      });
      return seen;
    })();
    return entries.map((entry) => (Array.isArray(entry)
      ? { key: entry[0], label: entry[1], collapsible: false, collapsed: false }
      : Object.assign({ collapsible: false, collapsed: false }, entry)));
  }

  function renderFields() {
    el.sfields.innerHTML = "";
    settingsState.inputs.clear();
    settingsState.fields = {};
    const schema = settingsState.schema;
    const values = settingsState.values;
    if (!schema || !values) {
      el.ssave.disabled = true;
    } else {
      el.ssave.disabled = false;
      sectionOrder(schema).forEach((section) => {
        // A hidden field is set elsewhere (card_root: the card list), not typed.
        const fields = schema.filter((field) => field.section === section.key && !field.hidden);
        if (!fields.length) return;
        const head = document.createElement("div");
        head.className = section.collapsible ? "ssec toggle" : "ssec";
        head.textContent = section.label;
        el.sfields.appendChild(head);
        let host = el.sfields;
        if (section.collapsible) {
          // Rows go in their own box so collapsing hides them as a group. The
          // remembered state wins over the bridge hint, so the section stays
          // where the user left it while the panel is open.
          const collapsed = settingsState.collapsed.has(section.key)
            ? settingsState.collapsed.get(section.key) : !!section.collapsed;
          const group = document.createElement("div");
          group.className = "sgroup";
          group.hidden = collapsed;
          el.sfields.appendChild(group);
          host = group;
          const setOpen = (open) => {
            group.hidden = !open;
            head.setAttribute("aria-expanded", String(open));
            settingsState.collapsed.set(section.key, !open);
            clampIntoView(el.settings);    // the panel just changed height
          };
          head.setAttribute("aria-expanded", String(!collapsed));
          head.tabIndex = 0;
          head.setAttribute("role", "button");
          head.addEventListener("click", () => setOpen(group.hidden));
          head.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              setOpen(group.hidden);
            }
          });
        }
        fields.forEach((field) => {
          settingsState.fields[field.key] = field;
          const row = fieldRow(field, values[field.key]);
          settingsState.inputs.set(field.key, row.input);
          host.appendChild(row.node);
        });
        if (section.key === "advanced") installSpeechPreset(host);
      });
      syncModelPicker();
      syncSliceDeps();
    }
    clampIntoView(el.settings);   // content height changed: keep the footer reachable
  }

  function collectValues() {
    const out = {};
    settingsState.inputs.forEach((input, key) => {
      const field = settingsState.fields[key];
      if (!field) return;
      if (field.control === "checkbox") out[key] = input.checked;
      else if (field.control === "number") {
        const text = String(input.value).trim();
        // An empty or non-numeric box is passed through as-is; the bridge's
        // validator rejects it with a field name, which beats guessing here.
        out[key] = text === "" ? text : Number(text);
      } else out[key] = input.value;
    });
    return out;
  }

  // rnnoise needs a voice and the other two methods ignore one, so the row is
  // live only while arnndn is selected. The value is left alone: a greyed row
  // says why it does not matter right now without losing the choice.
  function syncModelPicker() {
    const method = settingsState.inputs.get("nr_method");
    const model = settingsState.inputs.get("nr_model");
    if (!method || !model) return;
    const pick = () => { model.disabled = method.value !== "arnndn"; };
    method.addEventListener("change", pick);
    pick();
  }

  // The no-BPM and boundary pickers only describe what the slice box does, so
  // they are live only while it is ticked, and the pad box sits one step
  // further in: it only describes a padded boundary. Same deal as the voice
  // picker: the values are left alone, so each choice is still there when its
  // row comes back on instead of being reset to the schema default.
  function syncSliceDeps() {
    const box = settingsState.inputs.get("slice_to_beat");
    if (!box) return;   // an older bridge sends no beat-slice rows at all
    const noBpm = settingsState.inputs.get("slice_no_bpm");
    const boundary = settingsState.inputs.get("slice_boundary");
    const pad = settingsState.inputs.get("slice_pad_ms");
    const pick = () => {
      const on = box.checked;
      if (noBpm) noBpm.disabled = !on;
      if (boundary) boundary.disabled = !on;
      // The pad is live only while it would actually reach the cut: a padded
      // boundary under a ticked box. Asking for a padded boundary with the
      // slice off leaves the whole chain dark, rather than one live row that
      // changes nothing.
      if (pad) pad.disabled = !(on && boundary && boundary.value === "padded");
    };
    box.addEventListener("change", pick);
    // The boundary picker can move while the panel is open, and the pad's
    // liveness depends on it, so it needs its own listener.
    if (boundary) boundary.addEventListener("change", pick);
    pick();
  }

  // The quick toggles mirror two real settings so they stay honest without
  // opening the panel: slice_to_beat (BPM) and the speech preset over its four
  // band keys (VOX). They are a view over the stored values, never settings of
  // their own; the patch they post is partial and the bridge merges it.
  function quickOnValues(values, key) {
    if (!values) return false;
    if (key === "slice_to_beat") return Boolean(values.slice_to_beat);
    if (key === "speech") {
      return values.highpass === true
        && Number(values.highpass_hz) === SPEECH_BAND.highpass_hz
        && values.lowpass === true
        && Number(values.lowpass_hz) === SPEECH_BAND.lowpass_hz;
    }
    return false;
  }

  function quickPatch(values, key) {
    if (!values) return null;
    const has = (name) => Object.prototype.hasOwnProperty.call(values, name);
    if (key === "slice_to_beat") {
      return has("slice_to_beat") ? { slice_to_beat: !values.slice_to_beat } : null;
    }
    if (key === "speech") {
      if (!SPEECH_KEYS.every(has)) return null;
      if (quickOnValues(values, key)) return { highpass: false, lowpass: false };
      return {
        highpass: true, highpass_hz: SPEECH_BAND.highpass_hz,
        lowpass: true, lowpass_hz: SPEECH_BAND.lowpass_hz
      };
    }
    return null;
  }

  let quickBusy = false;

  async function toggleQuick(key) {
    if (quickBusy) return;
    quickBusy = true;
    if (!settingsState.values) await syncSettings();
    const before = settingsState.values;
    const patch = quickPatch(before, key);
    if (!patch) {
      quickBusy = false;
      setStatus(before ? "this bridge does not offer that setting"
        : "settings unavailable - is the bridge running?", "err");
      render();
      return;
    }
    settingsState.values = Object.assign({}, before, patch);
    render();
    const reply = await ask({ type: "settingsSave", payload: patch });
    quickBusy = false;
    if (!reply.ok) {
      settingsState.values = before;
      render();
      if (reply.offline) showOffline(reply.error);
      else setStatus(reply.error || "bridge rejected the setting", "err");
      return;
    }
    settingsState.values = reply.settings || settingsState.values;
    cacheSettings(settingsState.values);
    applySettings(settingsState.values, true);
    render();
    const card = reply.card_config || {};
    if (!ui.busy && (card.error || card.warning)) {
      setStatus(card.error || card.warning, "warn");
    }
  }

  // The "Isolate audio speech" checkbox is a shortcut over the four band
  // settings, not a setting of its own: it is never registered in
  // settingsState.inputs, so collectValues() cannot post it and the bridge
  // never sees an unknown key. It writes the four visible values only.
  function matchesSpeechBand(input, want) {
    return input.type === "checkbox" ? input.checked === want
      : String(input.value).trim() === String(want);
  }

  function setSpeechBandControl(input, want) {
    if (input.type === "checkbox") input.checked = want;
    else input.value = String(want);
  }

  function installSpeechPreset(host) {
    const boxes = {};
    SPEECH_KEYS.forEach((key) => { boxes[key] = settingsState.inputs.get(key); });
    // An older bridge without the low-pass sends no row for it: no shortcut.
    if (SPEECH_KEYS.some((key) => !boxes[key])) return;
    const row = document.createElement("div");
    row.className = "srow";
    const label = document.createElement("label");
    label.textContent = "Isolate audio speech";
    label.title = "Sets the high-pass to 200 Hz and the low-pass to 3 kHz: the "
      + "band a voice lives in, with the rumble and the hiss outside it. "
      + "Ticking it turns both filters on; unticking turns both off.";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.id = "spottytube-set-isolate_speech";
    label.htmlFor = box.id;
    const sync = () => {
      box.checked = matchesSpeechBand(boxes.highpass, true)
        && matchesSpeechBand(boxes.highpass_hz, SPEECH_BAND.highpass_hz)
        && matchesSpeechBand(boxes.lowpass, true)
        && matchesSpeechBand(boxes.lowpass_hz, SPEECH_BAND.lowpass_hz);
    };
    box.addEventListener("change", () => {
      setSpeechBandControl(boxes.highpass, box.checked);
      setSpeechBandControl(boxes.lowpass, box.checked);
      if (box.checked) {
        setSpeechBandControl(boxes.highpass_hz, SPEECH_BAND.highpass_hz);
        setSpeechBandControl(boxes.lowpass_hz, SPEECH_BAND.lowpass_hz);
      }
      sync();
    });
    SPEECH_KEYS.forEach((key) => { boxes[key].addEventListener("change", sync); });
    row.appendChild(label);
    row.appendChild(box);
    row.title = label.title;
    host.appendChild(row);
    sync();
  }

  function positionSettings() {
    // Open where the user dragged the widget, not in the factory corner.
    if (el.panel.style.left) {
      el.settings.style.left = el.panel.style.left;
      el.settings.style.top = el.panel.style.top;
      el.settings.style.right = "auto";
      el.settings.style.bottom = "auto";
    }
  }

  function clampIntoView(panel) {
    // The drag anchor was clamped for the small widget, but the settings
    // panel is much taller: opened low on screen its footer (Save / Cancel /
    // Restart) lands under the viewport edge, and a clipped position:fixed
    // panel cannot be scrolled into reach. Pull it back fully on screen.
    if (panel.hidden) return;
    const margin = 8;
    const rect = panel.getBoundingClientRect();
    if (!rect.height) return;
    let top = rect.top;
    let left = rect.left;
    let moved = false;
    if (rect.bottom > window.innerHeight - margin) {
      top -= rect.bottom - (window.innerHeight - margin);
      moved = true;
    }
    if (top < margin) { top = margin; moved = true; }
    if (rect.right > window.innerWidth - margin) {
      left -= rect.right - (window.innerWidth - margin);
      moved = true;
    }
    if (left < margin) { left = margin; moved = true; }
    if (moved) {
      panel.style.top = `${Math.round(top)}px`;
      panel.style.left = `${Math.round(left)}px`;
      panel.style.right = "auto";
      panel.style.bottom = "auto";
    }
  }

  function openSettings() {
    settingsState.open = true;
    positionSettings();
    el.settings.hidden = false;
    el.panel.style.display = "none";
    renderFields();
    if (!settingsState.schema) setSMsg("loading settings from the bridge\u2026");
    syncSettings().then((reply) => {
      if (!settingsState.open) return;
      if (reply.ok) {
        renderFields();
        setSMsg("");
        return;
      }
      renderFields();
      setSMsg(settingsState.schema
        ? "bridge unreachable \u2014 showing the last known values; saving needs the bridge"
        : (reply.error || "bridge unreachable \u2014 settings unavailable"), "err");
    });
  }

  function closeSettings() {
    settingsState.open = false;
    settingsState.collapsed.clear();   // "collapsed by default": the state is ephemeral (spec 71-74), cleared each close
    el.settings.hidden = true;
    el.panel.style.display = "";
  }

  async function saveSettings() {
    if (settingsState.busy || !settingsState.schema) return;
    settingsState.busy = true;
    el.ssave.disabled = true;
    el.scancel.disabled = true;
    setSMsg("saving\u2026");
    const reply = await ask({ type: "settingsSave", payload: collectValues() });
    settingsState.busy = false;
    el.scancel.disabled = false;
    if (!reply.ok) {
      el.ssave.disabled = false;
      setSMsg(reply.error || "bridge rejected the settings", "err");
      return;
    }
    el.ssave.disabled = false;
    settingsState.values = reply.settings || settingsState.values;
    cacheSettings(reply.settings);
    applySettings(reply.settings, true);
    const card = reply.card_config || {};
    let message = "settings saved";
    let kind = "";
    if (card.error || card.warning) {
      message = card.error || card.warning;
      kind = "warn";
    } else if (card.written) {
      message = "settings saved \u2014 config.txt written";
    }
    el.ssave.disabled = false;
    el.scancel.disabled = false;
    closeSettings();
    if (!ui.busy) setStatus(message, kind);
  }

  // The stale-bridge escape hatch: the service exits non-zero and systemd's
  // Restart=on-failure brings it back running whatever is on disk now. The
  // panel then re-syncs, which both proves the restart and shows the new
  // build's version — unsaved edits are dropped in favour of fresh values.
  async function restartBridge() {
    if (settingsState.busy) return;
    settingsState.busy = true;
    el.srestart.disabled = true;
    el.ssave.disabled = true;
    setSMsg("restarting the bridge service\u2026");
    const reply = await ask({ type: "restart" });
    if (!reply.ok) {
      settingsState.busy = false;
      el.srestart.disabled = false;
      el.ssave.disabled = !(settingsState.schema && settingsState.values);
      setSMsg(reply.error || "restart failed", "err");
      return;
    }
    // The unit is down for RestartSec (2s) plus boot; probe until it answers.
    const deadline = Date.now() + 15000;
    let back = null;
    while (Date.now() < deadline) {
      await sleep(700);
      const probe = await ask({ type: "health" });
      if (probe.ok) { back = probe; break; }
    }
    if (!alive()) return;
    settingsState.busy = false;
    el.srestart.disabled = false;
    if (!back) {
      el.ssave.disabled = !(settingsState.schema && settingsState.values);
      setSMsg("bridge did not come back within 15s \u2014 check: "
        + (reply.check || "systemctl --user status spottytube-bridge"), "err");
      return;
    }
    await syncSettings();   // re-pull schema + values from the new build
    if (!alive() || !settingsState.open) return;
    renderFields();
    setSMsg(`bridge restarted \u2014 now v${back.version}`, "ok");
  }

  el.gear.addEventListener("click", (event) => {
    event.stopPropagation();
    if (settingsState.open) closeSettings();
    else openSettings();
  });
  el.sclose.addEventListener("click", (event) => {
    event.stopPropagation();
    closeSettings();
  });
  el.ssave.addEventListener("click", (event) => {
    event.stopPropagation();
    saveSettings();
  });
  el.scancel.addEventListener("click", (event) => {
    event.stopPropagation();
    closeSettings();   // discard: nothing is applied until Save succeeds
  });
  el.srestart.addEventListener("click", (event) => {
    event.stopPropagation();
    restartBridge();
  });

  // --- speed --------------------------------------------------------------

  // The player is the only thing that knows the rate; everything here just
  // reads it. No page-specific API: any <video> element reports playbackRate.
  function playerRate() {
    const el = findVideo();
    const value = el && el.playbackRate;
    return typeof value === "number" && isFinite(value) && value > 0 ? value : null;
  }

  // A rate left over from the tab you were sampling in must not survive into a
  // page that starts at the site's own default, so the first rate this page
  // reports is adopted, once, as if SNAP TO PLAYER had been clicked. Off unless
  // the box is ticked. A player that is not there yet does not spend the one
  // shot: the rate poll tries again, and a snap click or a slider move in the
  // meantime answers it first.
  function autosnapFromPlayer(cfg, fresh) {
    if (!cfg || ui.snapDone) return false;
    if (!Object.prototype.hasOwnProperty.call(cfg, "snap_onload")) return false;
    // Same rule as the seed: a remembered payload settles nothing.
    if (!fresh) return false;
    if (!cfg.snap_onload) { ui.snapDone = true; return false; }
    const offered = playerRate();
    if (offered === null) return false;
    ui.snapDone = true;
    if (rate.state().snap) rate.follow(offered);
    else rate.toggleSnap(offered);
    render();
    persist();
    setStatus(`speed follows the player at ${rate.state().label}`, "");
    return true;
  }

  // A speed carried in from another tab is a claim about what was heard there,
  // not about this page. Left in place it retimes the take at a rate this page
  // never ran at, so a range heard at 1.00x is cut as if it were heard at 1.55x
  // and lands shorter on the tape than it was long on screen. When the slider
  // and the player disagree at load, the page wins, exactly as a SNAP TO PLAYER
  // click would settle it. Box or no box: this is not a preference, it is the
  // only reading of the page that can be right.
  function settleCarriedSpeed(offered) {
    if (!ui.restored) return false;    // the slider is still holding its default
    if (ui.carriedDone) return false;
    if (rate.state().snap) { ui.carriedDone = true; return false; }
    const value = Number(offered);
    if (!isFinite(value) || value <= 0) return false;   // the poll retries
    const carried = rate.state().label;
    ui.carriedDone = true;
    if (Math.abs(rate.state().speed - value) < 0.005) return false;
    rate.follow(value);
    rate.toggleSnap(value);
    render();
    persist();
    setStatus(`${carried} came from another tab; this page runs at ` +
              `${rate.state().label}, so the speed follows it`, "");
    return true;
  }

  el.speed.addEventListener("input", (event) => {
    event.stopPropagation();
    ui.snapDone = true;                      // a rate picked here answers the load
    ui.carriedDone = true;
    if (!rate.set(el.speed.value)) return;   // snapped: the player is in charge
    render();
    persist();
  });

  el.snap.addEventListener("click", (event) => {
    event.stopPropagation();
    ui.snapDone = true;                      // and so does a snap click
    ui.carriedDone = true;
    const on = rate.toggleSnap(playerRate());
    render();
    persist();
    setStatus(on ? `speed follows the player at ${rate.state().label}` : "", "");
  });

  // The two quick toggles beside the set button are shortcuts over real
  // settings: a partial patch the bridge validates and merges, the same values
  // the settings panel would send. They never post a key of their own.
  el.qbpm.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleQuick("slice_to_beat");
  });
  el.qvox.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleQuick("speech");
  });

  // No event fires on a speed change everywhere, so it is polled. Cheap: one
  // property read.
  let lastRate = null;
  function watchRate() {
    const now = playerRate();
    if (now === null) return;
    if (autosnapFromPlayer(ui.cfg, ui.cfgLive)) { lastRate = now; return; }
    if (settleCarriedSpeed(now)) { lastRate = now; return; }
    if (now === lastRate) return;
    lastRate = now;
    const followed = rate.follow(now);
    render();
    if (followed) {
      persist();
      setStatus(`speed follows the player at ${rate.state().label}`, "");
    }
  }

  // --- send ---------------------------------------------------------------

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // The bridge refuses a range the broadcast has not aired yet, and waiting is
  // the page's job: a player's live edge trails the encoder by a segment, so
  // the range is sent only once the edge is a whole segment past its end.
  // Nothing is asked of the bridge while the page waits.
  const LIVE_MARGIN_SECONDS = 4;
  const LIVE_STALL_MS = 90000;

  async function awaitBroadcast(end) {
    let lastEdge = null;
    let movedAt = Date.now();
    for (;;) {
      if (!alive()) return false;
      const edge = liveEdge();
      if (edge === null) return true;      // not live any more: the tool decides
      if (edge >= end + LIVE_MARGIN_SECONDS) return true;
      const left = Math.max(1, Math.ceil(end + LIVE_MARGIN_SECONDS - edge));
      setStatus(`waiting for the broadcast \u2014 ${fmt(end)} airs in ${left}s`, "busy");
      if (lastEdge === null || edge > lastEdge + 0.05) {
        lastEdge = edge;
        movedAt = Date.now();
      } else if (Date.now() - movedAt > LIVE_STALL_MS) {
        setStatus("the live stream stopped advancing \u2014 that range has not been broadcast", "err");
        return false;
      }
      await sleep(1000);
    }
  }

  function ask(message) {
    return new Promise((resolve) => {
      if (!alive()) {
        resolve({ ok: false, offline: true, error: "the extension was reloaded — reload this page" });
        return;
      }
      chrome.runtime.sendMessage(message, (reply) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, offline: true, error: chrome.runtime.lastError.message });
        } else {
          resolve(reply || { ok: false, error: "no reply from extension worker" });
        }
      });
    });
  }

  async function pollJob(jobId) {
    const started = Date.now();
    while (Date.now() - started < POLL_LIMIT_MS) {
      await sleep(POLL_MS);
      const job = await ask({ type: "job", job_id: jobId });
      if (job.offline) {
        showOffline(job.error);
        return false;
      }
      if (job.status === "queued" || job.status === "running") {
        setStatus("working — downloading and cutting\u2026", "busy");
        continue;
      }
      if (job.status === "done" && job.result) {
        const r = job.result;
        const at = r.speed && r.speed !== 1 ? ` @ ${Number(r.speed).toFixed(2)}x` : "";
        // A warning is worth knowing without being a failure: a beat-slice
        // that found no BPM still ships, and so does a job that had to fetch
        // the whole file because the downloader would not cut a range. Say it
        // under the success line rather than swallowing it. A ``block`` policy
        // never reaches here: the tool exits nonzero and the error branch
        // below already shows its stderr tail.
        const warn = r.warning ? `\n${r.warning}` : "";
        // Show where the sample lives ON THE UNIT — its tape directory and
        // slot — not the generated segment file on this machine.
        // Lead with the length of the WAV on the deck (after the speed and any
        // beat cut); the picked range follows when the two differ. An older
        // tool sends no seconds, so fall back to the range.
        const picked = `${Math.round(r.end - r.start)}s${at}`;
        const shipped = typeof r.seconds === "number" ? `${Math.round(r.seconds * 10) / 10}s` : null;
        const length = shipped === null ? picked
          : (!at && Math.abs(r.seconds - (r.end - r.start)) < 0.05) ? shipped
          : `${shipped} (from ${picked})`;
        setStatus(`saved \u2192 ${r.tape}/${r.slot}.WAV \u00b7 ${length}\n` +
                  `${r.mode === "append" ? "appended to the first free slot" : "bumped into slot 1"}` +
                  ` \u00b7 via ${r.folder ? "folder" : r.transport}` + warn, "ok");
        return true;
      }
      const detail = (job.stderr || job.stdout || "sampling tool failed").trim();
      setStatus(detail.split("\n").slice(-4).join("\n"), "err");
      return false;
    }
    setStatus("gave up waiting for the bridge — check `journalctl --user -u spottytube-bridge`", "err");
    return false;
  }

  el.send.addEventListener("click", async (event) => {
    event.stopPropagation();
    if (ui.busy) return;
    const s = pair.state();
    const sp = rate.state();
    // Re-check the stored length live: the slider may have moved since the
    // out-point was picked, and the deck limit is on stored seconds.
    const stored = window.SpottySpeed.outputSeconds(s.duration, sp.speed);
    if (!s.complete || (stored !== null && stored > MAX_LOOP + 1e-9)) return;

    ui.busy = true;
    render();
    setStatus("sending to bridge\u2026", "busy");

    if (!awaitBroadcast(s.end)) {
      ui.busy = false;
      render();
      return;
    }
    setStatus("sending to bridge\u2026", "busy");

    const reply = await ask({
      type: "sample",
      payload: {
        url: sourceUrl(),
        media: mediaUrl(),
        start: fmt(s.start),
        end: fmt(s.end),
        speed: rate.state().speed
      }
    });

    if (!reply.ok) {
      ui.busy = false;
      render();
      if (reply.offline) showOffline(reply.error);
      else setStatus(reply.error || "bridge rejected the request", "err");
      return;
    }

    showOnline(ui.transport, ui.card);
    const done = await pollJob(reply.job_id);
    ui.busy = false;
    render();
    if (done) setStatus(el.status.textContent, "ok");
  });

  // --- card list ----------------------------------------------------------

  // The cards the bridge can see, shown when the card needs the user: none is
  // set up, or several are and none is chosen, or a choice between several
  // set-up cards. Hidden while USB carries the samples.
  function gib(bytes) {
    return `${(bytes / 2 ** 30).toFixed(1)} GB`;
  }

  function cardInfo(card) {
    const size = card.size_bytes ? gib(card.size_bytes) : "";
    const state = card.in_use ? "in use"
      : !card.writable ? "read-only: check the lock switch"
      : card.sk ? "Spotykach card" : "no SK folder";
    return size ? `${size} \u00b7 ${state}` : state;
  }

  function cardButton(label, title, onClick) {
    const button = document.createElement("button");
    button.className = "cuse";
    button.textContent = label;
    button.title = title;
    button.addEventListener("click", () => onClick(button));
    return button;
  }

  // ``folder``: the folder standing in for the card ({root, found, in_use}),
  // shown with Forget. ``offerFolder``: add "Choose a folder…" at the end.
  function renderCards(list, folder = null, offerFolder = false) {
    el.cards.textContent = "";
    el.cards.hidden = (!list || !list.length) && !folder && !offerFolder;
    if (el.cards.hidden) return;
    (list || []).forEach((card) => {
      const row = document.createElement("div");
      row.className = card.in_use ? "card inuse" : "card";
      const name = document.createElement("div");
      name.className = "cname";
      name.textContent = card.label ? `${card.root}  ${card.label}` : card.root;
      const info = document.createElement("div");
      info.className = "cinfo";
      info.textContent = cardInfo(card);
      row.append(name, info);
      let action = null;
      if (!card.in_use && card.writable && card.sk) {
        action = { type: "cardUse", label: "Use this card",
                   title: `samples go to ${card.root}` };
      } else if (!card.in_use && card.writable) {
        action = { type: "cardSetup", label: "Set up as Spotykach card",
                   title: `creates an empty SK folder on ${card.root} and sends samples there` };
      }
      if (action) {
        row.append(cardButton(action.label, action.title,
                              (button) => chooseCard(action.type, card.root, button)));
      }
      el.cards.append(row);
    });
    if (folder) {
      const row = document.createElement("div");
      row.className = folder.in_use ? "card inuse" : "card";
      const name = document.createElement("div");
      name.className = "cname";
      name.textContent = folder.root;
      const info = document.createElement("div");
      info.className = "cinfo";
      info.textContent = folder.in_use ? "folder · in use"
        : folder.found ? "folder · used when no card is in"
        : "folder · not found: is its drive connected?";
      row.append(name, info, cardButton("Forget this folder",
        "stop sending samples to this folder", forgetFolder));
      el.cards.append(row);
    }
    if (offerFolder) {
      el.cards.append(cardButton(folder ? "Choose another folder…" : "Choose a folder…",
        "pick a folder to stand in for the SD card: samples go to SK/<tape>/<slot>.WAV inside it",
        browseFolder));
    }
  }

  async function syncCards(status) {
    if (!status || !status.ok || status.transport === "usb") {
      renderCards(null);
      return;
    }
    const reply = await ask({ type: "cards" });
    if (!reply.ok) {          // an older bridge has no /cards: no list
      renderCards(null);
      return;
    }
    const list = reply.cards || [];
    const setUp = list.filter((card) => card.sk).length;
    // A folder stands in only while no set-up card is in, so it is offered
    // then, and its row stays visible while samples go there.
    const folder = reply.folder || null;
    const offerFolder = setUp === 0 && (!status.ready || Boolean(folder && folder.in_use));
    const showList = !(status.ready && setUp < 2);
    renderCards(showList ? list : null, setUp === 0 ? folder : null, offerFolder);
  }

  // The bridge opens the system's folder dialog and answers at once; the pick
  // lands in /cards when the dialog closes, so poll until it is shut.
  async function browseFolder(button) {
    button.disabled = true;
    const reply = await ask({ type: "cardBrowse" });
    if (!reply.ok) {
      button.disabled = false;
      setStatus(reply.error || "the bridge could not open a folder dialog", "err");
      return;
    }
    ui.browsing = true;
    setStatus("choose the folder in the window that opened", "busy");
    let state = reply;
    const end = Date.now() + FOLDER_WAIT_MS;
    while (state.ok && state.browsing && Date.now() < end) {
      await sleep(FOLDER_POLL_MS);
      state = await ask({ type: "cards" });
    }
    ui.browsing = false;
    button.disabled = false;
    ui.notReadyText = null;
    if (!state.ok) {
      setStatus(state.error || "the bridge stopped answering", "err");
    } else if (state.browse_error) {
      setStatus(`no folder dialog: ${state.browse_error}`, "err");
    } else if (state.folder && state.folder.in_use) {
      setStatus(`samples go to ${state.folder.root}`, "ok");
    } else {
      setStatus("");
    }
    refreshStatus();
  }

  async function forgetFolder(button) {
    button.disabled = true;
    const reply = await ask({ type: "cardForget" });
    if (!reply.ok) {
      button.disabled = false;
      setStatus(reply.error || "the bridge could not forget the folder", "err");
      return;
    }
    ui.notReadyText = null;
    setStatus("");
    refreshStatus();
  }

  async function chooseCard(type, cardRoot, button) {
    button.disabled = true;
    const reply = await ask({ type, root: cardRoot });
    if (!reply.ok) {
      button.disabled = false;
      setStatus(reply.error || "the bridge could not use that card", "err");
      return;
    }
    ui.notReadyText = null;
    setStatus(type === "cardSetup"
      ? `${cardRoot} is set up: samples go there`
      : `samples go to ${cardRoot}`, "ok");
    refreshStatus();
  }

  // --- drag + persist -----------------------------------------------------

  function persist() {
    if (!alive()) return;
    try {
      const sp = rate.state();
      // Callback form on purpose: the promise form rejects with "Extension
      // context invalidated" inside a page that outlived the extension, and a
      // rejection nobody handles surfaces as an uncaught error in the console.
      chrome.storage.local.set({ spottytube: {
        collapsed: ui.collapsed, left: ui.left, top: ui.top,
        speed: sp.speed, snap: sp.snap, player: sp.player
      } }, () => { void chrome.runtime.lastError; });
    } catch { /* ignore */ }
  }

  // Reloading or updating the extension detaches every copy that is already
  // running in a page, and each chrome.* call then throws "Extension context
  // invalidated". Rather than poll a dead API forever, the widget checks and
  // takes itself out of the page; the next page load injects a fresh copy.
  function alive() {
    try { return Boolean(chrome.runtime && chrome.runtime.id); }
    catch { return false; }
  }

  function teardown() {
    clearInterval(rateTimer);
    clearInterval(statusTimer);
    clearInterval(hrefTimer);
    clearInterval(cdTimer);
    document.removeEventListener("yt-navigate-finish", onNavigate, true);
    document.removeEventListener("yt-page-data-updated", onNavigate, true);
    document.removeEventListener("visibilitychange", onVisible);
    root.remove();
  }

  // Back on the tab after plugging something in: check at once.
  function onVisible() {
    if (document.visibilityState !== "visible") return;
    if (!alive()) teardown();
    else if (ui.shown) refreshStatus();
  }

  let rateTimer = null;
  let statusTimer = null;
  let lastCheck = 0;
  let hrefTimer = null;
  let cdTimer = null;

  function place(left, top) {
    const width = 268;
    const clampedLeft = Math.max(4, Math.min(left, window.innerWidth - width - 4));
    const clampedTop = Math.max(4, Math.min(top, window.innerHeight - 60));
    ui.left = clampedLeft;
    ui.top = clampedTop;
    el.panel.style.left = `${clampedLeft}px`;
    el.panel.style.top = `${clampedTop}px`;
    el.panel.style.right = "auto";
    el.panel.style.bottom = "auto";
  }

  let drag = null;
  el.bar.addEventListener("pointerdown", (event) => {
    if (event.target === el.fold || event.target === el.gear) return;
    const box = el.panel.getBoundingClientRect();
    drag = { dx: event.clientX - box.left, dy: event.clientY - box.top };
    el.bar.classList.add("dragging");
    el.bar.setPointerCapture(event.pointerId);
  });
  el.bar.addEventListener("pointermove", (event) => {
    if (!drag) return;
    place(event.clientX - drag.dx, event.clientY - drag.dy);
  });
  el.bar.addEventListener("pointerup", () => {
    if (!drag) return;
    drag = null;
    el.bar.classList.remove("dragging");
    persist();
  });

  el.fold.addEventListener("click", (event) => {
    event.stopPropagation();
    ui.collapsed = !ui.collapsed;
    render();
    persist();
  });

  // --- lifecycle ----------------------------------------------------------

  // Which page the selection belongs to: the video id where the site has one,
  // the address without its fragment elsewhere. YouTube fires
  // yt-navigate-finish and yt-page-data-updated for the page it has just
  // finished loading, after this script has already placed the link's
  // in-point, so the reset keys off this identity changing rather than off the
  // event arriving.
  function pageKey() {
    return videoId() || location.href.split("#")[0];
  }

  function onNavigate() {
    const key = pageKey();
    if (key === ui.pairKey) {
      // Same page: the pair and the countdown belong to whatever the user, or
      // the link's own time, started. Nothing to clear.
      if (ui.shown) refreshStatus();
      return;
    }
    ui.pairKey = key;
    pair.reset();
    countdown.disarm();
    render();
    setStatus("");
    if (ui.shown) refreshStatus();
  }

  document.addEventListener("yt-navigate-finish", onNavigate, true);
  document.addEventListener("yt-page-data-updated", onNavigate, true);

  // The page the widget currently belongs to. Known from the start, so the
  // player's own data updates for this page cannot wipe an in-point, whether
  // the link's time or the user placed it.
  ui.pairKey = pageKey();

  let lastHref = location.href;
  hrefTimer = setInterval(() => {
    if (!alive()) { teardown(); return; }
    if (location.href !== lastHref) {
      lastHref = location.href;
      onNavigate();
    }
  }, 1500);

  // /status answers the one question the widget needs: can anything take a
  // sample right now, and over which transport. USB is preferred by the bridge;
  // the card is only reported when USB is not there.
  let checking = false;

  async function refreshStatus() {
    if (checking) return;
    checking = true;
    lastCheck = Date.now();
    try {
      const status = await ask({ type: "status" });
      if (status.offline) {
        renderCards(null);
        showOffline(status.error);
        return;
      }
      await syncCards(status);
      if (!status.ok) {
        showNotReady(status.error || "bridge could not check the instrument");
        return;
      }
      if (!status.ready) {
        // The bridge names the fix where it knows better (no USB on Windows).
        showNotReady(status.hint || status.error
          || "no usb device and no card — connect usb or insert the card");
        return;
      }
      showOnline(status.transport, status.card || null);
      // Clear the line showNotReady put there, and only that line.
      if (!ui.busy && ui.notReadyText && el.status.textContent === ui.notReadyText) {
        setStatus("");
      }
      ui.notReadyText = null;
    } finally {
      checking = false;
    }
  }

  // The toolbar popup's "Show the panel on video pages" switch. Hidden, the
  // panel stays loaded but stops asking the bridge, and comes back at once on
  // every open tab when the switch is turned on again.
  function applyShown(shown) {
    ui.shown = shown !== false;
    host.style.display = ui.shown ? "" : "none";
    if (ui.shown) refreshStatus();
  }

  try {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.spottytubeShow && alive()) {
        applyShown(changes.spottytubeShow.newValue);
      }
    });
  } catch { /* extension reloaded: teardown() follows */ }

  // Shown in the bar so a browser still running an older copy is obvious at a
  // glance after an update; reload the extension to pick up new code.
  try {
    el.ver.textContent = "v" + chrome.runtime.getManifest().version;
  } catch {
    el.ver.remove();
  }

  // Restore saved UI state and cached settings, then check the bridge once.
  try {
    chrome.storage.local.get(["spottytube", "spottytubeSettings", "spottytubeShow"], (saved) => {
      ui.restored = true;
      applyShown(saved && saved.spottytubeShow);
      const s = saved && saved.spottytube;
      if (s) {
        ui.collapsed = Boolean(s.collapsed);
        rate.restore(s);
        if (typeof s.left === "number" && typeof s.top === "number") place(s.left, s.top);
      }
      const cached = saved && saved.spottytubeSettings;
      if (cached) applySettings(cached);
      autostartFromLink(cached);
      if (!s || s.speed == null) {
        // No remembered speed: open on the configured slider default.
        rate.set(window.SpottySpeed.uiEnvelope().defaultSpeed);
      }
      render();
      syncSettings();   // silently pick up changes made elsewhere
    });
  } catch {
    applyShown(true);
    render();
  }

  render();
  watchRate();
  rateTimer = setInterval(() => { if (alive()) watchRate(); else teardown(); }, RATE_MS);
  // The countdown needs a tick finer than its 500 ms flash phase; 200 ms keeps
  // both the seconds readout and the blink honest without burning the page.
  cdTimer = setInterval(tickCountdown, COUNTDOWN_MS);
  // The Spotykach drops out of transfer mode on its own, so re-check even when
  // the page does nothing; the dot has to go red on its own too, and green
  // again without a page reload.
  statusTimer = setInterval(() => {
    if (!alive()) teardown();
    else if (ui.shown && Date.now() - lastCheck >= (ui.ready ? STATUS_READY_MS : STATUS_WAIT_MS)) {
      refreshStatus();
    }
  }, STATUS_WAIT_MS);
  document.addEventListener("visibilitychange", onVisible);
})();
