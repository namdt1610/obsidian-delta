from src import manifest, scraper


def test_html_to_markdown_headings_links_code_cleanup():
    html = """
    <nav>Navigation junk</nav>
    <h2 id="h1"><span style="color:red">Setup</span></h2>
    <p>See <a href="/hc/en-us/articles/123-Help">the guide</a> and <a href="#faq">FAQ</a>.</p>
    <pre class="wysiwyg-code-block"><code class="language-auto">curl -X POST https://example.com</code></pre>
    <script>alert(1)</script>
    <img src="/attachments/token/abc" alt="Screenshot">
    """
    md = scraper.html_to_markdown(html)
    assert "Navigation junk" not in md
    assert "alert(1)" not in md
    assert "## Setup" in md
    assert "https://support.optisigns.com/hc/en-us/articles/123-Help" in md
    assert "[FAQ](#faq)" in md
    assert "```\ncurl -X POST https://example.com\n```" in md
    assert "https://support.optisigns.com/attachments/token/abc" in md


def test_slugify_stable_and_unique():
    a = scraper.slugify("How to Use YouTube with OptiSigns ", 123)
    b = scraper.slugify("How to Use YouTube with OptiSigns", 456)
    assert a.startswith("how-to-use-youtube-with-optisigns-")
    assert a != b


def test_render_markdown_has_article_url_header():
    article = scraper.Article(
        id=1,
        title="Test Article",
        url="https://support.optisigns.com/hc/en-us/articles/1-Test",
        updated_at="2026-01-01T00:00:00Z",
        body_html="<p>Hello world</p>",
    )
    md = scraper.render_markdown(article)
    assert md.startswith("# Test Article")
    assert "Article URL: https://support.optisigns.com/hc/en-us/articles/1-Test" in md


def test_junk_articles_filtered():
    junk = scraper.Article(1, "Kiosk10", "u", "t", "<p>x</p>")
    assert not scraper.is_worth_keeping(junk, scraper.render_markdown(junk))


def test_classify_added_updated_skipped():
    existing = {
        1: manifest.TrackedDoc(1, "one", "u1", "hash-1"),
        2: manifest.TrackedDoc(2, "two", "u2", "hash-2"),
    }
    scraped = [
        {"id": 1, "slug": "one", "url": "u1", "hash": "hash-1"},
        {"id": 2, "slug": "two", "url": "u2", "hash": "hash-2-new"},
        {"id": 3, "slug": "three", "url": "u3", "hash": "hash-3"},
    ]
    delta = manifest.classify(existing, scraped)
    assert [a["id"] for a in delta.added] == [3]
    assert [(p.article_id, a["id"]) for p, a in delta.updated] == [(2, 2)]
    assert [a["id"] for a in delta.skipped] == [1]


def test_state_from_documents_roundtrip():
    docs = [
        {
            "name": "fileSearchStores/x/documents/abc",
            "display_name": "some-slug",
            "custom_metadata": [
                {"key": "article_id", "string_value": "42"},
                {"key": "slug", "string_value": "some-slug-42"},
                {"key": "url", "string_value": "https://support.optisigns.com/hc/en-us/articles/42"},
                {"key": "hash", "string_value": "deadbeef"},
            ],
        },
        {"name": "fileSearchStores/x/documents/no-meta", "custom_metadata": []},
    ]
    state = manifest.state_from_documents(docs)
    assert list(state) == [42]
    assert state[42].hash == "deadbeef"
    assert state[42].document_name == "fileSearchStores/x/documents/abc"


def test_mailto_and_relative_links():
    assert scraper._normalise_url("support@optisigns.com") == "mailto:support@optisigns.com"
    assert scraper._normalise_url("/attachments/x") == "https://support.optisigns.com/attachments/x"
    assert scraper._normalise_url("#faq") == "#faq"
