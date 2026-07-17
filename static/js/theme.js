/* Theme bootstrap.
 *
 * Loaded synchronously from <head> BEFORE any markup is parsed, so the correct
 * theme is on <html> at first paint and there is no flash of the wrong theme.
 * It is a separate file (rather than an inline script) so the Content Security
 * Policy can stay free of 'unsafe-inline'.
 *
 * Resolution order: saved preference -> operating-system preference -> light.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "mao-theme";
  var DARK = "dark";
  var LIGHT = "light";

  function systemPrefersDark() {
    return (
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches
    );
  }

  function storedTheme() {
    try {
      var value = window.localStorage.getItem(STORAGE_KEY);
      return value === DARK || value === LIGHT ? value : null;
    } catch (err) {
      return null; // private mode / storage disabled
    }
  }

  function apply(theme) {
    var root = document.documentElement;
    root.setAttribute("data-theme", theme);
    // Keep Bootstrap's own component theming in step with ours.
    root.setAttribute("data-bs-theme", theme);
  }

  function resolve() {
    return storedTheme() || (systemPrefersDark() ? DARK : LIGHT);
  }

  // --- runs immediately, before <body> exists -------------------------------
  apply(resolve());

  // --- wire up the toggle once the DOM is ready -----------------------------
  function ready() {
    // Enable colour transitions only after first paint so the initial render
    // is instant rather than fading in.
    requestAnimationFrame(function () {
      document.body.classList.add("mao-theme-ready");
    });

    var current = function () {
      return document.documentElement.getAttribute("data-theme") === DARK ? DARK : LIGHT;
    };

    var label = function (theme) {
      return theme === DARK ? "Switch to light theme" : "Switch to dark theme";
    };

    var toggles = document.querySelectorAll("[data-theme-toggle]");
    Array.prototype.forEach.call(toggles, function (button) {
      button.setAttribute("aria-label", label(current()));
      button.setAttribute("aria-pressed", current() === DARK ? "true" : "false");

      button.addEventListener("click", function () {
        var next = current() === DARK ? LIGHT : DARK;
        apply(next);
        try {
          window.localStorage.setItem(STORAGE_KEY, next);
        } catch (err) {
          /* preference simply will not persist */
        }
        Array.prototype.forEach.call(toggles, function (other) {
          other.setAttribute("aria-label", label(next));
          other.setAttribute("aria-pressed", next === DARK ? "true" : "false");
        });
        // Charts and any other themed canvas repaint themselves.
        window.dispatchEvent(new CustomEvent("mao:themechange", { detail: { theme: next } }));
      });
    });

    // Follow the OS while the user has expressed no explicit preference.
    if (typeof window.matchMedia === "function") {
      var query = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function (event) {
        if (storedTheme()) {
          return;
        }
        var next = event.matches ? DARK : LIGHT;
        apply(next);
        window.dispatchEvent(new CustomEvent("mao:themechange", { detail: { theme: next } }));
      };
      if (typeof query.addEventListener === "function") {
        query.addEventListener("change", onChange);
      } else if (typeof query.addListener === "function") {
        query.addListener(onChange); // older Safari
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ready);
  } else {
    ready();
  }

  /* Shared helper for Chart.js colours — reads the live CSS tokens so charts
   * always match the active theme. */
  window.maoThemeColors = function () {
    var styles = getComputedStyle(document.documentElement);
    var token = function (name, fallback) {
      return (styles.getPropertyValue(name) || fallback).trim();
    };
    return {
      theme: document.documentElement.getAttribute("data-theme") || LIGHT,
      grid: token("--mao-chart-grid", "rgba(128,128,128,0.1)"),
      tick: token("--mao-chart-tick", "#888"),
      series1: token("--mao-chart-series-1", "#34d399"),
      series2: token("--mao-chart-series-2", "#f87171"),
      donutBorder: token("--mao-chart-donut-border", "#fff"),
      unknown: token("--mao-chart-unknown", "rgba(128,128,128,0.4)"),
      warning: token("--mao-warning", "#fbbf24"),
      danger: token("--mao-danger", "#f87171"),
      success: token("--mao-success", "#34d399"),
    };
  };
})();
