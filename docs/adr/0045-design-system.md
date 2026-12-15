# ADR 0045: Design system for the app (Phase 12, Direction B)

Status: **proposed** (Phase 12 slice 1, #610). The direction (B, Depth) and D2-D12 were decided by the owner on 2026-12-09 (`docs/phases/phase-12.md`).

## Context
- The app had one small theme file: nine colours per scheme, picked from the OS setting.
- Every screen set its own font sizes, spacing and corner radius, so the look drifted (friction point F10).
- Many controls were smaller than 44 pt (F11).
- There was no way to choose light or dark inside the app (F14).

Phase 12 redesigns the whole app in six slices. All of them need one shared set of values and base components, settled before any screen is restyled.

## Decision
1. **Tokens.** `apps/mobile/src/themeTokens.ts` is the one source of visual values:
   - **Colour:** a light and a dark palette with the same keys. Text and control colours are solid hex, so their contrast is exact.
   - **Type:** system fonts only (D8). Display 34 down to micro 11; no text is smaller than 11 pt.
   - **Spacing:** an 8 pt grid with a 20 pt gutter.
   - **Corner radius:** cards 22, controls 16, pills.
   - **Elevation:** three levels.
   - **Motion:** 150 / 250 / 350 ms, with a 30 ms stagger.
2. **Theme choice.** `useTheme()` returns the palette for the owner's Light / Dark / System choice (D6).
   - The default is System.
   - The choice is kept on the device only (web `localStorage`, native SecureStore). It is not secret and never sent to the core.
   - Outside the provider (tests, the hand-off page) the theme follows the OS.
3. **Motion rules.**
   - No transition is longer than 350 ms.
   - `useReducedMotion()` follows the OS setting, and `prefers-reduced-motion` on the web. Under it, durations are 0 and sheets fade instead of sliding.
   - Animation uses the built-in `Animated` and CSS only (D7).
4. **Glass.**
   - Blur is allowed only on the tab bar and on sheets, so at most two layers are on screen. Lists are solid.
   - Glass is at least 85 % opaque behind text.
5. **Base components** in `src/components/`: `Button` (primary, secondary, danger, ghost), `Card` (levels 0-2), `Badge` (with words; colour only repeats them), `ListRow`, `Sheet` and `SegmentTabs`.
   - Each one is at least 44 x 44 pt where tappable.
   - Each takes every colour from the tokens; a test fails on any hex or rgba literal in that folder.
6. **Contrast in CI.** `__tests__/themeContrast.test.ts` checks every text and control pair in both palettes against WCAG 2.2 AA: 4.5:1 for text, 3:1 for control edges. A token that breaks contrast fails the build.

## Alternatives considered
- **A UI kit**, such as React Native Paper or Tamagui. It would add a dependency and that kit's own look. Rule 12 and D7/D8 favour no new runtime dependency.
- **A theme kept by the core** (synced across devices). It needs a server field and an endpoint for a device preference. The local choice is enough (D6).
- **Glass everywhere.** Blur on Safari is GPU work, and its contrast is hard to guarantee, so glass is limited to two layers (Direction B's guardrails).

## Consequences
- **Screens move gradually.** Slices 2-5 move each screen onto the tokens. Until then, older screens keep their own sizes but already get the new colours, because they read `useTheme()`.
- **Rules for later work:**
  - A new colour goes into both palettes and the contrast test.
  - A new base component takes its colours from the tokens.
- **Accepted risks:**
  - The new palette changes the accent (`#4b57e8` light, `#8f9bff` dark). The app icon and splash colours are unchanged; a later slice decides them.
  - The sign-in screen and the tab-bar labels still have hard-coded values. Slices 5 and 2 replace them.
