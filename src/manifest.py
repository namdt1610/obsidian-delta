"""State tracking for the sync job: hash-based diff + local manifest mirror."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


@dataclass
class TrackedDoc:
    article_id: int
    slug: str
    url: str
    hash: str
    document_name: str | None = None
    updated_at: str | None = None


@dataclass
class Delta:
    added: list[dict] = field(default_factory=list)
    updated: list[tuple[TrackedDoc, dict]] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)


def classify(existing: dict[int, TrackedDoc], scraped: Iterable[dict]) -> Delta:
    """Compare freshly scraped articles with the tracked state.

    * not tracked yet            -> added
    * tracked, hash differs      -> updated (old vector-store doc must be replaced)
    * tracked, hash identical    -> skipped
    """
    delta = Delta()
    for article in scraped:
        prev = existing.get(int(article["id"]))
        if prev is None:
            delta.added.append(article)
        elif prev.hash != article["hash"]:
            delta.updated.append((prev, article))
        else:
            delta.skipped.append(article)
    return delta


def state_from_documents(documents: Iterable[dict]) -> dict[int, TrackedDoc]:
    """Build tracked state from vector-store document metadata (stateless source of truth).

    Each document dict has: name, custom_metadata (list of {key, string_value}).
    """
    state: dict[int, TrackedDoc] = {}
    for doc in documents:
        meta = {m["key"]: m.get("string_value") for m in doc.get("custom_metadata") or []}
        if "article_id" not in meta or "hash" not in meta:
            continue
        try:
            article_id = int(meta["article_id"])
        except (TypeError, ValueError):
            continue
        state[article_id] = TrackedDoc(
            article_id=article_id,
            slug=meta.get("slug") or doc.get("display_name") or str(article_id),
            url=meta.get("url") or "",
            hash=meta["hash"],
            document_name=doc["name"],
            updated_at=meta.get("updated_at"),
        )
    return state


def save_manifest(
    path: Path,
    store_name: str,
    tracked: dict[int, TrackedDoc],
    stats: dict,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "store_name": store_name,
        "last_run": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": {k: stats.get(k, 0) for k in ("added", "updated", "skipped", "failed")},
        "articles": {
            str(aid): {
                "slug": t.slug,
                "url": t.url,
                "hash": t.hash,
                "document_name": t.document_name,
                "updated_at": t.updated_at,
                "embedded_at": stats.get("embedded_at", {}).get(str(aid)),
            }
            for aid, t in sorted(tracked.items())
        },
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def load_manifest(path: Path) -> dict[int, TrackedDoc]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    state: dict[int, TrackedDoc] = {}
    for aid, item in (payload.get("articles") or {}).items():
        state[int(aid)] = TrackedDoc(
            article_id=int(aid),
            slug=item.get("slug", str(aid)),
            url=item.get("url", ""),
            hash=item.get("hash", ""),
            document_name=item.get("document_name"),
            updated_at=item.get("updated_at"),
        )
    return state
