/**
 * Native app ids (#261, Phase 9 D2). The static config is app.json; this
 * file adds the iOS bundle id and the Android package, so anyone building
 * from a fork can use their own ids:
 *
 *   APP_IOS_BUNDLE_ID=com.example.assistant APP_ANDROID_PACKAGE=com.example.assistant npx expo prebuild
 *
 * Defaults come from the owner's GitHub Pages name. Both are permanent once
 * an app is published. Not bundled into the app: this runs at build time.
 */
import type { ConfigContext, ExpoConfig } from 'expo/config';

export const DEFAULT_IOS_BUNDLE_ID = 'io.github.gaurav-0704.jarvis';
export const DEFAULT_ANDROID_PACKAGE = 'io.github.gaurav_0704.jarvis';

// Apple allows letters, digits, hyphens and dots; Android packages are Java
// identifiers (no hyphen), at least two segments.
const IOS_ID = /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;
const ANDROID_ID = /^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$/;

/** The id from ``env[name]``, or ``fallback``; a malformed one stops the build. */
export function appId(
  env: Record<string, string | undefined>,
  name: string,
  fallback: string,
  pattern: RegExp,
): string {
  const value = env[name]?.trim() || fallback;
  if (!pattern.test(value)) throw new Error(`${name} is not a valid id: ${value}`);
  return value;
}

export default ({ config }: ConfigContext): ExpoConfig => {
  const env = process.env;
  return {
    ...config,
    name: config.name ?? 'Assistant',
    slug: config.slug ?? 'jarvis',
    ios: {
      ...config.ios,
      bundleIdentifier: appId(env, 'APP_IOS_BUNDLE_ID', DEFAULT_IOS_BUNDLE_ID, IOS_ID),
    },
    android: {
      ...config.android,
      package: appId(env, 'APP_ANDROID_PACKAGE', DEFAULT_ANDROID_PACKAGE, ANDROID_ID),
    },
  };
};
