/**
 * Native app config and build profiles (#261). Free first and no publishing
 * (owner, 2026-12-06): no account or submit settings in eas.json, no
 * over-the-air updates, and only the permissions the app uses today.
 */
import * as fs from 'node:fs';
import * as path from 'node:path';

import makeConfig, { appId, DEFAULT_ANDROID_PACKAGE, DEFAULT_IOS_BUNDLE_ID } from '../app.config';

const ROOT = path.join(__dirname, '..');
const read = (file: string) => JSON.parse(fs.readFileSync(path.join(ROOT, file), 'utf8'));
const APP = read('app.json').expo;
const EAS = read('eas.json');
const PKG = read('package.json');

type Plugin = string | [string, Record<string, unknown>];
const plugin = (name: string) =>
  (APP.plugins as Plugin[]).find((p) => (Array.isArray(p) ? p[0] : p) === name);

function resolved(env: Record<string, string | undefined> = {}) {
  const saved = { ...process.env };
  Object.assign(process.env, env);
  try {
    return makeConfig({ config: APP, projectRoot: ROOT, staticConfigPath: null, packageJsonPath: null });
  } finally {
    process.env = saved;
  }
}

describe('app ids (D2)', () => {
  it('default to the owner’s GitHub Pages name', () => {
    const config = resolved({ APP_IOS_BUNDLE_ID: '', APP_ANDROID_PACKAGE: '' });
    expect(config.ios?.bundleIdentifier).toBe(DEFAULT_IOS_BUNDLE_ID);
    expect(config.android?.package).toBe(DEFAULT_ANDROID_PACKAGE);
    expect(config.name).toBe('Assistant'); // never the assistant's name
  });

  it('can be overridden for a fork', () => {
    const config = resolved({ APP_IOS_BUNDLE_ID: 'com.example.app', APP_ANDROID_PACKAGE: 'com.example.app' });
    expect(config.ios?.bundleIdentifier).toBe('com.example.app');
    expect(config.android?.package).toBe('com.example.app');
  });

  it('stops the build on a malformed id', () => {
    expect(() =>
      appId({ X: 'io.github.has-hyphen' }, 'X', DEFAULT_ANDROID_PACKAGE, /^[A-Za-z][\w]*(\.[A-Za-z]\w*)+$/),
    ).toThrow('X is not a valid id');
    expect(() => resolved({ APP_ANDROID_PACKAGE: 'io.github.gaurav-0704.jarvis' })).toThrow();
  });
});

describe('no over-the-air updates (D9)', () => {
  it('turns updates off and does not ship expo-updates', () => {
    expect(APP.updates).toEqual({ enabled: false, checkAutomatically: 'NEVER' });
    expect(PKG.dependencies['expo-updates']).toBeUndefined();
  });
});

describe('permissions match what the app uses today', () => {
  it('asks Android for the network only and blocks the usual extras', () => {
    expect(APP.android.permissions).toEqual(['android.permission.INTERNET']);
    expect([...APP.android.blockedPermissions].sort()).toEqual(
      [
        'CAMERA',
        'RECORD_AUDIO',
        'READ_EXTERNAL_STORAGE',
        'WRITE_EXTERNAL_STORAGE',
        'SYSTEM_ALERT_WINDOW',
        'VIBRATE',
        'USE_BIOMETRIC',
        'USE_FINGERPRINT',
      ]
        .map((p) => `android.permission.${p}`)
        .sort(),
    );
  });

  it('keeps app data out of Android Auto Backup (Google Drive)', () => {
    expect(APP.android.allowBackup).toBe(false);
  });

  it('never turns on cleartext (plain HTTP) traffic', () => {
    expect(JSON.stringify(APP)).not.toMatch(/usesCleartextTraffic|NSAllowsArbitraryLoads/);
    expect(plugin('expo-build-properties')).toBeUndefined();
  });

  it('adds no iOS permission prompt (no Face ID text from secure store)', () => {
    expect(plugin('expo-secure-store')).toEqual(['expo-secure-store', { faceIDPermission: false }]);
    const plist = APP.ios.infoPlist ?? {};
    expect(Object.keys(plist).filter((k) => k.endsWith('UsageDescription'))).toEqual([]);
  });
});

describe('icons and splash (D3)', () => {
  it('use the brand mark and colour', () => {
    const splash = plugin('expo-splash-screen') as [string, Record<string, unknown>];
    expect(splash[1]).toMatchObject({ image: './assets/splash-icon.png', backgroundColor: '#2f5cd6' });
    expect(APP.android.adaptiveIcon.backgroundColor).toBe('#2f5cd6');
    for (const file of [APP.icon, splash[1].image as string, APP.android.adaptiveIcon.foregroundImage]) {
      expect(fs.existsSync(path.join(ROOT, file))).toBe(true);
    }
  });
});

describe('EAS build profiles', () => {
  it('has development, preview (APK) and production profiles', () => {
    expect(Object.keys(EAS.build).sort()).toEqual(['development', 'preview', 'production']);
    expect(EAS.build.preview.android.buildType).toBe('apk');
    expect(EAS.build.production.android.buildType).toBe('app-bundle');
    expect(EAS.cli.appVersionSource).toBe('local');
  });

  it('holds no account, project, submit or credential settings', () => {
    expect(EAS.submit).toBeUndefined();
    const text = JSON.stringify(EAS);
    for (const word of ['projectId', 'owner', 'credentialsSource', 'keystore', 'appleId', 'ascAppId', 'serviceAccountKeyPath']) {
      expect(text).not.toContain(word);
    }
  });
});
