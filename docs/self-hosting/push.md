# Notifications

## Web Push (the default)
Your instance sends notifications itself, with **Web Push**, to the app installed from your own server. There is no relay and no push service run by this project (decision D7).
- **Keys:** `install.sh` makes the instance's own push key (VAPID) in the secrets folder.
- **Turning them on:** on each device, **Settings > Notifications** in the app.
- **iPhone:** install the app first: open `https://jarvis.<your tailnet name>/app/` in Safari, then **Share > Add to Home Screen** (iOS 16.4 or later). Notifications work from the Home Screen app.
- **Android and desktop:** Chrome, Edge or Firefox, after allowing notifications for the site.

**What a notification says:** a fixed, generic line, for example "Approval waiting: Open the app to review it." Never the content of an email, a message or a finding. Your browser's push service (Google for Chrome and Android, Apple for Safari, Mozilla for Firefox, Microsoft for legacy Edge) carries that encrypted line to your device. The server reaches only those services, through its egress allowlist.

## Your own native app (optional)
The store builds of the native apps, when published, carry the publisher's push credentials. Those can't push from your server. If you want the native app with notifications from your own instance, build it yourself:
- **Android:** your own Firebase project for FCM;
- **iPhone:** your own Apple developer team for APNs.

The native build guide (`docs/native/`, Phase 9) explains the set-up. Without it, use the Home Screen web app above: it gets the same notifications.
