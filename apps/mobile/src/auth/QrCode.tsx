import makeQr from 'qrcode-generator';
import { View } from 'react-native';

/** The dark/light modules of a QR code for `text` (error correction M). */
export function qrMatrix(text: string): boolean[][] {
  const qr = makeQr(0, 'M');
  qr.addData(text);
  qr.make();
  const n = qr.getModuleCount();
  return Array.from({ length: n }, (_, r) => Array.from({ length: n }, (_, c) => qr.isDark(r, c)));
}

/**
 * A QR code drawn with plain views: no image, no SVG, no data URL, so the
 * strict CSP (ADR 0005) needs nothing new. Black on white with a quiet zone,
 * whatever the theme, so phone cameras read it.
 */
export function QrCode({ text, size = 200, label }: { text: string; size?: number; label: string }) {
  const matrix = qrMatrix(text);
  const quiet = 4;
  const cell = Math.max(2, Math.floor(size / (matrix.length + quiet * 2)));
  return (
    <View
      accessible
      accessibilityRole="image"
      accessibilityLabel={label}
      style={{ backgroundColor: '#fff', padding: cell * quiet, alignSelf: 'flex-start' }}
    >
      {matrix.map((row, r) => (
        <View key={r} style={{ flexDirection: 'row' }}>
          {row.map((dark, c) => (
            <View
              key={c}
              style={{ width: cell, height: cell, backgroundColor: dark ? '#000' : '#fff' }}
            />
          ))}
        </View>
      ))}
    </View>
  );
}
