// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services
//
// Small progressive enhancements: service worker, modal, toasts, failed HTMX requests.
// Every page works without JavaScript. User-facing texts come from data-msg-* attributes
// of <body>, rendered (and translated) by the server.
(function () {
  "use strict";

  var body = document.body;
  function msg(name) {
    return body.getAttribute("data-msg-" + name) || "";
  }

  // --- PWA: static-assets-only service worker (see app/routers/pwa.py) -------------------
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(function () {
        /* not critical: the app works the same without it */
      });
    });
  }

  // --- Modal ------------------------------------------------------------------------
  function closeModal() {
    var modal = document.getElementById("modal");
    if (modal) modal.innerHTML = "";
  }
  document.addEventListener("click", function (event) {
    var target = event.target;
    if (target instanceof HTMLElement && target.dataset.closeModal !== undefined) closeModal();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") closeModal();
  });
  body.addEventListener("closeModal", closeModal); // HX-Trigger from the server

  // --- Drop-down lists that submit their form on change (the button stays for no-JS) --
  document.addEventListener("change", function (event) {
    var target = event.target;
    if (target instanceof HTMLSelectElement && target.dataset.autosubmit !== undefined && target.form) {
      target.form.submit();
    }
  });

  // --- Toasts -------------------------------------------------------------------------
  function removeWhenFaded(toast) {
    toast.addEventListener("animationend", function (event) {
      if (event.animationName === "toast-out") toast.remove();
    });
  }
  document.querySelectorAll("#toasts .toast").forEach(removeWhenFaded);
  function showToast(message, level) {
    var container = document.getElementById("toasts");
    if (!container || !message) return;
    var toast = document.createElement("output");
    level = level === "error" || level === "warn" ? level : "success";
    toast.className = "toast toast-" + level;
    toast.setAttribute("role", level === "error" ? "alert" : "status");
    toast.textContent = message;
    removeWhenFaded(toast);
    container.appendChild(toast);
  }
  body.addEventListener("toast", function (event) {
    var detail = event.detail || {};
    showToast(detail.message, detail.level);
  });

  // --- Failed HTMX requests ------------------------------------------------------------
  // A failed GET from a link falls back to a normal navigation (the server renders the
  // same content as a full page); anything else shows an error toast, unless the server
  // already sent its own.
  function onHtmxFailure(event) {
    var detail = event.detail || {};
    var elt = detail.elt;
    var xhr = detail.xhr;
    var verb = ((detail.requestConfig || {}).verb || "").toLowerCase();
    if (xhr && /"toast"/.test(xhr.getResponseHeader("HX-Trigger") || "")) return;
    if (elt && elt.tagName === "A" && elt.href && verb === "get") {
      window.location.assign(elt.href);
      return;
    }
    showToast(msg("request-failed"), "error");
  }
  body.addEventListener("htmx:responseError", onHtmxFailure);
  body.addEventListener("htmx:sendError", onHtmxFailure);
})();
