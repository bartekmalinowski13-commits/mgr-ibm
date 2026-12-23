# Audit: first-visit path, Supabase pilot (main 7bc1b12)

Method: code read end to end; production build of apps/web (into signup/dist) driven by Playwright Chromium with mocked Supabase Auth and API
(signup/sim.cjs, sim2.cjs, sim3.cjs, sim4.cjs; logs *.log). Nothing ran against live services. Repo tree unchanged. None of the code findings
is fixed on origin/audit/onprem-2026-12-09 (PR #137): authReturn.ts is identical and router.tsx still captures in beforeLoad.

## Findings

### SU-1 Critical: every e-mail link result on the Site URL is lost; password reset cannot work
- apps/web/src/router.tsx:29-32, apps/web/src/lib/authReturn.ts:33-46.
- `captureFragmentReturn()` runs inside the root `beforeLoad` and calls `history.replaceState`. TanStack Router has patched it, so this starts a new
  load without the fragment that supersedes the `redirect()` thrown by the first one. History trace: `replaceState /`, then `pushState /login`.
- Recovery link (`#access_token=..&type=recovery`): lands on /login, no "New password" field, token gone. Signed-in user: lands on /start.
- Confirmation link (`type=signup`): lands on /login with no "E-mail confirmed" (the account is confirmed, sign-in works).
- Expired/used link (`#error_code=otp_expired`): lands on /login, no message at all.
- OAuth cancel is unaffected (pathname is already /auth/callback).
- Evidence: sim.log S4/S11, sim2.log. Unit tests cover parseAuthReturn and the screens, never the router, so CI is green.
- Fix: capture before `createRouter` (module level in router.tsx: `const early = captureFragmentReturn(); if (early) history.replaceState(null,"",early)`).
  Verified with a scratch build (sim3.log): all three show the right screen. Add a browser-level test. Size S. Owner: web session code is owner-reviewed; redeploy.

### SU-2 Critical (if custom SMTP is not configured): the supervisor cannot register by e-mail, and sees "Something went wrong"
- apps/web/src/lib/supabase.ts:92-113 (no mapping), docs/platform/runbooks/supabase-pilot.md:117-118.
- Supabase's built-in mailer delivers only to members of the Supabase organisation, a few per hour. Other addresses get 400
  `email_address_not_authorized`, mapped to `unknown`: "Something went wrong. Try again in a moment." (sim.log S2). Same for password reset.
- Could not verify whether SMTP is configured; the runbook presents it as optional ("for more testers") and does not say "team addresses only".
- Fix: owner configures custom SMTP (EU relay) in Supabase and raises Authentication -> Rate Limits; code: map `email_address_not_authorized` /
  `email_address_invalid` to a clear message; correct the runbook. Owner: yes (dashboard). Size S.

### SU-3 Important: Google in "Testing" mode blocks anyone who is not a listed test user
- docs/platform/runbooks/social-login.md "Prepared in consoles"; docs/OWNER_CHECKLIST.md:9; INSTRUKCJA.md step 1.2 offers Google and Microsoft.
- Per the runbook the consent screen is in Testing: an unlisted supervisor gets Google's "access blocked" page and never returns to the app.
- Microsoft: the runbook says the Entra app was never created, while live config reports azure enabled. Could not verify it works; click it once
  with a non-owner account or remove `azure` from BOMAGENT_SOCIAL_PROVIDERS.
- Fix: add the supervisor's Google address under Audience -> Test users (or publish). Owner: yes. Size S.

### SU-4 Important: any refresh failure signs the user out silently
- apps/web/src/lib/session.tsx:105-108.
- The single refresh attempt 60 s before expiry treats a network error (laptop wake, Wi-Fi change), 429 or 503 like a revoked token:
  `signOut()`, /login, no message, unsaved form input lost. Reproduced: sim2.log S9 (aborted request), sim.log S9b (503).
- Fix: sign out only on 400/401/403; otherwise retry with backoff while the token is valid; say "session expired" on /login. Size S. Owner review (session code).

### SU-5 Important: reload after the access token expired leaves the app stuck on "Loading…"
- apps/web/src/lib/session.tsx:66-117 (with main.tsx:14-22, no retry on 4xx).
- Session comes from sessionStorage with an expired token; queries fire before the refresh and get 401; after the refresh nothing refetches
  (query keys do not contain the token). Organisation shows "Loading…", Start shows dashes, until a window refocus or another reload.
- Evidence: sim2.log S10 (still stuck 6 s after a successful refresh). Related to but not the same as recorded web review M-9 (OIDC expiry).
- Fix: after a refresh `queryClient.invalidateQueries()`, or hold rendering while `expiresAt < now`. Size S. Owner review.

### SU-6 Important: already registered e-mail is told a confirmation link was sent; there is no resend
- apps/web/src/screens/SupabaseLogin.tsx:70-75; supabase.ts:185.
- Supabase answers 200 with an obfuscated user (`identities: []`); UI: "Check your inbox: we sent a confirmation link to X" (sim.log S1). Nothing
  arrives (also for someone who first used Google), and the tester waits.
- Unconfirmed e-mail at sign-in: "Confirm your e-mail first: open the link we sent you." with no resend (S3). Submitting "Create account" again
  should resend it (GoTrue behaviour, not verified), but nothing says so.
- Fix (copy only, keeps enumeration protection): "If this address is new, we sent a link. If you already have an account, sign in or use Forgot
  password." A resend action (`/auth/v1/resend`) is optional. Size S.

### SU-7 Important: mail scanners (Outlook SafeLinks at a university) can use up one-time links
- supabase.ts:205-226 and default Supabase templates. Not verifiable here (needs live mail).
- A prefetching scanner consumes the `/auth/v1/verify` link. Sign-up: the account becomes confirmed and the person's click reports
  "The link expired or was already used." (only after SU-1 is fixed; today nothing), with no hint to just sign in. Recovery: every link is dead
  before the click, so reset never works for that mailbox.
- Fix now: extend the expired message with "Try signing in; if you were confirming your e-mail it may already be done." Proper fix: e-mail template
  with `{{ .TokenHash }}` landing on a page with a button, or a typed 6-digit code (M, owner + code).

### SU-8 Minor: wrong password messages
- supabase.ts:104. `same_password` ("New password should be different…") contains "password should be", so reset says "The password is too weak.
  Use at least 8 characters." (sim4.log). Leaked/complexity rejections of long passwords get the same "at least 8 characters" text (S2c).
- Fix: check `same_password` first; reword weakPassword without claiming length is the only rule. Size S.

### SU-9 Minor: unverified Microsoft e-mail shows "Sign-in was cancelled or declined"
- supabase.ts:209-216. `error_code=provider_email_needs_verification` is not mapped (S6); the person is not told that a confirmation mail was sent.
  The exact GoTrue redirect parameters are from memory, not verified. Fix: map it to "check your inbox". Size S.
- Microsoft account with no e-mail: by default Supabase fails the sign-in ("The sign-in provider reported an error. Try again."). Only if the provider
  option "Allow users without an email" is on would a session exist and organisation creation return 403 email-not-verified
  (auth.py require_verified_email), with "Verify your e-mail address to continue." and no way forward. Keep that option off.

### SU-10 Minor: onboarding has no sign-out
- apps/web/src/screens/OnboardingScreen.tsx. A user with no organisation who signed in with the wrong account (for example other than the invited
  address) only has "Create organisation" / "Join organisation"; /login redirects back. Closing the tab is the only way out (sim.log S14).
- Fix: small sign-out link under the forms. Size S.

### SU-11 Minor: "Create organisation" has no busy state
- OnboardingScreen.tsx:34-43. Creation waits for sample seeding (files to Storage); a second click sends a second POST and shows "This organisation
  address is already taken" while the first is still succeeding (S15). Fix: disable both buttons while pending. Size S.

### SU-12 Minor: invitations send no e-mail on the pilot, the test instructions say they do
- INSTRUKCJA.md "Członkowie → zaproszenie e-mailem"; deploy/supabase/fly.toml has no BOMAGENT_SMTP_* / INVITE_BASE_URL (secrets not visible).
  The inviter gets a code to hand over; the invitee registers, lands on onboarding and pastes it. A wrong code or a different e-mail gives
  "The item was not found. It may have been removed; reload the page."
- Fix: reword the instruction ("send the code yourself"). Do not set the SMTP variables yet: the /invite/{token} link in that mail has no route
  ("Not Found", S12; web landing is already recorded as todo in docs/audit/PROGRESS.md UX-02). Size S.

## Owner checklist for the Supabase dashboard (and whether the runbooks say it)
| Check | Runbooks |
|---|---|
| Authentication -> Emails -> custom SMTP on (without it only team members get mail) | Partly: "low hourly limit" only (pilot §5.3); team-only not stated |
| Authentication -> Rate Limits: e-mails per hour raised after SMTP | No |
| URL Configuration: Site URL = https://mgr-ibm-bomagent.fly.dev (not localhost:3000) | Yes (pilot §5.1, social §0) |
| URL Configuration: Redirect URLs contain https://mgr-ibm-bomagent.fly.dev/auth/callback. If missing, OAuth returns to `/?code=` and the user silently lands on the sign-in page (S7) | Only social §0, not the pilot runbook |
| Google Auth Platform -> Audience: supervisor is a test user, or app published | Yes (social "Prepared in consoles", OWNER_CHECKLIST 1) |
| Azure provider: app registration and unexpired secret, `xms_edov`; "allow users without email" off | Setup yes (but recorded as not done); the option is not mentioned |
| "Confirm email" ON; no manual linking | Yes |
| Asymmetric JWT signing keys | Yes (pilot §1.3) |
| Password policy compatible with the UI's "8 characters"; e-mail link (OTP) expiry | No |
| After deploy of SU-1: click one real confirmation and one reset link from a university mailbox | No |

## Checked and fine
- E-mail links opened in another browser or device: implicit flow, no verifier needed; the account is confirmed server-side.
- OAuth cancel: "Sign-in was cancelled or declined by the provider." with a link back (S5).
- Mail/API 429: "Too many attempts. Try again in a few minutes." (S2b).
- Unconfirmed sign-in message is specific (S3).
- Social sign-in: PKCE S256, fresh per-tab verifier, fails closed without it; code and error removed from the URL; `scopes=email` for azure.
- Recovery token kept in memory only, fragment removed from the address bar.
- API verifies ES256/RS256 against JWKS with issuer and audience; organisation creation and invitation accept ask Supabase for `email_confirmed_at`, fail closed.
- Organisation creation: per-user quota under an advisory lock, duplicate slug gives 409, sample seeding is best effort and idempotent.
- Invited second user without an organisation is routed to onboarding, which has the code field.
- Sign-out clears the local session at once and revokes the refresh token best effort (retained query cache already recorded as web M-9).

## Not verified
Live Supabase settings (SMTP, Site URL, allow-list, templates, Azure app), real GoTrue responses (mocked from its documented error codes), real mail
delivery and SafeLinks behaviour, Google consent screen state today, the live deployment's commit (SU-1 assumes it runs this code).
