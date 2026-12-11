window.grampsjsConfig = {};
// Default interface language. Gramps Web takes the language from the browser
// and remembers it in localStorage; this sets DEFAULT_LANG once for every new
// visitor. If a person later picks another language in the settings, that
// choice is kept (marker key metrikon_default_lang).
var DEFAULT_LANG = "en"; // e.g. "uk", "pl", "de"
(function () {
  try {
    if (localStorage.getItem("metrikon_default_lang")) return;
    var s = JSON.parse(localStorage.getItem("grampsjs_settings") || "{}") || {};
    s.lang = DEFAULT_LANG;
    localStorage.setItem("grampsjs_settings", JSON.stringify(s));
    localStorage.setItem("metrikon_default_lang", "1");
  } catch (e) {}
})();
