# apps/mobile

The Expo app (React Native + TypeScript, Expo SDK 58, expo-router). It ships for web first, then iOS, Android and a desktop wrapper.
Tabs: Chat, Tasks, Approvals, Decision Log, Activity, Calendar, Settings (Phase 1, `docs/phases/phase-01.md`).

## Develop
```
npm ci
npm run web          # dev server for the web target
npm run lint
npm run typecheck
npm test
npm run export:web   # static web build into dist/
npm run check:native # Android JS bundle into dist-native/, then the secrets check
```

Native builds (free, local by default; nothing is published): see `docs/native/building.md`.

`EXPO_PUBLIC_API_URL` points the app at a core API (default `http://localhost:8000`, the Compose stack). `EXPO_PUBLIC_*` values are compiled into the client bundle, so **never put secrets in them**.

## Rules
- The assistant's name always comes from the owner's `assistant_name` setting. Don't hard-code it.
- Pin exact versions. Upgrade the Expo SDK with `npx expo install --fix`, not package by package.
- `npm audit` (high and critical) runs in CI. At the time of the #25 scaffold, 22 moderate advisories remain, in transitive `glob` and `minimatch` pulled in by Expo's CLI and build tooling. They're not shipped in the web bundle, and they're accepted until the SDK updates them.
