"""Daily sync job: re-scrape OptiSigns help center -> detect delta -> update Gemini File Search store.

Runs once and exits. State of what is already embedded lives in the vector store itself
(document custom metadata: article_id, hash, url, slug, updated_at), so the job works on an
ephemeral container filesystem; a local manifest mirror is written for humans/artifacts.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv

from src import manifest, scraper
from src.gemini_store import CHUNK_MAX_TOKENS, GeminiStore

ROOT = Path(__file__).resolve().parent
ARTICLES_DIR = ROOT / "articles"
UPLOAD_WORKERS = int(os.environ.get("UPLOAD_WORKERS", "4"))
REPORT_PATH = ROOT / "docs" / "last_run.md"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("optibot-sync")


def estimate_chunks(markdown: str) -> int:
    """Rough chunk count for logging (Gemini File Search does not expose an exact count).

    Uses ~1.33 tokens/word and the configured white-space chunker (400 tokens, 80 overlap).
    """
    words = len(markdown.split())
    tokens = 1.33 * words
    stride = CHUNK_MAX_TOKENS - 80
    return max(1, int((max(0.0, tokens - 80) / stride) + 0.999))


def _upload_one(store: GeminiStore, article: dict, *, retries: int = 3) -> dict:
    path = Path(article["path"])
    metadata = {
        "article_id": str(article["id"]),
        "slug": article["slug"],
        "url": article["url"],
        "hash": article["hash"],
        "updated_at": article["updated_at"],
    }
    for attempt in range(1, retries + 1):
        try:
            return store.upload_markdown(path, metadata)
        except Exception as exc:  # network / rate-limit / indexing failures
            if attempt == retries:
                raise
            log.warning("Upload attempt %d failed for %s: %s — retrying", attempt, article["slug"], exc)
            time.sleep(2 * attempt)
    raise AssertionError("unreachable")


def run(out_dir: Path = ARTICLES_DIR, state_path: Path | None = None) -> int:
    load_dotenv(ROOT / ".env")
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("API_KEY") or "").strip()
    if not api_key:
        log.error("GEMINI_API_KEY (or API_KEY) is not set")
        return 1
    state_path = state_path or Path(os.environ.get("STATE_PATH", "./data/manifest.json"))
    if not state_path.is_absolute():
        state_path = ROOT / state_path

    # 1. Re-scrape the help center to clean Markdown files
    scraped = scraper.scrape(out_dir)
    scraper.prune_stale(out_dir, [a["slug"] for a in scraped])
    by_id = {int(a["id"]): a for a in scraped}
    log.info("Scraped %d articles -> %s", len(scraped), out_dir)

    # 2. Read what is already embedded from the vector store (source of truth)
    store = GeminiStore(api_key, os.environ.get("FILE_SEARCH_STORE_NAME") or None)
    store.ensure_store()
    store_docs = store.list_documents()
    tracked = manifest.state_from_documents(store_docs)
    log.info("Store %s holds %d indexed documents", store.store_name, len(tracked))

    # 3. Diff by content hash
    delta = manifest.classify(tracked, scraped)
    log.info(
        "Delta: added=%d updated=%d skipped=%d removed=%d",
        len(delta.added),
        len(delta.updated),
        len(delta.skipped),
        len([aid for aid in tracked if aid not in by_id]),
    )

    stats = {"added": 0, "updated": 0, "skipped": len(delta.skipped), "failed": 0, "embedded_at": {}}
    added_slugs: list[str] = []
    updated_slugs: list[str] = []
    removed_slugs: list[str] = []
    embedded_chunks = 0
    docs_by_id = {}
    for doc in store_docs:
        meta = {m["key"]: m.get("string_value") for m in doc.get("custom_metadata") or []}
        if meta.get("article_id"):
            docs_by_id.setdefault(int(meta["article_id"]), []).append(doc["name"])

    # 4a. New articles -> upload
    added = delta.added
    if added:
        log.info("Uploading %d new articles...", len(added))
        with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
            futures = {pool.submit(_upload_one, store, a): a for a in added}
            for fut in as_completed(futures):
                article = futures[fut]
                try:
                    result = fut.result()
                except Exception as exc:
                    stats["failed"] += 1
                    log.error("FAILED add %s: %s", article["slug"], exc)
                    continue
                stats["added"] += 1
                added_slugs.append(article["slug"])
                stats["embedded_at"][str(article["id"])] = result.get("document_name")
                chunks = estimate_chunks(Path(article["path"]).read_text(encoding="utf-8"))
                embedded_chunks += chunks
                log.info("added  %s (doc=%s, ~%d chunks)", article["slug"], result.get("document_name"), chunks)

    # 4b. Updated articles -> delete old document, then upload new
    updated = delta.updated
    if updated:
        log.info("Replacing %d updated articles...", len(updated))
        for prev, article in updated:
            old_names = docs_by_id.get(int(article["id"]), [])
            if prev.document_name and prev.document_name not in old_names:
                old_names.append(prev.document_name)
            for name in old_names:
                try:
                    store.delete_document(name)
                except Exception as exc:
                    log.warning("Could not delete old doc %s for %s: %s", name, article["slug"], exc)
            try:
                result = _upload_one(store, article)
            except Exception as exc:
                stats["failed"] += 1
                log.error("FAILED update %s: %s", article["slug"], exc)
                continue
            stats["updated"] += 1
            updated_slugs.append(article["slug"])
            stats["embedded_at"][str(article["id"])] = result.get("document_name")
            chunks = estimate_chunks(Path(article["path"]).read_text(encoding="utf-8"))
            embedded_chunks += chunks
            log.info(
                "updated %s (%s -> %s, ~%d chunks)",
                article["slug"],
                prev.hash[:8],
                article["hash"][:8],
                chunks,
            )

    # 4c. Articles removed from the help center -> delete from store
    for aid in sorted(set(tracked) - set(by_id)):
        for name in docs_by_id.get(aid, []) or ([tracked[aid].document_name] if tracked[aid].document_name else []):
            try:
                store.delete_document(name)
                removed_slugs.append(tracked[aid].slug)
                log.info("removed %s (article %s no longer published)", tracked[aid].slug, aid)
            except Exception as exc:
                log.warning("Could not delete stale doc %s: %s", name, exc)

    # 5. Recompute tracked state from the store and persist a manifest mirror
    final_docs = store.list_documents()
    final_state = manifest.state_from_documents(final_docs)
    manifest.save_manifest(state_path, store.store_name, final_state, stats)
    write_report(
        REPORT_PATH,
        store.store_name,
        stats,
        added_slugs,
        updated_slugs,
        removed_slugs,
        len(delta.skipped),
        len(final_state),
        embedded_chunks,
    )

    log.info("=" * 60)
    log.info(
        "DONE added=%d updated=%d skipped=%d failed=%d | files_embedded=%d chunks_embedded~%d | store_docs=%d",
        stats["added"],
        stats["updated"],
        stats["skipped"],
        stats["failed"],
        stats["added"] + stats["updated"],
        embedded_chunks,
        len(final_state),
    )
    log.info("Manifest written to %s", state_path)
    return 1 if stats["failed"] else 0


def write_report(
    path: Path,
    store_name: str,
    stats: dict,
    added: list[str],
    updated: list[str],
    removed: list[str],
    skipped_count: int,
    total_docs: int,
    embedded_chunks: int,
) -> None:
    """Human-readable artifact of the last run (committed by CI / viewable in Render logs)."""
    from datetime import datetime, timezone

    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Last sync run",
        "",
        f"- When: {now}",
        f"- Store: `{store_name}`",
        f"- **added**: {stats['added']} · **updated**: {stats['updated']} · "
        f"**skipped**: {skipped_count} · **removed**: {len(removed)} · **failed**: {stats['failed']}",
        f"- Files embedded this run: {stats['added'] + stats['updated']}",
        f"- Estimated chunks embedded this run: ~{embedded_chunks}",
        f"- Documents in store after run: {total_docs}",
        "",
    ]
    for title, items in (("Added", added), ("Updated", updated), ("Removed", removed)):
        lines.append(f"## {title} ({len(items)})")
        lines.extend(f"- `{s}`" for s in sorted(items[:50]))
        if len(items) > 50:
            lines.append(f"- … and {len(items) - 50} more")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync OptiSigns help center into Gemini File Search")
    parser.add_argument("--out", type=Path, default=ARTICLES_DIR, help="Directory for scraped Markdown")
    args = parser.parse_args()
    sys.exit(run(out_dir=args.out))


if __name__ == "__main__":
    main()
