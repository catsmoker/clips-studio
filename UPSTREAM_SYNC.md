# Upstream synchronisation — state and how to finish it

The fork was at upstream **v2.1.0** (`8183937`). Upstream `main` is now **97
commits ahead** (`9ee6a72`, still tagged `v2.1.0-97`; no newer release tag).

The merge lives on **`sync/upstream-97`** and is **not** part of `app`. It is
pushed so the work is not lost, and it is deliberately not merged into the
branch the application is built from, because it is not green yet.

## What is done on `sync/upstream-97`

* 97 upstream commits merged; **20 conflicts** resolved:
  13 content conflicts and 7 files this fork deleted because they belonged to
  the paid publishing provider that was removed.
* The removed provider is swept out of the merged upstream code:
  * `campaigns/model.py` builds its platform list from `publish/openpost.py`
    instead of `publish/woopsocial.py` (which no longer exists).
  * `campaigns/queue.py` `PROVIDERS`/`PUBLISHERS`/`PROVIDER_LABELS` name
    `postiz`/`openpost` instead of `woopsocial`.
  * `server/publisher.py`'s link-back pass no longer imports the deleted
    service module.
  * `campaigns/{formatter,post_links,queue}.py` import from `postiz_service`.
* Three upstream service contracts ported into `server/postiz_service.py`:
  `record_outcomes(..., caption=, visibility=)`, `record_refresh(...)`,
  `resolve_project(...)`, plus `due_in_flight(...)` and
  `refresh_missing_urls(...)` and an `ids=` argument on `refresh_in_flight`.
* `core/state.py` keeps **both** sides' migrations: the fork's
  `attempts`/`next_retry_at` and upstream's `caption`/`visibility`.
* `video/outro.py` is taken from upstream: the fork's hard-off modification is
  **redundant** now, because upstream defaults the end card off and migrates
  old settings once (`core.paths.end_card_off_once`).
* `config/settings.yaml` and `server/api.py` take upstream's wording, which is
  the same behaviour the fork's mod forced.
* `ci.yml` = upstream's structure **plus** the fork's `publishing` job and its
  `fork/**`/`feat/**`/`sync/**` triggers.

## What is not finished (measured, not guessed)

`pytest tests` on `sync/upstream-97`, compared with the 34 known
environment-only failures on the pre-sync tree:

| Area | Failing | Why |
| - | - | - |
| `test_publish_followup` | 16 | upstream's `refresh_in_flight` has due-ordering and `last_checked` bookkeeping the fork's simpler version does not reproduce |
| `test_publish_discord_links` | 4 | fixtures still shaped around the removed provider's service API |
| `test_clip_posts` | 2 | same |
| `test_automation` | 2 | campaign assertions keyed to the old service |
| `test_vertical_live` | 1 | same |
| `test_ui_*` | 24 | pre-existing translation-string failures, unchanged by the merge |

Also not done: packaging the merged tree, running the app, or publishing
through either backend from it.

## How to finish it (order that works)

1. Port upstream's `refresh_in_flight` body verbatim from
   `server/woopsocial_service.py` at `upstream/main`, replacing
   `WoopSocialPublisher` with `make_publisher(db, data_dir)` and the provider
   string with `PROVIDER_NAME`. That single change should clear the 16
   `test_publish_followup` failures, because it restores the contract those
   tests describe.
2. Re-point the four remaining fixture files at `postiz_service`
   (`tests/campaign_fake.py`, `tests/test_clip_posts.py`,
   `tests/test_publish_discord_links.py`, `tests/test_automation.py`).
3. `npm run typecheck && npm run build` in `ui/`, then `pytest tests` and
   compare against the known-failure list.
4. Package with `npx electron-builder --win --dir` and run the packaged app:
   `/health`, `/openpost/status`, a clip through the pipeline.
5. Only then merge `sync/upstream-97` into `app`.

## Why the merge is worth finishing

Upstream's 97 commits carry fixes the fork would otherwise never get, including
work this fork's own mods duplicated (the end-card default is the clearest
example). Keeping `main` as a mirror and merging on a branch keeps that path
open without putting an unverified pipeline under the app people run.
