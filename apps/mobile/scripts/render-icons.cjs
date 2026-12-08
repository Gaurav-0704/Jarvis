/**
 * Renders the app icon (assets/brand/icon.svg's geometry) to the web app's
 * Home Screen icons (#270) and the native app's icons and splash (#261, D3):
 * one source for every size. Run: node scripts/render-icons.cjs
 * Drawn at 4x and scaled down for smooth edges. Keep the numbers in step
 * with icon.svg: background #2f5cd6, a white ring (r 300, width 72) and a
 * white dot (r 96) on a 1024 canvas. The maskable icon keeps the art inside
 * the central 80% (the safe zone).
 * Uses `jimp-compact`, which Expo's own tooling installs (no extra
 * dependency); paths are relative to apps/mobile whatever the working folder.
 */
const path = require('node:path');
const Jimp = require('jimp-compact');

const ROOT = path.join(__dirname, '..');

const BG = 0x2f5cd6ff;
const WHITE = 0xffffffff;
const CLEAR = 0x00000000;

/** The ring and dot in `fg` on `bg`; `scale` shrinks the art about the
 * centre (safe zones). */
function draw(size, scale, bg = BG, fg = WHITE) {
  const s = size * 4;
  const img = new Jimp(s, s, bg);
  const k = (s / 1024) * scale;
  const c = s / 2;
  const ringOuter = (300 + 36) * k;
  const ringInner = (300 - 36) * k;
  const dot = 96 * k;
  img.scan(0, 0, s, s, (x, y, idx) => {
    const d = Math.hypot(x + 0.5 - c, y + 0.5 - c);
    if (d <= dot || (d >= ringInner && d <= ringOuter)) img.bitmap.data.writeUInt32BE(fg, idx);
  });
  return img.resize(size, size, Jimp.RESIZE_BILINEAR);
}

(async () => {
  const out = [
    ['public/icon.png', 1024, 1],
    ['public/apple-touch-icon.png', 180, 1],
    ['public/icon-192.png', 192, 1],
    ['public/icon-512.png', 512, 1],
    ['public/icon-maskable-512.png', 512, 0.8],
    // Native (#261). iOS fills the square itself; Android's adaptive icon
    // keeps the art in the central 66 of 108 dp, so the foreground is drawn
    // at 0.6 on a clear background over a plain brand-colour layer.
    ['assets/icon.png', 1024, 1],
    ['assets/favicon.png', 48, 1],
    ['assets/android-icon-foreground.png', 512, 0.6, CLEAR, WHITE],
    ['assets/android-icon-background.png', 512, 0, BG, BG],
    ['assets/android-icon-monochrome.png', 512, 0.6, CLEAR, WHITE],
    // Splash: the white mark on the brand colour (app.json backgroundColor).
    ['assets/splash-icon.png', 1024, 1, CLEAR, WHITE],
  ];
  for (const [file, size, scale, bg, fg] of out)
    await draw(size, scale, bg, fg).writeAsync(path.join(ROOT, file));
  console.log('icons written:', out.map((o) => o[0]).join(', '));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
