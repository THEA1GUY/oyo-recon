/* Luxeron client toolkit.
 *
 * The single JS file every new in-app page mounts. Two contracts it honours:
 *
 *   1. Failure is local. A network error from /api/state must not break the
 *      shell — every public function either returns a value, returns a default
 *      that lets the page render, or surfaces the problem as a banner.
 *   2. The DOM is built with `h()`, not innerHTML. The only string the toolkit
 *      ever puts into the DOM is text content of a Text node, so an untrusted
 *      API field cannot become a script tag.
 *
 * Loaded as a plain <script src="/static/luxeron.js"></script> at the bottom
 * of <body>. Attaches the global `Lux`; pages destructure what they need.
 */
(function (root) {
  "use strict";

  // ---- small DOM helpers ----------------------------------------------------

  function h(tag, attrs, ...children) {
    var el = document.createElement(tag);
    if (attrs) {
      for (var k in attrs) {
        if (!Object.prototype.hasOwnProperty.call(attrs, k)) continue;
        var v = attrs[k];
        if (v == null || v === false) continue;
        if (k === "class") {
          el.className = v;
        } else if (k === "style" && typeof v === "object") {
          for (var s in v) {
            if (Object.prototype.hasOwnProperty.call(v, s)) {
              el.style.setProperty(s, v[s]);
            }
          }
        } else if (k === "dataset" && typeof v === "object") {
          for (var d in v) {
            if (Object.prototype.hasOwnProperty.call(v, d)) {
              el.dataset[d] = v[d];
            }
          }
        } else if (k.slice(0, 2) === "on" && typeof v === "function") {
          el.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k === "html") {
          // explicit, audited HTML — only used for SVG fragments
          el.innerHTML = v;
        } else if (k in el && k !== "list") {
          // form fields, etc.
          try { el[k] = v; } catch (e) { el.setAttribute(k, v); }
        } else {
          el.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    for (var i = 0; i < children.length; i++) {
      var c = children[i];
      if (c == null || c === false) continue;
      if (Array.isArray(c)) {
        for (var j = 0; j < c.length; j++) appendChild(el, c[j]);
      } else {
        appendChild(el, c);
      }
    }
    return el;
  }

  function appendChild(parent, child) {
    if (child == null || child === false) return;
    if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.from((root || document).querySelectorAll(sel)); }

  function esc(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ---- formatters -----------------------------------------------------------
  // Money is held server-side as Decimal strings. We round at display time
  // only — the rule "never reconstruct a number from a float" still holds: we
  // round the *string*, not a parsed number, so 0.1 + 0.2 never appears.

  function _decimalString(s) {
    if (s == null || s === "") return "0";
    if (typeof s === "number") return s.toString();
    // strip thousands separators and stray currency symbols
    var cleaned = String(s).replace(/[,\s₦$£€]/g, "").trim();
    if (cleaned === "" || cleaned === "-") return "0";
    return cleaned;
  }

  function fmtMoney(s) {
    var n = _decimalString(s);
    // split on the decimal point the *string* contains, never parse to float
    var neg = n.charAt(0) === "-";
    var body = neg ? n.slice(1) : n;
    var dot = body.indexOf(".");
    var intPart = dot === -1 ? body : body.slice(0, dot);
    // Always show kobo to 2dp; a whole number means ".00", never nothing.
    var fracPart = dot === -1 ? "" : body.slice(dot + 1, dot + 3);
    if (fracPart.length === 0) fracPart = "00";
    else if (fracPart.length === 1) fracPart = fracPart + "0";
    // thousands-separate the integer part
    var withSep = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return "\u20a6" + (neg ? "-" : "") + withSep + "." + fracPart;
  }

  function fmtInt(s) {
    var n = _decimalString(s);
    var neg = n.charAt(0) === "-";
    var body = neg ? n.slice(1) : n;
    var dot = body.indexOf(".");
    var intPart = dot === -1 ? body : body.slice(0, dot);
    return (neg ? "-" : "") + intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function fmtElapsed(ms) {
    if (ms == null || isNaN(ms)) return "—";
    var s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + "s";
    var m = Math.floor(s / 60);
    var rs = s - m * 60;
    if (m < 60) return m + "m " + (rs ? rs + "s" : "");
    var h = Math.floor(m / 60);
    var rm = m - h * 60;
    return h + "h " + (rm ? rm + "m" : "");
  }

  // ---- API client -----------------------------------------------------------

  function api(path, opts) {
    opts = opts || {};
    var method = (opts.method || "GET").toUpperCase();
    var init = {
      method: method,
      credentials: "same-origin",
      headers: Object.assign({ "Accept": "application/json" }, opts.headers || {}),
    };
    if (opts.body != null) {
      if (typeof opts.body === "string" || opts.body instanceof FormData) {
        init.body = opts.body;
      } else {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(opts.body);
      }
    }
    return fetch(path, init).then(function (r) {
      var ct = r.headers.get("content-type") || "";
      var body = ct.indexOf("application/json") !== -1
        ? r.json().catch(function () { return {}; })
        : r.text();
      return body.then(function (data) {
        if (!r.ok) {
          var msg = (data && (data.error || data.detail)) || (r.status + " " + r.statusText);
          var err = new Error(msg);
          err.status = r.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }

  // ---- theme ----------------------------------------------------------------
  // Three states, not two: "light", "dark", or no stored value meaning "follow
  // the operating system". The CSS in luxeron.css does the actual painting —
  // this only writes the `data-theme` attribute and remembers the choice.
  //
  // Why the attribute is set by an inline script in each page's <head> rather
  // than here: this file loads at the bottom of <body>, so by the time it runs
  // the first frame is already painted. A dark-mode user would see a cream
  // flash. Each page carries a 3-line boot snippet; `theme.init()` below is
  // idempotent and re-applies the same value for pages that skip it.

  var THEME_KEY = "luxeron_theme";

  function _storedTheme() {
    try { return localStorage.getItem(THEME_KEY); } catch (e) { return null; }
  }

  function _osTheme() {
    return (window.matchMedia &&
            window.matchMedia("(prefers-color-scheme: dark)").matches)
      ? "dark" : "light";
  }

  var theme = {
    // "light" | "dark" | "system" — what the person chose, not what is painted.
    choice: function () { return _storedTheme() || "system"; },

    // "light" | "dark" — what is actually on screen right now.
    effective: function () { return _storedTheme() || _osTheme(); },

    /** Apply the stored choice, and keep following the OS if there isn't one. */
    init: function () {
      var stored = _storedTheme();
      var el = document.documentElement;
      if (stored) el.setAttribute("data-theme", stored);
      else el.removeAttribute("data-theme");
      if (window.matchMedia && !theme._watching) {
        theme._watching = true;
        try {
          window.matchMedia("(prefers-color-scheme: dark)")
            .addEventListener("change", function () {
              // Only re-paint for people on "system"; an explicit choice wins.
              if (!_storedTheme()) el.removeAttribute("data-theme");
            });
        } catch (e) { /* Safari < 14 has no addEventListener here */ }
      }
      return theme.effective();
    },

    /** Store a choice. `next` is "light", "dark", or "system" to clear it. */
    set: function (next) {
      try {
        if (next === "system") localStorage.removeItem(THEME_KEY);
        else localStorage.setItem(THEME_KEY, next === "dark" ? "dark" : "light");
      } catch (e) { /* private mode: this session only, which is fine */ }
      return theme.init();
    },
  };

  // ---- toast + banner -------------------------------------------------------

  function _toastHost() {
    var host = document.querySelector(".toast-host");
    if (!host) {
      host = h("div", { class: "toast-host", "aria-live": "polite" });
      document.body.appendChild(host);
    }
    return host;
  }

  function toast(msg, kind) {
    var host = _toastHost();
    var dot = kind ? h("span", { class: "dot " + kind }) : h("span", { class: "dot" });
    var t = h("div", { class: "toast" }, dot, h("span", {}, msg));
    host.appendChild(t);
    // next frame: add .show to trigger the CSS transition
    requestAnimationFrame(function () { t.classList.add("show"); });
    setTimeout(function () {
      t.classList.remove("show");
      setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 280);
    }, 3200);
  }

  function banner(kind, title, msg) {
    var ico = h("span", { class: "ico" }, kind === "bad" ? "!" : kind === "warn" ? "!" : kind === "ok" ? "✓" : "i");
    var body = h("div", {},
      title ? h("b", {}, title) : null,
      msg ? h("span", { style: { marginLeft: title ? "8px" : "0" } }, msg) : null
    );
    return h("div", { class: "banner banner-" + (kind || "info") }, ico, body);
  }

  // ---- drawer + modal -------------------------------------------------------

  function _drawer() {
    var d = document.getElementById("lux-drawer");
    if (!d) {
      d = h("aside", { id: "lux-drawer", class: "drawer", role: "dialog", "aria-modal": "true" },
        h("div", { class: "dw-head" },
          h("div", {},
            h("p", { class: "eyebrow muted", id: "lux-drawer-kicker" }),
            h("h3", { id: "lux-drawer-title" })),
          h("button", { class: "iconbtn", type: "button", "aria-label": "Close",
                        onclick: function () { closeDrawer(); } },
            svgIcon("M5 5l8 8M13 5l-8 8"))),
        h("div", { class: "dw-body", id: "lux-drawer-body" }),
        h("div", { class: "dw-foot", id: "lux-drawer-foot" })
      );
      var scrim = h("div", { class: "scrim", id: "lux-scrim",
                              onclick: function () { closeDrawer(); } });
      document.body.appendChild(scrim);
      document.body.appendChild(d);
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { closeDrawer(); closeModal(); }
      });
    }
    return d;
  }

  function openDrawer(opts) {
    var d = _drawer();
    $("#lux-drawer-kicker", d).textContent = opts.kicker || "";
    $("#lux-drawer-title", d).textContent = opts.title || "";
    var body = $("#lux-drawer-body", d);
    body.innerHTML = "";
    if (opts.body) {
      if (opts.body instanceof Node) body.appendChild(opts.body);
      else body.appendChild(h("div", {}, String(opts.body)));
    }
    var foot = $("#lux-drawer-foot", d);
    foot.innerHTML = "";
    if (opts.actions) {
      opts.actions.forEach(function (a) {
        foot.appendChild(h("button", {
          class: "btn " + (a.kind === "primary" ? "btn-primary" :
                           a.kind === "danger" ? "btn-danger" : ""),
          onclick: function () { a.onClick && a.onClick(); }
        }, a.label));
      });
    }
    document.getElementById("lux-scrim").classList.add("show");
    d.classList.add("open");
  }

  function closeDrawer() {
    var d = document.getElementById("lux-drawer");
    if (d) d.classList.remove("open");
    var s = document.getElementById("lux-scrim");
    if (s) s.classList.remove("show");
  }

  function openModal(opts) {
    var wrap = h("div", { class: "modal-wrap show" },
      h("div", { class: "modal", role: "dialog", "aria-modal": "true" },
        opts.title ? h("h3", {}, opts.title) : null,
        opts.body ? (opts.body instanceof Node ? opts.body : h("p", {}, String(opts.body))) : null,
        h("div", { class: "modal-actions" },
          (opts.actions || [{ label: "OK", kind: "primary", onClick: function () { closeModal(); } }])
            .map(function (a) {
              return h("button", {
                class: "btn " + (a.kind === "primary" ? "btn-primary" :
                                 a.kind === "danger" ? "btn-danger" :
                                 a.kind === "ghost" ? "btn-ghost" : ""),
                onclick: function () { a.onClick && a.onClick(); }
              }, a.label);
            })
        )
      )
    );
    wrap.addEventListener("click", function (e) { if (e.target === wrap) closeModal(); });
    document.body.appendChild(wrap);
    return wrap;
  }

  function closeModal(node) {
    if (node && node.parentNode) { node.parentNode.removeChild(node); return; }
    $$(".modal-wrap.show").forEach(function (n) { if (n.parentNode) n.parentNode.removeChild(n); });
  }

  // ---- shell: topbar, nav, whoami, inbox -----------------------------------

  /** Is `item` the nav entry for `path`?
   *
   * Server-rendered pages live at real paths (`/settings`, `/runs`,
   * `/month/2026-06`) — NOT at `.html` filenames. An earlier version compared
   * `location.pathname.split("/").pop()` against `["settings.html"]`, which
   * matched nothing once the pages were served by routes, so no nav item ever
   * lit up.
   *
   * `match` is a list of path prefixes. An entry of "/" matches ONLY the exact
   * root, otherwise the Home tab would claim every page on the site. Any other
   * prefix matches itself or a deeper path under it, so `/month/2026-06`
   * lights up the `/month` tab.
   */
  function navActive(item, path) {
    var pats = (item && item.match) || (item && item.href ? [item.href] : []);
    var p = path || "/";
    // normalise away a trailing slash so "/settings/" behaves like "/settings"
    if (p.length > 1 && p.charAt(p.length - 1) === "/") p = p.slice(0, -1);
    for (var i = 0; i < pats.length; i++) {
      var m = pats[i];
      if (m === "/") { if (p === "/") return true; continue; }
      if (m.length > 1 && m.charAt(m.length - 1) === "/") m = m.slice(0, -1);
      if (p === m) return true;
      if (p.indexOf(m + "/") === 0) return true;
    }
    return false;
  }

  function mountShell(opts) {
    opts = opts || {};
    var target = opts.target || $("#app-shell") || $(".app-shell") || $("body");
    var nav = opts.nav || [];
    var here = location.pathname;

    var brand = h("a", { class: "brand", href: opts.home || "/",
                         "aria-label": "Luxeron home" },
      h("span", { class: "mark", "aria-hidden": "true" }),
      h("span", { class: "word" }, "Luxeron"));

    var navEl = h("nav", { class: "topnav", "aria-label": "Primary" },
      nav.map(function (n) {
        var active = navActive(n, here);
        return h("a", { href: n.href, "aria-current": active ? "page" : null }, n.label);
      })
    );

    var inboxWrap = h("div", { class: "inbox-wrap", id: "lux-inbox-wrap" },
      h("button", { class: "iconbtn", id: "lux-inbox-btn", type: "button",
                    "aria-label": "Notifications",
                    onclick: function () {
                      inboxWrap.classList.toggle("open");
                    } },
        svgIcon("M3 6h12M3 10h12M3 14h8"),
        h("span", { class: "badge", id: "lux-inbox-badge", hidden: true })
      ),
      h("div", { class: "inbox-pop", id: "lux-inbox-pop",
                  role: "menu", "aria-label": "Notifications" },
        h("div", { class: "inbox-head" },
          h("b", {}, "Notifications"),
          h("span", { id: "lux-inbox-count" }, "")),
        h("div", { id: "lux-inbox-list" })
      )
    );

    var whoami = h("div", { class: "whoami", id: "lux-whoami" },
      h("span", { class: "avatar", id: "lux-whoami-avatar" }, "—"),
      h("span", { id: "lux-whoami-name" }, "Loading…")
    );

    var shell = h("div", { class: "topbar no-print" },
      h("div", { class: "topbar-inner" },
        h("div", { class: "left" }, brand, navEl),
        h("div", { class: "topright" }, inboxWrap, whoami)
      )
    );

    target.innerHTML = "";
    target.appendChild(shell);

    function fillWhoami(s) {
      // display_name first, username second: the settings screen's account card
      // names the person the same way, and a topbar reading "smoke" beside a
      // card reading "Smoke Tester" looks like two different accounts.
      var name = (s && (s.display_name || s.signed_in_as)) || "—";
      $("#lux-whoami-name").textContent = name;
      $("#lux-whoami-avatar").textContent = (name || "—").charAt(0).toUpperCase();
      if (s && s.role) {
        $("#lux-whoami").appendChild(h("span", { class: "role" }, s.role));
      }
    }

    // close inbox when clicking outside
    document.addEventListener("click", function (e) {
      if (!inboxWrap.contains(e.target)) inboxWrap.classList.remove("open");
    });

    // A page that has already fetched /api/state passes it in; without that we
    // fetch it again and every page pays for two identical round trips.
    if (opts.state) fillWhoami(opts.state);
    else api("/api/state").then(fillWhoami).catch(function () {
      $("#lux-whoami-name").textContent = "—";
    });

    return shell;
  }

  function refreshInbox(state) {
    var items = _inboxFromState(state || {});
    var list = $("#lux-inbox-list");
    var badge = $("#lux-inbox-badge");
    var count = $("#lux-inbox-count");
    if (!list) return;
    list.innerHTML = "";
    if (!items.length) {
      list.appendChild(h("div", { class: "inbox-empty" }, "Nothing needs your attention."));
      if (badge) badge.hidden = true;
      if (count) count.textContent = "";
      return;
    }
    if (badge) { badge.hidden = false; badge.textContent = String(items.length); }
    if (count) count.textContent = items.length + (items.length === 1 ? " item" : " items");
    items.forEach(function (it) {
      list.appendChild(h("a", { class: "inbox-item", href: it.href || "#" },
        h("span", { class: "dot " + (it.kind || "info") }),
        h("div", { class: "text" },
          h("b", {}, it.title || ""),
          it.body ? h("p", {}, it.body) : null),
        it.when ? h("div", { class: "when" }, it.when) : null
      ));
    });
  }

  function _inboxFromState(state) {
    var items = [];
    var rec = state && state.reconcile;
    if (rec && rec.ok && Array.isArray(rec.monthly_results)) {
      rec.monthly_results.forEach(function (m) {
        if (m.status === "REVIEW" || m.severity === "material") {
          items.push({
            kind: m.severity === "material" ? "bad" : "warn",
            title: (m.period || "") + " — needs review",
            body: "₦" + (m.unexplained_gross != null ? m.unexplained_gross : "0") + " unresolved",
            href: "/month/" + (m.period || ""),
            when: "open"
          });
        }
      });
    }
    if (state && state.report_ready) {
      // already certified — small good-news ping
      items.push({
        kind: "ok",
        title: "Statement ready to download",
        body: "Excel report is on disk.",
        href: "/download",
        when: "now"
      });
    }
    return items.slice(0, 8);
  }

  function mountPreviewBanner(host) {
    // the marketing landing and a few pages use a "you're viewing demo data"
    // banner when the DB is empty. Detect and append.
    api("/api/state").then(function (s) {
      var empty = !s || !s.reconcile;
      if (!empty) return;
      var b = h("div", { class: "banner banner-warn no-print", style: {
        position: "fixed", bottom: "18px", left: "18px", right: "18px",
        maxWidth: "560px", margin: "0 auto", zIndex: "40",
        boxShadow: "var(--elev-pop)"
      } },
        h("span", { class: "ico" }, "!"),
        h("div", {},
          h("b", {}, "No reconciliation runs yet"),
          h("span", { style: { marginLeft: "8px" } },
            "Drop a bank statement and a cashbook on the "),
          h("a", { href: "/chat", style: { color: "var(--accent)", fontWeight: "600" } }, "new run"),
          h("span", {}, " page.")
        )
      );
      (host || document.body).appendChild(b);
    }).catch(function () { /* offline / unauthed — banner can wait */ });
  }

  // ---- chat-specific helpers ------------------------------------------------

  function pollReconcile(opts) {
    var stop = false;
    var lastSig = "";
    function tick() {
      if (stop) return;
      api("/api/reconcile/status").then(function (st) {
        var sig = JSON.stringify(st);
        if (sig !== lastSig) {
          lastSig = sig;
          opts.onUpdate && opts.onUpdate(st);
        }
        // `state` is what /api/reconcile/status actually returns (the ticket's
        // own key). Reading only `status` meant a running reconciliation looked
        // finished on the very first poll: onDone fired immediately, the ticker
        // never advanced, and the page announced a result while the run was
        // still going. `status`/`phase` are kept in case a caller passes them.
        if (_runState(st) === "running" || _runState(st) === "planning") {
          setTimeout(tick, 1200);
        } else {
          opts.onDone && opts.onDone(st);
        }
      }).catch(function () {
        setTimeout(tick, 3000);
      });
    }
    tick();
    return function () { stop = true; };
  }

  /** The run's state, whichever key it arrived under. */
  function _runState(st) {
    return (st && (st.state || st.phase || st.status)) || "";
  }

  function inferPhases(status) {
    // Map backend status strings to the four phases the ticker shows.
    // Phases: parse → plan → reconcile → sign.
    var s = _runState(status);
    if (s === "open" || s === "parsing" || s === "parse") return { parse: "active", plan: "pending", reconcile: "pending", sign: "pending" };
    if (s === "planned" || s === "planning") return { parse: "done", plan: "active", reconcile: "pending", sign: "pending" };
    if (s === "reconciling" || s === "running" || s === "reconcile") return { parse: "done", plan: "done", reconcile: "active", sign: "pending" };
    if (s === "reconciled" || s === "done") return { parse: "done", plan: "done", reconcile: "done", sign: "active" };
    if (s === "approved" || s === "signed") return { parse: "done", plan: "done", reconcile: "done", sign: "done" };
    if (s === "failed" || s === "error") return { parse: "failed", plan: "failed", reconcile: "failed", sign: "failed" };
    return { parse: "pending", plan: "pending", reconcile: "pending", sign: "pending" };
  }

  function loadPeriods() {
    return api("/api/periods").then(function (d) {
      return (d && (d.periods || d)) || [];
    });
  }

  function formEncodeRoles(form) {
    // Encode a FormData-like object as JSON. The chat page collects per-file
    // role picks and submits as JSON to /api/role.
    if (form instanceof FormData) {
      var obj = {};
      form.forEach(function (v, k) { obj[k] = v; });
      return JSON.stringify(obj);
    }
    return JSON.stringify(form || {});
  }

  // ---- small UI builder -----------------------------------------------------

  function buildTable(headers, rows) {
    return h("table", { class: "sched" },
      h("thead", {}, h("tr", {}, headers.map(function (c) { return h("th", {}, c); }))),
      h("tbody", {}, rows.map(function (r) {
        return h("tr", {}, r.map(function (c, i) {
          return h("td", { class: headers[i] && /amount|total|sum|diff|count/i.test(headers[i]) ? "n" : "" },
                   c == null ? "" : c);
        }));
      }))
    );
  }

  // ---- inline svg icons -----------------------------------------------------

  function svgIcon(d) {
    var ns = "http://www.w3.org/2000/svg";
    var s = document.createElementNS(ns, "svg");
    s.setAttribute("viewBox", "0 0 18 18");
    s.setAttribute("width", "18");
    s.setAttribute("height", "18");
    s.setAttribute("aria-hidden", "true");
    var p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", "1.6");
    p.setAttribute("fill", "none");
    p.setAttribute("stroke-linecap", "round");
    p.setAttribute("stroke-linejoin", "round");
    s.appendChild(p);
    return s;
  }

  // ---- export ---------------------------------------------------------------

  var Lux = {
    h: h, $: $, $$: $$, esc: esc,
    api: api,
    theme: theme,
    toast: toast, banner: banner,
    openDrawer: openDrawer, closeDrawer: closeDrawer,
    openModal: openModal, closeModal: closeModal,
    mountShell: mountShell, navActive: navActive, refreshInbox: refreshInbox,
    mountPreviewBanner: mountPreviewBanner,
    pollReconcile: pollReconcile, inferPhases: inferPhases,
    loadPeriods: loadPeriods, formEncodeRoles: formEncodeRoles,
    buildTable: buildTable,
    fmtMoney: fmtMoney, fmtInt: fmtInt, fmtElapsed: fmtElapsed,
    svgIcon: svgIcon,
  };
  root.Lux = Lux;

  // also export for node-side tests
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      esc: esc, fmtMoney: fmtMoney, fmtInt: fmtInt, fmtElapsed: fmtElapsed,
      inferPhases: inferPhases, formEncodeRoles: formEncodeRoles,
      navActive: navActive,
    };
  }
})(typeof window !== "undefined" ? window : globalThis);
