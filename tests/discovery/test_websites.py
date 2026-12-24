import pytest
from app.discovery import _urls, parse_listing, INDEX, discover

PIN = "https://pintern.net/job/example/"
POOL = "https://internpools.com/post/example-A33"
SHARD = "https://pintern.net/job_listing-sitemap4.xml"


def test_sitemap_filter_and_deduplication():
    index = f"<sitemapindex><sitemap><loc>{SHARD}</loc></sitemap><sitemap><loc>https://localhost/</loc></sitemap></sitemapindex>"
    xml = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<url><loc>{s}</loc></url>" for s in [PIN, PIN, PIN+"../", POOL]) + "</urlset>"
    responses = {INDEX["pintern"]:index, SHARD:xml, INDEX["internpools"]:xml}
    assert _urls("pintern", responses.__getitem__) == [PIN]
    assert _urls("internpools", responses.__getitem__) == [POOL]


def test_reject_unsafe_xml():
    with pytest.raises(ValueError):
        _urls("internpools", lambda _: "<!DOCTYPE xml><urlset/>")


def test_pintern_template_conflict():
    html = '''<article><h1>Amazon Intern</h1>
    <script type="application/ld+json">{"@type":"JobPosting","description":"YourSiteName","hiringOrganization":{"name":"Shariq Enterprises"}}</script>
    <div class="job_description">Location: Karachi
    How to Apply
    Send your resume to <a href="http://mailto:hr@example.org?subject=Application%20for%20Amazon%20Intern">HR</a></div></article>'''
    job = parse_listing(PIN, html)
    assert job["company"] == "Shariq Enterprises"
    assert job["email"] == "hr@example.org"
    assert job["subject"] == "Application for Amazon Intern"
    assert job["method"] == "email"


@pytest.mark.parametrize("instruction,method", [
    ("Email Subject: Application – IT Intern", "email"),
    ("Email Subject: Mention your preferred track", "review"),
    ("Walk-in Interview", "walk-in"),
    ("Email: someone@example.com", "review"),
])
def test_pool_section(instruction, method):
    html = f"""<main>Example Hiring
Position: IT Intern
How to Apply
Share your CV with hr@example.org
{instruction}
Back to Internships
wrong@example.com</main>"""
    job = parse_listing(POOL, html)
    assert job["method"] == method
    assert "wrong@" not in job["description"]


def test_invalid_sources():
    with pytest.raises(ValueError):
        discover("internal")
    with pytest.raises(ValueError):
        discover("pintern", 100000)


@pytest.mark.parametrize("bad", [
    "https://pintern.net/job/%2e%2e", "https://pintern.net/job/foo/../bar",
    "https://internpools.com/post/foo?next=localhost", "http://pintern.net/job/example",
    "https://pintern.net@localhost/job/demo", POOL + "#other", POOL + "/private",
    "https://internpools.com/post/ß", None, PIN + "\n",
])
def test_url_import_rejects_unsafe_paths(bad, monkeypatch):
    import app.discovery as d
    monkeypatch.setattr(d, "_get", lambda *_: pytest.fail("network"))
    monkeypatch.setattr(d, "_Renderer", lambda *_: pytest.fail("browser"))
    with pytest.raises(ValueError):
        d.discover_by_url(bad)


def test_shariq_url(monkeypatch):
    import app.discovery as d
    url = "https://pintern.net/job/paid-amazon-internship-at-shariq-enterprises/"
    html = "<article><h1>Amazon Intern</h1>How to apply: send your application to jobs@example.org</article>"
    monkeypatch.setattr(d, "_get", lambda client, u: {url:html}[u])
    job = d.discover_by_url(url[:-1])
    assert job["source"] == "pintern" and job["url"] == url


def test_redirect_skipped_and_reported(monkeypatch):
    import app.discovery as d
    import httpx
    original = httpx.Client
    def response(req):
        if str(req.url) == PIN:
            return httpx.Response(302, headers={"Location":"https://localhost/"})
        assert req.url.host == "pintern.net"
        return httpx.Response(200, text="<article><h1>Intern</h1>Practice assignment for software engineers in Karachi</article>")
    monkeypatch.setattr(d.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(response), **kw))
    monkeypatch.setattr(d, "_urls", lambda *_: [PIN, PIN.replace("example","other")])
    with pytest.raises(httpx.HTTPStatusError):
        d.discover_by_url(PIN)
    batch = discover("pintern")
    assert len(batch) == 1 and batch.failed == 1
