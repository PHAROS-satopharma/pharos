"""The product watch lane's own readers (collectors/product_watch.py, migration 0117): LiverTox from its PubMed
book record and the FDA's food and supplement reports. Nothing here reaches a website or Telegram: the answers
are the real ones saved under tests/fixtures/product_watch (23 Dec 2026), and Telegram is a stub."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from collectors import product_watch as pw
from collectors.alerts import Notifier
from collectors.core.memstore import MemoryStore
from collectors.faers import OpenFda
from collectors.matching import Term

FIXTURES = Path(__file__).parent / "fixtures" / "product_watch"
LIVERTOX_XML = (FIXTURES / "livertox-efetch-31643417.xml").read_text(encoding="utf-8")
CAERS_PAGE = json.loads((FIXTURES / "caers-garcinia-newest-3.json").read_text(encoding="utf-8"))
TODAY = date(2026, 12, 23)
GARCINIA = {"id": "ing-w", "inn_en": "Garcinia cambogia", "names": ["Garcinia cambogia", "hydroxycitric acid"]}


@pytest.fixture(autouse=True)
def no_real_token(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.delenv("NCBI_API_KEY", raising=False)


class MemoryState:
    """The twin of product_watch.State, in memory."""

    def __init__(self) -> None:
        self.search: dict[tuple[str, str], dict] = {}
        self.refs: dict[tuple[str, str], dict] = {}
        self.reports: dict[tuple[str, str], dict] = {}

    def searched(self, ingredient, reader):
        return (ingredient, reader) in self.search

    def mark_searched(self, ingredient, reader, names, found):
        self.search[(ingredient, reader)] = {"names": names, "found": found}

    def reference(self, ingredient, ref):
        return self.refs.get((ingredient, ref))

    def save_reference(self, ingredient, chapter, told_on):
        row = self.refs.get((ingredient, chapter["ref"]))
        if row is None:
            self.refs[(ingredient, chapter["ref"])] = {**chapter, "told_on": told_on}
        else:
            row.update(title=chapter["title"], url=chapter["url"], updated_on=chapter["updated_on"])

    def reference_told(self, ingredient, ref, day):
        self.refs[(ingredient, ref)]["told_on"] = day

    def known_reports(self, ingredient):
        return {n for (i, n) in self.reports if i == ingredient}

    def add_reports(self, ingredient, reports, *, baseline):
        for r in reports:
            self.reports.setdefault((ingredient, r["report_number"]), {**r, "baseline": baseline, "told_at": None})

    def untold_reports(self, ingredient):
        rows = [r for (i, _), r in self.reports.items() if i == ingredient and not r["baseline"] and not r["told_at"]]
        return sorted(rows, key=lambda r: (r["created_on"] or date.min, r["report_number"]), reverse=True)

    def reports_told(self, ingredient, numbers):
        for n in numbers:
            self.reports[(ingredient, n)]["told_at"] = "now"


class Teller:
    """What the readers would send, and whether Telegram takes it."""

    def __init__(self, ok: bool = True) -> None:
        self.ok, self.sent = ok, []

    def __call__(self, ingredient_id: str, text: str) -> bool:
        self.sent.append((ingredient_id, text))
        return self.ok


# ───────────────────────────── LiverTox ─────────────────────────────
def test_the_chapter_is_read_from_its_real_pubmed_book_record():
    assert pw.parse_livertox(LIVERTOX_XML) == [{
        "ref": "livertox:NBK548087", "title": "Garcinia Cambogia",
        "url": "https://www.ncbi.nlm.nih.gov/books/NBK548087/", "updated_on": date(2019, 2, 13)}]


def test_a_record_of_another_book_or_without_an_accession_is_left_out():
    other = LIVERTOX_XML.replace('book="livertox"', 'book="statpearls"')
    assert pw.parse_livertox(other) == []
    assert pw.parse_livertox(LIVERTOX_XML.replace('IdType="bookaccession"', 'IdType="other"')) == []
    with pytest.raises(ValueError):
        pw.parse_livertox("<html>Checking your browser</html><p>")


def test_the_search_asks_for_a_livertox_book_record_by_title():
    assert pw.livertox_term('Garcinia "cambogia" [x]') == (
        '"Garcinia cambogia x"[Title] AND livertox[All Fields] AND pubmed books[filter]')


def test_each_name_is_searched_and_a_chapter_found_twice_is_one():
    asked = []

    def get(url, params):
        asked.append((url.rsplit("/", 1)[-1], params.get("term") or params.get("id")))
        if "esearch" in url:
            return {"esearchresult": {"idlist": ["31643417"] if "Garcinia" in params["term"] else []}}
        return LIVERTOX_XML

    found = pw.read_livertox(get, ["Garcinia cambogia", "hydroxycitric acid", "Garcinia gummi-gutta"])
    assert [c["ref"] for c in found] == ["livertox:NBK548087"]
    assert [a for a, _ in asked] == ["esearch.fcgi", "efetch.fcgi", "esearch.fcgi", "esearch.fcgi", "efetch.fcgi"]


def test_the_first_read_is_the_baseline_and_a_later_update_is_told_once():
    state, tell = MemoryState(), Teller()
    old = pw.parse_livertox(LIVERTOX_XML)
    assert pw.watch_livertox(state, tell, GARCINIA, old, TODAY) == 0       # updated in 2019: not news
    assert tell.sent == [] and state.refs[("ing-w", "livertox:NBK548087")]["told_on"] == date(2019, 2, 13)
    assert pw.watch_livertox(state, tell, GARCINIA, old, TODAY) == 0       # unchanged: silent
    new = [{**old[0], "updated_on": date(2027, 1, 20)}]
    assert pw.watch_livertox(state, tell, GARCINIA, new, date(2027, 1, 27)) == 1
    (who, text), = tell.sent
    assert who == "ing-w" and text.startswith("<b>PHAROS</b> · product watch · reference updated")
    assert "<b>Garcinia cambogia</b>" in text and "updated its page “Garcinia Cambogia” on 20 Jan 2027." in text
    assert "Its update before that: 13 Feb 2019." in text
    assert '<a href="https://www.ncbi.nlm.nih.gov/books/NBK548087/">Open the page</a>' in text
    assert pw.watch_livertox(state, tell, GARCINIA, new, date(2027, 2, 3)) == 0 and len(tell.sent) == 1


def test_an_update_telegram_refused_is_told_by_the_next_run():
    state = MemoryState()
    old = pw.parse_livertox(LIVERTOX_XML)
    pw.watch_livertox(state, Teller(), GARCINIA, old, TODAY)
    new = [{**old[0], "updated_on": date(2027, 1, 20)}]
    refused = Teller(ok=False)
    assert pw.watch_livertox(state, refused, GARCINIA, new, date(2027, 1, 27)) == 0 and len(refused.sent) == 1
    assert state.refs[("ing-w", "livertox:NBK548087")]["told_on"] == date(2019, 2, 13)    # still owed
    again = Teller()
    assert pw.watch_livertox(state, again, GARCINIA, new, date(2027, 2, 3)) == 1


def test_a_chapter_first_seen_days_after_its_update_is_news():
    state, tell = MemoryState(), Teller()
    fresh = [{**pw.parse_livertox(LIVERTOX_XML)[0], "updated_on": date(2026, 12, 1)}]
    assert pw.watch_livertox(state, tell, GARCINIA, fresh, TODAY) == 1
    assert "Its update before that" not in tell.sent[0][1]


# ───────────────────────────── FDA food and supplement reports ─────────────────────────────
def test_a_real_report_is_kept_as_published_without_the_person():
    newest = pw.parse_report(CAERS_PAGE["results"][0])
    assert newest == {
        "report_number": "2023-CFS-000093", "created_on": date(2023, 1, 5),
        "products": ["D-LETE WITH CITRUS AURANTIUM D-LETE WITH GARCINIA CAMBOGIA"],
        "reactions": ["BLOOD PRESSURE INCREASED", "HEADACHE", "INFLUENZA LIKE ILLNESS", "MALAISE", "NAUSEA"],
        "outcomes": ["Life Threatening"]}
    assert "consumer" not in newest                                  # no age, no sex
    assert pw.parse_report({"report_number": " "}) is None
    assert pw.parse_report({"report_number": "X-1", "date_created": "20231345"})["created_on"] is None


def test_the_search_is_the_names_as_phrases_in_the_product_names():
    assert pw.caers_search(["Garcinia cambogia", 'hydroxy"citric" acid']) == (
        'products.name_brand:"Garcinia cambogia" OR products.name_brand:"hydroxy citric acid"')


def test_every_page_is_read_and_a_report_listed_twice_is_one():
    rows = CAERS_PAGE["results"]
    pages = {"0": {"meta": {"results": {"total": 102}}, "results": rows},
             "100": {"meta": {"results": {"total": 102}}, "results": rows[:1]}}
    asked = []

    def get(params):
        asked.append(params)
        return 200, pages[params["skip"]]

    api = OpenFda(get, None, sleep=lambda s: None, clock=lambda: 0.0)
    got = pw.read_caers(api, GARCINIA["names"])
    assert [r["report_number"] for r in got] == [r["report_number"] for r in rows]
    assert [p["skip"] for p in asked] == ["0", "100"] and asked[0]["sort"] == "date_created:desc"
    none = OpenFda(lambda p: (404, {"error": {"code": "NOT_FOUND"}}), None, sleep=lambda s: None, clock=lambda: 0.0)
    assert pw.read_caers(none, GARCINIA["names"]) == []              # openFDA's "No matches found" is a zero


def test_the_first_reports_are_the_baseline_and_a_new_one_is_told_once():
    state, tell = MemoryState(), Teller()
    old = [pw.parse_report(r) for r in CAERS_PAGE["results"]]
    assert pw.watch_caers(state, tell, GARCINIA, old) == 0 and tell.sent == []
    assert all(r["baseline"] for r in state.reports.values())
    new = {"report_number": "2027-CFS-000007", "created_on": date(2027, 1, 9), "products": ["SLIM X GARCINIA"],
           "reactions": ["ALANINE AMINOTRANSFERASE INCREASED", "JAUNDICE"], "outcomes": ["Hospitalization"]}
    assert pw.watch_caers(state, tell, GARCINIA, [new, *old]) == 1
    (_, text), = tell.sent
    assert text.startswith("<b>PHAROS</b> · product watch · FDA supplement reports")
    assert "1 new adverse event report to the FDA names it" in text
    assert "A report is a suspicion somebody filed, not a proven effect." in text
    assert "• 2027-CFS-000007 · 9 Jan 2027 · Hospitalization" in text
    assert "Slim x garcinia" in text and "Alanine aminotransferase increased, Jaundice" in text
    assert "report_number%3A%222027-CFS-000007%22" in text
    assert "2023-CFS-000093" not in text                                  # the baseline is never told
    assert pw.watch_caers(state, tell, GARCINIA, [new, *old]) == 0 and len(tell.sent) == 1


def test_reports_telegram_refused_wait_for_the_next_run_with_the_newer_ones():
    state = MemoryState()
    pw.watch_caers(state, Teller(), GARCINIA, [])                         # the first read found none
    one = {"report_number": "A-1", "created_on": date(2027, 1, 1), "products": [], "reactions": [], "outcomes": []}
    two = {"report_number": "A-2", "created_on": date(2027, 2, 1), "products": [], "reactions": [], "outcomes": []}
    assert pw.watch_caers(state, Teller(ok=False), GARCINIA, [one]) == 0
    tell = Teller()
    assert pw.watch_caers(state, tell, GARCINIA, [two, one]) == 2
    assert "2 new adverse event reports to the FDA name it" in tell.sent[0][1]
    assert tell.sent[0][1].index("A-2") < tell.sent[0][1].index("A-1")     # newest first


def test_a_long_list_names_ten_reports_and_counts_the_rest():
    reports = [{"report_number": f"R-{k:02d}", "created_on": None, "products": [], "reactions": [], "outcomes": []}
               for k in range(13)]
    text = pw.reports_message("Garcinia cambogia", reports)
    assert text.count("Open the report") == 10 and text.endswith("… and 3 more.")
    assert len(text) < 4000                                               # one Telegram message


# ───────────────────────────── a whole run ─────────────────────────────
def lane_store() -> MemoryStore:
    """Garcinia in the watch lane and lornoxicam in pharmacovigilance; the owner subscribed to Garcinia by name, the
    QPPV to every ingredient."""
    s = MemoryStore()
    s.ingredient["ing-w"] = {"inn_en": "Garcinia cambogia", "active": True, "lane": "watch"}
    s.ingredient["ing-1"] = {"inn_en": "lornoxicam", "active": True}
    s.terms += [Term(id="t1", term="Garcinia cambogia", lang="en", mode="stem", exclusions=(), ingredient_id="ing-w",
                     kind="inn"),
                Term(id="t2", term="hydroxycitric acid", lang="en", mode="stem", exclusions=(), ingredient_id="ing-w",
                     kind="synonym"),
                Term(id="t3", term="lornoxicam", lang="en", mode="stem", exclusions=(), ingredient_id="ing-1",
                     kind="inn")]
    for pid, name, chat in (("owner", "The Owner", 111), ("qppv", "The QPPV", 222)):
        s.person[pid] = {"id": pid, "full_name": name, "telegram_chat_id": chat, "role": "admin", "active": True}
    s.subscription += [{"person_id": "owner", "kind": "ingredient", "ingredient_id": "ing-w"},
                       {"person_id": "qppv", "kind": "ingredient", "ingredient_id": None}]
    return s


def test_only_the_watch_lane_is_read_and_only_its_subscriber_is_told():
    s, state = lane_store(), MemoryState()
    assert s.watch_names("en") == {"Garcinia cambogia": ["Garcinia cambogia", "hydroxycitric acid"]}
    searched = []

    def get(url, params):
        if "esearch" in url:
            searched.append(params["term"])
            return {"esearchresult": {"idlist": ["31643417"]}}
        return LIVERTOX_XML.replace("<Year>2019</Year><Month>2</Month><Day>13</Day>",
                                    "<Year>2026</Year><Month>12</Month><Day>20</Day>")

    api = OpenFda(lambda p: (200, CAERS_PAGE | {"meta": {"results": {"total": 3}}}), None, sleep=lambda x: None,
                  clock=lambda: 0.0)
    notifier = Notifier(s, s.settings())                               # a dry run: no token
    words, ok = pw.run(s, state, notifier, get=get, api=api, today=TODAY)
    assert ok and words == "1 product watch ingredient read, 1 reference update told, 0 FDA reports told"
    assert all("lornoxicam" not in term for term in searched)          # pharmacovigilance's ingredient is not read
    rows = s.notification
    assert [(r["person_id"], r["kind"], r["issue_id"]) for r in rows] == [("owner", "immediate", None)]
    assert "updated its page “Garcinia Cambogia” on 20 Dec 2026." in rows[0]["summary"]
    assert "Garcinia" not in words                                     # the log names no ingredient


def test_a_run_with_no_watch_ingredient_reads_nothing():
    s = lane_store()
    s.ingredient["ing-w"]["lane"] = "pv"

    def never(*a, **k):
        raise AssertionError("nothing is read when the lane is empty")

    words, ok = pw.run(s, MemoryState(), Notifier(s, s.settings()), get=never, api=OpenFda(never, None))
    assert ok and words == "no ingredient in the product watch lane"


def test_a_reader_that_fails_never_stops_the_other_and_all_failing_is_red(caplog):
    s = lane_store()

    def broken(url, params):
        raise RuntimeError("Garcinia cambogia must not be printed")

    api = OpenFda(lambda p: (200, {"meta": {"results": {"total": 0}}, "results": []}), None, sleep=lambda x: None,
                  clock=lambda: 0.0)
    words, ok = pw.run(s, MemoryState(), Notifier(s, s.settings()), get=broken, api=api, today=TODAY)
    assert ok and words.endswith("0 FDA reports told, 1 read to try again")
    down = OpenFda(lambda p: (400, {"error": {"code": "BAD"}}), None, sleep=lambda x: None, clock=lambda: 0.0)
    words, ok = pw.run(s, MemoryState(), Notifier(s, s.settings()), get=broken, api=down, today=TODAY)
    assert not ok and words.endswith("2 reads to try again")
    assert "Garcinia" not in caplog.text                               # the public log names no ingredient
