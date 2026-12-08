"""Signals Explore works out about a listing, with plain rules and no AI.

- Staffing agency: the job is posted by a recruiter for a client (CATS boards, "our client",
  C2C/visa recruiter text), or the company is on your known-agencies list
  (~/JobHunt/agencies.txt, yours to edit). Contract seekers often want these, so hiding them
  is a filter you turn on.
- Visa: what the posting says about sponsorship: "No sponsorship" ("unable to sponsor",
  "without sponsorship"), "US citizens only", "Clearance" (security clearances need US
  citizenship), or "Mentions sponsorship" (it says it sponsors). Only the posting's own words
  count: a posting that says nothing gets no flag, and its application form may still ask.
- Likely ghost job: reposted (the same company and title came back after being gone, or it
  is on several of the company's own boards), old (posted, or open in Explore, more than 45
  days), or possibly evergreen ("talent pool", "general application").
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

OLD_DAYS = 45  # posted (or open in Explore) longer than this: "Old"
GONE_DAYS = 7  # away at least this long, then back with a new link or date: "Reposted"

# A starting list of well-known US IT staffing firms; ~/JobHunt/agencies.txt is yours to edit.
AGENCY_SEED = (
    "Robert Half", "TEKsystems", "Insight Global", "Randstad", "Randstad Digital", "Adecco",
    "Kforce", "Apex Systems", "Aerotek", "Allegis Group", "Kelly Services", "ManpowerGroup",
    "Experis", "Modis", "Akkodis", "Collabera", "Cognizant", "Infosys", "Wipro",
    "Tata Consultancy Services", "HCLTech", "Tech Mahindra", "Mphasis", "LTIMindtree",
    "Hexaware", "Virtusa", "Igate", "Mastech Digital", "Hays", "Michael Page",
    "Beacon Hill Staffing Group", "Motion Recruitment", "Jobot", "CyberCoders", "Dexian",
    "DISYS", "Diverse Lynx", "Ampcus", "Synechron", "Yoh", "Volt", "Matlen Silver",
    "Judge Group", "The Judge Group", "Signature Consultants", "Vaco", "Addison Group",
    "Harvey Nash", "Revature", "Genesis10", "iTech US", "Kanini", "Russell Tobin",
    "Pyramid Consulting", "Tekfortune", "Hire IT People", "Vivid Resourcing", "Brooksource",
    "Eliassen Group", "Kellton", "Infojini", "Sligo Software Solutions", "Trigyn",
    "Steneral Consulting", "Intellectt", "Mindlance", "Net2Source", "Nityo Infotech",
    "Rapinno Tech", "Software Guidance & Assistance", "SGA", "Tential Solutions",
    "Ultimate Staffing", "Vector Consulting", "Xoriant", "Zensar", "Turing", "Toptal",
    "Andiamo", "Atrium", "BCforward", "Compunnel", "Diverse Lynx LLC", "Global Channel",
    "Horizontal Talent", "Innova Solutions", "IntelliPro", "K-Tek Resourcing", "Lancesoft",
    "Mitchell Martin", "Optomi", "Prime Team Partners", "Rangam", "Saicon", "Sogeti",
    "Strategic Staffing Solutions", "Talentify", "TalentBurst", "The Bachrach Group",
    "TSR Consulting", "Unicom Technologies", "Ascendion",
)  # fmt: skip

AGENCY_FILE_HEAD = """\
# Staffing agencies and IT consulting firms: Explore marks their listings "Agency".
# One company name per line; lines starting with # are ignored. Edit freely: Explore
# marks listings again with the next refresh.
"""

_AGENCY_TEXT = re.compile(
    r"\b(on behalf of (our|a) client|our client|my client|client of ours|end client|"
    r"implementation partner|prime vendor|staffing (firm|agency|company|partner)|"
    r"consulting firm|recruiting firm|we are a (leading )?staffing)\b",
    re.I,
)
_AGENCY_COMPANY = re.compile(
    r"\b(staffing|recruit\w*|talent (solutions|partners|group)|consult(ing|ants|ancy)|"
    r"workforce solutions|infotech|resourcing|it services)\b",
    re.I,
)
# Recruiter text: several of these together (C2C/W2 terms, visa status, a rate per hour).
_RECRUITER_TERMS = [
    re.compile(p, re.I)
    for p in (
        r"\b(c2c|corp[\s-]to[\s-]corp|corp2corp)\b",
        r"\bw-?2\b",
        r"\b(h-?1b|h4[\s-]?ead|gc[\s-]?ead|green card|usc|us citizens?|opt|cpt|visa)\b",
        r"\b(rate|pay rate|bill rate)\s*[:\-]|\$\s?\d+\s*/\s*(hr|hour)\b|\bper hour\b",
        r"\b(submit|share) (your|updated) (resume|profile)\b|\bhotlist\b",
        r"\b(duration|contract length)\s*[:\-]",
    )
]
_EVERGREEN = re.compile(
    r"\b(talent (pool|community|network|pipeline)|general (application|interest)|"
    r"future (opportunit(y|ies)|openings?|roles?|positions?)|open application|"
    r"expression of interest|join our talent|evergreen|always (hiring|accepting)|"
    r"spontaneous application|pipeline (role|requisition))\b",
    re.I,
)


def agencies_path(root: Path) -> Path:
    return root / "agencies.txt"


def load_agencies(root: Path) -> list[str]:
    """Your known-agencies list (made from the starting list the first time)."""
    path = agencies_path(root)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(AGENCY_FILE_HEAD + "\n".join(AGENCY_SEED) + "\n")
    names = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            names.append(line)
    return names


def _name_key(name: str) -> str:
    words = re.findall(r"[a-z0-9&]+", name.lower())
    tail = {"inc", "llc", "ltd", "corp", "corporation", "co", "group", "the", "us", "usa"}
    return " ".join(w for w in words if w not in tail)


class Agencies:
    """Which listings look like a staffing agency's."""

    def __init__(self, names: list[str] | tuple[str, ...] = ()) -> None:
        self.names = {_name_key(n) for n in names} - {""}

    def fingerprint(self) -> str:
        return hashlib.sha1("|".join(sorted(self.names)).encode()).hexdigest()[:16]

    def reason(self, url: str, company: str, description: str) -> str:
        """Why it looks like an agency's listing ("" if it doesn't)."""
        host = urlsplit(url).hostname or ""
        if host.endswith("catsone.com"):
            return "posted on CATS, a staffing agencies' system"
        if _name_key(company) in self.names:
            return "on your known-agencies list"
        if _AGENCY_COMPANY.search(company):
            return "the company name says staffing or consulting"
        text = description[:6000]
        found = _AGENCY_TEXT.search(text)
        if found:
            return f'the text says "{found.group(0)}"'
        if sum(1 for rule in _RECRUITER_TERMS if rule.search(text)) >= 3:
            return "recruiter text (C2C/W2, visa status, rate)"
        return ""


def evergreen(title: str) -> bool:
    """A standing ad rather than an opening: "Talent Pool", "General Application"..."""
    return bool(_EVERGREEN.search(title))


def old(posted: str | None, found: str | None, today: date | None = None) -> bool:
    """Posted more than OLD_DAYS ago, or open in Explore (found) that long."""
    limit = ((today or date.today()) - timedelta(days=OLD_DAYS)).isoformat()
    return any(v and v[:10] < limit for v in (posted, found))


def ghost_flags(
    *, title: str, posted: str | None, found: str | None, reposted: bool, today: date | None = None
) -> list[str]:
    """The flags to show next to a job: Reposted, Old, Possibly evergreen."""
    out = []
    if reposted:
        out.append("Reposted")
    if old(posted, found, today):
        out.append("Old")
    if evergreen(title):
        out.append("Possibly evergreen")
    return out


# --- visa sponsorship -----------------------------------------------------------------

VISA_LABELS = {
    "no-sponsor": "No sponsorship",
    "citizens": "US citizens only",
    "clearance": "Clearance",
    "sponsors": "Mentions sponsorship",
}
VISA_BLOCKS = ("no-sponsor", "citizens", "clearance")  # what "Hide jobs that won't sponsor" hides

_W = r"(?:[\w/'-]+\s+)"  # one word and its space
_SPONSORED = (
    r"(?:visa|sponsor(?:ship|ing)?|h-?1b|immigration|work (?:visa|permit|authori[sz]ation))"
)
_VISA_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "no-sponsor",
        re.compile(
            r"\b(?:not|unable|cannot|can ?not|won'?t|will not|do(?:es)? not|don'?t|doesn'?t|"
            r"are not able|is not able|no longer|not in a position)\s+(?:to\s+)?" + _W + r"{0,4}?"
            r"(?:provide|offer|sponsor|support|consider|extend)\w*\s+"
            + _W
            + r"{0,4}?"
            + _SPONSORED
            + r"|\b(?:visa|h-?1b|employment|immigration|work)\s+sponsorship\s+(?:is\s+)?"
            r"(?:not\s+(?:available|offered|provided|possible|supported)|unavailable)"
            r"|\bsponsorship\s+(?:is\s+|will\s+)?(?:not\s+(?:be\s+)?(?:available|offered|provided|"
            r"possible|supported|considered)|unavailable)"
            r"|\bno\s+(?:visa\s+|h-?1b\s+|employment\s+|immigration\s+)?sponsorship"
            r"|\bwithout\s+(?:the\s+)?(?:need\s+(?:for|of)\s+)?(?:current\s+or\s+future\s+|"
            r"present\s+or\s+future\s+|future\s+|any\s+)?(?:visa\s+|employer\s+|company\s+|"
            r"employment\s+|h-?1b\s+)?sponsorship"
            r"|\bnot\s+(?:eligible|able)\s+to\s+(?:be\s+)?sponsor"
            r"|\bno\s+(?:h-?1b|opt|cpt|ead|visa)s?\b(?!\s*(?:is\s+|are\s+)?(?:needed|required))",
            re.I,
        ),
    ),
    (
        "citizens",
        re.compile(
            r"\b(?:u\.?s\.?|united states)\s+citizenship\s+(?:is\s+)?(?:required|mandatory|needed)"
            r"|\bcitizenship\s+(?:is\s+)?required"
            r"|\bmust\s+(?:be|hold)\s+(?:an?\s+)?(?:u\.?s\.?|united states)\s+citizen"
            r"|\b(?:u\.?s\.?|united states)\s+citizens?\s+only"
            r"|\bonly\s+(?:u\.?s\.?\s+|united states\s+)?citizens"
            r"|\b(?:open|available)\s+(?:only\s+)?to\s+(?:u\.?s\.?|united states)\s+citizens"
            r"|\b(?:usc|gc)\s*(?:/|or|and|&|,)\s*(?:gc|usc)\b"
            r"|\b(?:green\s+card|permanent\s+residents?)\s+(?:holders?\s+)?(?:or|and)\s+"
            r"(?:u\.?s\.?\s+)?citizens?\s+only",
            re.I,
        ),
    ),
    (
        "clearance",
        re.compile(
            r"\b(?:active|current|existing|interim)\s+(?:top\s+)?(?:secret|ts/sci|ts|dod|doe|"
            r"public\s+trust|security)\s+(?:security\s+)?clearance"
            r"|\b(?:security\s+)?clearance\s+(?:is\s+)?required"
            r"|\b(?:must|able\s+to|ability\s+to)\s+(?:obtain|maintain|hold|possess)\s+"
            r"(?:and\s+maintain\s+)?(?:an?\s+)?(?:active\s+)?(?:(?:top\s+)?secret|ts/sci|dod|"
            r"government|federal|security)\s+(?:security\s+)?clearance"
            r"|\bts\s*/\s*sci\b|\b(?:top\s+)?secret\s+(?:security\s+)?clearance\b|\bq\s+clearance\b",
            re.I,
        ),
    ),
    (
        "sponsors",
        re.compile(
            r"\b(?:visa|h-?1b|immigration|employment)\s+sponsorship\s+(?:is\s+|may\s+be\s+)?"
            r"(?:available|offered|provided|possible|supported)"
            r"|\bsponsorship\s+(?:is\s+|may\s+be\s+)?available"
            r"|\b(?:we|will|can|do|does|may)\s+(?:also\s+)?(?:provide|offer|consider)\s+"
            r"(?:visa\s+|h-?1b\s+|immigration\s+)?sponsorship"
            r"|\bwe\s+(?:will|can|do|may)\s+sponsor\b"
            r"|\bopen\s+to\s+sponsor(?:ing)?\b"
            r"|\bsponsorship\s+(?:is\s+)?(?:offered|provided)\s+for",
            re.I,
        ),
    ),
)


def visa(title: str, text: str) -> tuple[list[str], str]:
    """What the posting says about visas: (tags, the words it says it in). Tags come from
    VISA_LABELS. "Mentions sponsorship" only counts when nothing says the opposite."""
    body = f"{title}\n{(text or '')[:20000]}"
    tags: list[str] = []
    quotes: list[str] = []
    for tag, rule in _VISA_RULES:
        if tag == "sponsors" and tags:
            continue
        m = rule.search(body)
        if m:
            tags.append(tag)
            quotes.append(" ".join(m.group(0).split())[:90])
    return tags, " · ".join(f"\u201c{q}\u201d" for q in quotes)
