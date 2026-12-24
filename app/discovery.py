"""Read-only discovery for two allowlisted public boards. No application actions."""
import json
import logging
import os
import re
from contextlib import ExitStack
from datetime import datetime
from urllib.parse import parse_qs, unquote
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)
INDEX = {
    "pintern": "https://pintern.net/sitemap_index.xml",
    "internpools": "https://internpools.com/sitemap.xml",
}
SHARD = r"https://pintern\.net/job_listing-sitemap\d*\.xml"
LISTING = {
    "pintern": r"https://pintern\.net/job/[\w-]+/?",
    "internpools": r"https://internpools\.com/post/[\w-]+/?",
}
ADDRESS = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
MAX_BYTES = 4_000_000


def _get(client, url):
    with client.stream("GET", url) as res:
        res.raise_for_status()
        buf = bytearray()
        for chunk in res.iter_bytes(chunk_size=65536):
            if len(buf) + len(chunk) > MAX_BYTES:
                raise ValueError("Discovery response too large")
            buf.extend(chunk)
        return buf.decode("utf-8-sig")


def _entries(xml, pattern):
    if "<!" in xml and re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("Unexpected XML declaration")
    for node in ElementTree.fromstring(xml):
        url = node.findtext("{*}loc", "").strip()
        if re.fullmatch(pattern, url, re.ASCII):
            try:
                modified = datetime.fromisoformat(node.findtext("{*}lastmod", "")).timestamp()
            except (ValueError, OverflowError, OSError):
                modified = 0
            yield modified, url


def _urls(source, fetch):
    index = fetch(INDEX[source])
    docs = [index]
    if source == "pintern":
        shards = sorted(_entries(index, SHARD), reverse=True)
        docs = (fetch(url) for _, url in shards[:12])
    items = {}
    for doc in docs:
        for changed, url in _entries(doc, LISTING[source]):
            items[url] = max(changed, items.get(url, 0))
    return sorted(items, key=items.get, reverse=True)


def _label(text, name):
    m = re.search(rf"(?im)^(?:[^\w\n]*)?(?:{name})[ \t]*:[ \t]*([^\n]+)", text)
    return m[1].strip()[:300] if m else ""


def parse_listing(url, html):
    pin = url.startswith("https://pintern.net/")
    soup = BeautifulSoup(html, "html.parser")
    meta = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            item = json.loads(script.get_text())
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("@type") == "JobPosting":
            meta = item
            break
    title = soup.find("h1")
    title = title.get_text(" ", strip=True) if title else ""
    region = soup.select_one(".job_description, article, main") or soup
    if pin:
        body = region.get_text("\n", strip=True)
        if not title or not soup.select_one(".job_description,article"):
            raise ValueError("Missing Pintern listing")
    else:
        body = region.get_text("\n", strip=True)
        if "Back to Internships" not in body:
            raise ValueError("Missing rendered InternPools listing")
        body = body.split("Back to Internships")[0].split("Sign In")[-1].strip()
        title = body.split("\n")[0]
    body = body.replace("\xa0", " ")
    if len(body) < 50:
        raise ValueError("Incomplete listing")
    org = meta.get("hiringOrganization") or {}
    company = _label(body, "Company") or (org.get("name") if isinstance(org, dict) else "")
    if not pin and not company:
        company = title.removesuffix(" Hiring")
    location = _label(body, "Location|Work Mode|Venue")
    title = _label(body, "Position|Role") or title
    section = re.split(r"(?i)how to apply|application process", body)[-1]
    section = section.split("Need a professional CV")[0]
    emails = set(ADDRESS.findall(section))
    subjects = set()
    if pin:
        for link in (soup.select_one(".single_job_listing") or region).select("a[href]"):
            href = link["href"].removeprefix("http://")
            if href.startswith("mailto:"):
                address, _, query = href[7:].partition("?")
                if ADDRESS.fullmatch(unquote(address)):
                    emails.add(unquote(address))
                    subjects.update(parse_qs(query).get("subject", []))
    explicit = _label(section, "Email Subject|Subject Line|Subject")
    if explicit:
        subjects.add(explicit)
    email = next(iter(emails)) if len(emails) == 1 else ""
    subject = next(iter(subjects)) if len(subjects) == 1 else ""
    ambiguous = len(subjects) > 1 or re.search(
        r"(?i)mention your|track|e\.g\.|YourSiteName|[\r\n]|\(please ensure", subject
    )
    method = "review"
    if re.search(r"walk[- ]?in interview", body, re.I):
        method = "walk-in"
    elif email and not ambiguous and re.search(r"apply|send|share", section, re.I):
        method = "email"
    requirements = re.split(r"(?i)eligibility criteria|requirements|qualifications", body, maxsplit=1)[-1]
    return dict(url=url, title=title[:300], company=company or "", location=location,
                description=body[:10000], email=email, subject=subject if not ambiguous else "",
                method=method, requirements=requirements[:3000])


class _Renderer:
    """One temporary browser per batch with only first-party GET requests."""
    def __init__(self, stack):
        from playwright.sync_api import sync_playwright
        engine = stack.enter_context(sync_playwright())
        self.browser = engine.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
        stack.callback(self.browser.close)

    def fetch(self, url):
        page = self.browser.new_page(service_workers="block", accept_downloads=False)

        def route(r):
            req = r.request
            if (req.method == "GET" and req.url.startswith("https://internpools.com/")
                    and req.resource_type in {"document", "script", "fetch", "xhr", "stylesheet"}):
                if req.resource_type == "document" and req.url != url:
                    return r.abort()
                try:
                    response = r.fetch(max_redirects=0, timeout=15000)
                    if 300 <= response.status < 400:
                        return r.abort()
                    r.fulfill(response=response)
                except Exception:
                    r.abort()
            else:
                r.abort()

        page.context.route("**/*", route)
        page.context.route_web_socket("**/*", lambda ws: ws.close())
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            if url == "https://internpools.com/search/internship":
                links=page.locator('a[href*="/post/"]')
                links.first.wait_for(state="attached", timeout=15000)
                paths=links.evaluate_all("(links)=>links.map(a=>a.href)")
                return list(dict.fromkeys(u for u in paths if re.fullmatch(LISTING["internpools"],u,re.ASCII)))
            page.get_by_text("Back to Internships", exact=True).first.wait_for(timeout=10000)
            from html import escape
            return "<main>" + escape(page.locator("body").inner_text()[:50000]) + "</main>"
        finally:
            page.close()


def discover_by_url(url):
    """Inspect a single known public listing path with no query or redirects."""
    if not isinstance(url, str) or len(url) > 512:
        raise ValueError("Expected a public listing URL")
    source = next((name for name, pattern in LISTING.items()
                   if re.fullmatch(pattern, url, re.ASCII)), None)
    if source is None:
        raise ValueError("Unsupported job listing URL")
    if source == "pintern":
        url = url.rstrip("/") + "/"
        with httpx.Client(timeout=45, follow_redirects=False) as client:
            html = _get(client, url)
    else:
        with ExitStack() as stack:
            html = _Renderer(stack).fetch(url)
    return {"source": source, **parse_listing(url, html)}


class Batch(list):
    """Successful items plus count of failed listing reads."""
    failed = 0


def discover(source, limit=10, select_batch=None):
    """Fetch up to 25 recent records. Run in a worker thread outside async loops."""
    if source not in INDEX or not 1 <= limit <= 25:
        raise ValueError("Unsupported source or limit")
    with ExitStack() as stack:
        client = stack.enter_context(httpx.Client(timeout=45, follow_redirects=False,
                                                  headers={"User-Agent": "ApplyAI/1.0"}))
        renderer = None
        try:
            urls = _urls(source, lambda u: _get(client, u))
        except (httpx.HTTPError, ElementTree.ParseError):
            if source != "internpools":
                raise
            urls = []
        if not urls and source == "internpools":
            log.warning("InternPools sitemap unavailable. Reading public recent listings.")
            renderer = _Renderer(stack)
            urls = renderer.fetch("https://internpools.com/search/internship")
        if select_batch:
            if not urls:
                raise RuntimeError("No public listing URLs")
            urls = select_batch(urls)
            if not urls:
                return Batch()
        results = Batch()
        results.attempted = urls[:limit]
        for url in urls[:limit]:
            try:
                if source == "internpools":
                    if renderer is None:
                        renderer = _Renderer(stack)
                    html = renderer.fetch(url)
                else:
                    html = _get(client, url)
                results.append(parse_listing(url, html))
            except ImportError as exc:
                raise RuntimeError("Install Playwright and Chromium to render InternPools") from exc
            except Exception as exc:
                if source == "internpools" and renderer is None:
                    raise RuntimeError("Unable to launch Chromium for InternPools") from exc
                results.failed += 1
                log.warning("Skipped %s (%s)", url, type(exc).__name__)
        if not results:
            raise RuntimeError(f"No readable listings for {source}")
        return results
