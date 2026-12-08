# Building the native apps (#261)

Nothing here publishes anything. There is no store enrollment and no publishing for now (owner decision, 2026-12-06), and builds are free first. The phone app in daily use is the Home Screen web app. These builds are for checking the native app and for later, when the owner decides to publish.

## What is configured
| Setting | Where | Value |
|---|---|---|
| iOS bundle id | `apps/mobile/app.config.ts` | `io.github.gaurav-0704.jarvis` (D2). Override with `APP_IOS_BUNDLE_ID` |
| Android package | `apps/mobile/app.config.ts` | `io.github.gaurav_0704.jarvis` (D2; no hyphen allowed). Override with `APP_ANDROID_PACKAGE` |
| Display name | `apps/mobile/app.json` | "Assistant". The assistant's name is a user setting, never in the binary |
| Icons and splash | `apps/mobile/assets/`, from `assets/brand/icon.svg` | Re-render with `node scripts/render-icons.cjs` (D3) |
| Over-the-air updates | `app.json` `updates` | Off, and `expo-updates` isn't installed (D9). Every change ships as a reviewed, rebuilt release |
| Android permissions | `app.json` `android` | `INTERNET` only; camera, microphone, storage, overlay, vibrate and biometrics are blocked |
| Android backup | `app.json` `android.allowBackup` | Off: Android Auto Backup never copies app data (the session token among it) to Google Drive. Cleartext HTTP stays off (the Android default) |
| iOS permission prompts | `app.json` plugins | None. The secure-store plugin's Face ID text is turned off, since the app doesn't use biometrics on the device key today |
| Build profiles | `apps/mobile/eas.json` | `development` (debug), `preview` (Android APK, iOS simulator), `production` (Android AAB). There are no account, project, submit or credential settings |

Add a permission text only when a feature that needs it lands, in the same PR. For example, the camera for scanning the link QR, or Face ID if the device key asks for it (#262).

Both ids are permanent once an app is published. Someone building from a fork sets their own ids:

```powershell
$env:APP_IOS_BUNDLE_ID="com.example.assistant"; $env:APP_ANDROID_PACKAGE="com.example.assistant"; npx expo prebuild --clean
```

## Default: build locally (free)
Everything below runs on your own machine, with no Expo or store account.

### Android APK, installed directly on your phone
You need JDK 17 and the Android SDK, both free; Android Studio installs the SDK. Run these from `apps/mobile`:

```powershell
npm ci
```

```powershell
npx expo prebuild --platform android --clean
```

```powershell
cd android; .\gradlew.bat assembleRelease
```

- The APK is at `android/app/build/outputs/apk/release/app-release.apk`. Copy it to the phone and allow "install unknown apps" for the file manager you use.
- The release build that prebuild generates is signed with the debug key. Check `android/app/build.gradle` to confirm. That is fine for installing on your own phone, but not for a store.
- Signing for a store is decided at submission (D9).
- `android/` and `ios/` are generated output, git-ignored. `app.json` and `app.config.ts` are the source; change those and run prebuild again.

### iOS
- An iOS build needs a Mac with Xcode, which is free: `npx expo prebuild --platform ios --clean`, then build for the simulator in Xcode.
- Installing on an iPhone needs the Apple Developer Program, which is paid. It waits for enrollment, and the native iOS checks are listed as "waits for publishing".

### Optional: `eas build --local`
`eas build --local --profile preview --platform android` runs the EAS build steps on your machine, also at no cost. It needs `eas-cli`, an Expo account login (the free plan is enough) and the project linked to that account. The plain prebuild and Gradle route above needs none of that, so it is the default.

## Not the default: hosted EAS builds (paid tier)
`eas build` without `--local` builds on Expo's servers.
- Expo's free plan includes a limited number of hosted builds each month, in a slower queue.
- More builds, or priority builds, are on a paid plan.
- They are not used here. If they ever are, that is the owner's decision, made with the cost shown first.

## Checks before sharing a build
- `npm run check:native` exports the Android JavaScript bundle to `dist-native/` and runs the same secrets check as the web bundle (`scripts/check-bundle.mjs`). It fails on server variable names, tokens, keys or local paths.
- `npx jest --selectProjects native --testPathPatterns nativeConfig` checks:
  - the ids;
  - updates are off;
  - the permissions;
  - the profiles hold no account, submit or credential settings.
