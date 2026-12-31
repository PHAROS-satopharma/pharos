"""TGA's safety alerts and safety updates, read from the mail TGA sends (0124): one mailbox, three sources."""

from __future__ import annotations

import dataclasses
import re
import types
from datetime import date

import pytest

from collectors.core.models import DOC_TYPES
from collectors.core.registry import load_catalogue
from collectors.parsers import email_inbox

SOURCES = {s.id: s for s in load_catalogue()[1]}
FAMILY = ("tga-email", "tga-alerts", "tga-updates")

# Every subject TGA sent from 9 Nov to 23 Dec 2026, exactly as sent, and the source that reads it.
SENT = [
    ("tga-email", "2026-11-09", "Medicine shortages information report for the week commencing Monday, 2 November 2026"),
    ("tga-email", "2026-11-12", "Andrographis recalls: concerns over allergy risk"),
    ("tga-email", "2026-11-16", "Medicine shortages information report for the week commencing Monday, 9 November 2026"),
    ("tga-email", "2026-11-19", "Andrographis recalls: concerns over allergy risk"),
    ("tga-email", "2026-11-23", "Medicine shortages information report for the week commencing Monday, 16 November 2026"),
    ("tga-email", "2026-11-26", "Andrographis recalls: concerns over allergy risk"),
    ("tga-updates", "2026-11-26", "TGA Health Professional Update - 27 November 2026"),
    ("tga-email", "2026-11-30", "Medicine shortages information report for the week commencing Monday, 23 November 2026"),
    ("tga-alerts", "2026-12-01", "Safety alert: Safety warning for people taking finasteride or dutasteride"),
    ("tga-email", "2026-12-01", "Substitution approval extended for Dapsone 25 mg tablet shortage"),
    ("tga-email", "2026-12-04", "Andrographis recalls: concerns over allergy risk"),
    ("tga-email", "2026-12-07", "Medicine shortages information report for the week commencing Monday, 30 November 2026"),
    ("tga-email", "2026-12-10", "Andrographis recalls: concerns over allergy risk"),
    ("tga-email", "2026-12-13", "Product Correction: SERTRALINE-WGR sertraline 50mg tablet blister pack"),
    ("tga-email", "2026-12-14", "Medicine shortages information report for the week commencing Monday, 7 December 2026"),
    ("tga-email", "2026-12-15", "Medicine shortage alert: Substitutions available during shortage of nicorandil tablets"),
    ("tga-alerts", "2026-12-15", "Safety alert: National regulators warn of health risks from IV wellness infusions"),
    ("tga-alerts", "2026-12-18", "Safety advisory: TGA testing finds unapproved peptides do not contain what their labels claim"),
    ("tga-updates", "2026-12-18", "TGA Health Professional Update - 18 December 2026"),
    ("tga-email", "2026-12-21", "Andrographis recalls: concerns over allergy risk"),
    ("tga-email", "2026-12-23", "Product correction: HeartSine samaritan PAD Automated External Defibrillator (AED)"),
    ("tga-email", "2026-12-23", "Medicine shortage alert: Shortages of inhaled mannitol products"),
]


def _rows(sent=SENT):
    return [{"id": f"{n:08d}-0000-0000-0000-000000000000", "received_at": day, "from_addr": "info@tgamail.health.gov.au",
             "subject": subject, "r2_key": None, "text_body": "text", "html_body": None, "processed_at": None}
            for n, (_, day, subject) in enumerate(sent)]


class _Db:
    """The three queries the parser makes, over one mailbox."""

    def __init__(self, rows, on=FAMILY, stored=()):
        self.rows, self.on, self.stored, self.marked = rows, set(on), dict(stored), []

    def fetchall(self, sql, params):
        if sql == email_inbox.SWITCHED_ON:
            return [{"id": i} for i in params["ids"] if i in self.on]
        if sql == email_inbox.STORED:
            return [{"external_id": e} for e, sid in self.stored.items()
                    if sid in params["sids"] and e in params["ids"]]
        assert sql == email_inbox.SQL
        return self.rows if params["sid"] == "tga-email" else []

    def execute(self, sql, params):
        assert sql == email_inbox.MARK
        self.marked += params["ids"]


def _run(db, sid, *, store=True):
    ctx = types.SimpleNamespace(db=db, dry_run=False)
    items = email_inbox.list_items(ctx, SOURCES[sid])
    if store:
        db.stored.update({i.external_id: sid for i in items if i.external_id not in db.stored})
        email_inbox.after_store(ctx, SOURCES[sid], items, {i.external_id for i in items})
    return items


@pytest.mark.parametrize("order", [FAMILY, FAMILY[::-1]])
def test_each_mail_is_read_by_exactly_one_source_whichever_reads_first(order):
    db = _Db(_rows())
    got = {i.title + str(i.published): sid for sid in order for i in _run(db, sid)}
    assert got == {subject + day: sid for sid, day, subject in SENT}
    assert len(db.stored) == len(SENT) and sorted(db.marked) == sorted(r["id"] for r in db.rows)


def test_the_notices_carry_their_kind():
    db = _Db(_rows())
    kinds = {i.title: i.doc_type for sid in FAMILY for i in _run(db, sid)}
    assert kinds["Safety alert: Safety warning for people taking finasteride or dutasteride"] == "safety_alert"
    assert kinds["TGA Health Professional Update - 18 December 2026"] == "safety_update"
    assert kinds["Andrographis recalls: concerns over allergy risk"] == "recall"
    assert kinds["Medicine shortage alert: Shortages of inhaled mannitol products"] == "newsletter"
    assert set(kinds.values()) <= DOC_TYPES


def test_tga_email_never_marks_a_mail_it_hands_over_as_read():
    db = _Db(_rows())
    _run(db, "tga-email")
    waiting = {r["subject"] for r in db.rows if r["id"] not in db.marked}
    assert waiting == {subject for sid, _, subject in SENT if sid != "tga-email"}


def test_a_source_switched_off_loses_no_notice():
    # On Sources a person may switch tga-alerts off: its mail then stays with tga-email.
    db = _Db(_rows(), on={"tga-email", "tga-updates"})
    titles = [i.title for i in _run(db, "tga-email")]
    assert [t for t in titles if t.startswith("Safety a")] == [s for sid, _, s in SENT if sid == "tga-alerts"]
    assert not any("Health Professional Update" in t for t in titles)


def test_no_mail_is_stored_twice_when_a_switch_moves():
    rows = _rows()
    alerts = {f"email:{r['id']}" for r, (sid, _, _) in zip(rows, SENT, strict=True) if sid == "tga-alerts"}
    # stored by tga-email before the change (or while tga-alerts was off): tga-alerts leaves them
    assert _run(_Db(rows, stored=dict.fromkeys(alerts, "tga-email")), "tga-alerts") == []
    # stored by tga-alerts, which was then switched off: tga-email leaves them
    db = _Db(rows, on={"tga-email"}, stored=dict.fromkeys(alerts, "tga-alerts"))
    assert not alerts & {i.external_id for i in _run(db, "tga-email")}


def test_an_alert_opens_on_tgas_own_page_and_no_link_is_followed():
    # The alert of 1 Dec 2026: every link runs through TGA's mail service; one shows the page's own address.
    page = ("https://www.tga.gov.au/safety/safety-monitoring-and-information/safety-alerts/"
            "safety-warning-people-taking-finasteride-or-dutasteride")
    link = "https://tgacomms.health.gov.au/link/id/zzzz{}/page.html"
    row = {**_rows()[8], "html_body": (
        f"<a href='#top'></a><a href='{link.format(1)}'>Click here</a> to view this email. Read more: "
        f"&lt;<a href='{link.format(2)}'>{page}</a>&gt; <a href='{link.format(3)}'>Unsubscribe</a>")}
    (item,) = _run(_Db([row]), "tga-alerts")
    assert item.url == page and item.published == date(2026, 12, 1) and item.attachment_urls == []
    # an advisory whose link shows only words keeps the stored e-mail as its address (Sources opens it)
    row = {**_rows()[17], "html_body": f"<a href='{link.format(4)}'>safety advisory on our website</a>"}
    (item,) = _run(_Db([row]), "tga-alerts")
    assert item.url == item.external_id == f"email:{row['id']}"


@pytest.mark.parametrize("text", ["https://tga.gov.au.example.test/x", "see https://www.tga.gov.au/x", "tga.gov.au/x"])
def test_only_a_whole_address_on_the_regulators_site_counts(text):
    assert email_inbox._printed_address([("https://m.test/1", text)], "tga.gov.au") is None


def test_the_catalogue_reads_no_page_of_tgas_site():
    for sid in FAMILY:
        src = SOURCES[sid]
        assert (src.channel, src.parser, src.schedule, src.enabled) == ("email", "email_inbox", "4h", True), sid
    box = SOURCES["tga-email"].options
    assert box["hand_over"] == {sid: SOURCES[sid].options["subjects"] for sid in FAMILY[1:]}
    for sid in FAMILY[1:]:
        assert SOURCES[sid].options["mailbox"] == "tga-email" and "from_domains" not in SOURCES[sid].options
        re.compile(SOURCES[sid].options["subjects"])


def test_a_mailbox_that_could_not_be_read_is_said_on_all_three(monkeypatch):
    from collectors.core import imap_inbox
    from collectors.run import Runner

    def down(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(imap_inbox, "collect", down)
    runner = types.SimpleNamespace(ctx=None, imap_note={})
    Runner.pull_mail(runner, [dataclasses.replace(SOURCES[sid]) for sid in FAMILY])
    assert runner.imap_note == dict.fromkeys(FAMILY, "imap: OSError: connection refused")
