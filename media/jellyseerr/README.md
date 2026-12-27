# jellyseerr — the request desk

Jellyseerr at `https://requests.zachd.duckdns.org`: browse and request
movies/TV, sign in with your Jellyfin account. Approved requests are handed
to Radarr/Sonarr ([`media/arr`](../arr/)), which acquire and import; the item
then appears in [Jellyfin](../jellyfin/) and Jellyseerr flips it to
"available" and emails the requester (see [Notifications](#notifications)).

Not behind Authelia — it authenticates against Jellyfin itself, so household
members have one account for both, and a forward-auth portal in front would
just be a second login.

## First-run wiring (in the UI, stored in the config PVC)

1. Sign in as the Jellyfin admin → point it at
   `http://jellyfin.media.svc.cluster.local:8096`.
2. Settings → Services → add Radarr:
   `http://arr-radarr.media.svc.cluster.local:7878`, its API key
   (Radarr → Settings → General), root folder `/media/movies`, quality
   profile of your choice, mark as default.
3. Same for Sonarr: `http://arr-sonarr.media.svc.cluster.local:8989`, root
   folder `/media/tv`.
4. Users tab → import Jellyfin users; set auto-approve (or leave requests
   pending for admin approval).

All of that state (plus request history) is SQLite on a 5Gi `truenas-iscsi`
PVC, backed up by k8up like every other small config volume.

## Notifications

Email is the only agent enabled (Settings → Notifications → Email, enabled
2026-12-27). It sends through the same Gmail relay as Authelia
(`smtp.gmail.com:587`, STARTTLS, app password from Authelia's
`secrets.smtp.*` in the vault), so mail arrives from the owner's Gmail
address under the sender name "Diemer Requests". The credentials live only in
`settings.json` on the config PVC, like the Radarr/Sonarr keys. If the app
password is rotated, re-enter it there.

Who gets what is per-user (Settings → Users → user → Notifications):

| User | Email | Types |
| --- | --- | --- |
| masterncommander (owner's dad) | real address | Request Available only |
| zachd, kelsey, ldiemer | — | none (email types = 0) |

Two things to know before changing it:

- A user with **no** per-user settings row receives **every** email type,
  including the admin "pending request" ones. Seerr treats a missing row as
  "all on", which is why the other users are set to 0 explicitly rather than
  left blank.
- Users imported from Jellyfin have their Jellyfin username as their email.
  Seerr skips those with an "Invalid email address" warning, so a user needs a
  real address on their profile before email does anything for them.

`main.applicationUrl` is `https://requests.diemer.codes`, so the links in the
email work from outside the LAN.
