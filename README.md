# obsidian-delta

OptiBot mini-clone: scrape the OptiSigns help center to clean Markdown, embed it in a
**Gemini File Search** store via API, and keep it in sync with a scheduled daily job.

## How it works

```
main.py  (daily job, runs once and exits)
  ├─ src/scraper.py      Zendesk Help Center API → clean Markdown → articles/<slug>-<id>.md
  ├─ src/manifest.py     hash-based diff: added / updated / skipped / removed
  └─ src/gemini_store.py Gemini File Search store: upload, delete, grounded query
ask.py                   query the assistant with the verbatim OptiBot system prompt
tests/                   7 unit tests (scraper cleaning, slugging, diff, state)
```

**Delta detection is stateless.** Every uploaded document carries custom metadata
(`article_id`, `slug`, `url`, `hash`, `updated_at`). Each run lists the documents in the
store, compares their `hash` with the freshly scraped SHA-256, and only:
- **added** → upload new articles,
- **updated** → delete the old document (force) and upload the new one,
- **skipped** → unchanged, no API call,
- **removed** → articles no longer published are deleted from the store.

`data/manifest.json` is a human-readable mirror of the last run (counts + per-article hashes).

**Chunking strategy:** uploaded as `text/markdown`, indexed with Gemini File Search's
white-space chunker at **400 tokens per chunk, 80 tokens overlap**. This keeps a section
plus its neighbour in context without exceeding the embedding window; the overlap prevents
answers from being cut at chunk boundaries. Chunk counts in the logs are estimated
(`~words×1.33` / 320, min 1) because the File Search API does not expose an exact chunk count.

## Setup

```bash
cp .env.sample .env        # fill in GEMINI_API_KEY
python -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Run locally

```bash
.venv/bin/python main.py            # scrape + upload delta (first run uploads all)
.venv/bin/python ask.py "How do I add a YouTube video?"
.venv/bin/python -m pytest -q       # 7 tests
```

Docker (runs once, exits 0):

```bash
docker build -t obsidian-delta .
docker run --rm -e API_KEY=... obsidian-delta   # GEMINI_API_KEY is also accepted
```

## Last run result

```
Scraped 396 articles -> articles/
Store fileSearchStores/optisignssupportdocs-f3ike079fvxr holds 396 indexed documents
DONE added=0 updated=0 skipped=396 failed=0 | files_embedded=0 chunks_embedded~0 | store_docs=396
```

First load: `added=127 updated=0 skipped=269 failed=0 | files_embedded=127 chunks_embedded~436 | store_docs=396`
(269 had been uploaded before an interrupted run; the resume skipped them — demonstrating the delta logic).

Update run (after a link-normalisation fix changed 2 articles): `added=0 updated=2 skipped=394 failed=0 | files_embedded=2 chunks_embedded~13 | store_docs=396`
— the two changed articles were detected by hash, old documents deleted, new ones uploaded; store has 396 docs, no duplicates.

## Daily job on Render

`Dockerfile` + `render.yaml` blueprint (Docker runtime, schedule `0 0 * * *`, env vars
`API_KEY` or `GEMINI_API_KEY`, `FILE_SEARCH_STORE_NAME`). To deploy: Render dashboard → New → Blueprint →
pick this repo → set `GEMINI_API_KEY` (shown as `API_KEY` in the spec). Logs (added/updated/skipped counts) are in the Render
dashboard → Cron Job → Logs. The last local run is in `docs/last_run.md` and
`docs/logs/first_full_load.log`.

Reference: [https://dashboard.render.com/cron/crn-dcm00oifngtc73e27teg/logs](https://dashboard.render.com/cron/crn-dcm00oifngtc73e27teg/logs)
*(Verified cron run on Dec 24, 2026 00:37 GMT+7 finished successfully with `added=0 updated=0 skipped=396 failed=0`, `store_docs=396`.)*[cite: 4]

## Assistant sanity check

Verbatim system prompt from the spec is used in `ask.py`:

> You are OptiBot, the customer-support bot for OptiSigns.com.
> • Tone: helpful, factual, concise.
> • Only answer using the uploaded docs.
> • Max 5 bullet points; else link to the doc.
> • Cite up to 3 "Article URL:" lines per reply.

Question: **"How do I add a YouTube video?"** → screenshot: `docs/sanity_check.png`

![OptiBot answer](docs/sanity_check.png)

*Note: Google AI Studio's web UI currently does not expose API-created File Search Stores under Tools, so the sanity check was run via `ask.py` against `fileSearchStores/optisignssupportdocs-f3ike079fvxr` using the exact system prompt above.*[cite: 4, 5]

## What I cut (8-hour constraint)
- No web UI / Slack integration — the assistant is queried via `ask.py`.
- No incremental chunk-level updates — an updated article replaces its whole document.
- Estimated chunk counts instead of exact (API does not expose per-document chunk counts).
