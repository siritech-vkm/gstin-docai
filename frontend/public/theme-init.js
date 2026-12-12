// Apply the saved theme before first paint, so there is no light flash in dark mode.
// A separate file (not inline) so a Content-Security-Policy can stay at script-src 'self'.
try {
  var t = localStorage.getItem("theme");
  var dark = t ? t === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.classList.toggle("dark", dark);
} catch {}
