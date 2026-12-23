"""PHAROS screening reports: daily and weekly (Cairo calendar), and monthly for re-making an old one.

    python -m collectors.report [--week YYYY-MM-DD | --daily | --day YYYY-MM-DD | --month YYYY-MM] [--dry-run]

Weekly (the default; ``--week`` is the Sunday, default the last complete week): ``PHAROS-weekly-<Sunday>.xlsx``
and ``.pdf`` (report_templates/weekly.html), built in ``collectors/report_weekly.py`` from the Ingredients
screen's own functions, recorded in ``weekly_report``.

Daily (``--daily`` for yesterday, ``--day`` for any day; owner, 6 Nov 2026): the same report for one Cairo day,
``PHAROS-daily-<day>.xlsx`` and ``.pdf``, recorded in ``daily_report``, made every morning at 07:00 Cairo.

Monthly (``--month``, for the months reported before November 2026): ``PHAROS-screening-YYYY-MM.xlsx`` (sheets:
Summary, Sources screened, Issues found, Review log) and ``.pdf`` (report_templates/monthly.html), recorded in
``monthly_report``.

All are printed by Playwright (A4), archived with their hashes, and the PDF goes to the admins on Telegram
(dry-run aware). Times are shown in Cairo local time.
"""

from __future__ import annotations

import argparse
import functools
import io
import logging
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger("collectors.report")

CAIRO = ZoneInfo("Africa/Cairo")
TEMPLATES = Path(__file__).resolve().parent / "report_templates"
# The owner's final logos, used as supplied: stacked (1536×1024) for cover/title positions, wide
# (2000×667) for one-line running headers. The monthly report has no cover and no running header,
# so page 1 opens with the stacked logo and no other logo appears.
LOGO_STACKED = TEMPLATES / "pharos-logo-stacked.png"
LOGO_WIDE = TEMPLATES / "pharos-logo.png"
LOGO = LOGO_STACKED
# Sato Pharma's own logo (dark, cropped to its ink): the maker's credit at the foot, never the identity.
SATO_LOGO = TEMPLATES / "sato-pharma.png"
SATO_W, SATO_H = 307, 116
TITLE = "PHAROS — Monthly screening report"
CREDIT = "Developed in-house by Sato Pharma for the Pharmacovigilance Department"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATUS_LABEL = {"new": "New", "reviewed": "Reviewed", "relevant": "Relevant",
                "not_relevant": "Not relevant"}
HEALTH_LABEL = {"unknown": "Not yet run", "ok": "OK", "degraded": "Needs attention",
                "down": "Down", "blocked": "Blocked"}
# The PDF page geometry and colours shared by monthly.html (@page, :root) and footer.html, so the running
# foot always lines up with the body column.
PAGE = {"top": "18mm", "side": "16mm", "bottom": "20mm", "rule": "#D9D5CC", "muted": "#5B6670"}


@dataclass
class Month:
    first: date
    name = "Monthly screening report"

    @property
    def label(self) -> str:
        return f"{self.first:%B %Y}"

    @property
    def footer(self) -> str:
        """The report and its period in the running foot of every PDF page (one line, never cut)."""
        return f"{self.name} · {self.label}"

    @property
    def slug(self) -> str:
        return f"{self.first:%Y-%m}"

    @property
    def next_first(self) -> date:
        y, m = self.first.year + (self.first.month == 12), self.first.month % 12 + 1
        return date(y, m, 1)

    def bounds_utc(self) -> tuple[datetime, datetime]:
        a = datetime.combine(self.first, time(0), CAIRO).astimezone(timezone.utc)
        b = datetime.combine(self.next_first, time(0), CAIRO).astimezone(timezone.utc)
        return a, b


def previous_month(today: date | None = None) -> Month:
    today = today or datetime.now(CAIRO).date()
    y, m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    return Month(date(y, m, 1))


def cairo(ts: datetime | None) -> str:
    return ts.astimezone(CAIRO).strftime("%d %b %Y %H:%M") if ts else ""


def copyright_line() -> str:
    """The copyright, in the year the file is made (Cairo calendar)."""
    return f"© {datetime.now(CAIRO).year} Sato Pharma. All rights reserved."


# ───────────────────────────── data ─────────────────────────────

def gather(db: Any, month: Month) -> dict:
    start, end = month.bounds_utc()
    p = {"a": start, "b": end}
    sources = db.fetchall(
        """select s.id, s.kind::text as kind, s.channel::text as channel, s.health::text as health,
                  s.enabled, r.country_name, r.name as regulator,
                  count(sr.id) as runs,
                  count(sr.id) filter (where not source_run_failed(sr.error)) as successes,
                  count(sr.id) filter (where source_run_failed(sr.error)) as failures,
                  coalesce(sum(sr.items_seen), 0) as items_seen,
                  coalesce(sum(sr.items_new), 0) as items_new,
                  coalesce(sum(sr.items_matched), 0) as items_matched,
                  max(sr.started_at) as last_run
             from source s
             join regulator r on r.id = s.regulator_id
             left join source_run sr on sr.source_id = s.id
                  and sr.started_at >= %(a)s and sr.started_at < %(b)s
            where s.enabled or exists (select 1 from source_run x where x.source_id = s.id
                                        and x.started_at >= %(a)s and x.started_at < %(b)s)
            group by s.id, r.country_name, r.name
            order by r.country_name, s.id""", p)
    issues = db.fetchall(
        """select v.id, v.first_date, v.doc_type::text as doc_type, v.title, v.status::text as status,
                  v.class_only, v.is_backfill, v.link, v.countries, v.ingredients, v.copies,
                  i.created_at,
                  (select json_build_object('to', re.to_status::text, 'comment', re.comment,
                          'person', p.full_name, 'at', re.created_at)
                     from review_event re join person p on p.id = re.person_id
                    where re.issue_id = v.id order by re.created_at desc limit 1) as decision
             from v_issue_table v join issue i on i.id = v.id
            where i.created_at >= %(a)s and i.created_at < %(b)s
              and not issue_watch_only(i.id)       -- the product watch lane (0117) is not pharmacovigilance's
            order by v.first_date nulls last, i.created_at""", p)
    reviews = db.fetchall(
        """select re.created_at, re.from_status::text as from_status, re.to_status::text as to_status,
                  re.comment, p.full_name as person, i.title
             from review_event re join person p on p.id = re.person_id
             join issue i on i.id = re.issue_id
            where re.created_at >= %(a)s and re.created_at < %(b)s
            order by re.created_at""", p)
    runs = db.fetchone(
        """select count(*) as runs, count(*) filter (where ok) as ok_runs
             from run where started_at >= %(a)s and started_at < %(b)s""", p) or {}
    return {"sources": sources, "issues": issues, "reviews": reviews, "runs": runs}


def summary_rows(data: dict, month: Month) -> list[tuple[str, Any]]:
    s, i = data["sources"], data["issues"]
    return [
        ("Report", TITLE),
        ("Month", month.label),
        ("Generated (Cairo)", cairo(datetime.now(timezone.utc))),
        ("Collector runs", data["runs"].get("runs", 0)),
        ("Runs completed without error", data["runs"].get("ok_runs", 0)),
        ("Sources screened", sum(1 for r in s if r["runs"])),
        ("Sources with failures", sum(1 for r in s if r["failures"])),
        ("Notices read", sum(int(r["items_seen"]) for r in s)),
        ("New notices stored", sum(int(r["items_new"]) for r in s)),
        ("Notices matching the watchlist", sum(int(r["items_matched"]) for r in s)),
        ("Issues found", sum(1 for r in i if not r["is_backfill"])),
        ("Issues from the backfill", sum(1 for r in i if r["is_backfill"])),
        ("Review decisions", len(data["reviews"])),
    ]


# ───────────────────────────── XLSX ─────────────────────────────

XLSX_INK, XLSX_RULE = "02224C", "D9D5CC"   # the navy of the logo, the hairline
XLSX_SEA, XLSX_MUTED = "1F4E5F", "5B6670"   # headings and links; the quiet words


def xlsx_workbook(title: str):
    """A workbook made by Sato Pharma for the Pharmacovigilance Department; its first sheet is the Summary."""
    from openpyxl import Workbook

    wb = Workbook()
    wb.properties.creator = "Sato Pharma"
    wb.properties.title = title
    wb.properties.subject = "Pharmacovigilance Department"
    wb.active.title = "Summary"
    return wb


def xlsx_print_credit(ws) -> None:
    """Every printed page carries the report's name above, the credit and its page number below, and prints on A4
    landscape, one page wide; the screen shows no gridlines (the hairlines are the rules)."""
    title = ws.parent.properties.title or ""
    ws.oddHeader.left.text = f"{title} · {ws.title}" if title else ws.title
    ws.oddHeader.left.size = 8
    ws.oddHeader.left.color = XLSX_INK
    ws.oddFooter.left.text = f"{copyright_line()} Pharmacovigilance Department."
    ws.oddFooter.left.size = 8
    ws.oddFooter.right.text = "Page &P of &N"
    ws.oddFooter.right.size = 8
    ws.sheet_view.showGridLines = False
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6


def xlsx_text(cell, value: Any) -> None:
    """A value as it was published: characters Excel cannot hold are dropped, and a text starting with "=" stays
    text (a scraped title is never a formula)."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if cell.value.startswith("="):
            cell.data_type = "s"
    else:
        cell.value = value


def xlsx_sheet(wb, title: str, header: list[str], rows: list[list[Any]], widths: list[int], *,
               links: bool = False, empty: str | None = None):
    """One table: a navy header row (printed on every page), wrapped body rows under a hairline, frozen and
    filterable, numbers to the right. With ``links``, every cell holding a web address opens it. With no row,
    ``empty`` says so in words."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    head_font = Font(name="IBM Plex Sans", bold=True, size=9, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor=XLSX_INK)
    thin = Border(bottom=Side(style="thin", color=XLSX_RULE))
    body_font = Font(name="IBM Plex Sans", size=9, color=XLSX_INK)
    link_font = Font(name="IBM Plex Sans", size=9, color=XLSX_SEA, underline="single")
    ws = wb.create_sheet(title)
    ws.append(header)
    ws.row_dimensions[1].height = 24
    for c in ws[1]:
        c.font, c.fill = head_font, head_fill
        c.alignment = Alignment(vertical="center", wrap_text=True)
    numeric = [True] * len(header)
    for r, values in enumerate(rows, start=2):
        for k, v in enumerate(values, start=1):
            c = ws.cell(row=r, column=k)
            xlsx_text(c, v)
            c.font, c.border = body_font, thin
            number = isinstance(v, (int, float)) and not isinstance(v, bool)
            if k <= len(numeric) and not number and v not in (None, ""):
                numeric[k - 1] = False
            c.alignment = Alignment(wrap_text=not number, vertical="top", horizontal="right" if number else None)
            if links and isinstance(v, str) and v.startswith(("https://", "http://")):
                c.hyperlink = v
                c.font = link_font
    # a column of numbers has its header over them, on the right
    for k, is_number in enumerate(numeric, start=1):
        if is_number and rows:
            ws.cell(row=1, column=k).alignment = Alignment(vertical="center", horizontal="right", wrap_text=True)
    for k, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(k)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    if not rows and empty:
        c = ws.cell(row=2, column=1, value=empty)
        c.font = Font(name="IBM Plex Sans", size=9, italic=True, color=XLSX_MUTED)
    ws.print_title_rows = "1:1"
    xlsx_print_credit(ws)
    return ws


def xlsx_summary(ws, rows: list[tuple[str, Any]],
                 groups: list[tuple[str, list[tuple[str, Any]]]] | None = None) -> None:
    """The Summary sheet: the wide PHAROS logo, the figures (under their headings when ``groups`` are given), then
    the maker's credit (a hairline, the small Sato Pharma logo, the credit and the copyright)."""
    from openpyxl.styles import Alignment, Border, Font, Side

    first = 1
    if LOGO_WIDE.exists():
        from openpyxl.drawing.image import Image as XLImage

        logo = XLImage(str(LOGO_WIDE))
        logo.height = 66  # px; the width keeps the logo's own 2000:667 shape
        logo.width = round(66 * 2000 / 667)
        ws.add_image(logo, "A1")
        ws.row_dimensions[1].height = 54
        ws.append([])
        ws.append([])
        first = 3
    for k, v in rows:
        ws.append([k, None])
        xlsx_text(ws.cell(row=ws.max_row, column=2), v)
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 48
    ws[f"A{first}"].font = Font(name="IBM Plex Sans", bold=True, size=13, color=XLSX_INK)
    ws[f"B{first}"].font = Font(name="IBM Plex Sans", bold=True, size=13, color=XLSX_INK)
    if groups:
        quiet = Font(name="IBM Plex Sans", size=9, color=XLSX_MUTED)
        label = Font(name="IBM Plex Sans", size=9, color=XLSX_INK)
        rule = Border(bottom=Side(style="thin", color=XLSX_RULE))
        for r in range(first + 1, ws.max_row + 1):
            ws[f"A{r}"].font = ws[f"B{r}"].font = quiet
        for heading, items in groups:
            ws.append([])
            ws.append([heading])
            h = ws.max_row
            ws.row_dimensions[h].height = 20
            ws[f"A{h}"].font = Font(name="IBM Plex Sans", bold=True, size=10, color=XLSX_SEA)
            for col in ("A", "B"):
                ws[f"{col}{h}"].border = Border(bottom=Side(style="thin", color=XLSX_INK))
                ws[f"{col}{h}"].alignment = Alignment(vertical="bottom")
            for k, v in items:
                ws.append([k, None])
                r = ws.max_row
                xlsx_text(ws.cell(row=r, column=2), v)
                for col in ("A", "B"):
                    ws[f"{col}{r}"].font, ws[f"{col}{r}"].border = label, rule
                ws[f"A{r}"].alignment = Alignment(vertical="top", wrap_text=True)
                ws[f"B{r}"].alignment = Alignment(horizontal="right", vertical="top", wrap_text=True)
        ws.column_dimensions["A"].width = 46
        ws.column_dimensions["B"].width = 72
    gap = ws.max_row + 2
    for col in ("A", "B"):
        ws[f"{col}{gap}"].border = Border(top=Side(style="thin", color=XLSX_RULE))
    credit_row = gap + 1
    if SATO_LOGO.exists():
        from openpyxl.drawing.image import Image as XLImage

        sato = XLImage(str(SATO_LOGO))
        sato.height = 26  # px, small: it credits the maker, PHAROS stays the identity
        sato.width = round(26 * SATO_W / SATO_H)
        ws.add_image(sato, f"A{credit_row}")
        ws.row_dimensions[credit_row].height = 24
        credit_row += 1
    ws[f"A{credit_row}"] = CREDIT
    ws[f"A{credit_row}"].font = Font(name="IBM Plex Sans", bold=True, size=9, color=XLSX_INK)
    ws[f"A{credit_row + 1}"] = copyright_line()
    ws[f"A{credit_row + 1}"].font = Font(name="IBM Plex Sans", size=8, color="5B6670")
    xlsx_print_credit(ws)


def build_xlsx(data: dict, month: Month) -> bytes:
    wb = xlsx_workbook(f"{TITLE}, {month.label}")
    xlsx_summary(wb.active, summary_rows(data, month))

    def sheet(title: str, header: list[str], rows: list[list[Any]], widths: list[int]):
        return xlsx_sheet(wb, title, header, rows, widths)

    sheet("Sources screened",
          ["Country", "Regulator", "Source", "Kind", "Channel", "Runs", "Successes", "Failures",
           "Items seen", "Items new", "Items matched", "Health now", "Last run (Cairo)"],
          [[r["country_name"], r["regulator"], r["id"], r["kind"], r["channel"], r["runs"],
            r["successes"], r["failures"], r["items_seen"], r["items_new"], r["items_matched"],
            HEALTH_LABEL.get(r["health"], r["health"]), cairo(r["last_run"])] for r in data["sources"]],
          [16, 34, 20, 10, 10, 7, 10, 9, 10, 10, 12, 16, 18])
    sheet("Issues found",
          ["Date", "Title (original)", "Countries", "Ingredients", "Type", "Class-wide", "Backfill",
           "Status", "Decision", "Reviewer", "Decision date (Cairo)", "Link"],
          [[r["first_date"], r["title"], ", ".join(r["countries"] or []),
            ", ".join(r["ingredients"] or []), r["doc_type"], "yes" if r["class_only"] else "",
            "yes" if r["is_backfill"] else "", STATUS_LABEL.get(r["status"], r["status"]),
            (r["decision"] or {}).get("comment") or "", (r["decision"] or {}).get("person") or "",
            _decision_at(r), r["link"]] for r in data["issues"]],
          [12, 60, 24, 18, 12, 10, 9, 13, 40, 20, 18, 50])
    sheet("Review log",
          ["When (Cairo)", "Issue", "From", "To", "Reviewer", "Comment"],
          [[cairo(r["created_at"]), r["title"], STATUS_LABEL.get(r["from_status"]),
            STATUS_LABEL.get(r["to_status"]), r["person"], r["comment"] or ""] for r in data["reviews"]],
          [18, 60, 12, 13, 20, 50])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _decision_at(row: dict) -> str:
    at = (row.get("decision") or {}).get("at")
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            return at
    return cairo(at) if at else ""


# ───────────────────────────── PDF ─────────────────────────────

@functools.cache
def _env():
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    return Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))


def render_footer(period: Any) -> str:
    """The running foot Chromium prints on every page: the report and its period (a Month or a Week), the Sato
    Pharma credit and the page number."""
    return _env().get_template("footer.html").render(
        period=period, page=PAGE, sato_src=logo_data_uri(SATO_LOGO), copyright=copyright_line())


def render_html(data: dict, month: Month) -> str:
    env = _env()
    env.filters["cairo"] = cairo
    env.filters["status"] = lambda s: STATUS_LABEL.get(s, s)
    env.filters["health"] = lambda s: HEALTH_LABEL.get(s, s)
    return env.get_template("monthly.html").render(
        title=TITLE, month=month, page=PAGE, summary=summary_rows(data, month), sources=data["sources"],
        issues=data["issues"], reviews=data["reviews"], logo_src=logo_data_uri(),
        sato_src=logo_data_uri(SATO_LOGO), credit=CREDIT, copyright=copyright_line())


@functools.cache
def logo_data_uri(path: Path = LOGO) -> str:
    """A logo embedded in the HTML, so set_content() needs no file access and the PDF carries it."""
    import base64

    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def build_pdf(html: str, footer: str) -> bytes:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="networkidle")
            # The page margins come from the template's @page rule; Chromium prints the footer inside the bottom
            # margin of every page (a position: fixed footer printed on the last page only).
            return page.pdf(format="A4", print_background=True, prefer_css_page_size=True,
                            display_header_footer=True, header_template="<span></span>",
                            footer_template=footer)
        finally:
            browser.close()


# ───────────────────────────── main ─────────────────────────────

def make_report(db: Any, store: Any, month: Month, *, dry_run: bool = False) -> dict:
    from collectors.alerts import Notifier
    from collectors.core.archive import Archive

    data = gather(db, month)
    xlsx = build_xlsx(data, month)
    pdf = build_pdf(render_html(data, month), render_footer(month))
    archive = Archive()
    base = f"reports/{month.slug}/PHAROS-screening-{month.slug}"
    # A re-run for the same month never overwrites (bucket lock): it is stored as -r2, -r3 …
    xlsx_sha, xlsx_key = archive.put_named(f"{base}.xlsx", xlsx, XLSX_MIME, revise=True)
    pdf_sha, pdf_key = archive.put_named(f"{base}.pdf", pdf, "application/pdf", revise=True)
    db.execute(
        """insert into monthly_report (month, xlsx_r2_key, xlsx_sha256, pdf_r2_key, pdf_sha256)
           values (%(m)s, %(xk)s, %(xs)s, %(pk)s, %(ps)s)
           on conflict (month) do update set xlsx_r2_key = excluded.xlsx_r2_key,
             xlsx_sha256 = excluded.xlsx_sha256, pdf_r2_key = excluded.pdf_r2_key,
             pdf_sha256 = excluded.pdf_sha256, generated_at = now()""",
        {"m": month.first, "xk": xlsx_key, "xs": xlsx_sha, "pk": pdf_key, "ps": pdf_sha})
    out_dir = Path(os.environ.get("REPORT_DIR", "."))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"PHAROS-screening-{month.slug}.xlsx").write_bytes(xlsx)
    (out_dir / f"PHAROS-screening-{month.slug}.pdf").write_bytes(pdf)
    notifier = Notifier(store, store.settings(), dry_run=dry_run, archive=archive)
    notifier.admin_document(f"PHAROS-screening-{month.slug}.pdf", pdf,
                            f"{TITLE}, {month.label}")
    return {"month": month.slug, "xlsx_sha256": xlsx_sha, "pdf_sha256": pdf_sha}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m collectors.report")
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--week", help="YYYY-MM-DD, the Sunday that starts the week (default: the last complete "
                                      "Sunday to Saturday week, Cairo calendar)")
    which.add_argument("--month", help="YYYY-MM: make a monthly report again (the format before November 2026)")
    which.add_argument("--daily", action="store_true",
                       help="the daily report of yesterday, the last Cairo day that has ended")
    which.add_argument("--day", help="YYYY-MM-DD: the daily report of that Cairo day")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--preview", action="store_true",
                    help="a daily or weekly report written to REPORT_DIR only: not archived, recorded or sent")
    ap.add_argument("--if-missing", action="store_true",
                    help="the timed runs: make the day or week only when it has no report yet (a report made "
                         "again takes a new fingerprint, and a signed week must keep its own)")
    args = ap.parse_args(argv)
    from collectors import report_weekly

    # A wrong day is refused before anything connects.
    week = None
    try:
        if args.week:
            week = report_weekly.week_starting(date.fromisoformat(args.week))
        elif args.day:
            week = report_weekly.Day(date.fromisoformat(args.day))
        elif args.daily:
            week = report_weekly.yesterday()
        elif not args.month:
            week = report_weekly.last_complete_week()
    except ValueError as e:
        ap.error(str(e))
    logging.basicConfig(level="INFO")
    from collectors.core.context import install_log_redaction

    install_log_redaction()     # httpx logs api.telegram.org/bot<TOKEN>/… at INFO
    from collectors.core.db import Db
    from collectors.core.store import Store

    db = Db()
    if week is not None and args.if_missing and not args.preview and report_weekly.already_made(db, week):
        print({"week" if week.kind == "weekly" else "day": week.slug, "skipped": "already made"})
        return 0
    if week is not None:
        result = report_weekly.make_weekly_report(db, Store(db), week, dry_run=args.dry_run, preview=args.preview)
    else:
        month = Month(date.fromisoformat(args.month + "-01"))
        result = make_report(db, Store(db), month, dry_run=args.dry_run)
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
