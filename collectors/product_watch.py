"""The product watch lane's own readers (migration 0117).

    python -m collectors.product_watch        every active ingredient of the watch lane (weekly, with the trials)

An ingredient of the watch lane (``ingredient.lane = 'watch'``) is watched for a product's own people, outside
pharmacovigilance. The authorities, PubMed, Europe PMC and ClinicalTrials.gov are read for it by the same runs as
for every ingredient. Two more places are read here, and what they hold is kept in this lane's own tables
(``watch_search``, ``watch_reference``, ``watch_report``), never as a source of the reports:

- **LiverTox** (the US National Institutes of Health's reference on liver injury from drugs and supplements). Its
  website answers a script with a bot check, so the chapter is read from its PubMed book record instead
  (E-utilities, the library's own interface): PubMed is searched for a book record of LiverTox whose title is one of
  the ingredient's English names, and the record gives the chapter's accession (``NBK548087``), its title and its
  ``ContributionDate``, the day the chapter was last updated. A later day than the one kept is news.
- **FDA adverse event reports for food and supplements** (CAERS, published by openFDA as ``food/event``). The
  reports whose product names carry one of the ingredient's English names are listed, newest first. A report
  number not kept yet is news. A report is a suspicion somebody filed with the FDA, not a proven effect, and
  the message says so.

The first read of a reader for an ingredient is its baseline: what it finds is kept and told to nobody (LiverTox's
update of 2019 and the FDA's hundred old reports are not news). After that, what is new goes on Telegram to the
people subscribed to the ingredient by name, and to nobody else; a message Telegram refuses is tried again by the
next run.

A third reader serves the watched product's posts (migration 0118). Beside a watch ingredient stand its **rival
ingredients** (``watch_rival``): what other products of its kind carry and it does not. A rival is no ingredient of
the watchlist, so nothing else in PHAROS reads anything for it. Here PubMed is asked for the reviews whose title
names it and whose abstract speaks of unwanted effects, entered in the last ``RIVAL_DAYS`` days. Each review is
kept once in ``watch_paper`` with its abstract and waits there for its draft (collectors/watch_drafts.py); this
reader tells nobody anything. A rival's first read is its baseline but for its newest ``RIVAL_FIRST`` reviews, which
are drafted so that its people have something to start from.

The run logs are public: they print counts only, never an ingredient or a request address.
"""

from __future__ import annotations

import html
import logging
import os
import sys
import time
import xml.etree.ElementTree as ET  # the answer of NCBI's own E-utilities, never a page a stranger wrote
from datetime import date, timedelta
from typing import Any, Callable

from collectors.alerts import BRAND, MAX_MESSAGE_CHARS, Notifier, esc, esc_cut, fmt_date
from collectors.faers import OpenFda, OpenFdaError, _quoted

log = logging.getLogger("collectors.product_watch")

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
BOOKSHELF = "https://www.ncbi.nlm.nih.gov/books"
CAERS = "https://api.fda.gov/food/event.json"
NCBI_GAP_S = 0.4              # NCBI asks for at most 3 requests a second without a key
CAERS_PAGE = 100
CAERS_MAX = 1000              # reports read for one ingredient, newest first
MAX_NAMES = 10
RECENT_DAYS = 45              # a first read still tells an update this young: it is news to its people
MAX_LISTED = 10               # reports named in one message; the rest are a count
PUBMED = "https://pubmed.ncbi.nlm.nih.gov"
RIVAL_DAYS = 400              # how far back PubMed is asked for a rival ingredient's reviews, by the day they entered
RIVAL_MAX = 60                # reviews read for one rival ingredient, newest first
RIVAL_LATE_DAYS = 7           # PubMed can list a review some days after the day it took it in
RIVAL_FIRST = 5               # of a first read, the newest that are drafted; the rest is the baseline
# the abstract speaks of an unwanted effect, and the paper is a review of the evidence, not one experiment
HARM = ('("adverse effects"[Subheading] OR adverse[Title/Abstract] OR safety[Title/Abstract] OR '
        'toxicity[Title/Abstract] OR "side effects"[Title/Abstract] OR hepatotoxicity[Title/Abstract] OR '
        '"liver injury"[Title/Abstract])')
REVIEWS = "(systematic review[Publication Type] OR meta-analysis[Publication Type] OR review[Publication Type])"
MONTHS = {m: k for k, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), start=1)}

Get = Callable[[str, dict], Any]          # (address, parameters) -> the decoded answer (JSON) or its text (XML)


# ───────────────────────────── LiverTox, from its PubMed book record ─────────────────────────────
def _phrase(name: str) -> str:
    """A name as a PubMed phrase: nothing in it can close the quotes or open a field."""
    return " ".join(name.replace('"', " ").replace("[", " ").replace("]", " ").split())


def found_ids(answer: Any) -> list[str]:
    """The record numbers of an esearch answer. PubMed can answer HTTP 200 with its error inside the JSON
    (``esearchresult.ERROR``) and no list: that is a failed read, never "nothing found" (a rival ingredient's
    first read would be spent on it, and its whole year of reviews would arrive as new the week after)."""
    result = (answer or {}).get("esearchresult") if isinstance(answer, dict) else None
    if not isinstance(result, dict) or result.get("ERROR") or not isinstance(result.get("idlist"), list):
        raise ValueError("PubMed's search gave an error, not a list")
    return [str(i) for i in result["idlist"]]


def livertox_term(name: str) -> str:
    """The PubMed search for LiverTox's chapter titled ``name``."""
    return f'"{_phrase(name)}"[Title] AND livertox[All Fields] AND pubmed books[filter]'


def parse_livertox(xml_text: str) -> list[dict]:
    """The LiverTox chapters of an efetch answer: ``{"ref", "title", "url", "updated_on"}``. A book record of
    another book, or one without an accession, is left out."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"PubMed's answer is not XML: {exc}") from exc
    out = []
    for doc in root.iter("BookDocument"):
        book = doc.find("Book/BookTitle")
        if book is None or (book.get("book") or "").lower() != "livertox":
            continue
        acc = next((a.text or "" for a in doc.iter("ArticleId") if a.get("IdType") == "bookaccession"), "").strip()
        title = " ".join("".join(doc.find("ArticleTitle").itertext()).split()) if doc.find("ArticleTitle") is not None else ""
        if not acc or not title:
            continue
        out.append({"ref": f"livertox:{acc}", "title": title, "url": f"{BOOKSHELF}/{acc}/",
                    "updated_on": _xml_day(doc.find("ContributionDate"))})
    return out


def _xml_day(node: Any) -> date | None:
    if node is None:
        return None
    try:
        return date(int(node.findtext("Year") or 0), int(node.findtext("Month") or 1), int(node.findtext("Day") or 1))
    except ValueError:
        return None


def read_livertox(get: Get, names: list[str]) -> list[dict]:
    """LiverTox's chapters titled with one of ``names``, each once."""
    found: dict[str, dict] = {}
    key = os.environ.get("NCBI_API_KEY", "").strip()
    common = {"tool": "pharos", **({"api_key": key} if key else {})}
    for name in names[:MAX_NAMES]:
        answer = get(f"{EUTILS}/esearch.fcgi", {"db": "pubmed", "term": livertox_term(name), "retmode": "json",
                                                 **common})
        ids = found_ids(answer)[:20]
        if not ids:
            continue
        xml_text = get(f"{EUTILS}/efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml", **common})
        for chapter in parse_livertox(xml_text):
            found.setdefault(chapter["ref"], chapter)
    return list(found.values())


# ───────────────────────────── FDA food and supplement reports (CAERS) ─────────────────────────────
def caers_search(names: list[str]) -> str:
    """The reports whose product names carry one of ``names`` as a phrase."""
    return " OR ".join(f"products.name_brand:{_quoted(n)}" for n in names[:MAX_NAMES])


def parse_report(rec: dict) -> dict | None:
    number = str(rec.get("report_number") or "").strip()
    if not number:
        return None
    day = str(rec.get("date_created") or "")
    created = None
    if len(day) == 8 and day.isdigit():
        try:
            created = date(int(day[:4]), int(day[4:6]), int(day[6:]))
        except ValueError:
            created = None

    def words(values: Any) -> list[str]:
        out: list[str] = []
        for v in values if isinstance(values, list) else []:
            text = " ".join(str(v or "").split())
            if text and text not in out:
                out.append(text)
        return out

    products = words([(p or {}).get("name_brand") for p in rec.get("products") or [] if isinstance(p, dict)])
    return {"report_number": number, "created_on": created, "products": products,
            "reactions": words(rec.get("reactions")), "outcomes": words(rec.get("outcomes"))}


def read_caers(api: OpenFda, names: list[str]) -> list[dict]:
    """Every report naming the ingredient, newest first (at most CAERS_MAX)."""
    search, out, skip = caers_search(names), [], 0
    while skip < CAERS_MAX:
        body = api.ask(search=search, sort="date_created:desc", limit=str(CAERS_PAGE), skip=str(skip))
        rows = (body or {}).get("results") or []
        out += [r for r in (parse_report(x) for x in rows if isinstance(x, dict)) if r]
        total = int((((body or {}).get("meta") or {}).get("results") or {}).get("total") or 0)
        skip += CAERS_PAGE
        if not rows or skip >= total:
            break
    seen: set[str] = set()
    return [r for r in out if not (r["report_number"] in seen or seen.add(r["report_number"]))]


def report_link(number: str) -> str:
    """The report itself, as openFDA publishes it (there is no page per report)."""
    from urllib.parse import quote

    return f"{CAERS}?search=" + quote(f'report_number:"{number}"')


# ───────────────────────────── a rival ingredient's reviews, from PubMed ─────────────────────────────
def rival_term(names: list[str]) -> str:
    """The PubMed search for the reviews of a rival ingredient's unwanted effects: one of ``names`` in the title."""
    titles = " OR ".join(f'"{_phrase(n)}"[Title]' for n in names[:MAX_NAMES] if _phrase(n))
    return f"({titles}) AND {HARM} AND {REVIEWS}"


def _words(node: Any) -> str:
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _pub_day(article: Any) -> date | None:
    """The day the paper was published: the journal issue's date, else the day it went online."""
    for node in (article.find("Journal/JournalIssue/PubDate"), article.find("ArticleDate")):
        if node is None:
            continue
        year = (node.findtext("Year") or (node.findtext("MedlineDate") or "")[:4]).strip()
        month = (node.findtext("Month") or "1").strip()
        try:
            return date(int(year), MONTHS.get(month[:3].lower()) or int(month), int(node.findtext("Day") or 1))
        except ValueError:
            continue
    return None


def parse_papers(xml_text: str) -> list[dict]:
    """The papers of an efetch answer: ``{"pmid", "title", "journal", "published_on", "entered_on", "kinds",
    "abstract", "url"}``; ``entered_on`` is the day PubMed took the paper in.
    The authors are not kept. A record without a number or a title is left out."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"PubMed's answer is not XML: {exc}") from exc
    out = []
    for record in root.iterfind("PubmedArticle"):
        cit = record.find("MedlineCitation")
        if cit is None:
            continue
        article = cit.find("Article")
        pmid = (cit.findtext("PMID") or "").strip()
        title = _words(article.find("ArticleTitle")) if article is not None else ""
        if not pmid.isdigit() or not title:
            continue
        parts = []
        for node in article.iterfind("Abstract/AbstractText"):
            text = _words(node)
            if text:
                parts.append(f"{node.get('Label')}: {text}" if node.get("Label") else text)
        kinds = [k for k in (_words(n) for n in article.iterfind("PublicationTypeList/PublicationType"))
                 if k and k != "Journal Article"]
        journal = _words(article.find("Journal/ISOAbbreviation")) or _words(article.find("Journal/Title"))
        out.append({"pmid": pmid, "title": title, "journal": journal or None, "published_on": _pub_day(article),
                    "entered_on": _xml_day(record.find("PubmedData/History/PubMedPubDate[@PubStatus='entrez']")),
                    "kinds": kinds, "abstract": "\n".join(parts) or None, "url": f"{PUBMED}/{pmid}/"})
    return out


def read_rival(get: Get, names: list[str]) -> list[dict]:
    """The reviews of a rival ingredient PubMed took in during the last ``RIVAL_DAYS`` days, newest first."""
    key = os.environ.get("NCBI_API_KEY", "").strip()
    common = {"tool": "pharos", **({"api_key": key} if key else {})}
    answer = get(f"{EUTILS}/esearch.fcgi", {"db": "pubmed", "term": rival_term(names), "retmode": "json",
                                             "retmax": str(RIVAL_MAX), "sort": "pub_date", "datetype": "edat",
                                             "reldate": str(RIVAL_DAYS), **common})
    ids = found_ids(answer)[:RIVAL_MAX]
    if not ids:
        return []
    return parse_papers(get(f"{EUTILS}/efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml", **common}))


# ───────────────────────────── the messages ─────────────────────────────
def reference_message(ingredient: str, chapter: dict, before: date | None) -> str:
    was = f" Its update before that: {esc(fmt_date(before))}." if before else ""
    return "\n".join([
        f"<b>{BRAND}</b> · product watch · reference updated",
        f"<b>{esc(ingredient)}</b>",
        f"LiverTox (US National Institutes of Health) updated its page “{esc_cut(chapter['title'], 300)}” on "
        f"{esc(fmt_date(chapter['updated_on']))}.{was}",
        "",
        f'<a href="{html.escape(chapter["url"], quote=True)}">Open the page</a>',
    ])


def _sentence(words: list[str], limit: int) -> str:
    listed = ", ".join(w.capitalize() for w in words[:limit])
    return listed + (f", and {len(words) - limit} more" if len(words) > limit else "")


def _report_head(ingredient: str, n: int, more: bool = False) -> list[str]:
    if more:
        return [f"<b>{BRAND}</b> · product watch · FDA supplement reports (continued)", f"<b>{esc(ingredient)}</b>"]
    return [
        f"<b>{BRAND}</b> · product watch · FDA supplement reports",
        f"<b>{esc(ingredient)}</b>",
        f"{n} new adverse event report{'' if n == 1 else 's'} to the FDA name{'s' if n == 1 else ''} it "
        "(food and supplements, CAERS). A report is a suspicion somebody filed, not a proven effect.",
    ]


def _report_lines(r: dict) -> list[str]:
    head = " · ".join(x for x in (esc(r["report_number"]), esc(fmt_date(r["created_on"])) if r["created_on"] else "",
                                   esc_cut(_sentence(r["outcomes"], 3), 200)) if x)
    lines = ["", f"• {head}"]
    if r["products"]:
        lines.append(f"  {esc_cut(_sentence(r['products'], 2), 300)}")
    if r["reactions"]:
        lines.append(f"  {esc_cut(_sentence(r['reactions'], 8), 500)}")
    lines.append(f'  <a href="{html.escape(report_link(r["report_number"]), quote=True)}">Open the report</a>')
    return lines


def report_parts(ingredient: str, reports: list[dict]) -> list[tuple[str, list[str]]]:
    """The message about the new reports, split on report boundaries so that no part passes Telegram's limit
    (ten reports with long lists of products and reactions do): each part with the report numbers it carries.
    The reports past ``MAX_LISTED`` are a count in the last part, and are told with it."""
    n = len(reports)
    parts: list[tuple[str, list[str]]] = []
    lines, numbers = _report_head(ingredient, n), []
    for r in reports[:MAX_LISTED]:
        entry = _report_lines(r)
        if numbers and len("\n".join(lines + entry)) > MAX_MESSAGE_CHARS:
            parts.append(("\n".join(lines), numbers))
            lines, numbers = _report_head(ingredient, n, more=True), []
        lines += entry
        numbers.append(r["report_number"])
    if n > MAX_LISTED:
        lines += ["", f"… and {n - MAX_LISTED} more."]
        numbers += [r["report_number"] for r in reports[MAX_LISTED:]]
    parts.append(("\n".join(lines), numbers))
    return parts


def reports_message(ingredient: str, reports: list[dict]) -> str:
    """The whole message in one text (short lists; ``report_parts`` is what a run sends)."""
    lines = _report_head(ingredient, len(reports))
    for r in reports[:MAX_LISTED]:
        lines += _report_lines(r)
    if len(reports) > MAX_LISTED:
        lines += ["", f"… and {len(reports) - MAX_LISTED} more."]
    return "\n".join(lines)


# ───────────────────────────── the lane's tables ─────────────────────────────
class State:
    """The lane's own tables over a ``Db`` (migration 0117). tests/test_product_watch.py has its twin in memory;
    tests/test_product_watch_pg.py runs this one on the migrated schema."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def searched(self, ingredient: str, reader: str) -> bool:
        return self.db.fetchone("select 1 as x from watch_search where ingredient_id = %(i)s::uuid and reader = %(r)s",
                                {"i": ingredient, "r": reader}) is not None

    def last_search(self, ingredient: str, reader: str) -> dict | None:
        """The reader's last read for the ingredient: ``{"names", "searched_at"}``; None before its first."""
        return self.db.fetchone(
            "select names, searched_at from watch_search where ingredient_id = %(i)s::uuid and reader = %(r)s",
            {"i": ingredient, "r": reader})

    def mark_searched(self, ingredient: str, reader: str, names: list[str], found: int) -> None:
        self.db.execute(
            """insert into watch_search (ingredient_id, reader, names, found, searched_at)
               values (%(i)s::uuid, %(r)s, %(n)s, %(f)s, now())
               on conflict (ingredient_id, reader) do update
                  set names = excluded.names, found = excluded.found, searched_at = now()""",
            {"i": ingredient, "r": reader, "n": names, "f": found})

    def reference(self, ingredient: str, ref: str) -> dict | None:
        return self.db.fetchone(
            """select ref, title, url, updated_on, told_on from watch_reference
                where ingredient_id = %(i)s::uuid and ref = %(r)s""", {"i": ingredient, "r": ref})

    def save_reference(self, ingredient: str, chapter: dict, told_on: date | None) -> None:
        """Keep the chapter as read now. ``told_on`` is written only when the row is new."""
        self.db.execute(
            """insert into watch_reference (ingredient_id, ref, title, url, updated_on, told_on)
               values (%(i)s::uuid, %(ref)s, %(title)s, %(url)s, %(u)s, %(t)s)
               on conflict (ingredient_id, ref) do update
                  set title = excluded.title, url = excluded.url, updated_on = excluded.updated_on,
                      fetched_at = now()""",
            {"i": ingredient, "ref": chapter["ref"], "title": chapter["title"], "url": chapter["url"],
             "u": chapter["updated_on"], "t": told_on})

    def reference_told(self, ingredient: str, ref: str, day: date | None) -> None:
        self.db.execute("update watch_reference set told_on = %(d)s where ingredient_id = %(i)s::uuid and ref = %(r)s",
                        {"i": ingredient, "r": ref, "d": day})

    def known_reports(self, ingredient: str) -> set[str]:
        rows = self.db.fetchall("select report_number from watch_report where ingredient_id = %(i)s::uuid",
                                {"i": ingredient})
        return {r["report_number"] for r in rows}

    def add_reports(self, ingredient: str, reports: list[dict], *, baseline: bool) -> None:
        for r in reports:
            self.db.execute(
                """insert into watch_report (ingredient_id, report_number, created_on, products, reactions, outcomes,
                                             baseline)
                   values (%(i)s::uuid, %(n)s, %(c)s, %(p)s, %(r)s, %(o)s, %(b)s)
                   on conflict (ingredient_id, report_number) do nothing""",
                {"i": ingredient, "n": r["report_number"], "c": r["created_on"], "p": r["products"],
                 "r": r["reactions"], "o": r["outcomes"], "b": baseline})

    def untold_reports(self, ingredient: str) -> list[dict]:
        return self.db.fetchall(
            """select report_number, created_on, products, reactions, outcomes from watch_report
                where ingredient_id = %(i)s::uuid and not baseline and told_at is null
                order by created_on desc nulls last, report_number desc""", {"i": ingredient})

    def reports_told(self, ingredient: str, numbers: list[str]) -> None:
        self.db.execute(
            """update watch_report set told_at = now()
                where ingredient_id = %(i)s::uuid and report_number = any(%(n)s)""", {"i": ingredient, "n": numbers})

    def rivals(self, ingredient: str) -> list[dict]:
        """The active rival ingredients set beside a watch ingredient (0118); ``first`` until its first read."""
        return self.db.fetchall(
            """select id::text as id, names, first_read_at is null as first, last_read_at from watch_rival
                where ingredient_id = %(i)s::uuid and active order by name_en""", {"i": ingredient})

    def known_papers(self, rival: str) -> set[str]:
        rows = self.db.fetchall("select pmid from watch_paper where rival_id = %(r)s::uuid", {"r": rival})
        return {r["pmid"] for r in rows}

    def add_paper(self, rival: str, paper: dict, *, baseline: bool) -> None:
        self.db.execute(
            """insert into watch_paper (rival_id, pmid, title, journal, published_on, kinds, abstract, url, baseline)
               values (%(r)s::uuid, %(pmid)s, %(title)s, %(journal)s, %(day)s, %(kinds)s, %(abstract)s, %(url)s, %(b)s)
               on conflict (rival_id, pmid) do nothing""",
            {"r": rival, "pmid": paper["pmid"], "title": paper["title"], "journal": paper["journal"],
             "day": paper["published_on"], "kinds": paper["kinds"], "abstract": paper["abstract"],
             "url": paper["url"], "b": baseline})

    def rival_read(self, rival: str) -> None:
        self.db.execute("update watch_rival set first_read_at = coalesce(first_read_at, now()), last_read_at = now() "
                        "where id = %(r)s::uuid", {"r": rival})


# ───────────────────────────── one run ─────────────────────────────
def watch_livertox(state: Any, tell: Callable[[str, str], bool], ingredient: dict, chapters: list[dict],
                   today: date) -> int:
    """Keep the chapters read and tell the updates; how many were told."""
    told = 0
    for chapter in chapters:
        kept = state.reference(ingredient["id"], chapter["ref"])
        day = chapter["updated_on"]
        if kept is None:
            # A chapter seen for the first time is the baseline (its own date counts as told), unless it was
            # updated in the last days: that is news to its people.
            news = day is not None and (today - day) <= timedelta(days=RECENT_DAYS)
            state.save_reference(ingredient["id"], chapter, None if news else day)
            before = None
        else:
            state.save_reference(ingredient["id"], chapter, kept["told_on"])
            before = kept["told_on"]
            # told_on empty: an update a refused message (or nobody subscribed yet) left untold
            news = day is not None and (before is None or day > before)
        if news and tell(ingredient["id"], reference_message(ingredient["inn_en"], chapter, before)):
            state.reference_told(ingredient["id"], chapter["ref"], day)
            told += 1
    state.mark_searched(ingredient["id"], "livertox", ingredient["names"], len(chapters))
    return told


def _day(value: Any) -> date | None:
    return value.date() if hasattr(value, "date") else value


def watch_caers(state: Any, tell: Callable[[str, str], bool], ingredient: dict, reports: list[dict]) -> int:
    """Keep the reports read and tell the new ones; how many reports were told. The first read is the baseline.
    So are, after a name was added to the ingredient, the reports that name finds from before the last read:
    they are old reports found late, not news."""
    last = state.last_search(ingredient["id"], "caers")
    known = state.known_reports(ingredient["id"])
    new = [r for r in reports if r["report_number"] not in known]
    old: list[dict] = []
    if last is None:
        old, new = new, []
    else:
        added = {n.lower() for n in ingredient["names"]} - {n.lower() for n in last.get("names") or []}
        since = _day(last.get("searched_at"))
        if added and since is not None:
            old = [r for r in new if r["created_on"] is None or r["created_on"] < since]
            new = [r for r in new if r not in old]
    state.add_reports(ingredient["id"], old, baseline=True)
    state.add_reports(ingredient["id"], new, baseline=False)
    state.mark_searched(ingredient["id"], "caers", ingredient["names"], len(reports))
    waiting = state.untold_reports(ingredient["id"])       # the new ones, and any a refused message left
    told = 0
    for text, numbers in (report_parts(ingredient["inn_en"], waiting) if waiting else []):
        if not tell(ingredient["id"], text):
            break                                          # this part and the ones after it wait for the next run
        state.reports_told(ingredient["id"], numbers)
        told += len(numbers)
    return told


def keep_rival(state: Any, rival: dict, papers: list[dict]) -> int:
    """Keep the reviews not kept yet; how many of them wait for a draft. A first read leaves all but its newest
    ``RIVAL_FIRST`` as the baseline; a later one leaves what PubMed took in before the last read (an old review
    that only now came into the list, or was found by a name added)."""
    last = rival.get("last_read_at")
    since = last.date() - timedelta(days=RIVAL_LATE_DAYS) if last else date.min
    known = state.known_papers(rival["id"])
    new = sorted((p for p in papers if p["pmid"] not in known),
                 key=lambda p: (p["published_on"] or date.min, int(p["pmid"])), reverse=True)
    waiting = 0
    for k, paper in enumerate(new):
        if rival["first"]:
            baseline = k >= RIVAL_FIRST
        else:
            baseline = (paper.get("entered_on") or date.min) < since
        state.add_paper(rival["id"], paper, baseline=baseline)
        waiting += not baseline
    state.rival_read(rival["id"])
    return waiting


def run(store: Any, state: Any, notifier: Notifier, *, get: Get, api: OpenFda,
        today: date | None = None) -> tuple[str, bool]:
    """Read every place for every watch ingredient: what was done, in words (counts only), and whether at least
    one read answered (false when every read failed: the run then shows red)."""
    today = today or date.today()
    names = store.watch_names("en")
    ids = {r["inn_en"]: str(r["id"]) for r in store.active_ingredients() if r.get("lane") == "watch"}
    ingredients = [{"id": ids[n], "inn_en": n, "names": names[n]} for n in sorted(names) if n in ids]
    if not ingredients:
        return "no ingredient in the product watch lane", True

    def tell(ingredient_id: str, text: str) -> bool:
        return notifier.watch_message(ingredient_id, text) > 0

    updates = reports = failed = reads = rivals = reviews = 0
    for ing in ingredients:
        reads += 2
        try:
            updates += watch_livertox(state, tell, ing, read_livertox(get, ing["names"]), today)
        except Exception as exc:      # one reader never stops the other, nor the next ingredient
            failed += 1
            log.warning("Product watch: a LiverTox read failed (%s)", type(exc).__name__)
        try:
            reports += watch_caers(state, tell, ing, read_caers(api, ing["names"]))
        except Exception as exc:
            failed += 1
            log.warning("Product watch: an FDA reports read failed (%s)",
                        f"HTTP {exc.status}" if isinstance(exc, OpenFdaError) else type(exc).__name__)
        try:
            beside = state.rivals(ing["id"])
        except Exception as exc:
            beside = []
            reads += 1
            failed += 1
            log.warning("Product watch: the rival ingredients could not be listed (%s)", type(exc).__name__)
        for rival in beside:
            reads += 1
            rivals += 1
            try:
                reviews += keep_rival(state, rival, read_rival(get, rival["names"]))
            except Exception as exc:
                failed += 1
                log.warning("Product watch: a rival ingredient's read failed (%s)", type(exc).__name__)
    n = len(ingredients)
    words = (f"{n} product watch ingredient{'' if n == 1 else 's'} read, {updates} reference update"
             f"{'' if updates == 1 else 's'} told, {reports} FDA report{'' if reports == 1 else 's'} told"
             + (f", {rivals} rival ingredient{'' if rivals == 1 else 's'} read, {reviews} review"
                f"{'' if reviews == 1 else 's'} kept for a draft" if rivals else "")
             + (f", {failed} read{'' if failed == 1 else 's'} to try again" if failed else ""))
    return words, failed < reads


def _http_get(client: Any) -> Get:
    """The real getter over an ``httpx.Client``: paced for NCBI, asked again after 429 or a server error."""
    import httpx

    last = [0.0]

    def get(url: str, params: dict) -> Any:
        for attempt in range(3):
            wait = NCBI_GAP_S - (time.monotonic() - last[0])
            if wait > 0:
                time.sleep(wait)
            last[0] = time.monotonic()
            try:
                res = client.get(url, params=params)
                if res.status_code == 429 or res.status_code >= 500:
                    raise httpx.TransportError(f"HTTP {res.status_code}")
                res.raise_for_status()
                return res.json() if params.get("retmode") == "json" else res.text
            except httpx.TransportError:
                if attempt == 2:
                    raise
                time.sleep(10 * (attempt + 1))
        raise AssertionError("unreachable")

    return get


def _caers_getter(client: Any) -> Callable[[dict], tuple[int, Any]]:
    import httpx

    def get(params: dict) -> tuple[int, Any]:
        try:
            res = client.get(CAERS, params=params)
        except httpx.TransportError:
            return 0, None
        try:
            return res.status_code, res.json()
        except ValueError:
            return res.status_code, None

    return get


def main(argv: list[str] | None = None) -> int:
    import argparse

    argparse.ArgumentParser(prog="python -m collectors.product_watch",
                            description=__doc__.split("\n\n")[0]).parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    import httpx

    from collectors.core.context import install_log_redaction
    from collectors.core.db import Db
    from collectors.core.store import Store

    install_log_redaction()   # the request addresses carry the names and the keys: never printed
    db = Db()
    try:
        store = Store(db)
        notifier = Notifier(store, store.settings())
        key = os.environ.get("OPENFDA_API_KEY", "").strip() or None
        with httpx.Client(timeout=60, headers={"User-Agent": "PHAROS product watch (Sato Pharma)"}) as client:
            words, ok = run(store, State(db), notifier, get=_http_get(client),
                            api=OpenFda(_caers_getter(client), key))
    finally:
        db.close()
    print("product watch:", words)
    return 0 if ok else 1     # every read failed (an interface is down or changed): the run shows red on Actions


if __name__ == "__main__":
    sys.exit(main())
