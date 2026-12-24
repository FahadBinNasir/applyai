"""Deterministic advice and evidence-only review packages. No network I/O."""
import io
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from dateutil.parser import parse
from pypdf import PdfReader
from rapidfuzz.fuzz import ratio
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas


def _line(value):
    return " ".join(str(value or "").split())


def _usable(value):
    return bool(_line(value)) and "TODO" not in _line(value).upper()


def _contains(text, key):
    return bool(key and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", text, re.I))


def _text(item):
    return " ".join(_line(item.get(k)) for k in ("title", "description", "requirements", "location"))


def _skills(profile):
    return list(dict.fromkeys(_line(s) for group in profile.skills.model_dump().values()
                              for s in group if _usable(s)))


def _portfolio(profile):
    for label, url in profile.links.items():
        if not re.search("github|portfolio|website|projects", label, re.I):
            continue
        try:
            parts = urlsplit(url)
            if (parts.scheme == "https" and parts.hostname and not parts.username
                    and not re.search(r"\s", url) and _usable(url)):
                yield url
        except ValueError:
            continue


def _closing(item):
    raw = item.get("deadline") or item.get("validThrough")
    if not raw:
        dates = re.search(
            r"(?i)(?:deadline|last date(?: to apply)?|apply by|closing date)\s*[:–-]?\s*"
            r"(\d{4}-\d\d-\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{4}|"
            r"\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+,?\s+\d{4}|[a-z]+\s+\d{1,2},?\s+\d{4})",
            _text(item))
        raw = dates.group(1) if dates else None
    if not raw:
        return None
    try:
        return parse(str(raw), dayfirst=not bool(re.match(r"^\d{4}", str(raw)))).date()
    except (ValueError, OverflowError):
        return None


def review_flags(profile, item):
    flags = []
    body = _text(item)
    closing = _closing(item)
    if closing and closing < datetime.now(timezone(timedelta(hours=5))).date():
        flags.append(f"Expired on {closing.isoformat()}")
    if re.search(r"(?i)\b(?:applications? (?:are )?closed|position (?:is )?filled)\b", body):
        flags.append("Listing indicates applications closed")
    if re.search(r"(?i)\b(?:pay (?:a |an |the )?(?:fee|deposit|registration|application|rs\b|pkr)|"
                 r"(?:application|registration|processing) fee (?:required|of|rs\b|pkr)|"
                 r"security deposit required|share (?:your )?(?:otp|password|bank details))", body):
        flags.append("Check suspicious payment or credential request")
    if re.search(r"(?i)\b(?:portfolio|github)\b", body) and not list(_portfolio(profile)):
        flags.append("Check portfolio requirement and add verified links")
    return flags


def _field(title, fields):
    for setting in fields:
        for part in re.split(r"[,/]", setting):
            part = re.sub(r"\([^)]*\)", "", part).strip()
            if _contains(title, part):
                return part
    return None


def rank(profile, item):
    text = _text(item)
    title = _line(item.get("title"))
    hits = [s for s in _skills(profile) if _contains(text, s)]
    score = 25 + min(40, 8 * len(hits))
    reasons = ["Profile matches: " + ", ".join(hits[:6]) if hits else "No explicit skill overlap"]
    target = _field(title, profile.matching.target_fields)
    avoid = _field(title, profile.matching.avoid_fields)
    if target:
        score += 20
        reasons.append("Target field: " + target)
    if avoid:
        score -= 35
        reasons.append("Avoided field: " + avoid)
    if re.search(r"\b(intern(ship)?|trainee|junior|graduate|entry.level)\b", title, re.I):
        score += 15
        reasons.append("Early career")
    years = re.search(r"(?i)\b(\d{1,2})(?:\s*[-–]\s*\d+)?\+?\s*years?['’]?(?: of)?\s+(?:relevant )?experience", text)
    if years and int(years[1]) > profile.matching.experience.stretch_max_years:
        score -= 30
        reasons.append("Check experience: " + years[0])
    elif re.search(r"\b(senior|principal|director|sr)\b", title, re.I):
        score -= 18
        reasons.append("Check seniority")
    locs = profile.matching.hard_locations
    remote = re.search(r"(?i)\b(remote|work from home)\b", text)
    if remote and locs and any(_contains(l, "remote") for l in locs):
        reasons.append("Remote · verify country eligibility")
        if profile.matching.remote_must_accept_pakistan and re.search(
                r"(?i)\b(?:US|USA|UK|EU|Canada|India)[ -]only\b", text):
            score -= 40
            reasons.append("Check country restriction")
    elif locs and item.get("location"):
        if not any(_contains(item["location"], re.sub(
                r"(?i)\b(?:on.?site|hybrid)\b", "", l).strip()) for l in locs):
            score -= 25
            reasons.append("Location outside preferences")
    if item.get("method") == "walk-in":
        reasons.append("Walk-in · bring documents")
    flags = review_flags(profile, item)
    if flags:
        score = min(score, 10 if any("portfolio" not in f for f in flags) else 55)
    return max(0, min(score, 100)), " · ".join(reasons + flags)


def _tokens(text):
    return re.findall(r"[\w+#]+", _line(text).casefold())


def duplicate(a, b):
    """Conservative same-vacancy signal. Never merge on shared recruitment email alone."""
    def org(row):
        ignored = {"ltd", "limited", "pvt", "private", "inc", "llc"}
        return [w for w in _tokens(row.get("company")) if w not in ignored]

    if not org(a) or org(a) != org(b):
        return False
    for key in ("track", "reference", "reference_id", "job_code", "location", "email"):
        if a.get(key) and b.get(key) and _tokens(a[key]) != _tokens(b[key]):
            return False
    if _closing(a) and _closing(b) and _closing(a) != _closing(b):
        return False

    def title(row):
        aliases = {"jr": "junior", "sr": "senior", "internship": "intern",
                   "sqa": "qa", "dev": "developer"}
        t = re.sub(r"(?i)\b(full|back|front)[ -](stack|end)\b", r"\1\2", row.get("title", ""))
        return sorted(aliases.get(w, w) for w in _tokens(t)
                      if w not in org(row) + ["hiring", "at", "for", "paid", "remote"])

    left, right = title(a), title(b)
    if not left or left != right:
        return False
    shared_email = bool(a.get("email") and b.get("email"))
    x, y = (_line(r.get("description")).casefold() for r in (a, b))
    return shared_email or (min(len(x), len(y)) >= 80 and ratio(x, y) >= 90)


def _projects(profile, text):
    def match(project):
        return sum(_contains(text, t) for t in project.tech + project.tags)
    return sorted((p for p in profile.projects if _usable(p.name)), key=match, reverse=True)


def draft(profile, item, title, subject):
    text = _text(item)
    skills = [s for s in _skills(profile) if _contains(text, s)]
    evidence = []
    if skills:
        evidence.append("My relevant skills include " + ", ".join(skills[:4]) + ".")
    for p in _projects(profile, text):
        tech = [t for t in p.tech if _usable(t) and _contains(text, t)]
        if tech:
            evidence.append(f"My project {_line(p.name)} uses {', '.join(tech[:3])}.")
            break
    links = list(_portfolio(profile))
    intro = f"I am applying for {_line(title)}."
    content = " ".join([intro, *evidence, "Please find my CV attached for your review."])
    if links:
        content += "\n\n" + "\n".join(links)
    return (f"To: {_line(item.get('email')) or 'Verify recipient'}\nSubject: {_line(subject)}"
            f"\n\nDear Hiring Team,\n\n{content}\n\nKind regards,\n{_line(profile.name)}")


def package(row, profile):
    """Two-page maximum. Select complete project blocks and confirm text survived rendering."""
    text = _text(row.details)
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4, invariant=1)
    width, height = A4
    margin = 46
    usable = width - 2 * margin
    y = height - margin
    pages = 1
    evidence = []

    def block(heading, lines, name=False):
        nonlocal y, pages
        rows = []
        for i, value in enumerate([heading, *lines]):
            if not _usable(value):
                continue
            font = "Helvetica-Bold" if not i else "Helvetica"
            size = (19 if name else 12) if not i else 10
            for part in simpleSplit(_line(value), font, size, usable):
                # Break an unusually long link even when it has no whitespace.
                while pdf.stringWidth(part, font, size) > usable:
                    n = min(120, len(part))
                    while pdf.stringWidth(part[:n], font, size) > usable:
                        n -= 1
                    rows.append((part[:n], font, size))
                    part = part[n:]
                rows.append((part, font, size))
        needed = sum(s + 4 for _, _, s in rows) + 10
        if needed > height - 2 * margin or (y - needed < margin and pages == 2):
            return False
        if y - needed < margin:
            pdf.showPage()
            y = height - margin
            pages += 1
        for part, font, size in rows:
            y -= size
            pdf.setFillColorRGB(*( (0.04,0.28,0.31) if font.endswith("Bold") else (0.11,0.16,0.2) ))
            pdf.setFont(font, size)
            pdf.drawString(margin, y, part)
            evidence.append(part)
            y -= 4
        y -= 10
        return True

    contact = " | ".join(_line(v) for v in [profile.email, profile.phone, profile.location] if _usable(v))
    if not _usable(profile.name) or not block(profile.name, [contact, *_portfolio(profile)], name=True):
        raise ValueError("Review profile contact information")
    skills = sorted(_skills(profile), key=lambda s: not _contains(text, s))
    if skills:
        block("Skills", [", ".join(skills)])
    for role in profile.experience:
        heading = " · ".join(_line(role.get(k)) for k in ("title","company","years") if _usable(role.get(k)))
        if heading:
            block(heading, role.get("bullets", [])[:4])
    for e in profile.education:
        block("Education", [" | ".join(_line(v) for v in (e.degree,e.school,e.years) if _usable(v))])
    for project in _projects(profile,text)[:3]:
        block(project.name, [", ".join(t for t in project.tech if _usable(t)), *project.bullets[:3]])
    pdf.save()
    result = output.getvalue()
    reader = PdfReader(io.BytesIO(result))
    rendered = "\n".join(page.extract_text() for page in reader.pages)
    if len(reader.pages) != pages or any(part.isascii() and part not in rendered for part in evidence):
        raise ValueError("CV layout verification failed")
    return result
