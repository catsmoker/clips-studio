# Working on this fork

This repository is a fork of
[ColinGPT9/clips-studio](https://github.com/ColinGPT9/clips-studio) (AGPL-3.0).
It keeps upstream's history and adds two deliberate local changes plus the
self-hosted publishing rewrite. Read this before touching publishing code.

## Layout of the branches

| Branch | What it is |
| - | - |
| `main` | untouched mirror of upstream, so GitHub's "Sync fork" keeps working |
| `fork/2.1.0-local` | upstream v2.1.0 plus this fork's original local modifications |
| `feat/self-hosted-publishing` | the publishing rewrite (Postiz replaces WoopSocial) |
| tag `local-baseline-2.1.0` | the fork's starting point, for diffing and bisecting |

`upstream` points at the original repository and `origin` at this fork.

## Local modifications that must stay

1. **The end card is off, permanently.** `video/outro.py::enabled()` returns
   `False`, `finish()` degrades to a copy, `PATCH /settings` refuses
   `outro: true`, and there is no Branding toggle. A test holds `outro` off in
   `tests/test_vertical_live.py` and `tests/test_outro.py`.
2. **Oversized clips are compressed for the upload** rather than refused
   (`_compress_for_upload` in `publish/postiz.py`, carried across from the
   provider this fork replaced).
3. **Published destinations are never sent twice**: `ClipStudio` counts what is
   left, and the publish dialog leaves out clips and platform cells already
   published or in progress.

## Publishing: how the pieces fit

```
publish/postiz.py           Postiz Public API v1 client + publisher (stdlib only)
server/postiz_service.py    settings, key, accounts, schedule, queue, retries
server/postiz_api.py        /postiz/* routes
server/publishing_backend.py   the local Docker stack: detect, write, start, stop, back up
ui/src/renderer/src/components/PostizCard.tsx   Settings → Publishing
docs/PUBLISHING.md          the reader-facing documentation
```

Rules that are load-bearing, in the order they get broken:

- **`publish/` stays stdlib-only.** No `requests`, no `httpx`: the tests import
  it on a runner with none of the pipeline's packages installed.
- **A post is not "published" until Postiz says `PUBLISHED`.** Created posts are
  `queued`. `DRAFT` and `ERROR` are failures with the platform's own message.
- **The API key never reaches the renderer**, not even partially: the UI gets
  `has_key` and the last four characters. Errors go through `redact()`.
- **Never retry a send whose outcome is unknown.** A row caught at `sending`
  becomes a reported failure (`reconcile_sending`), not a retry: that would
  post twice.
- **`already_sent()` is deliberately not filtered by provider.** Rows written by
  the old provider still count, so a clip published before the switch is not
  published again.
- **The compose file is generated, the secrets are not re-generated.** Rotating
  `JWT_SECRET` signs every connected account out and makes Postiz's database
  unreachable (`write_stack` keeps the existing `stack.env`).
- **The stack is smaller than Postiz's official compose on purpose** — no
  Elasticsearch, no Temporal UI, memory caps on every service — because it runs
  beside the video pipeline on a creator's PC.

Adding a second backend: implement the same three functions `postiz_service`
exposes (`publish_clips`, `refresh_in_flight`, `already_sent`), reuse
`publish.base.FanOutResult`/`PlatformOutcome`, and keep the row provider name
so history stays readable. Do not duplicate scheduling: the backend owns the
calendar.

## Checks

```bash
python -m pytest -q                       # whole suite
python -m pytest tests/test_postiz*.py -q # publishing only
ruff check .
cd ui && npx tsc --noEmit -p tsconfig.web.json && npx tsc --noEmit -p tsconfig.node.json
cd ui && npx electron-vite build
```

The publishing tests need no Docker, no network and no Postiz: `tests/mock_postiz.py`
serves a real HTTP instance on loopback.

Known environment-only failures on this machine, unchanged by the fork (they
fail the same way on `local-baseline-2.1.0`): the mascot regeneration test
(Pillow version), `test_haar_cascade_missing`, several `test_plugin_sdk*` and
`test_ui_*` translation-string tests.

## Style

Upstream's conventions, which this fork follows: no third-party dependency
where the standard library will do, a docstring that explains *why* rather than
what, comments that name the failure they prevent, and tests that exercise the
real database and a real (fake) server rather than mocks.

## Merging upstream

This branch is based on upstream **v2.1.0**. Upstream `main` has moved on
substantially (a `campaigns/`, `connected_accounts/`, `posts_api.py`
restructuring, and 90+ commits), so a merge is a real piece of work rather
than a fast-forward:

1. `git fetch upstream main`
2. `git merge upstream/main` on a scratch branch, and resolve the publishing
   files by hand — `publish/`, `server/postiz_*`, `ui/src/renderer/src/lib/uploadpost.ts`
   and the publish dialog are where upstream's own publishing changes will
   land.
3. Keep this fork's three local modifications (end card off, oversized-clip
   compression, no double-posting) and re-apply them where upstream moved the
   code; the tests named in "Checks" fail loudly if one is dropped.
4. Run the full suite and compare the failure list with the one recorded in
   this file: only the environment-only failures listed above may appear.

Nothing in the publishing layer depends on upstream's newer modules, so a
partial merge (upstream everything except `publish/` and the provider UI) is
also a legitimate route.
