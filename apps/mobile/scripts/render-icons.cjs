/**
 * Renders the app icon (assets/brand/icon.svg's geometry) to the web app's
 * Home Screen icons (#270). Run: node scripts/render-icons.cjs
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

function draw(size, scale) {
  const s = size * 4;
  const img = new Jimp(s, s, BG);
  const k = (s / 1024) * scale;
  const c = s / 2;
  const ringOuter = (300 + 36) * k;
  const ringInner = (300 - 36) * k;
  const dot = 96 * k;
  img.scan(0, 0, s, s, (x, y, idx) => {
    const d = Math.hypot(x + 0.5 - c, y + 0.5 - c);
    if (d <= dot || (d >= ringInner && d <= ringOuter)) img.bitmap.data.writeUInt32BE(WHITE, idx);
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
  ];
  for (const [file, size, scale] of out) await draw(size, scale).writeAsync(path.join(ROOT, file));
  console.log('icons written:', out.map((o) => o[0]).join(', '));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
