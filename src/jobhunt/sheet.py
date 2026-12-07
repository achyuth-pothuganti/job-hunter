"""Write 'Job Tracker.xlsx' from the job list. It's a view: it is rebuilt on every change,
so change status and notes with jobhunt commands, not in the spreadsheet."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from jobhunt.db import STATUSES, Job

Column = tuple[str, int, Callable[[Job], object]]

COLUMNS: Sequence[Column] = (
    ("ID", 6, lambda j: j.id),
    ("Status", 13, lambda j: j.status.replace("_", " ")),
    ("Fit", 6, lambda j: j.fit),
    ("ATS", 6, lambda j: j.ats),
    ("Company", 22, lambda j: j.company),
    ("Title", 34, lambda j: j.title),
    ("Location", 20, lambda j: j.location),
    ("Remote", 8, lambda j: None if j.remote is None else "yes" if j.remote else "no"),
    ("Type", 11, lambda j: j.job_type),
    ("Salary", 20, lambda j: j.salary),
    ("Posted", 11, lambda j: j.date_posted),
    ("Found", 11, lambda j: j.found),
    ("Applied", 11, lambda j: j.applied),
    ("Recruiter", 18, lambda j: j.recruiter_name),
    ("Recruiter email", 26, lambda j: j.recruiter_email),
    ("Recruiter phone", 16, lambda j: j.recruiter_phone),
    ("Why it fits", 50, lambda j: j.reasons),
    ("Missing keywords", 30, lambda j: ", ".join(j.missing) or None),
    ("Watch out", 30, lambda j: j.watch_out),
    ("Resume sent", 30, lambda j: Path(j.resume_path).name if j.resume_path else None),
    ("Link", 12, lambda j: j.apply_url),
    ("Source", 10, lambda j: j.site),
    ("Notes", 30, lambda j: j.notes),
)

# Active applications first, then what's ready to send, then the rest.
ORDER = {
    s: i
    for i, s in enumerate(
        (
            "interviewing",
            "offer",
            "replied",
            "applied",
            "ready",
            "scored",
            "new",
            "rejected",
            "not_interested",
            "closed",
            "skipped",
        )
    )
}
assert set(ORDER) == set(STATUSES)

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
STATUS_FILL = {
    "ready": "FFF4CC",
    "applied": "DDEBFF",
    "replied": "E6E0FF",
    "interviewing": "D9F2D9",
    "offer": "B6E3B6",
    "rejected": "EEEEEE",
}


def sort_key(job: Job) -> tuple[int, int, int]:
    return (ORDER.get(job.status, 99), -(job.fit or -1), job.id or 0)


def export(jobs: Sequence[Job], path: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Jobs"
    ws.append([name for name, _, _ in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    link_col = [name for name, _, _ in COLUMNS].index("Link") + 1
    status_col = [name for name, _, _ in COLUMNS].index("Status") + 1

    for job in sorted(jobs, key=sort_key):
        ws.append([get(job) for _, _, get in COLUMNS])
        row = ws.max_row
        link = ws.cell(row=row, column=link_col)
        if link.value:
            link.hyperlink = str(link.value)
            link.value = "Open"
            link.font = Font(color="0563C1", underline="single")
        color = STATUS_FILL.get(job.status)
        if color:
            ws.cell(row=row, column=status_col).fill = PatternFill("solid", fgColor=color)

    for i, (_, width, _) in enumerate(COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    for name in ("Fit", "ATS"):
        letter = get_column_letter([n for n, _, _ in COLUMNS].index(name) + 1)
        ws.conditional_formatting.add(
            f"{letter}2:{letter}{max(ws.max_row, 2)}",
            ColorScaleRule(
                start_type="num",
                start_value=40,
                start_color="F8696B",
                mid_type="num",
                mid_value=70,
                mid_color="FFEB84",
                end_type="num",
                end_value=90,
                end_color="63BE7B",
            ),
        )

    summary = wb.create_sheet("Summary")
    summary.append(["Status", "Jobs"])
    summary["A1"].font = summary["B1"].font = Font(bold=True)
    for status in sorted(ORDER, key=ORDER.get):
        summary.append([status.replace("_", " "), sum(j.status == status for j in jobs)])
    summary.column_dimensions["A"].width = 16

    # Write to a temp file and swap it in, so a crash never leaves half a spreadsheet.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".xlsx")
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path
