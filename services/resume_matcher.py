"""
ResumeMatch resume analyzer.

Nothing is hard-coded: skills and job roles are read from the resume itself.

  Skills  <- the resume's Skills / Technologies section (category labels,
             commas, bullets, pipes), "Tech stack:" lines in projects and
             jobs, and technical-looking terms repeated in the body
             (PyTorch, Node.js, C++, SQL ...).
  Roles   <- job titles written in Experience, the headline at the top, and
             the Objective / Summary. If the resume's top skills fit, extra
             roles such as "<top skill> Engineer" are suggested.

Connected to job_finder.py:

    profile = analyze_resume(pdf_bytes)
    jobs, errors = search_public_jobs(profile["roles"], location)   # job_finder
    jobs = filter_jobs_by_date(jobs, "Last 1 week")
    jobs = rank_jobs(jobs, profile)                                  # adds match_score

or in one call:

    result = find_jobs_for_resume(pdf_bytes, location="Ahmedabad")
"""

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache

try:
    import pymupdf
except ImportError:  # older PyMuPDF installs expose it as fitz
    import fitz as pymupdf
import spacy

# Load the small English model installed by the setup command.
try:
    NLP = spacy.load("en_core_web_sm")
except OSError as exc:
    raise RuntimeError(
        "spaCy English model is missing. Run: python -m spacy download en_core_web_sm"
    ) from exc


# ==========================================================================
# 1. PDF text
# ==========================================================================
def extract_pdf_text(pdf_bytes):
    parts = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            parts.append(page.get_text("text"))
    text = "\n".join(parts).replace("\x00", " ").replace("\r", "\n")
    text = re.sub(r"[\uf000-\uf8ff]", "•", text)          # icon-font bullets
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 40:
        raise ValueError("No readable text found. This may be a scanned PDF; OCR support is not included yet.")
    return text


# ==========================================================================
# 2. Resume sections (header, skills, experience, projects, ...)
# ==========================================================================
_SECTION_PATTERNS = {
    "skills": r"(?:(?:technical|key|core|professional|it|computer)\s+)?"
              r"(?:skills?(?:\s*set)?|technologies|tech\s+stack|tools(?:\s*(?:&|and)\s*technologies)?|"
              r"technical\s+proficiency|competenc(?:y|ies)|areas\s+of\s+expertise|expertise|proficiencies)"
              r"(?:\s*(?:&|and)\s*[a-z]+)?",
    "experience": r"(?:(?:work|professional|employment|relevant|industry|internship)\s+)?(?:experience|history)|"
                  r"employment(?:\s+history)?|internships?|career\s+history",
    "projects": r"(?:(?:academic|personal|key|major|selected|notable)\s+)?projects?(?:\s+experience)?",
    "education": r"education(?:al)?(?:\s+(?:background|qualifications?))?|academics?|"
                 r"academic\s+(?:background|qualifications?)|qualifications?",
    "summary": r"(?:(?:professional|career|executive)\s+)?(?:summary|profile|objective)|about(?:\s+me)?|"
               r"summary\s+of\s+qualifications",
    "other": r"certifications?(?:\s*(?:&|and)\s*[a-z]+)?|courses?|achievements?|awards?|honou?rs|publications?|"
             r"interests?|hobbies|languages?|references?|declaration|extra\s*curricular(?:\s+activities)?|"
             r"activities|volunteer(?:ing)?(?:\s+experience)?|personal\s+(?:details|information)|links?",
}


def _heading_of(line):
    s = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z&/ ]", " ", line)).strip()
    if not s or len(s.split()) > 5 or len(s) > 40:
        return None
    for name, pattern in _SECTION_PATTERNS.items():
        if re.fullmatch(pattern, s, re.I):
            return name
    return None


def split_sections(text):
    """Return ({section: [lines]}, {section: [heading lines]})."""
    sections, headings, current = {"header": []}, {}, "header"
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        name = _heading_of(line)
        if name:
            current = name
            sections.setdefault(name, [])
            headings.setdefault(name, []).append(line)
        else:
            sections.setdefault(current, []).append(line)
    return sections, headings


# ==========================================================================
# 3. Skills (read from the resume, not from a library)
# ==========================================================================
_BULLETS = "•●▪■◦►·"
_CATEGORY_LAST = {
    "languages", "language", "frameworks", "framework", "libraries", "library", "tools", "tool",
    "technologies", "technology", "databases", "database", "platforms", "platform", "skills", "skill",
    "concepts", "packages", "environments", "environment", "ides", "methodologies", "systems",
    "services", "others", "other", "stack", "software", "proficiencies",
}
_TECH_CATEGORY = {
    "languages", "language", "frameworks", "framework", "libraries", "library", "tools", "tool",
    "technologies", "technology", "databases", "database", "platforms", "platform", "packages",
    "ides", "stack", "software", "environments", "environment",
}
_LEAD_IN = re.compile(
    r"^(?:proficient|skilled|experienced|familiar|well[- ]versed|knowledge|working knowledge|"
    r"hands[- ]on(?: experience)?|expertise|experience|exposure)\s+(?:in|with|of|on|to)\s+", re.I)
_LEVEL_TAIL = re.compile(r"\s*\b(?:basic|intermediate|advanced|beginner|proficient)\b\s*$", re.I)
_NOISE = {
    "and", "or", "etc", "others", "other", "various", "basic", "intermediate", "advanced", "beginner",
    "expert", "proficient", "good", "strong", "excellent", "skills", "skill", "tools", "technologies",
    "knowledge", "familiar", "hands-on", "hands on", "experience", "languages", "frameworks",
    "libraries", "databases", "platforms", "concepts", "technical", "technical skills", "soft skills",
    "more", "english", "the", "a", "an", "of", "in", "with", "using",
}
_NOISE_CAPS = {
    "CV", "THE", "AND", "BTECH", "GPA", "CGPA", "BE", "ME", "MS", "UK", "USA", "IND", "PVT", "LTD",
    "INC", "LLC", "BA", "BSC", "MSC", "MBA", "BCA", "MCA", "SSC", "HSC", "CBSE", "ICSE", "ID", "NO",
    "PH", "DOB", "GST", "PDF", "CEO", "CTO", "HR", "FOR", "WITH", "FROM", "NOT", "ALL", "YES", "NOV",
    "OCT", "SEP", "AUG", "JUL", "JUN", "MAY", "APR", "MAR", "FEB", "JAN", "DEC", "AM", "PM",
}
_NOISE_BODY = {"linkedin", "youtube", "whatsapp", "facebook", "instagram", "twitter"}
_GENERIC_NOUNS = {
    "team", "project", "projects", "company", "work", "experience", "year", "years", "month", "months",
    "role", "responsibilities", "client", "clients", "business", "application", "applications", "system",
    "systems", "solution", "solutions", "process", "processes", "member", "members", "time", "day",
    "knowledge", "skills", "ability", "environment", "product", "products", "service", "services",
    "requirement", "requirements", "customer", "customers", "result", "results", "performance", "use",
    "support", "development", "tasks", "task", "issues", "issue", "number", "part", "level", "way",
}
_TECH_LINE = re.compile(
    r"^\W*(?:tech(?:nolog(?:y|ies))?(?:\s+stack)?(?:\s+used)?|tools?(?:\s+used)?|stack|built\s+with|"
    r"libraries|frameworks?)\s*[:\-–—]\s*(.+)$", re.I)
_SHAPE_PATTERNS = [
    re.compile(r"\b[A-Z](?:\+\+|#)(?!\w)"),                                      # C++, C#
    re.compile(r"\b[A-Za-z]+\.(?:js|ts|NET|net)\b|(?<!\w)\.NET\b"),              # Node.js, ASP.NET
    re.compile(r"\b(?:[A-Z][a-z0-9]+){2,}[A-Za-z0-9]*\b"),                        # PyTorch, TensorFlow
    re.compile(r"\b[a-z]+(?:[A-Z][a-z0-9]+)+\b"),                                 # scikitLearn style
    re.compile(r"\b[A-Z][a-z]+[A-Z]{2,}[a-z]*\b"),                                # FastAPI, MongoDB
    re.compile(r"\b[a-z][A-Z]{2,}\b"),                                            # iOS
    re.compile(r"\b[A-Z]{2,6}\b"),                                                # SQL, AWS, NLP
]


def _valid_skill(s):
    if not (1 < len(s) <= 40) or not re.search(r"[A-Za-z]", s):
        return False
    low = s.lower()
    words = s.split()
    if low in _NOISE or len(words) > 4:
        return False
    if re.search(r"@|https?://|www\.", low):
        return False
    if len(words) > 1 and re.search(
            r"\b(?:years?|months?|experience|responsible|worked|working|developed|built|created|managed)\b", low):
        return False
    if s.endswith(".") and len(words) > 2:
        return False
    return True


def _clean_skill(item):
    s = item.strip(" \t.:-–—•*·")
    s = _LEAD_IN.sub("", s)
    s = _LEVEL_TAIL.sub("", s).strip(" .:-")
    return re.sub(r"\s+", " ", s)


def _add_skill(store, raw, technical=False, source="skills"):
    s = _clean_skill(raw)
    if not _valid_skill(s):
        return
    if s.isupper() and len(s) > 5:
        s = s.title()
    key = re.sub(r"[\s\-_]+", "", s.lower())
    entry = store.get(key)
    if entry is None:
        store[key] = {"display": s, "technical": technical, "source": source, "order": len(store)}
    else:
        entry["technical"] = entry["technical"] or technical


def _split_skill_line(line):
    """Split one resume skills line into items. Returns (items, is_technical_category)."""
    technical = False
    line = re.sub(rf"^[\s{_BULLETS}\-*]+", "", line)
    m = re.match(r"^([^:]{1,40}):\s*(.+)$", line)
    if m:
        head, tail = m.group(1).strip(), m.group(2)
        last = head.lower().split()[-1] if head.split() else ""
        if last in _CATEGORY_LAST:                       # "Programming Languages: Python, Java"
            technical = last in _TECH_CATEGORY or bool(re.search(r"\b(?:technical|programming|tools?|tech)\b", head, re.I))
            line = tail
        elif len(head.split()) <= 3:                     # "Python: Pandas, NumPy" -> keep the head too
            line = f"{head}, {tail}"
    line = re.sub(r"[()\[\]{}]", ",", line)
    parts = re.split(rf"[,;|{_BULLETS}]|\s[-–—/]\s|\s&\s|\s+and\s+|\s{{3,}}|\t", line)
    return parts, technical


def _join_wrapped(lines):
    """A line ending with a comma continues on the next line."""
    out = []
    for line in lines:
        if out and out[-1].rstrip().endswith(","):
            out[-1] = out[-1].rstrip() + " " + line
        else:
            out.append(line)
    return out


@lru_cache(maxsize=4096)
def _term_re(term):
    pattern = re.escape(term).replace(r"\ ", r"[\s\-]+").replace(r"\-", r"[\s\-]?")
    return re.compile(rf"(?<![A-Za-z0-9+#]){pattern}(?![A-Za-z0-9+#])", re.I)


def extract_skill_details(text, sections=None, headings=None):
    """Return skills as dicts (display, technical, weight, count), most important first."""
    if sections is None:
        sections, headings = split_sections(text)
    headings = headings or {}
    heading_technical = any(re.search(r"tech|tool", h, re.I) for h in headings.get("skills", []))
    store = {}

    # 1) The resume's own Skills section.
    for line in _join_wrapped(sections.get("skills", [])):
        items, tech = _split_skill_line(line)
        for item in items:
            _add_skill(store, item, technical=tech or heading_technical)

    # 2) "Tech stack: ..." lines inside jobs/projects.
    body_sections = ("experience", "projects", "summary", "header")
    for name in body_sections:
        for line in sections.get(name, []):
            m = _TECH_LINE.match(line)
            if m:
                items, _ = _split_skill_line(m.group(1))
                for item in items:
                    _add_skill(store, item, technical=True, source="body")

    # 3) Technical-looking terms repeated in the body (PyTorch, Node.js, SQL ...).
    body_lines = [l for name in body_sections if name != "header" for l in sections.get(name, [])
                  if not re.search(r"@|https?://|www\.", l)]
    body_text = "\n".join(body_lines)
    counts = Counter()
    for pattern in _SHAPE_PATTERNS:
        for match in pattern.findall(body_text):
            if match in _NOISE_CAPS or match.lower() in _NOISE_BODY:
                continue
            counts[match] += 1
    for term, n in counts.items():
        if n >= 2:
            _add_skill(store, term, technical=True, source="body")

    # 4) Last resort for resumes without a skills section: repeated noun phrases.
    if len(store) < 6 and body_text:
        chunk_counts = Counter()
        for chunk in NLP(body_text[:20000]).noun_chunks:
            toks = [t for t in chunk if not (t.is_stop or t.is_punct or t.pos_ in {"PRON", "DET", "NUM"})]
            words = [t.text.lower() for t in toks]
            if 1 <= len(words) <= 3 and all(w.isalpha() and w not in _GENERIC_NOUNS for w in words):
                chunk_counts[" ".join(words)] += 1
        for term, n in chunk_counts.most_common(20):
            if n >= 3:
                _add_skill(store, term, source="body")

    # Rank: skills listed in the resume AND used in projects/jobs come first.
    for entry in store.values():
        pat = _term_re(entry["display"])
        entry["count"] = len(pat.findall(text))
        used = len(pat.findall(body_text))
        entry["weight"] = round(1.0 + min(used, 4) * 0.35 + (0.25 if entry["source"] == "skills" else 0), 2)
    ranked = sorted(store.values(), key=lambda e: (-e["weight"], e["order"]))
    return ranked[:60]


def extract_skills(text):
    """List of skill names found in the resume, most important first."""
    return [e["display"] for e in extract_skill_details(text)]


# ==========================================================================
# 4. Job roles (read from titles in the resume)
# ==========================================================================
_TITLE_HEADS = (
    r"engineer|developer|programmer|analyst|scientist|architect|consultant|manager|designer|administrator|"
    r"specialist|researcher|intern|trainee|lead|director|executive|officer|associate|technician|coordinator|"
    r"strategist|tester|writer|editor|accountant|teacher|lecturer|professor|assistant|representative|recruiter|"
    r"marketer|auditor|advisor|adviser|supervisor|operator|technologist|statistician|economist|planner|buyer|"
    r"clerk|nurse|pharmacist|counsell?or|therapist|physician|surgeon|lawyer|paralegal|journalist|producer|"
    r"animator|illustrator|photographer|mechanic|electrician|inspector|controller|owner|founder|head|principal|"
    r"evangelist|translator|instructor|trainer|apprentice"
)
_HEAD_RE = re.compile(rf"^(?:{_TITLE_HEADS})$", re.I)
_LEVEL_WORDS = {"i", "ii", "iii", "iv", "v", "1", "2", "3"}
_TECH_HEADS = {"engineer", "developer", "programmer", "analyst", "scientist", "architect", "consultant",
               "administrator", "specialist", "tester", "designer", "researcher"}
_SKIP_FIRST = {"responsible", "worked", "working", "developed", "managed", "led", "built", "created",
               "using", "used", "designed", "implemented", "assisted", "helped"}
_TITLE_SPLIT = re.compile(r"\s*(?:\||·|•|\s[-–—@]\s|\bat\b|\bwith\b|,|\(|\)|;|:)\s*", re.I)
_SMALL = {"and", "of", "&", "/", "for", "in", "the"}


def _smart_title(seg):
    return " ".join(w if len(w) <= 3 else w.capitalize() for w in seg.split())


def _title_from_segment(seg):
    seg = seg.strip(" \t-–—|,:;·•*()[]")
    words = seg.split()
    if not 2 <= len(words) <= 6 or re.search(r"\d{4}", seg):
        return None
    if not (seg[0].isupper() or seg[0].isdigit()) or words[0].lower() in _SKIP_FIRST:
        return None
    if words[0].lower().endswith("ed") and len(words[0]) > 4:
        return None
    last = re.sub(r"[^A-Za-z0-9]", "", words[-1])
    prev = re.sub(r"[^A-Za-z]", "", words[-2])
    if not (_HEAD_RE.match(last) or (last.lower() in _LEVEL_WORDS and _HEAD_RE.match(prev))):
        return None
    if any(w[0].islower() and w.lower() not in _SMALL for w in words if w[0].isalpha()):
        return None
    return _smart_title(seg) if seg.isupper() else seg


def _titles_in_lines(lines, weight, counter, display, strip_dates=True):
    for line in lines:
        if len(line.split()) > 14 or re.match(rf"^[\s]*[{_BULLETS}*\-]\s", line):
            continue
        if strip_dates:
            line = _RANGE.sub(" | ", line)
        for seg in _TITLE_SPLIT.split(line):
            title = _title_from_segment(seg)
            if title:
                key = re.sub(r"\s+", " ", title.lower())
                counter[key] += weight
                display.setdefault(key, title)


def extract_titles(text, sections=None):
    """Job titles written in the resume, best first: [(title, weight)]."""
    if sections is None:
        sections, _ = split_sections(text)
    counter, display = Counter(), {}
    experience = sections.get("experience", [])
    if experience:
        _titles_in_lines(experience, 3, counter, display)
    else:   # fresher / no Experience heading: look in any non-project section
        for name in ("summary", "skills"):
            _titles_in_lines(sections.get(name, []), 1, counter, display)
    _titles_in_lines(sections.get("header", [])[:15], 2, counter, display)     # headline under the name

    objective = " ".join(sections.get("summary", []))
    for m in re.finditer(rf"(?:\bas|\bfor|seeking|become|position\s+of|role\s+of)\s+(?:an?\s+|the\s+)?"
                         rf"((?:[A-Za-z][\w+#./&-]*\s+){{0,4}}?(?:{_TITLE_HEADS}))\b", objective, re.I):
        phrase = m.group(1)
        phrase = " ".join(w.upper() if len(w) <= 2 else w.capitalize() for w in phrase.split())
        title = _title_from_segment(phrase)
        if title:
            key = title.lower()
            counter[key] += 1.5
            display.setdefault(key, title)
    return [(display[k], w) for k, w in counter.most_common(8)]


def _search_form(title):
    return re.sub(r"\s+(?:I{1,3}|IV|V|[1-3])$", "", title).strip()


def infer_roles(titles, skill_details):
    """Roles to search for: resume titles first, plus roles built from the top technical skills."""
    found = [_search_form(t) for t, _ in titles]
    technical = [e for e in skill_details if e["technical"]] or []
    heads = Counter()
    for title, weight in titles:
        last = re.sub(r"[^a-z]", "", title.lower().split()[-1])
        if last in {"intern", "trainee"} or last in _LEVEL_WORDS:
            continue
        heads[last] += weight
    head = heads.most_common(1)[0][0] if heads else ("developer" if technical else None)

    derived = []
    if head in _TECH_HEADS:
        existing = " ".join(found).lower()
        for entry in technical:
            skill = entry["display"]
            if len(skill.split()) <= 2 and skill.lower() not in existing:
                derived.append(f"{skill} {head.capitalize()}")
            if len(derived) == 2:
                break

    roles = found[:2] + derived[:2] + found[2:] + derived[2:]
    seen, unique = set(), []
    for role in roles:
        if role.lower() not in seen:
            seen.add(role.lower())
            unique.append(role)
    if not unique:   # no titles at all: search by the strongest skills
        unique = [e["display"] for e in skill_details[:3]]
    return unique[:6], {r: ("resume title" if r in found else "built from your skills") for r in unique[:6]}


# ==========================================================================
# 5. Experience
# ==========================================================================
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_EDU_LINE = re.compile(
    r"\b(?:b\.?\s?tech|m\.?\s?tech|b\.?\s?e|b\.?\s?sc|m\.?\s?sc|bca|mca|mba|bachelor|master|diploma|"
    r"university|college|school|cgpa|gpa|hsc|ssc|class\s*(?:x|xii)|percentage)\b", re.I)


def _date_pat(t):
    return (rf"(?:\b(?P<m{t}>{_MONTHS})\.?\s*[’']?\s*,?\s*(?P<y{t}>(?:19|20)\d{{2}})"
            rf"|\b(?P<n{t}>\d{{1,2}})\s*[/.]\s*(?P<z{t}>(?:19|20)\d{{2}})"
            rf"|\b(?P<w{t}>(?:19|20)\d{{2}}))")


_RANGE = re.compile(
    rf"{_date_pat('a')}\s*(?:-|–|—|to|till|until)\s*"
    rf"(?:{_date_pat('b')}|(?P<now>present|current|now|till\s+date|ongoing|today|date))", re.I)


def _month_number(value):
    months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    return months.get((value or "")[:3].lower(), 1)


def _ym(match, tag, default_month):
    g = match.groupdict()
    if g.get(f"y{tag}"):
        return int(g[f"y{tag}"]), _month_number(g[f"m{tag}"])
    if g.get(f"z{tag}"):
        month = int(g[f"n{tag}"])
        return int(g[f"z{tag}"]), month if 1 <= month <= 12 else default_month
    return int(g[f"w{tag}"]), default_month


def extract_experience(text, sections=None):
    """Estimate total experience from date ranges in the Experience section and explicit statements."""
    if sections is None:
        sections, _ = split_sections(text)
    now = datetime.now()
    lines = sections.get("experience") or [
        l for name, ls in sections.items() if name not in {"education", "other"} for l in ls
        if not _EDU_LINE.search(l)]
    scan = "\n".join(lines)

    occupied = set()
    for m in _RANGE.finditer(scan):
        sy, sm = _ym(m, "a", 1)
        if m.group("now"):
            ey, em = now.year, now.month
        else:
            ey, em = _ym(m, "b", 12)
            if (ey, em) > (now.year, now.month):
                ey, em = now.year, now.month
        if (ey, em) < (sy, sm) or ey - sy > 50:
            continue
        y, mo = sy, sm
        while (y, mo) <= (ey, em):
            occupied.add((y, mo))
            mo += 1
            if mo == 13:
                y, mo = y + 1, 1
    from_dates = len(occupied) / 12 if occupied else None

    lower = text.lower()
    stated = [float(x) for x in re.findall(
        r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)(?:\s+of)?\s+(?:[a-z\-]+\s+){0,3}?experience", lower)]
    stated += [float(x) for x in re.findall(
        r"experience\s*(?:of|:|-)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", lower)]
    stated = [x for x in stated if x <= 50]
    from_text = max(stated) if stated else None

    if from_dates is None and from_text is None:
        return None, "Experience could not be reliably estimated from the PDF text."
    if from_text is not None and (from_dates is None or from_text >= from_dates):
        return from_text, "Taken from an experience statement in the resume."
    return from_dates, "Estimated from job date ranges (overlaps counted once). Please verify."


def format_experience(years):
    if years is None:
        return "Not detected"
    if years < 1:
        return f"{max(1, round(years * 12))} months"
    return f"{years:.1f}".rstrip("0").rstrip(".") + " years"


# ==========================================================================
# 6. Profile summary and full analysis
# ==========================================================================
def make_profile_summary(text, skills, roles, experience_label, sections=None):
    """Extractive summary built from the resume's own sentences; nothing is invented."""
    if sections is None:
        sections, _ = split_sections(text)
    source = sections.get("summary") or (sections.get("experience", []) + sections.get("projects", []))
    body = " ".join(source)[:3000]
    skill_res = [_term_re(s) for s in skills[:25]]
    scored = []
    if body:
        for i, sent in enumerate(NLP(body).sents):
            s = re.sub(r"\s+", " ", sent.text).strip(" •-")
            if len(s) < 35 or re.search(r"@|https?://|linkedin|github\.com", s, re.I):
                continue
            score = 2 * sum(1 for r in skill_res if r.search(s)) + (1 if re.search(r"\d", s) else 0)
            scored.append((score, i, s))
    best = sorted(sorted(scored, key=lambda x: -x[0])[:2], key=lambda x: x[1])
    intro = " ".join(s for _, _, s in best) or \
        "Resume profile based on the skills and work-history information detected in the uploaded PDF."
    if len(intro) > 550:
        intro = intro[:547].rsplit(" ", 1)[0] + "..."
    skill_line = ", ".join(skills[:12]) if skills else "No skills confidently detected"
    role_line = ", ".join(roles) if roles else "No roles detected"
    return (f"{intro}\n\nDetected skills: {skill_line}.\nSuggested roles: {role_line}. "
            f"Experience estimate: {experience_label}.")


def analyze_resume(pdf_bytes):
    text = extract_pdf_text(pdf_bytes)
    sections, headings = split_sections(text)
    details = extract_skill_details(text, sections, headings)
    skills = [e["display"] for e in details]
    titles = extract_titles(text, sections)
    roles, role_sources = infer_roles(titles, details)
    years, note = extract_experience(text, sections)
    label = format_experience(years)
    return {
        "resume_text": text,
        "skills": skills,
        "skill_weights": {e["display"].lower(): e["weight"] for e in details},
        "roles": roles,
        "role_sources": role_sources,
        "titles_found": [t for t, _ in titles],
        "experience_years": years,
        "experience_label": label,
        "experience_note": note,
        "sections_found": [k for k, v in sections.items() if v and k != "header"],
        "summary": make_profile_summary(text, skills, roles, label, sections),
    }


# ==========================================================================
# 7. Matching resume <-> jobs (uses the fields job_finder produces)
# ==========================================================================
_TITLE_STOP = {"and", "of", "the", "for", "a", "an", "in", "at", "to", "with", "senior", "junior", "jr", "sr",
               "lead", "principal", "intern", "trainee", "associate", "i", "ii", "iii", "remote", "full", "time"}


def _title_tokens(text):
    tokens = set()
    for t in re.findall(r"[a-z0-9+#]+", (text or "").lower()):
        if t in _TITLE_STOP:
            continue
        tokens.add(t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t)
    return tokens


def _job_experience_range(job):
    for source in (job.get("experience") or "", job.get("title") or ""):
        s = source.lower()
        m = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)", s)
        if m:
            return float(m.group(1)), float(m.group(2))
        m = re.search(r"(\d+)\s*\+", s) or re.search(r"(\d+)\s*(?:years?|yrs?)", s)
        if m:
            return float(m.group(1)), None
        if re.search(r"fresher|entry|intern|graduate|trainee", s):
            return 0.0, 1.5
        if "junior" in s:
            return 0.0, 2.0
        if re.search(r"senior|lead|principal|head", s):
            return 5.0, None
        if "mid" in s:
            return 2.0, 6.0
    return None


def _experience_fit(years, job):
    rng = _job_experience_range(job)
    if rng is None:
        return 10
    if years is None:
        return 8
    lo, hi = rng
    hi = hi if hi is not None else lo + 4
    if lo - 1 <= years <= hi + 1:
        return 15
    gap = lo - years if years < lo else years - hi
    return 8 if gap <= 2 else 3


def _analyze_match(job, profile):
    title = (job.get("title") or "").lower()
    description = (job.get("description") or "").lower()
    skills = profile.get("skills", [])
    weights = profile.get("skill_weights", {})

    top = skills[:25]
    matched, matched_w = [], 0.0
    for skill in top:
        pat = _term_re(skill.lower())
        in_title = bool(pat.search(title))
        if in_title or pat.search(description):
            matched.append(skill)
            matched_w += weights.get(skill.lower(), 1.0) * (1.5 if in_title else 1.0)
    top_total = sum(weights.get(s.lower(), 1.0) for s in skills[:15])
    skill_score = 60 * min(1.0, matched_w / max(3.0, 0.4 * top_total)) if skills else 0

    title_tokens, align = _title_tokens(title), 0.0
    for role in profile.get("roles", []):
        if role.lower() in title:
            align = 1.0
            break
        role_tokens = _title_tokens(role)
        if role_tokens:
            align = max(align, len(role_tokens & title_tokens) / len(role_tokens))
    role_score = 25 * align

    # Experience fit only counts when the job is related; otherwise unrelated jobs would score points.
    exp_score = _experience_fit(profile.get("experience_years"), job) if (skill_score or role_score) else 0
    return min(100, round(skill_score + role_score + exp_score)), matched


def calculate_match_score(job, profile):
    return _analyze_match(job, profile)[0]


def rank_jobs(jobs, profile, min_score=0):
    """Add match_score (0-100) and matched_skills to each job; best matches first."""
    ranked = []
    for job in jobs:
        score, matched = _analyze_match(job, profile)
        if score >= min_score:
            item = dict(job)
            item["match_score"], item["matched_skills"] = score, matched
            ranked.append(item)
    ranked.sort(key=lambda j: (j["match_score"], str(j.get("posted") or "")), reverse=True)
    return ranked


# ==========================================================================
# 8. Posting dates (understands the YYYY-MM-DD dates job_finder returns)
# ==========================================================================
def _parse_posted(value):
    """Return (datetime in UTC, is_date_only) or (None, False)."""
    if value is None or value == "":
        return None, False
    try:
        if isinstance(value, datetime):
            dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc), False
        if isinstance(value, (int, float)) or str(value).strip().isdigit():
            ts = float(value)
            if ts > 1e11:
                ts /= 1000
            return datetime.fromtimestamp(ts, tz=timezone.utc), False
        raw = str(value).strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            dt = parsedate_to_datetime(raw)
        date_only = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc), date_only
    except (ValueError, TypeError, OverflowError, OSError):
        return None, False


def parse_posted_date(value):
    return _parse_posted(value)[0]


_DATE_RANGES = {"Last 24 hours": 1, "Last 3 days": 3, "Last 1 week": 7, "Last 2 weeks": 14,
                "Last 1 month": 30, "Any time": None}


def filter_jobs_by_date(jobs, date_range, include_undated=False):
    days = _DATE_RANGES.get(date_range, 7)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days) if days else None
    output = []
    for job in jobs:
        posted, date_only = _parse_posted(job.get("posted"))
        item = dict(job)
        if posted is None:
            if include_undated:
                item["posted_display"] = "Date not listed"
                output.append(item)
            continue
        # A date without a time counts as the end of that day, so "today" is never excluded.
        effective = min(posted.replace(hour=23, minute=59, second=59), now) if date_only else posted
        if effective > now + timedelta(days=1):
            continue
        if cutoff is None or effective >= cutoff:
            item["posted_display"] = posted.strftime("%d %b %Y" if date_only else "%d %b %Y, %H:%M UTC")
            output.append(item)
    return output


# ==========================================================================
# 9. One-call pipeline: resume -> roles -> live jobs -> ranked matches
# ==========================================================================
def find_jobs_for_resume(pdf_bytes, location="", date_range="Last 1 week", max_results=100,
                         min_score=0, include_undated=False, profile=None):
    """Analyze the resume, search job_finder with the roles found in it, then rank the results."""
    from job_finder import search_public_jobs   # imported here so the analyzer also works on its own

    profile = profile or analyze_resume(pdf_bytes)
    jobs, errors = search_public_jobs(profile["roles"], location, max_results=max_results * 2)
    jobs = filter_jobs_by_date(jobs, date_range, include_undated=include_undated)
    jobs = rank_jobs(jobs, profile, min_score=min_score)[:max_results]
    return {"profile": profile, "jobs": jobs, "errors": errors, "searched_roles": profile["roles"][:3]}
