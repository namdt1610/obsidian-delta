"""Ask the OptiBot assistant (Gemini File Search) a question and print reply + citations.

The assistant is defined by the verbatim system prompt from the take-home spec and the
Gemini File Search store populated by main.py. Usage:

    python ask.py "How do I add a YouTube video?"
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv

from src.gemini_store import DEFAULT_MODEL, GeminiStore

SYSTEM_PROMPT = """You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply."""


def _fmt_citations(chunks) -> list[str]:
    urls: list[str] = []
    for chunk in chunks or []:
        ctx = getattr(chunk, "retrieved_context", None)
        if ctx is None:
            continue
        meta = {m.key: m.string_value for m in (ctx.custom_metadata or [])}
        url = meta.get("url") or ctx.uri
        if url and url not in urls:
            urls.append(url)
    return urls[:3]


def answer(question: str, model: str = DEFAULT_MODEL) -> dict:
    load_dotenv(Path(__file__).resolve().parent / ".env")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY is not set")
    store = GeminiStore(api_key, os.environ.get("FILE_SEARCH_STORE_NAME") or None)
    store.ensure_store()
    response = store.ask(question, model=model, system_instruction=SYSTEM_PROMPT)
    text = response.text or ""
    gm = response.candidates[0].grounding_metadata if response.candidates else None
    urls = _fmt_citations(gm.grounding_chunks if gm else [])

    # Normalise citations: flatten "[Article URL: x](x)" links to plain "Article URL: x"
    # and append up to 3 canonical lines if the model did not include them.
    text = _normalise_citations(text)
    if urls and "Article URL:" not in text:
        text = text.rstrip() + "\n\n" + "\n".join(f"Article URL: {u}" for u in urls)
    return {"question": question, "answer": text, "citations": urls, "model": model}


def _normalise_citations(text: str) -> str:
    return re.sub(r"\[Article URL:\s*([^\]]+)\]\([^)]+\)", r"Article URL: \1", text)


def main() -> None:
    parser = argparse.ArgumentParser(description="Query the OptiBot assistant")
    parser.add_argument("question", nargs="?", default="How do I add a YouTube video?")
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--html-out", type=Path, default=None)
    args = parser.parse_args()

    result = answer(args.question, model=args.model)
    print(result["answer"])
    if result["citations"] and "Article URL:" not in result["answer"]:
        for url in result["citations"]:
            print(f"Article URL: {url}")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    if args.html_out:
        args.html_out.parent.mkdir(parents=True, exist_ok=True)
        args.html_out.write_text(_render_html(result), encoding="utf-8")


def _md_to_html(text: str) -> str:
    """Minimal Markdown -> HTML for the sanity-check page (bold, links, bullets)."""
    import html

    def inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r'<a href="\2">\1</a>',
            s,
        )
        s = re.sub(
            r"(Article URL: )(https?://\S+)",
            r'\1<a href="\2">\2</a>',
            s,
        )
        return s

    out: list[str] = []
    in_list = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("* ", "- ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(stripped[2:])}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            if stripped:
                out.append(f"<p>{inline(stripped)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _render_html(result: dict) -> str:
    import html

    body = _md_to_html(result["answer"])
    # Only add a separate citation block when the answer text itself has no Article URL lines
    cites = ""
    if "Article URL:" not in result["answer"]:
        cites = "".join(
            f'<div class="cite">Article URL: <a href="{html.escape(u)}">{html.escape(u)}</a></div>'
            for u in result["citations"]
        )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>OptiBot sanity check</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;background:#f5f6f8;margin:0;padding:40px}}
 .chat{{max-width:820px;margin:0 auto;background:#fff;border-radius:14px;box-shadow:0 2px 16px rgba(0,0,0,.08);padding:28px}}
 h1{{font-size:18px;margin:0 0 4px}} .sub{{color:#666;font-size:13px;margin-bottom:22px}}
 .q{{background:#e8f0fe;border-radius:10px;padding:12px 16px;margin-bottom:18px;font-weight:500}}
 .a{{line-height:1.55;font-size:15px}} .a p{{margin:8px 0}} .a ul{{margin:8px 0;padding-left:20px}}
 .cite{{margin-top:8px;font-size:13px;color:#1a5fb4;word-break:break-all}}
</style></head><body><div class="chat">
<h1>OptiBot Mini-Clone <span style="font-weight:400;color:#888">· Gemini File Search</span></h1>
<div class="sub">Model: {html.escape(result["model"])} · system prompt: verbatim OptiBot spec</div>
<div class="q">{html.escape(result["question"])}</div>
<div class="a">{body}</div>{cites}
</div></body></html>"""


if __name__ == "__main__":
    main()
