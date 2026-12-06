/*
 * The iPhone Home Screen app's status bar, chosen before the first paint (#282).
 *
 * "default" is a light bar with dark text: right for the light theme, but a
 * white strip over the dark theme. In dark mode we use "black-translucent":
 * the bar is see-through with light text, over the theme's dark background
 * (index.html paints html/body and pads #root by the safe-area insets, so
 * nothing sits under the text). iOS reads the tag when the app starts, so
 * this runs as a blocking script in <head>, right after the tag. A file, not
 * inline: the page's CSP allows scripts from 'self' only. The service worker
 * keeps it with the build's files, so the offline shell still opens.
 */
(function () {
  const meta = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
  const dark =
    typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches;
  if (meta && dark) meta.setAttribute('content', 'black-translucent');
})();
