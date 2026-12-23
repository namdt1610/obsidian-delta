"""Fetch OptiSigns help-center articles via the Zendesk API and convert them to clean Markdown."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import requests
from bs4 import BeautifulSoup, Tag
from markdownify import MarkdownConverter

HELP_CENTER_BASE = "https://support.optisigns.com"
ARTICLES_API = f"{HELP_CENTER_BASE}/api/v2/help_center/en-us/articles.json"
USER_AGENT = "obsidian-delta/1.0 (+support-docs-sync)"
MIN_BODY_CHARS = 120  # drop stub / placeholder articles (e.g. "Kiosk10")
JUNK_TITLE = re.compile(r"^kiosk\d*$", re.IGNORECASE)
SKIP_TAGS = {"script", "style", "noscript", "nav", "form", "button", "svg"}


@dataclass(frozen=True)
class Article:
    id: int
    title: str
    url: str
    updated_at: str
    body_html: str
    section_id: int | None = None


class _MarkdownConverter(MarkdownConverter):
    """Markdownify tweaks: ATX headings, pipe tables, fenced code, no noisy escapes."""

    def convert_pre(self, el, text, parent_tags):
        code = el.find("code")
        lang = ""
        if code is not None:
            classes = code.get("class") or []
            for c in classes:
                if c.startswith("language-") and c != "language-auto":
                    lang = c.split("-", 1)[1]
        body = (code or el).get_text()
        body = body.strip("\n")
        return f"\n\n```{lang}\n{body}\n```\n\n"

    def convert_iframe(self, el, text, parent_tags):
        src = el.get("src", "")
        if not src:
            return ""
        return f"\n\n[Embedded video / media]({src})\n\n"

    def convert_video(self, el, text, parent_tags):
        src = el.get("src", "")
        if src:
            return f"\n\n[Video]({src})\n\n"
        sources = el.find_all("source")
        links = [f"[Video]({s.get('src')})" for s in sources if s.get("src")]
        return "\n\n" + "\n".join(links) + "\n\n" if links else ""

    def convert_figure(self, el, text, parent_tags):
        return f"\n\n{text.strip()}\n\n" if text.strip() else ""


def slugify(title: str, article_id: int) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:80].strip("-")
    return f"{slug or 'article'}-{article_id}"


def _normalise_url(href: str) -> str:
    if not href:
        return href
    if href.startswith(("#", "http://", "https://", "mailto:", "tel:")):
        return href
    if href.startswith("/"):
        return HELP_CENTER_BASE + href
    # bare e-mail addresses used as hrefs (Zendesk editor quirk)
    if re.fullmatch(r"[^/\s@]+@[^/\s@]+\.[^/\s@]+", href):
        return "mailto:" + href
    # Zendesk sometimes stores raw relative targets without a leading slash
    if "." in href.split("/", 1)[0] and " " not in href:
        return "https://" + href
    return href


def html_to_markdown(body_html: str) -> str:
    soup = BeautifulSoup(body_html, "html.parser")

    for tag in soup.find_all(SKIP_TAGS):
        tag.decompose()
    # drop empty anchor targets (<a name="...">) used only for in-page jumps
    for tag in soup.find_all("a", attrs={"name": True}):
        if not tag.get_text(strip=True):
            tag.decompose()
    for tag in soup.find_all(["span", "font"]):
        tag.unwrap()
    for tag in soup.find_all(["a", "img"]):
        attr = "href" if tag.name == "a" else "src"
        if tag.get(attr):
            tag[attr] = _normalise_url(tag[attr])
    # remove presentational/editor metadata attributes
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            if attr in {"data-list-item-id", "target", "rel", "loading", "width", "height"}:
                del tag[attr]

    converter = _MarkdownConverter(
        heading_style="ATX",
        bullets="-",
        strong_em_symbol="*",
        escape_asterisks=False,
        escape_underscores=False,
        escape_misc=False,
        table_infer_header=True,
        code_language_callback=lambda el: "",
    )
    md = converter.convert_soup(soup)
    md = re.sub(r"\n{3,}", "\n\n", md)
    md = re.sub(r"[ \t]+\n", "\n", md)
    return md.strip()


def render_markdown(article: Article) -> str:
    body = html_to_markdown(article.body_html)
    header = [
        f"# {article.title.strip()}",
        "",
        f"Article URL: {article.url}",
        f"Updated: {article.updated_at}",
        "",
        body,
        "",
    ]
    return "\n".join(header)


def content_hash(markdown: str) -> str:
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


def fetch_articles(
    session: requests.Session | None = None,
    per_page: int = 100,
    timeout: int = 30,
) -> list[Article]:
    """Page through the Zendesk Help Center API and return all published English articles."""
    session = session or requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    articles: list[Article] = []
    url: str | None = f"{ARTICLES_API}?per_page={per_page}&page=1"
    while url:
        resp = session.get(url, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        for raw in payload.get("articles", []):
            if raw.get("draft") or raw.get("archived"):
                continue
            articles.append(
                Article(
                    id=int(raw["id"]),
                    title=(raw.get("title") or "Untitled").strip(),
                    url=raw["html_url"],
                    updated_at=raw.get("updated_at") or "",
                    body_html=raw.get("body") or "",
                    section_id=raw.get("section_id"),
                )
            )
        url = payload.get("next_page")
    return articles


def is_worth_keeping(article: Article, markdown: str) -> bool:
    if JUNK_TITLE.match(article.title.strip()):
        return False
    body_start = markdown.split("Updated:", 1)[-1]
    return len(body_start.strip()) >= MIN_BODY_CHARS


def scrape(out_dir: Path, session: requests.Session | None = None) -> list[dict]:
    """Fetch, convert, write `<slug>.md` files and return metadata for each written file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[dict] = []
    for article in fetch_articles(session=session):
        if JUNK_TITLE.match(article.title.strip()):
            continue
        markdown = render_markdown(article)
        if not is_worth_keeping(article, markdown):
            continue
        slug = slugify(article.title, article.id)
        path = out_dir / f"{slug}.md"
        path.write_text(markdown, encoding="utf-8")
        written.append(
            {
                "id": article.id,
                "slug": slug,
                "title": article.title,
                "url": article.url,
                "updated_at": article.updated_at,
                "path": str(path),
                "hash": content_hash(markdown),
            }
        )
    return written


def prune_stale(out_dir: Path, keep_slugs: Iterable[str]) -> None:
    keep = set(keep_slugs)
    for path in out_dir.glob("*.md"):
        if path.stem not in keep:
            path.unlink()
