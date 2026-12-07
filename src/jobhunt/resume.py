"""Your resume as structured facts, and honest tailoring.

The master resume is imported once into resume.json (review it!). Tailoring may only
reorder, trim and rephrase what's in it. Code then enforces that:
- employers, titles, dates, schools and contact details are copied from the master;
- skills the master never mentions are removed;
- numbers and job keywords the master doesn't contain are flagged for you to check.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jobhunt.llm import Ask

_ENTRY = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Job title, degree, or project name"},
        "org": {"type": "string", "description": "Company, school, or '' for projects"},
        "location": {"type": "string"},
        "dates": {"type": "string", "description": "Exactly as written, e.g. 'Jan 2022 - Present'"},
        "bullets": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "org", "location", "dates", "bullets"],
    "additionalProperties": False,
}

RESUME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "headline": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string"},
        "location": {"type": "string"},
        "links": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
        "experience": {"type": "array", "items": _ENTRY},
        "projects": {"type": "array", "items": _ENTRY},
        "education": {"type": "array", "items": _ENTRY},
        "skills": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["category", "items"],
                "additionalProperties": False,
            },
        },
        "certifications": {"type": "array", "items": {"type": "string"}},
        "other": {
            "type": "array",
            "description": "Any other section (awards, publications, languages...)",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "lines": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["heading", "lines"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "name",
        "headline",
        "email",
        "phone",
        "location",
        "links",
        "summary",
        "experience",
        "projects",
        "education",
        "skills",
        "certifications",
        "other",
    ],
    "additionalProperties": False,
}

_PICK = {
    "type": "object",
    "properties": {
        "source": {"type": "integer", "description": "Index of the entry in the master resume"},
        "bullets": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["source", "bullets"],
    "additionalProperties": False,
}

TAILOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "3-4 sentences, facts from the master only"},
        "experience": {"type": "array", "items": _PICK},
        "projects": {"type": "array", "items": _PICK},
        "skills": RESUME_SCHEMA["properties"]["skills"],
        "changes": {"type": "string", "description": "One sentence: what you changed and why"},
    },
    "required": ["summary", "experience", "projects", "skills", "changes"],
    "additionalProperties": False,
}

IMPORT_PROMPT = """Convert this resume into the JSON structure. Copy every fact exactly as written:
names, titles, employers, dates, numbers, skills and bullet text. Don't fix, improve, add or
summarise anything. Use "" or [] for anything the resume doesn't have. Put each section in the
field that matches it; sections that fit nowhere go in "other".

RESUME:
{text}
"""

TAILOR_PROMPT = """Tailor this resume for the job below.

Hard rules (a program checks them):
- Use only facts in MASTER RESUME. Never add a skill, tool, employer, title, date, degree,
  number or achievement that isn't there. If the job wants something the resume doesn't show,
  leave it out.
- Timeline: every bullet stays in the job it came from. Never move work, a tool or a
  technology into another job, and never name a technology in a job that ended before that
  technology existed (no LangGraph before 2024, no FastAPI before 2019, no Kubernetes before
  2015). A bullet that breaks this is deleted.
- You may reorder bullets, drop weak or unrelated ones, and rephrase a bullet to use the job's
  wording when it describes the same thing.
- experience: one item per master experience entry, by its index ("source"). {length}
- projects: pick the most relevant master projects by index, best first (may be empty).
- skills: only skills the master mentions (skills section, summary or bullets), grouped and
  ordered for this job. The skills section is the only place for lists.
- No "Environment:", "Technologies:" or "Tools used:" lines, and no keyword lists added to the
  end of a bullet, a job or the summary. They are deleted.
- Plain text only: no markdown, emojis, em dashes or special symbols.

Make it read as if the candidate wrote it (a recruiter must not sense a tool rewrote it):
- Spread the job's keywords across the whole resume: put each one in the bullets of the jobs
  where the master shows that work, in the natural place in the sentence. A keyword appearing
  in two or three fitting places reads naturally; the same keyword in every job does not.
- Each bullet is one sentence of about 15-35 words: what was done, how, and why or the result.
  Name only the one to four technologies that bullet really involved.
- Vary sentence openings and verbs; no verb starts more than two bullets in the same job.
  Avoid filler and buzzwords: leveraged, utilized, seamless, robust, cutting-edge, dynamic,
  synergy, passionate, results-driven, delve, spearheaded (unless the master uses it there).
- Keep the candidate's own wording where it already fits the job; change only what helps.
- summary: 3-4 sentences about the person's experience, strengths and the kind of work they
  do best, written like a person would describe themselves (no "I"). Mention at most five or
  six technologies there; it is not a skills list.

JOB: {title} at {company}
REQUIRED KEYWORDS: {keywords}
PREFERRED KEYWORDS: {preferred}

JOB DESCRIPTION:
{description}

MASTER RESUME (JSON, entries are indexed from 0):
{master}
"""


# --- reading files -------------------------------------------------------------------


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        lines = [p.text for p in doc.paragraphs]
        for table in doc.tables:  # many resume templates put content in tables
            for row in table.rows:
                lines.extend(cell.text for cell in row.cells)
        text = "\n".join(lines)
    elif suffix == ".pdf":
        from pypdf import PdfReader

        text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    elif suffix in (".md", ".txt"):
        text = path.read_text()
    else:
        raise ValueError(f"Can't read {suffix} files. Use .docx, .pdf, .md or .txt.")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 200:
        raise ValueError(f"Found almost no text in {path.name}. Is it a scanned image?")
    return text


# --- checks --------------------------------------------------------------------------

_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text)}


def _stem(word: str) -> str:
    """'reviews' -> 'review', 'APIs' -> 'api'; leaves 'class', 'aws', 'js' alone."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _norm(s: str) -> str:
    words = re.sub(r"[^a-z0-9+#]+", " ", s.lower().replace("'", "")).split()
    return " ".join(_stem(w) for w in words)


# Terms an ATS usually treats as the same thing. Matched after _norm.
SYNONYMS: tuple[tuple[str, ...], ...] = (
    (
        "bachelor's degree",
        "bachelor's",
        "bachelor",
        "BS",
        "B.S.",
        "BA",
        "B.A.",
        "BSc",
        "B.Sc",
        "BE",
        "B.E.",
        "BTech",
        "B.Tech",
        "bachelor of science",
        "bachelor of engineering",
        "bachelor of technology",
        "bachelor of arts",
        "undergraduate degree",
    ),
    (
        "master's degree",
        "master's",
        "masters",
        "MS",
        "M.S.",
        "MSc",
        "M.Sc",
        "MTech",
        "M.Tech",
        "master of science",
        "master of engineering",
    ),
    ("JavaScript", "JS"),
    ("TypeScript", "TS"),
    ("PostgreSQL", "Postgres"),
    ("Kubernetes", "k8s"),
    ("AWS", "Amazon Web Services"),
    ("GCP", "Google Cloud", "Google Cloud Platform"),
    ("Azure", "Microsoft Azure"),
    ("CI/CD", "CICD", "continuous integration"),
    ("Node.js", "Node", "NodeJS"),
    ("React", "React.js", "ReactJS"),
    ("machine learning", "ML"),
    ("REST API", "REST", "RESTful", "RESTful API"),
    ("SQL Server", "MSSQL", "Microsoft SQL Server"),
    ("large language models", "LLM", "LLMs"),
    ("infrastructure as code", "IaC"),
    ("containerization", "containerized", "containerize", "containers"),
)

# One-way: a job asking for the general term is met by any of the specific tools
# (Terraform is infrastructure as code), but not the other way round.
IMPLIED_BY: dict[str, tuple[str, ...]] = {
    "infrastructure as code": ("Terraform", "CloudFormation", "AWS CDK", "Pulumi", "Bicep"),
    "containerization": ("Docker", "Podman"),
}
_SYN = {_norm(v): {_norm(x) for x in group} for group in SYNONYMS for v in group}
for _general, _specific in IMPLIED_BY.items():
    for _v in _SYN.get(_norm(_general), {_norm(_general)}):
        _SYN[_v] = _SYN.get(_v, {_v}) | {_norm(x) for x in _specific}


def contains_term(text: str, term: str) -> bool:
    """Whole words, case- and plural-insensitive, with common equivalents:
    'Node.js' matches 'node js', 'Code reviews' matches 'code review',
    "Bachelor's degree" matches 'BS Computer Science'."""
    t = _norm(term)
    if not t:
        return False
    hay = f" {_norm(text)} "
    return any(f" {v} " in hay for v in _SYN.get(t, {t}))


def to_text(r: dict[str, Any]) -> str:
    lines = [
        r["name"],
        r["headline"],
        " | ".join(x for x in (r["email"], r["phone"], r["location"], *r["links"]) if x),
    ]
    if r["summary"]:
        lines += ["SUMMARY", r["summary"]]
    for key, heading in (
        ("experience", "EXPERIENCE"),
        ("projects", "PROJECTS"),
        ("education", "EDUCATION"),
    ):
        if r[key]:
            lines.append(heading)
            for e in r[key]:
                lines.append(
                    " | ".join(x for x in (e["title"], e["org"], e["location"], e["dates"]) if x)
                )
                lines += [f"- {b}" for b in e["bullets"]]
    if r["skills"]:
        lines.append("SKILLS")
        lines += [
            f"{s['category']}: {', '.join(s['items'])}" if s["category"] else ", ".join(s["items"])
            for s in r["skills"]
        ]
    if r["certifications"]:
        lines += ["CERTIFICATIONS", *r["certifications"]]
    for o in r["other"]:
        lines += [o["heading"].upper(), *o["lines"]]
    return "\n".join(x for x in lines if x)


def check_import(source_text: str, r: dict[str, Any]) -> list[str]:
    """Numbers in the structured resume that aren't in the original file."""
    extra = numbers(to_text(r)) - numbers(source_text)
    return [f"Number not in your original resume: {n}" for n in sorted(extra)]


# --- tailoring -----------------------------------------------------------------------


@dataclass(slots=True)
class Tailored:
    resume: dict[str, Any]
    changes: str = ""
    warnings: list[str] = field(default_factory=list)


WORDS_PER_PAGE = 500  # a dense one-column resume page
LIST_LINE = re.compile(
    r"^\s*(environment|technologies|tech stack|tools( used)?|skills used)\s*:", re.I
)
SOFT_GROUP = re.compile(r"lead|soft|manage|method|process|communicat|domain", re.I)
# Practices, not tools: describing the same work in these words is fine in any job.
PRACTICE = re.compile(
    r"architect|moderni[sz]|design|develop|leader|mentor|agile|scrum|review|deploy|test|"
    r"analys|management|communicat|collaborat|infrastructure|engineering|programming|"
    r"integration|migration|optimi[sz]|automation|security|performance|monitoring|"
    r"microservice|api|full.?stack|backend|frontend|cloud|data|ai-assisted|object.oriented",
    re.I,
)


def length_rule(pages: int) -> str:
    if pages <= 2:
        return "2-6 bullets each; the whole resume fits about 2 pages."
    return (
        f"The whole resume may run up to about {pages * WORDS_PER_PAGE - 300} words "
        f"({pages} pages) but no longer. Give the recent and most relevant jobs the most "
        "bullets (up to 12), older jobs fewer (3-6). Keep every bullet that helps for this job "
        "and drop the rest; never pad."
    )


def _tech_terms(master: dict[str, Any]) -> list[str]:
    """Technologies whose place in the timeline matters: the dated list plus your skills
    (not soft skills like mentoring)."""
    from jobhunt.timeline import TECH_SINCE

    terms = dict.fromkeys(TECH_SINCE)
    for group in master.get("skills", []):
        if SOFT_GROUP.search(group.get("category", "")):
            continue
        for item in group.get("items", []):
            head = item.split("(")[0].strip()
            if 1 < len(head) < 40 and not PRACTICE.search(head):
                terms[head] = None
    return list(terms)


def _timeline_ok(
    bullet: str, entry: dict[str, Any], master_entry_text: str, terms: list[str]
) -> str | None:
    """Why a bullet can't stay in this job, or None."""
    from jobhunt.timeline import end_year, too_new

    if LIST_LINE.match(bullet):
        return "a keyword list line"
    late = too_new(bullet, end_year(entry.get("dates", "")))
    if late:
        tech, year = late[0]
        return f"{tech} came out in {year}, after this job"
    moved = [
        t for t in terms if contains_term(bullet, t) and not contains_term(master_entry_text, t)
    ]
    if moved:
        return f"your master resume doesn't show {', '.join(moved[:3])} in this job"
    return None


def _trim_to(out: dict[str, Any], max_words: int) -> int:
    """Drop the last bullets of the oldest jobs until the resume fits. Returns how many."""
    dropped = 0
    while len(to_text(out).split()) > max_words:
        for entry in reversed(out["experience"]):
            if len(entry["bullets"]) > 2:
                entry["bullets"].pop()
                dropped += 1
                break
        else:
            return dropped
    return dropped


def merge(
    master: dict[str, Any],
    answer: dict[str, Any],
    keywords: list[str] | None = None,
    *,
    pages: int = 2,
) -> Tailored:
    out = copy.deepcopy(master)
    warnings: list[str] = []
    master_text = to_text(master)
    master_nums = numbers(master_text)

    out["summary"] = answer.get("summary") or master["summary"]

    # Experience: every job stays, in the original order, facts from the master, and each
    # bullet keeps to that job's own technologies and dates.
    max_bullets = 6 if pages <= 2 else 12
    terms = _tech_terms(master)
    picks = {
        p["source"]: p
        for p in answer.get("experience", [])
        if 0 <= p.get("source", -1) < len(master["experience"])
    }
    for i, entry in enumerate(out["experience"]):
        source = master["experience"][i]
        own_text = " ".join([source.get("title", ""), *source.get("bullets", [])])
        bullets = [b.strip() for b in picks.get(i, {}).get("bullets", []) if b.strip()]
        kept = []
        for b in bullets[:max_bullets]:
            why = _timeline_ok(b, entry, own_text, terms)
            if why:
                where = entry.get("org") or entry.get("title")
                warnings.append(f'Removed from {where} ({entry.get("dates")}): {why}: "{b[:70]}…"')
            else:
                kept.append(b)
        if kept:
            entry["bullets"] = kept
        else:  # nothing usable: the master's own bullets that pass the same checks
            entry["bullets"] = [
                b for b in source["bullets"] if not _timeline_ok(b, entry, own_text, terms)
            ][:max_bullets]

    # Projects: the chosen ones, best first. None chosen: keep the master's.
    chosen = []
    for p in answer.get("projects", []):
        i = p.get("source", -1)
        if 0 <= i < len(master["projects"]) and i not in [c[0] for c in chosen]:
            entry = copy.deepcopy(master["projects"][i])
            bullets = [b.strip() for b in p.get("bullets", []) if b.strip()]
            entry["bullets"] = bullets[:5] or entry["bullets"]
            chosen.append((i, entry))
    if chosen:
        out["projects"] = [e for _, e in chosen]

    # Skills: only ones the master already lists.
    # Skills: only ones your master resume mentions somewhere (skills list, summary or bullets).
    allowed = {_norm(item) for group in master["skills"] for item in group["items"]}
    # "AWS (EC2, S3, ...)" by its head, "AWS": if the tailored version of such an item adds
    # something, fall back to your original wording instead of losing the whole item.
    originals = {
        _norm(item.split("(")[0]): item for group in master["skills"] for item in group["items"]
    }
    groups, removed = [], []
    for group in answer.get("skills", []):
        items = []
        for item in group.get("items", []):
            if _norm(item) in allowed or contains_term(master_text, item):
                items.append(item)
            elif (orig := originals.get(_norm(item.split("(")[0]))) and orig not in items:
                items.append(orig)
                removed.append(f"{item} (kept your original: {orig})")
            else:
                removed.append(item)
        if items:
            groups.append({"category": group.get("category", ""), "items": items})
    if groups:
        out["skills"] = groups
    if removed:
        warnings.append(f"Removed skills not in your resume: {', '.join(removed)}")

    trimmed = _trim_to(out, pages * WORDS_PER_PAGE)
    if trimmed:
        warnings.append(f"Shortened to fit {pages} pages ({trimmed} older bullets left out)")

    tailored_text = to_text(out)
    for n in sorted(numbers(tailored_text) - master_nums):
        warnings.append(f"Check this number, it isn't in your resume: {n}")
    for kw in keywords or []:
        if contains_term(tailored_text, kw) and not contains_term(master_text, kw):
            warnings.append(f"Check '{kw}': it's now in the resume but wasn't in your master")
    return Tailored(resume=out, changes=answer.get("changes", ""), warnings=warnings)


def tailor(
    ask: Ask,
    master: dict[str, Any],
    *,
    title: str,
    company: str,
    description: str,
    keywords: Sequence[str],
    preferred: Sequence[str] = (),
    pages: int = 2,
) -> Tailored:
    prompt = TAILOR_PROMPT.format(
        length=length_rule(pages),
        title=title,
        company=company or "unknown company",
        keywords=", ".join(keywords) or "(none listed)",
        preferred=", ".join(preferred) or "(none listed)",
        description=description[:15000],
        master=json.dumps(master, indent=1),
    )
    return merge(master, ask(prompt, TAILOR_SCHEMA), [*keywords, *preferred], pages=pages)


def structure(ask: Ask, source_text: str) -> tuple[dict[str, Any], list[str]]:
    r = ask(IMPORT_PROMPT.format(text=source_text[:30000]), RESUME_SCHEMA)
    return r, check_import(source_text, r)


def load_master(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError("No resume imported yet. Run: jobhunt resume <your file>")
    data = json.loads(path.read_text())
    missing = set(RESUME_SCHEMA["required"]) - set(data)
    if missing:
        raise ValueError(f"{path} is missing: {', '.join(sorted(missing))}")
    return data


# --- writing files -------------------------------------------------------------------


def render_docx(r: dict[str, Any], path: Path) -> Path:
    """One column, standard headings, real text: what ATS parsers handle best."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt

    doc = Document()
    for section in doc.sections:
        section.top_margin = section.bottom_margin = Inches(0.6)
        section.left_margin = section.right_margin = Inches(0.7)
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(2)

    def para(
        text: str = "",
        *,
        bold: bool = False,
        size: float | None = None,
        center: bool = False,
        style: str | None = None,
    ) -> None:
        p = doc.add_paragraph(style=style)
        run = p.add_run(text)
        run.bold = bold
        if size:
            run.font.size = Pt(size)
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    def heading(text: str) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        run = p.add_run(text.upper())
        run.bold = True
        run.font.size = Pt(11.5)

    para(r["name"], bold=True, size=18, center=True)
    if r["headline"]:
        para(r["headline"], center=True)
    contact = " | ".join(x for x in (r["email"], r["phone"], r["location"], *r["links"]) if x)
    para(contact, center=True)

    if r["summary"]:
        heading("Summary")
        para(r["summary"])
    for key, title in (
        ("experience", "Experience"),
        ("projects", "Projects"),
        ("education", "Education"),
    ):
        if not r[key]:
            continue
        heading(title)
        for e in r[key]:
            first = " | ".join(x for x in (e["title"], e["org"]) if x)
            second = " | ".join(x for x in (e["location"], e["dates"]) if x)
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(4)
            p.add_run(first).bold = True
            if second:
                p.add_run(f"  ({second})")
            for b in e["bullets"]:
                para(b, style="List Bullet")
    if r["skills"]:
        heading("Skills")
        for s in r["skills"]:
            p = doc.add_paragraph()
            if s["category"]:
                p.add_run(f"{s['category']}: ").bold = True
            p.add_run(", ".join(s["items"]))
    if r["certifications"]:
        heading("Certifications")
        for c in r["certifications"]:
            para(c, style="List Bullet")
    for o in r["other"]:
        heading(o["heading"])
        for line in o["lines"]:
            para(line)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def safe_filename(*parts: str) -> str:
    joined = "-".join(p for p in parts if p)
    return re.sub(r"[^A-Za-z0-9]+", "-", joined).strip("-")[:80] or "resume"
