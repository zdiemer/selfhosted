# free-games-claimer

Claims the free games on **Epic Games**, **Amazon Prime Gaming** (now Amazon
Luna), **GOG** and the **PlayStation Plus** monthly games into the owner's
accounts, once a day. It runs
[vogler/free-games-claimer](https://github.com/vogler/free-games-claimer)
as a CronJob in the `games` namespace, plus a PlayStation claimer of our own
(below).

```
CronJob 14:30 PT ──▶ job pod: TurboVNC display + headed Chromium
                       node epic-games; node prime-gaming; node gog; node ps-plus
                       │
                       ├── PVC /fgc/data: browser profile (the sessions),
                       │   claimed-game JSON, screenshots
                       └── :6080 noVNC ◀── Traefik ◀── Authelia ◀── you, to log in
```

## Nothing stores a password

The chart has no secrets. Each store's session is a cookie in the Chromium
profile on the PVC, and it gets there by logging in **once, by hand**, through
the noVNC page while a job is running. Upstream refreshes the cookies on each
run, so a session normally lasts for months.

This is a deliberate choice. The automatic-login alternative (below) puts the
Amazon password and its TOTP seed in the cluster. Amazon is a payment
account, so keeping them out is worth one manual login now and then. It also
helps on Epic, which often answers a scripted login from a container with an
hCaptcha that the script cannot solve (upstream #183).

## First run: log in

```sh
./upgrade.sh
kubectl -n games create job --from=cronjob/free-games-claimer fgc-login-$(date +%s)
kubectl -n games logs -f job/fgc-login-...
```

When a store logs `Waiting for you to login in the browser`, open
<https://freegames.zachd.duckdns.org/?autoconnect=true> (Authelia, two
factor) and sign in on the page shown. Tick "remember me" or "keep me signed
in" where the store offers it. Each store waits `loginTimeoutSeconds` (20
minutes) and then moves on to the next. The stores run one after another:
Epic, then Prime, then GOG, then PlayStation.

Re-login works the same way: a daily run whose log shows that line has an
expired session, and the next manual job is where you fix it.

Between runs the host has no pod behind it and returns 503. That is
expected.

### GOG (and any login that rejects the bot): `./login-browser.sh`

GOG's login form is behind Cloudflare Turnstile. Turnstile fails inside the
claimer's browser, because that Chromium is driven by patchright, but passes
in the same Chromium with nothing attached. So for GOG, skip the claimer and
log in from a plain browser on the same profile:

```sh
./login-browser.sh            # GOG; or: epic, prime, or any URL
./login-browser.sh psn        # PSN: a different browser, see "PlayStation Plus"
```

It refuses while a claimer pod is running, because both use one profile. It
opens Chromium at the store, prints the same noVNC URL, and waits. Sign in,
then press Enter. The script closes Chromium with SIGTERM, which is what
writes the session cookies to the profile, and removes the pod. The next
run then logs `Signed in as …` and claims.

With no terminal (an agent, a script), use the two halves:

```sh
./login-browser.sh start gog
# ... sign in over noVNC ...
./login-browser.sh stop
```

Close it with `stop`, not `kubectl delete`. Killing the pod outright can
lose the session. The pod stops itself after 30 minutes either way.

## Checking on it

```sh
kubectl -n games get jobs -l app.kubernetes.io/name=free-games-claimer
kubectl -n games logs job/<name>
```

A job **fails** if any store's claimer exited non-zero. One broken store does
not stop the others, because the stores are separated by `;` and not `&&`.
Per [notification routing](../../docs/notification-routing.md), failed jobs
do not send a push.

What was claimed is in `/fgc/data/*.json` on the PVC, and each claim has a
screenshot under `/fgc/data/screenshots/`.

## Image: `:dev`, re-pulled daily

`latest` is built from upstream `main`, which has not changed since
2025-05. It still sends Prime Gaming to the pre-Luna URL, which has returned
404 since the rebrand (upstream #557). `dev` has the Luna fix and follows
Epic's UI changes. It is **not** digest-pinned: a scraper breaks when a store
changes its pages, and the fix arrives upstream, so a pinned digest would
only keep it broken longer.

The trade-off is that unreviewed third-party code runs daily with live
sessions for four accounts (`ps-plus.js` is ours and reviewed here, but it
runs in the same browser). It has no cluster credentials
(`automountServiceAccountToken: false`). Its egress is limited to public IPv4
and DNS by `infra/application-isolation`, and its ingress to Traefik by this
chart's NetworkPolicy. If that trade-off changes, pin
`image.tag: dev@sha256:<digest>`.

## PlayStation Plus: `files/ps-plus.js`

Upstream has no PlayStation claimer, because its maintainer has no PS Plus
(discussion #107). `files/ps-plus.js` is ours. The chart mounts it at
`/fgc/ps-plus.js` from a ConfigMap, so it uses upstream's helpers, browser
profile and options (`DRYRUN`, `NOWAIT`, `LOGIN_TIMEOUT`) and writes
`data/ps-plus.json` and `screenshots/ps-plus/` like the other stores.

It claims the **Essential monthly games**, which need an active PS Plus
subscription on the signed-in account (US store):

1. It reads this month's games from the "monthly games" block of
   <https://www.playstation.com/en-us/ps-plus/whats-new/>. Only the cards
   after that block's heading count, so the Game Catalog promos above it and
   the Game Trials below it are left out.
2. On each game's playstation.com page it reads the PS Store buy box
   (`data-qa="mfeCtaMain…"`), selects the "Included with PlayStation Plus"
   offer and clicks **Add to Library**. "Download", "In Library" and the like
   mean the game is already yours.

It uses the game pages rather than store.playstation.com because the store
answers a scripted browser with Akamai's "Access Denied" more readily, and
the game page's buy box is already the edition being given away.

The run fails (and pushes) if the monthly block disappears, if the button
says **Subscribe** (PS Plus lapsed), or if a click does not turn into an
owned state within 30 seconds. A game page without a PS Plus offer is
skipped and logged.

**Signing in: only `./login-browser.sh psn`.** Sony's sign-in page
(my.account.sony.com) crashes the image's Chromium 136 with "Aw, Snap!
SIGSEGV", on a fresh profile too and with JIT, GPU and WebGPU all off. So
`ps-plus.js` never tries to log in: when PSN is signed out, the run fails and
the push says to run the script.

`login-browser.sh psn` runs a current Chrome for Testing (`CFT_VERSION`) on a
throwaway profile instead of the claimer's. Sign in there over noVNC, then
`stop` reads the Sony and PlayStation cookies over its loopback-only DevTools
port and adds them to the claimer's profile with the claimer's own Chromium,
in one process, so the values are never written to a file. It refuses (and
leaves the browser open) if there is no `npsso` cookie yet, which means the
sign-in hasn't finished. Opening the real profile in the newer Chrome would
be simpler, but it upgrades the profile's databases past what Chromium 136
can read, which would lose every store's session.

## Local patches

Several upstream bugs had no upstream fix, so the job edits the image's files
before the claimers start (`patches` in values.yaml):

- **`patchrightNth`**: Prime failed right after login and GOG failed on every
  run with `Can't query n-th element` (upstream #569, #580). The image bundles
  patchright 1.52.5, which throws from `.first()` whenever nothing matches
  yet, where Playwright would wait or return false. Later patchright versions
  return no elements instead; the patch backports that one line.
- **`epicLoginRedirect`**: after an Epic login over noVNC, Epic now lands on
  `/free-games?lang=en-US`, but the script waited for exactly
  `/en-US/free-games`, so it never noticed and sat out the login timeout.
- **`epicAgeGate`**: since 2026-12-28 Epic's 18+ gate asks for a date of
  birth in Month/Day/Year comboboxes and keeps "Continue" disabled until they
  are filled; the old cookie no longer skips it. The script only knew the old
  form, so it waited on the disabled button and gave up on Epic for the day
  (Alien: Isolation). The patch enters 01/01/1987, as upstream PR #603 does,
  then clicks Continue once it is enabled.
- **`epicCaptcha`**: since 2026-12-30, "Get" can open Epic's "One more
  step" hCaptcha on the store page itself, before checkout. Upstream only
  handles a captcha inside the checkout iframe, so it timed out after 60s.
  The patch spots the overlay in any frame and waits `loginTimeoutSeconds`
  for you to solve it, and the job pushes "solve the captcha" with the noVNC
  link. Solving services and FlareSolverr were considered and rejected:
  FlareSolverr clears Cloudflare's page-load check, not an image hCaptcha on
  a signed-in action, and a paid solver means a third party in the
  purchase flow.
- **`gogLoginRace`**: GOG checked "signed in?" with instant visibility checks
  before the page had rendered either answer, skipped the login, then timed
  out waiting for a user name. The patch waits up to 30s for one to appear.
- **`gogMenuV3`**: GOG's redesigned menu replaced the "Sign in" link with a
  button and dropped `#menuUsername`, so gog.js saw neither. The patch points
  it at the new sign-in button, avatar button and user-name label.

Each patch first looks for the exact line it replaces. The log shows
`==> patch: … (applied)` or `(target line gone, not needed)`; once every run
says the latter, upstream has changed that code and the patch can go.

## Known rough edges (upstream, 2026)

- **Epic captchas**: can appear at login or right before a claim (#183,
  #483). Solve them on the noVNC page during a run; before checkout, the
  `epicCaptcha` patch waits and pushes for you.
- **Epic UI changes**: e.g. "Place Order" became "Add to library" (#590).
  These are fixed on `dev` first.
- **Prime/Luna**: some titles are keys for other stores (GOG, Epic, Legacy
  Games). They are listed but not redeemed unless `extraEnv.PG_REDEEM: "1"`,
  which upstream calls experimental.
- **GOG**: unsubscribes you from its newsletter after a claim unless
  `extraEnv.GOG_NEWSLETTER: "1"`.

## Automatic login (not enabled)

If manual re-logins become a chore, upstream reads `EG_EMAIL`/`EG_PASSWORD`/
`EG_OTPKEY`, `PG_EMAIL`/`PG_PASSWORD`/`PG_OTPKEY` and `GOG_EMAIL`/
`GOG_PASSWORD` from the environment. Wire them through a
`values.local.tpl.yaml` of `op://` references and a Secret, in the same way
as `life/laundry`. Do not use `extraEnv`. GOG has no TOTP option, only an
email code, so GOG never fully automates.

## Notifications

The job pushes to ntfy's `alerts` topic (values.yaml `ntfy`) in two cases:

- **A store is waiting for a login** (priority 4). It links the noVNC page,
  and the store waits `loginTimeoutSeconds` (20 min) for you.
- **Epic is waiting for a captcha** (priority 4), the same way.
- **A store exited non-zero** (priority 3), with the first error from its
  output and the `kubectl logs` command for the pod.

The publisher is ntfy's write-only `alerts` user. `upgrade.sh` copies its
password from `infra/ntfy-seed` into `free-games-claimer-ntfy` with
`provision-ntfy-secret.py` on every deploy. The pod treats that Secret as
optional, so if it is missing, runs still claim and the log says
`ntfy: no publisher password, not sent`.

A job killed at `activeDeadlineSeconds` sends nothing, because bash never
gets to the push. In practice a long hang is a missed login, and that case
already pushed when the wait began.

Upstream's own apprise `NOTIFY` (claimed-game summaries) stays off.
