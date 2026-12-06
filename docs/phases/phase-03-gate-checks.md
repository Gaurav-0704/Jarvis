# Your checks: the Phase 3 gate (iPhone Home Screen app and laptop)

Written by Track A on 2026-12-06 for the Phase 3 gate. These are the checks the phase marks "on the iPhone at the gate": Definition of done items 5 and 10, and S4-10.

Earlier checks cover their own ground:
- the Phase 9 slice 1 iPhone check list covers linking, notifications, approving and Tailscale;
- the slice 4 checks on staging cover drafts, the calendar and stop-all.

Where one of those checks already passed, the step here only confirms it from the iPhone.

Use the server you use every day (the laptop over Tailscale, or staging). You need:
- the iPhone with the Home Screen app, already linked;
- the laptop browser, signed in;
- Gmail connected.

Step 1: Check that every request from the iPhone is signed.
Where: the iPhone Home Screen app > Tasks > pull to refresh > More > Activity
You should see: your tasks and your activity load, with no "Sign in again" screen. Every one of these requests carries a proof from the iPhone's own key.
If not: send me the message shown.

Step 2: Make new recovery codes on the iPhone.
Where: the iPhone Home Screen app > Settings > Recovery codes > New recovery codes > Face ID if asked
You should see: ten codes and "10 unused recovery codes left". Save them in your password manager, then tap "I've saved them". The codes are hidden after that. The old codes stop working.
If not: send me the message shown.

Step 3: Check the sign-in screen offers recovery (don't use a code).
Where: the laptop, in a private browser window > your server's `/app/` address
You should see: the sign-in screen with "Use a recovery code". Close the window without signing in.
If not: send me a screenshot.

Step 4: Check that a new email reaches the checklist.
Where: send yourself an email from another account with the subject `Gate check` and the body `Library books are due on <a date next week>.` Wait about 15 minutes. Then the iPhone Home Screen app > Tasks (or the Daily thread)
You should see: a checklist line for it, with a source link that opens the email's text.
If not: tell me what the Gmail section in Settings says under the last sync.

Step 5: Propose a draft reply from the iPhone and check the approval card.
Where: the iPhone > open the `Gate check` email from its line > "Draft a reply (not sent)" > type `Thanks, noted.` > Propose draft > More > Approvals > the card
You should see: the card shows the risk, the verifier result, and To, Subject and your text.
If not: send me a screenshot of the card.

Step 6: Approve it on the iPhone.
Where: same card > Approve > Face ID
You should see: "Done." on the card, and the draft in Gmail > Drafts, not in Sent.
If not: send me the message shown.

Step 7: Check the two Settings switches on the iPhone.
Where: the iPhone > Settings > Gmail
You should see: "Let the assistant create Gmail drafts" and "Let the assistant add events to its own calendar", each showing its current state. Leave both as they are.
If not: send me a screenshot.

Step 8: Ask the departments a question.
Where: the iPhone > Tasks > new task: `What bills, renewals or job emails need my attention this week?`
You should see: an answer with sources. Anything it found is offered under "Suggestions", for you to accept or dismiss. Nothing is done for you.
If not: send me the reply text.

Step 9: Kill switch on, then off.
Where: the iPhone > Settings > Kill switch > on > ask anything in a task > Settings > Kill switch > off (with Face ID)
You should see: while it's on, Settings says "On: agents are stopped" and the task gets no answer from the agents. Turning it off asks for Face ID, and then a new question is answered again.
If not: send me the message shown.

Step 10: Check the activity log matches.
Where: the laptop > More > Activity
You should see: steps 2, 5, 6 and 9 listed, with your devices named.
If not: tell me which step is missing.

Send me back:
```
Server used (laptop tailnet / staging): ____
Step 1 iPhone requests load, no sign-in prompt: ____
Step 2 ten new codes, "10 unused" shown, then hidden: ____
Step 3 "Use a recovery code" offered: ____
Step 4 checklist line from the email, source opens: ____
Step 5 card shows risk, verifier result, To/Subject/text: ____
Step 6 "Done." and draft in Drafts, not Sent: ____
Step 7 both switches shown in Settings > Gmail: ____
Step 8 answer with sources, suggestions only: ____
Step 9 paused while on, answers after off: ____
Step 10 steps listed in Activity: ____
```
