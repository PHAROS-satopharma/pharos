"""PHAROS — Swissmedic (Switzerland): letters to health professionals (DHPC / HPC) and site news.

Swissmedic replaced its whole website on 1 Dec 2026 and every older address answers 404. The new pages
draw their lists by script from ``/.rest/…``, which the site's robots.txt asks automated readers to leave
alone, so PHAROS reads what Swissmedic publishes as files instead (checked 23 Dec 2026).

``swissmedic-hpc`` — ``/de/product-safety/pharmacovigilance/dhpc.html`` links one Excel list of every
DHPC/HPC since 2024 (``a[href$=".xlsx"]``, a new address each time it changes). One row per letter: date,
active substance, authorisation numbers, then the German, French and Italian titles, each cell linked to
the letter's page in that language. Each language is one item; a title that is not published in a language
has an empty cell.

``page: updates`` — ``swissmedic-updates``, ``/en/sitemap.xml``, the page list robots.txt points to: the
pages of the sections in ``SECTIONS``, newest change first. The sitemap has no title or date, so both come
from the page itself, and a page that carries an old date (an old notice edited later) is history.

Page of a letter or notice: ``main``, ``h1``, ``span.hero-news__subline``, ``time[datetime]`` (dd.mm.yyyy),
originals ``/dam/…pdf``.

Options:

* ``page`` — ``updates`` for the sitemap; otherwise the letters list.
* ``new_from`` — letters dated earlier are left out, and pages dated earlier are history: PHAROS holds them
  under their addresses on the old site.
* ``modified_from`` — updates only: sitemap entries last changed earlier are left out (the old site's pages,
  all loaded into the new one early on 3 Dec 2026).
* ``also`` — updates only: pages read although they were last changed before ``modified_from``.
* ``include_keywords`` / ``exclude_keywords`` — letters only.
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime

from collectors.parsers._html_util import absolute, clean, fill_detail, keep, local_date, node_text
from collectors.parsers.base import Item, ParseError, SourceConfig, soup

_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_LANGS = ("de", "fr", "it")
# path under /en/ → doc_type; only the pages directly under each (an e-paper copy sits one level deeper)
SECTIONS = {
    "product-safety/pharmacovigilance/dhpc": "dhpc",
    "product-safety/pharmacovigilance/vigilance-news": "newsletter",
    "product-safety/pharmacovigilance/pharmacovigilance-spotlight": "newsletter",
    "product-safety/medicines-market-surveillance/batch-recalls-human-medicines": "recall",
    "product-safety/medicines-market-surveillance/out-of-stock-human-medicines": "other",
    "news-reference/all-announcements": "other",
}
_SECTION = re.compile(r"^https://www\.swissmedic\.ch/en/(" + "|".join(SECTIONS) + r")/[^/]+$")

_PAGE = re.compile(r"^https://www\.swissmedic\.ch/(de|fr|it|en)/")


def doc_type_for(title: str) -> str:
    t = title.lstrip().upper()
    if t.startswith("DHPC"):
        return "dhpc"
    if t.startswith("HPC"):
        return "safety_update"
    return "safety_alert"


def update_type(title: str, url: str) -> str:
    """doc_type of a page found in the sitemap."""
    m = _SECTION.match(url)
    kind = SECTIONS[m.group(1)] if m else "other"
    t = title.lstrip().upper()
    if t.startswith("DHPC"):
        return "dhpc"
    if t.startswith("HPC") or kind == "dhpc":
        return "safety_update"
    return kind


def is_updates(source: SourceConfig) -> bool:
    return str((source.options or {}).get("page", "")).lower() == "updates"


def new_from(source: SourceConfig) -> date | None:
    value = (source.options or {}).get("new_from")
    return date.fromisoformat(str(value)) if value else None


def page_url(url: str) -> str:
    """The files name pages without ``.html``; without it, a name with a full stop in it does not open."""
    on_site = _PAGE.match(url)
    return url + ".html" if on_site and not url.endswith(".html") else url


def parse_letters(content: bytes, base_url: str, source: SourceConfig) -> list[Item]:
    """Every letter of the Excel list, one item per language it is published in."""
    from openpyxl import load_workbook

    try:
        sheet = load_workbook(io.BytesIO(content)).worksheets[0]
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many kinds for a file that is not a workbook
        raise ParseError(f"Swissmedic's list of letters does not open: {type(exc).__name__}: {exc}") from exc
    since = new_from(source)
    items: list[Item] = []
    cols: dict[str, int] = {}
    letters = 0
    for row in sheet.iter_rows():
        text = [clean(str(c.value)) if c.value is not None else "" for c in row]
        if not cols:
            if text and text[0].lower().startswith("datum"):
                heads = [t.lower() for t in text]
                for key, word in (("substance", "wirkstoff"), ("de", "titel"), ("fr", "titre"),
                                  ("it", "titolo")):
                    cols[key] = next((i for i, h in enumerate(heads) if h.startswith(word)), -1)
                if min(cols.values()) < 0:
                    raise ParseError(f"Swissmedic's list of letters changed its columns: {heads}")
            continue
        value = row[0].value
        published = value.date() if isinstance(value, datetime) else local_date(text[0], "de")
        substance = text[cols["substance"]]
        for lang in _LANGS:
            cell = row[cols[lang]]
            title = text[cols[lang]]
            if not title:
                continue
            letters += 1
            if since and published and published < since:
                continue
            if not keep(source, title, substance):
                continue
            link = cell.hyperlink.target if cell.hyperlink else None
            url = page_url(absolute(link, base_url)) if link else base_url
            # a letter without a page of its own (a link to another site, or none) is known by date and title
            ext = url if link and _PAGE.match(url) else f"{url}#{text[0][:10]}/{lang}/{title}"
            items.append(Item(
                external_id=ext, url=url, title=title, published=published, doc_type=doc_type_for(title),
                lang=lang, body_text=substance or None, structured={"active_substance": substance or None}))
    if not letters:
        raise ParseError("no letters recognised in Swissmedic's list")
    return items


def parse_sitemap(content: bytes, source: SourceConfig) -> list[Item]:
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ParseError(f"Swissmedic's sitemap does not open: {exc}") from exc
    options = source.options or {}
    since = options.get("modified_from")
    since = datetime.fromisoformat(str(since)) if since else None
    also = set(options.get("also") or [])
    found: list[tuple[datetime | None, str]] = []
    sections = 0
    for node in root.iter(f"{_NS}url"):
        loc = clean(node.findtext(f"{_NS}loc"))
        if not _SECTION.match(loc):
            continue
        sections += 1
        stamp = clean(node.findtext(f"{_NS}lastmod"))
        modified = datetime.fromisoformat(stamp) if stamp else None
        if since and modified and modified < since and loc not in also:
            continue
        found.append((modified, loc))
    if not sections:
        raise ParseError("no news pages recognised in Swissmedic's sitemap")
    found.sort(key=lambda f: f[0].timestamp() if f[0] else float("inf"), reverse=True)
    items = []
    for _, loc in found:
        slug = loc.rsplit("/", 1)[1]
        # title and date are on the page (fetch_detail); until it is read, the address is all there is
        items.append(Item(external_id=page_url(loc), url=page_url(loc), title=slug.replace("-", " "),
                          published=None, doc_type=update_type(slug, loc), lang="en"))
    return items


def list_items(ctx, source: SourceConfig) -> list[Item]:
    f = ctx.get(source.url)
    if f.status == 304:
        return []
    if is_updates(source):
        return parse_sitemap(f.content, source)
    link = next((a["href"] for a in soup(f).select('a[href*=".xlsx"]') if "dhpc" in a["href"].lower()), None)
    if link is None:
        raise ParseError(f"no Excel list of letters at {f.final_url}")
    # its address changes with its content, so an unchanged list is fetched only when the page changed
    book = ctx.get(absolute(link, f.final_url))
    if book.status == 304:
        return []
    return parse_letters(book.content, f.final_url, source)


def fetch_detail(ctx, source: SourceConfig, item: Item) -> Item:
    f = ctx.get(item.url)
    if f.status == 200:
        doc = soup(f)
        if is_updates(source):
            title = node_text(doc.select_one("main h1"))
            if not title:
                raise ParseError(f"no title at {f.final_url}")
            item.title = title
            item.doc_type = update_type(title, item.url.removesuffix(".html"))
            subject = node_text(doc.select_one("main .hero-news__subline"))
            item.structured = {"subject": subject or None}
        stamp = doc.select_one("main time[datetime]")
        if item.published is None and stamp is not None:   # the sitemap has no dates; the list has misprints
            item.published = local_date(stamp["datetime"], "de")
        since = new_from(source)
        if since and item.published and item.published < since:
            item.structured = {**(item.structured or {}), "before_move": True}
    return fill_detail(item, f, "main", patterns=(".pdf",))


def is_history(item: Item) -> bool:
    """A page dated before the site moved: PHAROS read it on the old site, so it never alerts again."""
    return bool((item.structured or {}).get("before_move"))
