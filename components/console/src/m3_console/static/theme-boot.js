// Apply the user's theme before the first paint. It runs from a file of its own, not inline, so
// the Content-Security-Policy allows no inline script. The mock keeps preferences in the browser,
// under the user's id (app.js, "themes and preferences"); ?theme= overrides them, for links.
(function () {
  var t = new URLSearchParams(location.search).get("theme");
  try { t = t || (JSON.parse(localStorage.getItem("m3-prefs:u-1042")) || {}).theme; } catch (e) {}
  document.documentElement.dataset.theme = t || "clean";
})();
