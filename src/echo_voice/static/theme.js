/*
src/echo_voice/static/theme.js
Author: maymeridian
Description: Dark or light: applies the appearance chosen in the sidebar. Dark unless changed.
             - index.html loads it in the head, before the page is drawn, so that a light page
               does not start dark. That is why it is not a module: modules run last.
             - app.js calls `applyTheme` again when the choice changes, or the system's theme.
*/

// The choices in the sidebar's Appearance box; the first is the default.
const THEMES = ["dark", "light", "system"];

/** The appearance chosen in the sidebar. */
function chosenTheme() {
  try {
    const kept = localStorage.getItem("echo.theme");
    return THEMES.includes(kept) ? kept : THEMES[0];
  } catch {
    return THEMES[0]; // storage is blocked
  }
}

/** Put this choice's colours on the page, and tell the app's window (packaging/windows/Echo.cs),
 * whose title bar and background follow them. */
function applyTheme(choice) {
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const light = choice === "light" || (choice === "system" && !systemDark);
  document.documentElement.dataset.theme = light ? "light" : "dark";
  window.chrome?.webview?.postMessage(`theme-${choice}`);
}

applyTheme(chosenTheme());
