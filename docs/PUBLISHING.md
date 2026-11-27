# Publishing clips to social platforms

Clips Kitty sends a rendered clip to YouTube Shorts, Instagram Reels, Facebook
Reels, TikTok and more — without a subscription, and without a third party
holding your accounts.

It does that through **[Postiz](https://github.com/gitroomhq/postiz-app)**, an
open-source (AGPL-3.0) social scheduler you run yourself. Clips Kitty is the
part that finds and renders the clips; Postiz is the part that holds the
connections, keeps the calendar and delivers the post.

```
long video ─► Clips Kitty (find, cut, caption, title) ─► Postiz (deliver, schedule)
                                                            │
                                    YouTube · Instagram · Facebook · TikTok · X …
```

## Why a backend at all

Posting to nine networks means nine OAuth exchanges, nine sets of developer
apps and nine different rules for what a video may carry. Clips Kitty does not
duplicate that, and does not want a paid service in the middle either, so the
backend is a program you run.

| | WoopSocial (removed) | Upload-Post (optional) | Postiz (default) |
| - | - | - | - |
| Cost | paid plans, credits | paid plans | **free** |
| Post limit | 5 YouTube a day on free | plan-dependent | **none** |
| Accounts | 2 on free | plan-dependent | **unlimited** |
| Runs on | their servers | their servers | **your machine** |
| Source | closed | closed | **AGPL-3.0** |

Upload-Post is still selectable under **Settings → Publishing** for anyone
already paying for it. Nothing requires it.

## Install the backend (Windows 11)

Two ways. The first is what almost everyone wants.

### A. Let Clips Kitty run it (Docker)

1. **Settings → Publishing**.
2. If Docker is missing, the card says so and gives the one command that
   installs it: `winget install -e --id Docker.DockerDesktop`. Run it, start
   Docker Desktop once, and let it finish updating WSL2.
3. Back in Clips Kitty, press **Start Postiz for me**. The first run downloads
   the images (a few hundred MB), starts four containers and waits until the
   app answers — usually 2–4 minutes on a normal connection.
4. Press **Open ↗**, which opens `http://localhost:4007`. Create the admin
   account Postiz asks for. It lives in your own database.
5. In Postiz: **Settings → Developers → Create API key**. Copy it.
6. Paste the key into Clips Kitty and press **Connect**.
7. Optional, recommended: **Publishing settings → Close sign-ups**. Postiz then
   allows exactly one account, yours.

What actually runs, and what it costs the machine:

| Container | Role | Memory cap |
| - | - | - |
| `clipskitty-postiz` | the app and the API | 1200 MB |
| `clipskitty-postiz-db` | PostgreSQL | 400 MB |
| `clipskitty-postiz-redis` | queues and rate limiting | 200 MB |
| `clipskitty-temporal` + `clipskitty-temporal-db` | Postiz's delivery scheduler | 800 MB |

That is deliberately smaller than Postiz's official compose file, which adds
Elasticsearch and a Temporal UI — several gigabytes that would fight the video
pipeline for RAM. The caps above leave a render room to work. Stop the stack
from the same screen when you are not publishing; nothing in Clips Kitty needs
it to make clips.

Files land in `<data folder>/publishing/`:

```
publishing/
  docker-compose.yml   generated; regenerated on a port change
  stack.env            the two generated secrets — back this up
  state.json           port, URL, when it was last started
  backups/             one folder per backup
```

### B. Point at an instance you already run

Clips Kitty talks to any Postiz over its Public API. On a NAS, a VPS or a
Raspberry Pi:

```bash
git clone https://github.com/gitroomhq/postiz-docker-compose.git
cd postiz-docker-compose
cp example.env .env      # set FRONTEND_URL, NEXT_PUBLIC_BACKEND_URL, JWT_SECRET
docker compose up -d
```

Then in Clips Kitty enter the address (for example
`http://192.168.1.20:4007` or `https://postiz.example.com`) and an API key from
that instance. A pasted address may include `/api/public/v1` — Clips Kitty
normalises it either way.

## Connecting your accounts

Every platform is connected **inside Postiz**, never in Clips Kitty: Clips
Kitty never sees a social password or an OAuth token.

Each platform needs its own developer app before Postiz can connect it. These
are free to create but some require review, and that is where the real lead
time is:

| Platform | Video support | What you need |
| - | - | - |
| **YouTube Shorts** | yes | Google Cloud project, YouTube Data API v3, OAuth client. Until the project passes Google's free audit, uploads stay **private** — this affects you whichever publisher you use. |
| **Instagram Reels** | yes | Meta app with Instagram Graph permissions, a Business/Creator account, review for publishing. |
| **Facebook Reels** | yes | Same Meta app, plus a Page you administer. |
| **TikTok** | yes | TikTok developer app with the Content Posting API. Until the app is audited, TikTok accepts **`SELF_ONLY`** only — Postiz cannot and does not work around that. |
| **X** | yes | X developer app with write access. |
| **Threads** | yes | Threads app credentials. |
| **Bluesky** | yes | App password; no review. |
| **LinkedIn** | yes | LinkedIn app with `w_member_social` (or a company page app). |
| **Pinterest** | video pins | Pinterest app, plus a board id in the publish dialog. |

Postiz's own provider guides list the exact scopes:
<https://docs.postiz.com/self-host/providers/overview>.

Connect a channel in Postiz under **Channels → Add**, then come back to Clips
Kitty: the account list refreshes when the window regains focus. If a platform
holds more than one account (two YouTube channels, a personal and a company
LinkedIn), Clips Kitty asks which one to use instead of guessing.

## Publishing a clip

**From the Clip Editor:** Publish tab → pick platforms → title, description,
hashtags → **Publish** (now), **Schedule** (a time) or **Draft** (staged in
Postiz).

**A whole batch:** **Publish all** in the Clip Editor. It shows exactly what
will go where and when before anything is sent:

- **Everywhere** or individual platforms.
- **A daily budget** — "5 a day, 1 hour apart" — which is the shape posting
  limits actually take. Postiz spreads the run; Clips Kitty shows the first
  slots and the number of posts already queued ahead of them.
- **Exceptions per clip**, for the one clip you do not want on TikTok.
- Clips and destination cells already published or in progress are **greyed
  out**, so pressing the button twice cannot double-post.

**Automatic:** a watched channel, or a job queued with "publish when done",
publishes through the same code path with the duplicate guard on.

## What is stored where

| Data | Where | Notes |
| - | - | - |
| The API key | Clips Kitty's secrets store (`core/secrets.py`) | never sent to the renderer, not even partially: the UI gets the last four characters |
| Postiz account tokens | Postiz's own database | Clips Kitty never receives them |
| Publish history, per platform | Clips Kitty `state.db` → `clip_publishes` | survives restarts, keyed by clip identity so a re-render is not re-posted |
| Schedule | Postiz | and mirrored in Clips Kitty so the plan is visible offline |
| The stack's secrets | `publishing/stack.env` | back this up; without it the accounts cannot be decrypted |

## Reliability

- **Not published means not published.** A post is `queued` until Postiz
  reports `PUBLISHED`; only then does Clips Kitty show a URL. A `DRAFT` or an
  error is reported as a failure with the platform's own words.
- **The queue survives a restart.** Everything is in `state.db`, including the
  attempt count and the next retry time.
- **Retries with backoff.** Rate limits, dropped connections and 5xx answers
  are retried after 1 min, 4, 16, 64, then every 4 hours, up to six times.
  Failures only you can fix (a missing Pinterest board, a disconnected
  account) are not retried in a loop.
- **Retry only what failed.** The **Retry** button narrows to the failed
  destinations; the platforms that already worked are not sent again.
- **Interrupted sends are reported, never guessed.** If Clips Kitty stops
  between "sending" and the answer, the row becomes a failure that says so,
  with the instruction to check Postiz. It is never silently re-sent (which
  could double-post) and never silently marked published (which would be a
  lie).
- **Withdraw before it goes out.** A scheduled post can be deleted from Clips
  Kitty, which removes it from Postiz too.

## Troubleshooting

**"Could not reach Postiz at …"** — the instance is not running. Start it from
**Settings → Publishing** (or `docker compose up -d` where it lives), then
**Test connection**.

**"Postiz did not accept that API key"** — create a new key in Postiz under
Settings → Developers. Keys are per workspace.

**"Port 4007 is already in use"** — pick another port in the publishing card
and start again; the compose file is regenerated with it.

**No channels appear** — the accounts are connected in Postiz, not here. Open
the instance, add a channel, then click back into Clips Kitty (the list
refreshes on focus).

**A post failed** — open Postiz's calendar and read the post. The reason is the
platform's own message (unaudited TikTok app, expired token, too many uploads
that day). Reconnect the channel in Postiz if the token expired, then press
Retry in Clips Kitty.

**Logs** — **Publishing settings → Troubleshooting log** shows the last 200
lines from every container. The same output is in
`publishing/` via `docker compose logs`.

**Backups** — **Publishing settings → Back up** writes the compose file, the
env file and a `pg_dump` into `publishing/backups/<timestamp>/`. Restore by
copying the two files back, `docker compose up -d`, and importing the dump.

## Command line use

The MCP/agent tools follow the same provider:

| Tool | What it does |
| - | - |
| `postiz_status` | is a backend connected, and which platforms |
| `schedule_clips_plan` | what a batch would do — creates nothing |
| `schedule_clips` | the batch itself |

The local API is documented in [`docs/API.md`](API.md); every route is under
`/postiz`.

## What Clips Kitty deliberately does not do

- **No shared keys, no relay, no analytics on your posts.** Nothing about your
  channels passes through anyone else's server.
- **No fake support for a platform.** A destination that cannot take a vertical
  video is not offered.
- **No bypassing a platform's rules.** An unaudited app's restrictions are
  shown, not hidden.
- **No duplicate calendar.** Scheduling, the media library and the account
  connections live in Postiz; Clips Kitty shows them and links to them rather
  than growing a second copy.
