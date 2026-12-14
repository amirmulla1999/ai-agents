// Applies the saved appearance (src/theme.ts) to <html> before the first paint, so a dark theme does not
// flash white. A classic external script because the CSP blocks inline scripts. Keep in step with theme.ts.
(function () {
  try {
    var prefs = null;
    try {
      prefs = JSON.parse(window.localStorage.getItem("hirefinch.theme"));
    } catch (e) {
      prefs = null;
    }
    if (!prefs || typeof prefs !== "object") prefs = {};
    var root = document.documentElement;
    var mode = prefs.mode === "light" || prefs.mode === "dark" ? prefs.mode : "system";
    var dark = mode === "dark" || (mode === "system" && !!window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    if (dark) root.classList.add("dark");
    else root.classList.remove("dark");
    // indigo is the default and needs no attribute.
    var accents = ["blue", "violet", "fuchsia", "rose"];
    if (accents.indexOf(prefs.accent) >= 0) root.setAttribute("data-accent", prefs.accent);
    else root.removeAttribute("data-accent");
    if (prefs.text === "large") root.setAttribute("data-text", "large");
    else root.removeAttribute("data-text");
  } catch (e) {
    // Never block the app over a preference.
  }
})();
