# Store screenshots (#266)

Screenshots are **provisional** (D12): they come from the web app at phone sizes, and real iOS and Android shots replace them once native builds exist. None are committed yet. Take them with demo data only, never the owner's real email, names or tasks.

## Sizes
| Store | Size (portrait, pixels) | Required count |
|---|---|---|
| App Store, iPhone 6.9" | 1320 × 2868 | 1 to 10 |
| App Store, iPhone 6.5" | 1284 × 2778 | Only if 6.9" is missing |
| Google Play, phone | 1080 × 1920 (9:16) or larger | 2 to 8 |

The sizes are Apple's and Google's current lists; check them again at submission.

## Screens, in order
1. Chat with the assistant: a task being handed over.
2. Approvals: a waiting approval, with the passkey prompt.
3. Tasks: a list with statuses.
4. Inbox: emails with the bill and due date found.
5. Commitments.
6. Settings: the security summary (kill switch, devices).

## How to take them (free)
1. Start a local instance with demo data only (`docs/self-hosting/`), with no real Gmail connected.
2. Open the web app in Chrome, then DevTools → device toolbar. Set the size above at device-pixel ratio 1, or a smaller size with the matching ratio. Then "Capture screenshot".
3. Save them under `docs/native/screenshots/<store>/NN-name.png`. Before committing, check that every visible name, email and address is invented.
