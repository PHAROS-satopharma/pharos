"""PHAROS — EMA PRAC: recommendations on safety signals, and PRAC meeting highlights.

Source: ``ema-prac`` (English; EMA translates the signal recommendations into every EU language).

1. ``source.url`` — the signals page
   ``https://www.ema.europa.eu/en/human-regulatory-overview/post-authorisation/pharmacovigilance-post-authorisation/signal-management/prac-recommendations-safety-signals``.
   Each document is a ``div.bcl-file[data-ema-document-type="prac-recommendation"]`` holding
   ``p.file-title`` ("PRAC recommendations on signals adopted at the 28 September-1 October 2026
   PRAC meeting"), a "Reference Number" ``span.value`` (EMA/PRAC/206892/2026), the English PDF link
   (``…-prac_en.pdf``) with ``time[datetime]`` (first published), and ``div.file-translations`` with
   one link per language ``/xx/documents/…-prac_xx.pdf``. One item per document, doc_type
   ``signal``, ``lang`` ``en``; the translations go to ``structured.translations`` as
   ``{lang: url}`` (the contract has no per-attachment language). The page is large (> 1 MB).
2. ``options.highlights_url`` (default: the PRAC committee page
   ``https://www.ema.europa.eu/en/committees/pharmacovigilance-risk-assessment-committee-prac``) —
   ``h3.teaser-title a[href^="/en/news/"]`` whose text has "highlights", with the date in the card's
   ``div.metadata-item`` ("30 October 2026"). doc_type ``safety_update``; detail body ``main``.
3. ``options.events_url`` (default: EMA's open data file of its events, ``events-json-report_en.json``) — the
   agendas and minutes of PRAC meetings. The file names every meeting ("Pharmacovigilance Risk Assessment
   Committee (PRAC): 23 - 26 November 2026") with its page, and that page carries the meeting's agenda and,
   about two months later, its minutes: ``div.bcl-file[data-ema-document-type="agenda"|"minutes"]`` with
   ``.file-title``, the Reference Number, the English PDF and ``time[datetime]``. The meetings of the last
   ``MEETING_DAYS`` days and of the next ``AHEAD_DAYS`` are read. An agenda names every substance PRAC will
   discuss, weeks before a recommendation: the early warning. One item per PDF, doc_type ``safety_update``,
   ``structured.kind`` ``prac_agenda`` or ``prac_minutes``; the PDF is screened as the attachment. An agenda is
   published as a draft and may be replaced under the same address, which EMA marks with a "Last updated" date:
   the URL is the identity of the first version, and a revised one is a new item ``<url>#updated-<that date>``,
   dated that day and screened again, so a substance added to the agenda is not missed (finding 11 of the
   6 Nov 2026 review of #100).
   Until 14 Dec 2026 one page listed them all (``…/prac-agendas-minutes-highlights``). EMA then sent that
   address to the committee's page, which only links to its site search, and that is closed to readers (401):
   the run warned and stayed green for 17 days. A part that cannot be read is now a note on the Sources screen
   (``ctx.list_errors``), never only a line in the log.

(checked 4 Nov 2026; agendas 31 Dec 2026)

Options: ``highlights_url`` / ``events_url`` (``""`` switches either off), ``attach_languages`` — translation languages
whose PDFs are also downloaded as attachments (default none: the English original is screened),
``include_keywords`` / ``exclude_keywords``.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from urllib.parse import urlsplit

from collectors.parsers._html_util import (absolute, clean, fill_detail, keep, local_date,
                                           node_text, require)
from collectors.parsers.base import Item, ParseError, SourceConfig, soup

HOST = "https://www.ema.europa.eu"
COMMITTEE = HOST + "/en/committees/pharmacovigilance-risk-assessment-committee-prac"
EVENTS = HOST + "/en/documents/report/events-json-report_en.json"
MEETING_DAYS = 130      # minutes come out about 60 days after a meeting, and are corrected up to 90 days after
AHEAD_DAYS = 10         # an agenda comes out on the meeting's first day, now and then a few days before
_MEETING = "Pharmacovigilance Risk Assessment Committee (PRAC):"
_LAST_DAY = re.compile(r"(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4})\s*$")
_MEETING_KIND = {"agenda": "prac_agenda", "minutes": "prac_minutes"}
_PDF_LANG = re.compile(r"_([a-z]{2})\.pdf$", re.I)
_PATH_LANG = re.compile(r"^/([a-z]{2})/documents/")
_REF = re.compile(r"EMA/PRAC/\d+/\d{4}")
log = logging.getLogger(__name__)


def _lang_of(href: str) -> str | None:
    m = _PDF_LANG.search(href.split("?")[0])
    if m:
        return m.group(1).lower()
    m = _PATH_LANG.search(href)
    return m.group(1).lower() if m else None


def parse_signals(html, base_url: str, source: SourceConfig) -> list[Item]:
    doc = soup(html)
    attach = {x.lower() for x in (source.options or {}).get("attach_languages") or []}
    items: list[Item] = []
    seen: set[str] = set()
    for block in doc.select('div.bcl-file[data-ema-document-type="prac-recommendation"]'):
        title = node_text(block.select_one("p.file-title"))
        translations: dict[str, str] = {}
        tr_box = block.select_one("div.file-translations")
        if tr_box is not None:
            for a in tr_box.select("a[href$='.pdf']"):
                lang = _lang_of(a["href"])
                if lang:
                    translations.setdefault(lang, absolute(a["href"], base_url))
            tr_box.extract()
        english = None
        for a in block.select("a[href]"):
            if a["href"].lower().endswith(".pdf"):
                english = absolute(a["href"], base_url)
                break
        if not title or not english or english in seen or not keep(source, title):
            continue
        seen.add(english)
        t = block.select_one("time[datetime]")
        ref = _REF.search(node_text(block))
        attachments = [english] + [u for lg, u in translations.items() if lg in attach]
        items.append(Item(
            external_id=ref.group(0) if ref else english, url=english, title=title,
            published=local_date((t["datetime"] if t else "")[:10], "en"), doc_type="signal",
            lang="en", attachment_urls=attachments,
            structured={"reference": ref.group(0) if ref else None,
                        "translations": translations or None}))
    return items


def parse_highlights(html, base_url: str, source: SourceConfig) -> list[Item]:
    doc = soup(html)
    items: list[Item] = []
    seen: set[str] = set()
    for a in doc.select("h3.teaser-title a[href]"):
        href = a["href"]
        title = node_text(a)
        if "/news/" not in href or "highlight" not in title.casefold():
            continue
        url = absolute(href, base_url)
        if url in seen or not keep(source, title):
            continue
        seen.add(url)
        card = a.find_parent("article") or a.find_parent("div")
        meta = " ".join(node_text(m) for m in card.select("div.metadata-item")) if card else ""
        items.append(Item(external_id=url, url=url, title=title, published=local_date(meta, "en"),
                          doc_type="safety_update", lang="en"))
    return items


def _dated(block, label: str) -> str:
    """The ``time[datetime]`` of the block's date row whose label starts with ``label`` ("First published",
    "Last updated"), or ""."""
    for row in block.select(".dates-metadata .metadata-row, .metadata-row"):
        name = node_text(row.select_one(".label")) if row.select_one(".label") else node_text(row)
        t = row.select_one("time[datetime]")
        if t is not None and name.casefold().startswith(label.casefold()):
            return t["datetime"]
    return ""


def parse_meetings(html, base_url: str, source: SourceConfig) -> list[Item]:
    doc = soup(html)
    items: list[Item] = []
    seen: set[str] = set()
    for block in doc.select("div.bcl-file[data-ema-document-type]"):
        kind = _MEETING_KIND.get(block.get("data-ema-document-type", ""))
        if kind is None:
            continue
        title = node_text(block.select_one(".file-title"))
        pdf = next((absolute(a["href"], base_url) for a in block.select("a[href]")
                    if a["href"].lower().split("?")[0].endswith("_en.pdf")), None)
        if not title or not pdf or pdf in seen or not keep(source, title):
            continue
        seen.add(pdf)
        t = block.select_one("time[datetime]")
        first = _dated(block, "First published") or (t["datetime"] if t else "")
        updated = _dated(block, "Last updated")
        ref = _REF.search(node_text(block))
        published = local_date(first[:10], "en")
        revised = local_date(updated[:10], "en") if updated else None
        items.append(Item(
            external_id=f"{pdf}#updated-{updated}" if revised else pdf, url=pdf,
            title=f"{title} (updated {revised.day} {revised:%B %Y})" if revised else title,
            published=revised or published, doc_type="safety_update", lang="en", attachment_urls=[pdf],
            structured={"reference": ref.group(0) if ref else None, "kind": kind,
                        "first_published": published.isoformat() if published else None,
                        "updated": revised.isoformat() if revised else None}))
    return items


def meeting_pages(data, today: date) -> list[str]:
    """The pages of the PRAC meetings to read, newest first, from EMA's events file."""
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows or not {"title", "event_url"} <= set(rows[0]):
        raise ParseError("EMA events JSON changed shape")
    pages: dict[str, date] = {}
    for row in rows:
        title = " ".join((row.get("title") or "").split())
        url = (row.get("event_url") or "").strip()
        m = _LAST_DAY.search(title)
        last = local_date(" ".join(m.groups()), "en") if m and title.startswith(_MEETING) else None
        if last is None or not url or not today - timedelta(days=MEETING_DAYS) <= last <= (
                today + timedelta(days=AHEAD_DAYS)):
            continue
        pages[url] = last
    return sorted(pages, key=lambda u: pages[u], reverse=True)


def list_meetings(ctx, source: SourceConfig, events_url: str, today: date | None = None) -> list[Item]:
    """The agendas and minutes on the pages of the recent PRAC meetings. A page that cannot be read is noted
    (``ctx.list_errors``) and the others still count."""
    today = today or date.today()
    f = ctx.get(events_url, accept="application/json")
    if f.status == 304:
        return []
    pages = meeting_pages(f.json(), today)
    if not pages:
        raise ParseError(f"no PRAC meeting of the last {MEETING_DAYS} days in EMA's events file")
    out: list[Item] = []
    seen: set[str] = set()
    failed = 0
    for url in pages:
        try:
            if urlsplit(url).hostname != urlsplit(HOST).hostname:
                raise ParseError(f"not an EMA page: {url}")
            page = ctx.get(url)
            if page.status == 304:
                continue
            for it in parse_meetings(page, page.final_url, source):
                if it.external_id not in seen:
                    seen.add(it.external_id)
                    out.append(it)
        except Exception as exc:  # noqa: BLE001 - one meeting's page never stops the others
            failed += 1
            _note(ctx, f"PRAC meeting page {url}: {type(exc).__name__}: {exc}")
    if not out and not failed:
        raise ParseError(f"no agenda or minutes on the pages of the last {len(pages)} PRAC meetings")
    return out


def _note(ctx, message: str) -> None:
    log.warning("ema-prac: %s", message)
    errors = getattr(ctx, "list_errors", None)
    if errors is not None:
        errors.append(message)


def list_items(ctx, source: SourceConfig) -> list[Item]:
    out: list[Item] = []
    f = ctx.get(source.url)
    if f.status != 304:
        got = parse_signals(f, f.final_url, source)
        require(got or soup(f).select('div[data-ema-document-type="prac-recommendation"]'), f,
                marker="prac-recommendation")
        out.extend(got)
    hl = (source.options or {}).get("highlights_url", COMMITTEE)
    if hl:
        g = ctx.get(hl)
        if g.status != 304:
            out.extend(parse_highlights(g, g.final_url, source))
    events = (source.options or {}).get("events_url", EVENTS)
    if events:
        try:
            out.extend(list_meetings(ctx, source, events))
        except Exception as exc:  # noqa: BLE001 - never fail the signals over the agendas: note it, and go on
            _note(ctx, f"PRAC agendas and minutes not read: {type(exc).__name__}: {exc}")
    return out


def fetch_detail(ctx, source: SourceConfig, item: Item) -> Item:
    if item.url.lower().endswith(".pdf"):
        return item
    return fill_detail(item, ctx.get(item.url), "main", patterns=(".pdf",))


__all__ = ["clean", "fetch_detail", "list_items", "list_meetings", "meeting_pages", "parse_highlights",
           "parse_meetings", "parse_signals"]
