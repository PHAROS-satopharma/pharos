"""Telegram alerts. Nothing here can reach Telegram: the client is a stub, and every dry-run test uses a
stub that fails the test if it is called at all."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from collectors.alerts import Notifier, is_dry_run
from collectors.core.memstore import MemoryStore

CAIRO = ZoneInfo("Africa/Cairo")


class ExplodingTelegram:
    def send_message(self, *a, **k):
        raise AssertionError("Telegram must not be called in a dry run")

    send_document = send_message


class RecordingTelegram:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []
        self.documents: list[tuple[int, dict]] = []

    def send_message(self, chat_id: int, text: str) -> int:
        self.messages.append((chat_id, text))
        return 1000 + len(self.messages)

    def send_document(self, chat_id: int, **doc) -> int:
        self.documents.append((chat_id, doc))
        return 2000 + len(self.documents)


@pytest.fixture(autouse=True)
def no_real_token(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("DRY_RUN", raising=False)


def store_with_issue(*, class_only: bool = False, is_backfill: bool = False) -> tuple[MemoryStore, str]:
    s = MemoryStore()
    s.upsert_regulator({"id": "BFARM", "country_code": "DE", "country_name": "Germany",
                        "name": "BfArM", "languages": ["de"], "homepage": None})
    s.source["bfarm-rhb"] = {"id": "bfarm-rhb", "regulator_id": "BFARM", "origin": "catalogue"}
    s.ingredient["ing-1"] = {"inn_en": "lornoxicam", "active": True}
    did = s.insert_document({"source_id": "bfarm-rhb", "external_id": "x", "lang": "de",
                             "url": "https://www.bfarm.de/x.html?a=1&b=2",
                             "title_orig": "Rote-Hand-Brief zu Xefo <8 mg> & Lornoxicam",
                             "doc_type": "dhpc", "published_date": date(2026, 10, 30),
                             "structured": None, "is_backfill": is_backfill})
    iid = s.create_issue(doc_type="dhpc", title="Rote-Hand-Brief zu Xefo", anchor_document_id=did,
                         first_date=date(2026, 10, 30), class_only=class_only, is_backfill=is_backfill)
    s.link_document(iid, did, link="anchor", method="auto", score=None)
    if not class_only:
        s.add_issue_ingredients(iid, ["ing-1"])
    for pid, name, chat, role in (("p1", "Reviewer One", 111, "reviewer"),
                                  ("p2", "Admin Two", 222, "admin"),
                                  ("p3", "No Telegram", None, "reviewer")):
        s.person[pid] = {"id": pid, "full_name": name, "telegram_chat_id": chat, "role": role,
                         "active": True}
    s.subscription += [{"person_id": "p1", "kind": "ingredient", "ingredient_id": "ing-1"},
                       {"person_id": "p2", "kind": "ingredient", "ingredient_id": None},
                       {"person_id": "p3", "kind": "ingredient", "ingredient_id": "ing-1"},
                       {"person_id": "p1", "kind": "class_digest", "ingredient_id": None},
                       {"person_id": "p2", "kind": "admin_health", "ingredient_id": None},
                       {"person_id": "p1", "kind": "admin_health", "ingredient_id": None}]
    return s, iid


def test_dry_run_is_the_default():
    assert is_dry_run({})                                   # no setting → dry run
    assert is_dry_run({"telegram_dry_run": True})


def test_env_override_wins(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    assert not is_dry_run({"telegram_dry_run": False})
    monkeypatch.setenv("DRY_RUN", "1")
    assert is_dry_run({"telegram_dry_run": False})
    monkeypatch.delenv("DRY_RUN")
    assert is_dry_run({"telegram_dry_run": False}, flag=True)


def test_missing_token_is_a_dry_run():
    assert is_dry_run({"telegram_dry_run": False})


def test_dry_run_writes_rows_and_never_calls_telegram():
    s, iid = store_with_issue()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.dry_run
    assert n.issue_alert(iid) == 2                          # p3 has no chat id
    rows = s.notification
    assert {r["person_id"] for r in rows} == {"p1", "p2"}
    assert all(r["dry_run"] is True and r["kind"] == "immediate" and r["error"] is None
               and r["tg_message_id"] is None for r in rows)
    text = rows[0]["summary"]
    assert text.startswith("<b>PHAROS</b> · new notice")
    assert "<b>lornoxicam</b>" in text and "Germany · BfArM" in text
    assert "Direct healthcare professional communication · 30 Oct 2026" in text
    assert "&lt;8 mg&gt; &amp; Lornoxicam" in text          # every value escaped
    assert 'href="https://www.bfarm.de/x.html?a=1&amp;b=2"' in text
    assert n.issue_alert(iid) == 0                          # never twice to the same person


def test_dry_run_setting_true_even_with_token(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": True}, telegram=ExplodingTelegram())
    assert n.issue_alert(iid) == 2 and all(r["dry_run"] for r in s.notification)


def test_live_path_with_stub_client(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = RecordingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    assert not n.dry_run
    assert n.issue_alert(iid) == 2
    assert sorted(c for c, _ in tg.messages) == [111, 222]
    assert all(r["dry_run"] is False and r["tg_message_id"] for r in s.notification)


def test_class_only_and_backfill_issues_are_not_immediate():
    for kw in ({"class_only": True}, {"is_backfill": True}):
        s, iid = store_with_issue(**kw)
        n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
        assert n.issue_alert(iid) == 0 and s.notification == []


def store_with_paper(*, class_only: bool = False) -> tuple[MemoryStore, str, str]:
    """The notice above and a PubMed paper on lornoxicam (or only on its class), for the same people."""
    s, notice = store_with_issue(class_only=class_only)
    s.upsert_regulator({"id": "NLM", "country_code": "INT", "country_name": "International (literature)",
                        "name": "National Library of Medicine — PubMed", "languages": ["en"],
                        "homepage": None})
    s.source["pubmed"] = {"id": "pubmed", "regulator_id": "NLM", "origin": "catalogue", "kind": "literature"}
    did = s.insert_document({"source_id": "pubmed", "external_id": "42846100", "lang": "en",
                             "url": "https://pubmed.ncbi.nlm.nih.gov/42846100/",
                             "title_orig": "Lornoxicam after knee surgery", "doc_type": "literature",
                             "published_date": date(2026, 11, 4), "structured": {"pmid": "42846100"},
                             "is_backfill": False})
    paper = s.create_issue(doc_type="literature", title="Lornoxicam after knee surgery",
                           anchor_document_id=did, first_date=date(2026, 11, 4), class_only=class_only,
                           is_backfill=False)
    s.link_document(paper, did, link="anchor", method="auto", score=None)
    if not class_only:
        s.add_issue_ingredients(paper, ["ing-1"])
    return s, notice, paper


def test_a_paper_is_never_an_immediate_alert(monkeypatch):
    # Papers are read on the Ingredients screen and in the weekly report, never on Telegram.
    s, _, paper = store_with_paper()
    assert Notifier(s, s.settings(), telegram=ExplodingTelegram()).issue_alert(paper) == 0
    assert s.notification == []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    tg = RecordingTelegram()
    live = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    assert live.issue_alert(paper) == 0 and tg.messages == [] and tg.documents == []


NINE_TEN = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
SCREEN_URL = "https://pharos-satopharma.pages.dev/ingredients/ing-1"


def store_with_case_report(*, class_only: bool = False, is_backfill: bool = False,
                           reason: str | None = "pubtype") -> tuple[MemoryStore, str, str]:
    """The notice and the paper above; the paper found this morning, and a possible case report when ``reason``
    says so (as collectors/parsers/pubmed.py stores it)."""
    s, notice, paper = store_with_paper(class_only=class_only)
    did = s.issue[paper]["anchor_document_id"]
    s.document[did]["structured"] = {
        "pmid": "42846100", "journal": "Drug Saf", "pubtype": ["Journal Article"],
        **({"pubtype": ["Journal Article", "Case Reports"]} if reason == "pubtype" else {}),
        "case_report": {"reason": reason} if reason else None}
    s.document[did]["first_seen_at"] = NINE_TEN - timedelta(hours=3)
    s.issue[paper]["created_at"] = NINE_TEN - timedelta(hours=3)
    s.issue[paper]["is_backfill"] = is_backfill
    s.issue[notice]["created_at"] = NINE_TEN - timedelta(hours=3)
    return s, notice, paper


def test_possible_case_reports_are_a_block_in_the_daily_digest():
    # Her decision (6 Nov 2026): a paper that looks like a case report reaches her as a block in the daily message,
    # with day zero and the 15-day date, once; never again the next day; never a real send in a dry run.
    s, notice, paper = store_with_case_report()
    s.issue[notice]["class_only"] = True                     # the class notice is in the digest as before
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN)
    assert n.digest_if_due() == 1                            # p1, the one class_digest subscriber
    rows = [r for r in s.notification if r["kind"] == "digest"]
    assert sorted(r["issue_id"] for r in rows) == sorted([notice, paper])
    assert all(r["dry_run"] and r["person_id"] == "p1" for r in rows)
    text = rows[0]["summary"]
    assert text.startswith("<b>PHAROS</b> · class-wide notices · 4 Nov 2026")
    assert text.index("Rote-Hand-Brief") < text.index("<b>Possible case reports (1)</b>") < text.index(
        "Lornoxicam after knee surgery")
    assert "Drug Saf" in text and "day zero 4 Nov 2026 · 15 days: 19 Nov 2026" in text
    assert f'<a href="{SCREEN_URL}">Open the ingredient</a>' in text
    for r in rows:
        r["sent_at"] = NINE_TEN
    next_day = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN + timedelta(days=1))
    assert next_day.digest_if_due() == 0                     # nothing new: no message, the paper not again
    assert [r["issue_id"] for r in s.notification if r["kind"] == "digest"].count(paper) == 1


def test_a_case_report_alone_makes_the_daily_message():
    s, _, paper = store_with_case_report(reason="title")
    assert s.class_only_issues_since(NINE_TEN - timedelta(days=1)) == []
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN)
    assert n.digest_if_due() == 1
    row = s.notification[-1]
    assert row["issue_id"] == paper and row["kind"] == "digest"
    assert row["summary"].startswith("<b>PHAROS</b> · possible case reports · 4 Nov 2026")
    assert "<b>Possible case reports (1)</b>" in row["summary"]
    assert "class-wide" not in row["summary"]


def test_a_case_report_reaches_the_subscriber_on_the_live_path(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, _, paper = store_with_case_report()
    tg = RecordingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: NINE_TEN)
    assert n.digest_if_due() == 1
    assert [c for c, _ in tg.messages] == [111] and "Possible case reports (1)" in tg.messages[0][1]
    assert s.notified("p1", paper, "digest")
    assert not Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                        now=lambda: NINE_TEN + timedelta(hours=2)).digest_due()


def test_a_class_only_or_history_case_report_is_not_in_the_block():
    for kw in ({"class_only": True}, {"is_backfill": True}):
        s, notice, paper = store_with_case_report(**kw)
        if kw.get("class_only"):
            s.issue[notice]["class_only"] = False            # nothing else to send: the digest must stay quiet
        n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN)
        assert n.digest_if_due() == 0, kw
        assert not [r for r in s.notification if r["issue_id"] == paper], kw


def test_a_paper_that_is_not_a_case_report_stays_off_telegram():
    s, _, paper = store_with_case_report(reason=None)
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN)
    assert n.digest_if_due() == 0 and s.notification == []
    assert s.case_report_papers_since(NINE_TEN - timedelta(days=1)) == []


def test_a_class_paper_is_never_in_the_digest():
    s, notice, paper = store_with_paper(class_only=True)
    nine_ten = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
    for iid in (notice, paper):
        s.issue[iid]["created_at"] = nine_ten - timedelta(hours=3)
    assert s.class_only_issues_since(nine_ten - timedelta(days=1)) == [notice]
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert n.digest_if_due() == 1                           # the notice, for its one subscriber
    assert [r["issue_id"] for r in s.notification] == [notice]
    assert "Lornoxicam after knee surgery" not in s.notification[0]["summary"]


def test_digest_once_a_day_after_the_hour():
    s, iid = store_with_issue(class_only=True)
    nine_ten = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
    s.issue[iid]["created_at"] = nine_ten - timedelta(hours=3)
    early = Notifier(s, s.settings(), telegram=ExplodingTelegram(),
                     now=lambda: nine_ten - timedelta(hours=1))
    assert early.digest_if_due() == 0                       # 08:10 Cairo: not yet
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert n.digest_due()
    assert n.digest_if_due() == 1                           # one class_digest subscriber
    row = s.notification[-1]
    assert row["kind"] == "digest" and row["issue_id"] == iid and row["dry_run"]
    assert "class-wide notices" in row["summary"]
    later = Notifier(s, s.settings(), telegram=ExplodingTelegram(),
                     now=lambda: nine_ten + timedelta(hours=2))
    assert not later.digest_due()                           # already sent today


def test_health_alert_goes_to_admins_only():
    s, _ = store_with_issue()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.health_alert("bfarm-rhb", "down", "HTTP 503 <html>") == 1
    row = s.notification[-1]
    assert row["person_id"] == "p2" and row["kind"] == "health" and row["issue_id"] is None
    assert "is down" in row["summary"] and "&lt;html&gt;" in row["summary"]


def test_admin_document_dry_run():
    s, _ = store_with_issue()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.admin_document("PHAROS-screening-2026-10.pdf", b"%PDF-1.7", "October 2026") == 1
    assert s.notification[-1]["kind"] == "report" and s.notification[-1]["dry_run"]


def test_monthly_report_reaches_an_admin_without_health_alerts():
    """The QPPV is an admin who never chose "Source health alerts": she gets the monthly report, never a
    health alert. A reviewer with a health subscription gets neither."""
    s, _ = store_with_issue()
    s.person["p4"] = {"id": "p4", "full_name": "QPPV Admin", "telegram_chat_id": 444, "role": "admin",
                      "active": True}
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.admin_document("PHAROS-screening-2026-10.pdf", b"%PDF-1.7", "October 2026") == 2
    assert {r["person_id"] for r in s.notification if r["kind"] == "report"} == {"p2", "p4"}
    assert n.health_alert("bfarm-rhb", "down", "HTTP 503") == 1
    assert {r["person_id"] for r in s.notification if r["kind"] == "health"} == {"p2"}


class RefusingTelegram(RecordingTelegram):
    """Telegram refusing the message (e.g. HTML it cannot parse) while ``refuse`` is set."""

    refuse = True

    def send_message(self, chat_id: int, text: str) -> int:
        from collectors.alerts import TelegramError

        if self.refuse:
            raise TelegramError("Bad Request: can't parse entities")
        return super().send_message(chat_id, text)


def many_class_issues(n: int) -> tuple[MemoryStore, datetime]:
    s, first = store_with_issue(class_only=True)
    nine_ten = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
    s.issue[first]["created_at"] = nine_ten - timedelta(hours=3)
    anchor = s.issue[first]["anchor_document_id"]
    for k in range(n - 1):
        iid = s.create_issue(doc_type="dhpc", title=f"NSAR-Hinweis {k}", anchor_document_id=anchor,
                             first_date=date(2026, 10, 30), class_only=True, is_backfill=False)
        s.link_document(iid, anchor, link="anchor", method="auto", score=None)
        s.issue[iid]["created_at"] = nine_ten - timedelta(hours=2, minutes=k)
    s.subscription.append({"person_id": "p2", "kind": "class_digest", "ingredient_id": None})
    return s, nine_ten


def test_a_class_issue_revived_from_history_reaches_the_next_digest(monkeypatch):
    # Stored as history on a seed run long before; a fresh copy made it current this morning.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = many_class_issues(1)
    anchor = next(iter(s.issue.values()))["anchor_document_id"]
    old = s.create_issue(doc_type="dhpc", title="NSAR-Hinweis alt", anchor_document_id=anchor,
                         first_date=date(2026, 9, 1), class_only=True, is_backfill=True)
    s.link_document(old, anchor, link="anchor", method="auto", score=None)
    s.issue[old]["created_at"] = nine_ten - timedelta(days=30)
    s.mark_issue_current(old)
    s.issue[old]["current_since"] = nine_ten - timedelta(hours=1)
    tg = RecordingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    n.digest_if_due()
    assert sum(t.count("<a href=") for c, t in tg.messages if c == 111) == 2   # the new one and it


def test_digest_is_split_on_whole_entries(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = many_class_issues(40)
    tg = RecordingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    assert n.digest_if_due() == 2
    to_p1 = [t for c, t in tg.messages if c == 111]
    assert len(to_p1) >= 2                                   # 40 entries do not fit one message
    for text in to_p1:
        assert len(text) <= 4000
        assert text.count("<a href=") == text.count("</a>")  # never cut inside a link
    assert sum(t.count("<a href=") for t in to_p1) == 40     # nobody's notice dropped


def test_refused_digest_is_retried_not_marked_sent(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = many_class_issues(3)
    tg = RefusingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    n.digest_if_due()
    assert tg.messages == [] and all(r["error"] for r in s.notification if r["kind"] == "digest")
    # a refused digest does not count as "sent today": the next run in the window tries again
    tg.refuse = False
    later = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: nine_ten + timedelta(hours=2))
    assert later.digest_due()
    assert later.digest_if_due() == 2
    assert sorted(c for c, _ in tg.messages) == [111, 222]
    # and once delivered, nobody gets it twice
    again = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: nine_ten + timedelta(hours=3))
    assert not again.digest_due()


class PickyTelegram(RecordingTelegram):
    """Refuses one chat while ``refuse`` holds its id (a person who blocked the bot, say)."""

    refuse: int | None = 111

    def send_message(self, chat_id: int, text: str) -> int:
        from collectors.alerts import TelegramError

        if chat_id == self.refuse:
            raise TelegramError("Forbidden: bot was blocked by the user")
        return super().send_message(chat_id, text)


def _broken_entity(text: str) -> bool:
    import re

    return re.search(r"&(?!amp;|lt;|gt;)", text) is not None


def test_esc_cut_never_leaves_half_an_entity():
    from collectors.alerts import esc_cut

    for n in range(590, 610):
        out = esc_cut("x" * n + "&" * 400, 600)
        assert len(out) <= 600 and not _broken_entity(out) and out.endswith("…")
    assert esc_cut("a & b", 600) == "a &amp; b"


def test_health_alert_cuts_a_long_error_without_breaking_an_entity():
    s, _ = store_with_issue()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    n.health_alert("bfarm-rhb", "down", "GET https://x.example/?" + "a=1&b=2&" * 200)
    assert not _broken_entity(s.notification[-1]["summary"])


def test_a_long_admin_message_is_split_under_telegrams_limit():
    s, _ = store_with_issue()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    lines = [f"- source-{k}: {'HTTP 503 <html> & more ' * 5}"[:130] for k in range(60)]
    assert n.admin_message("Backfill finished.\n" + "\n".join(lines)) == 1
    rows = [r for r in s.notification if r["kind"] == "report"]
    assert len(rows) >= 2 and all(len(r["summary"]) <= 4000 for r in rows)
    assert rows[0]["summary"].startswith("<b>PHAROS</b>\nBackfill finished.")
    assert sum(r["summary"].count("- source-") for r in rows) == 60   # no line lost


def test_a_very_long_title_still_fits_one_alert():
    s, iid = store_with_issue()
    s.document[s.issue[iid]["anchor_document_id"]]["title_orig"] = "Lornoxicam & " * 2000
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    n.issue_alert(iid)
    assert all(len(r["summary"]) <= 4000 and not _broken_entity(r["summary"]) for r in s.notification)


def test_a_refused_immediate_alert_is_sent_again_on_a_later_run(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = RefusingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    n.issue_alert(iid)
    assert tg.messages == [] and all(r["error"] for r in s.notification)
    tg.refuse = False
    assert n.retry_refused_alerts() == 2
    assert sorted(c for c, _ in tg.messages) == [111, 222]
    assert n.retry_refused_alerts() == 0                     # delivered: never twice


def test_a_refused_alert_older_than_the_retry_window_is_left(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = RefusingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    n.issue_alert(iid)
    tg.refuse = False
    later = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: datetime.now(timezone.utc) + timedelta(days=3))
    assert later.retry_refused_alerts() == 0 and tg.messages == []


def test_a_refusal_is_retried_for_two_days_from_the_first_one_only(monkeypatch):
    # Every retry writes a new refused row; the window must not restart from it, or a person who
    # blocked the bot is retried on every run for ever.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = RefusingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    n.issue_alert(iid)
    for r in s.notification:
        r["sent_at"] -= timedelta(days=3)
    n.issue_alert(iid)                                       # yesterday's retry, refused again
    assert n.retry_refused_alerts() == 0


class TextOnlyTelegram(RecordingTelegram):
    """Delivers the text but refuses the PDF after it."""

    def send_document(self, chat_id: int, **doc) -> int:
        from collectors.alerts import TelegramError

        raise TelegramError("Bad Request: wrong file identifier/HTTP URL specified")


def test_a_refused_pdf_never_sends_the_alert_text_again(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = TextOnlyTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    monkeypatch.setattr(n, "_pdf_for", lambda issue: {"filename": "n.pdf", "url": "https://x.test/n.pdf"})
    n.issue_alert(iid)
    assert len(tg.messages) == 2 and all(r["error"] for r in s.notification)
    assert n.retry_refused_alerts() == 0 and len(tg.messages) == 2


def test_a_retry_skips_a_person_whose_two_days_are_over(monkeypatch):
    # Both refused; one of them three days ago. Retrying the issue for the other must not reach them.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue()
    tg = RefusingTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    n.issue_alert(iid)
    old = s.notification[0]["person_id"]
    for r in s.notification:
        if r["person_id"] == old:
            r["sent_at"] -= timedelta(days=3)
    tg.refuse = False
    assert n.retry_refused_alerts() == 1
    assert len(tg.messages) == 1 and not s.notified(old, iid, "immediate")


class SecondPartRefusedTelegram(RecordingTelegram):
    """Delivers the first message to chat 111 and refuses the next ones while ``refuse`` is set."""

    refuse = True

    def send_message(self, chat_id: int, text: str) -> int:
        from collectors.alerts import TelegramError

        if self.refuse and chat_id == 111 and any(c == 111 for c, _ in self.messages):
            raise TelegramError("Too Many Requests: retry after 5")
        return super().send_message(chat_id, text)


def test_a_digest_refused_partway_resends_only_what_did_not_arrive(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = many_class_issues(40)
    tg = SecondPartRefusedTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    n.digest_if_due()
    first = [t for c, t in tg.messages if c == 111]
    assert len(first) == 1 and 0 < first[0].count("<a href=") < 40
    tg.refuse = False
    later = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: nine_ten + timedelta(hours=2))
    assert later.digest_due()                                # part 2 still waits
    later.digest_if_due()
    to_p1 = [t for c, t in tg.messages if c == 111]
    assert len(to_p1) > 1
    assert sum(t.count("<a href=") for t in to_p1) == 40     # each notice once: none lost, none twice
    assert not later.digest_due()


def test_a_digest_refused_for_one_person_is_retried_for_that_person_only(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = many_class_issues(3)
    tg = PickyTelegram()
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    n.digest_if_due()
    assert [c for c, _ in tg.messages] == [222]              # p1 (111) refused, p2 (222) delivered
    later = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: nine_ten + timedelta(hours=2))
    tg.refuse = None
    assert later.digest_due()                                # p1 still waits for today's digest
    assert later.digest_if_due() == 1
    assert [c for c, _ in tg.messages] == [222, 111]         # p2 is not sent it twice
    assert sum(t.count("<a href=") for c, t in tg.messages if c == 111) == 3
    assert not later.digest_due()


# ───────────────────────────── new items on the authorities' pages, once a day ─────────────────────────────

def store_with_new_items() -> tuple[MemoryStore, datetime]:
    """Germany (BfArM and the Paul-Ehrlich-Institut) and the United Kingdom published in the last day; a label
    from the label watch, a history row and an older item are not counted."""
    s, _ = store_with_issue()
    nine_ten = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
    for d in s.document.values():
        d["first_seen_at"] = nine_ten - timedelta(days=10)
    s.upsert_regulator({"id": "PEI", "country_code": "DE", "country_name": "Germany",
                        "name": "Paul-Ehrlich-Institut", "languages": ["de"], "homepage": None})
    s.upsert_regulator({"id": "MHRA", "country_code": "GB", "country_name": "United Kingdom",
                        "name": "MHRA", "languages": ["en"], "homepage": None})
    s.source["bfarm-rhb"]["kind"] = "safety"
    for sid, reg, kind in (("pei-rhb", "PEI", "safety"), ("mhra-dsu", "MHRA", "safety"),
                           ("spc-mhra", "MHRA", "spc")):
        s.source[sid] = {"id": sid, "regulator_id": reg, "kind": kind, "origin": "catalogue"}
    for sid, ext, hours, backfill in (("bfarm-rhb", "a", 3, False), ("pei-rhb", "b", 5, False),
                                      ("mhra-dsu", "c", 20, False), ("mhra-dsu", "old", 30, False),
                                      ("spc-mhra", "label", 2, False), ("bfarm-rhb", "hist", 2, True)):
        did = s.insert_document({"source_id": sid, "external_id": ext, "lang": "en",
                                 "url": f"https://example.test/{ext}", "title_orig": ext,
                                 "doc_type": "other", "published_date": None, "structured": None,
                                 "is_backfill": backfill})
        s.document[did]["first_seen_at"] = nine_ten - timedelta(hours=hours)
    s.subscription.append({"person_id": "p1", "kind": "new_items_digest", "ingredient_id": None})
    return s, nine_ten


def test_new_items_message_once_a_day_with_a_count_per_country():
    s, nine_ten = store_with_new_items()
    early = Notifier(s, s.settings(), telegram=ExplodingTelegram(),
                     now=lambda: nine_ten - timedelta(hours=1))
    assert early.new_items_digest_if_due() == 0              # 08:10 Cairo: not yet
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert n.new_items_digest_if_due() == 1                  # p1, the only subscriber
    row = s.notification[-1]
    assert (row["kind"], row["person_id"], row["issue_id"], row["dry_run"]) == \
        ("new_items_digest", "p1", None, True)
    assert row["summary"] == "\n".join([
        "<b>PHAROS</b> · new items",
        "New on the authorities' pages since 3 Nov 2026, 09:10 Cairo time:",
        "",
        "Germany: 2",                                        # BfArM and the Paul-Ehrlich-Institut
        "United Kingdom: 1",                                 # not the label, not the 30-hour-old item
        "",
        "https://pharos-satopharma.pages.dev/sources",
    ])
    row["sent_at"] = nine_ten
    later = Notifier(s, s.settings(), telegram=ExplodingTelegram(),
                     now=lambda: nine_ten + timedelta(hours=2))
    assert later.new_items_digest_if_due() == 0              # already sent today
    assert [r["kind"] for r in s.notification].count("new_items_digest") == 1


def test_no_new_items_message_when_nothing_is_new():
    s, nine_ten = store_with_new_items()
    for d in s.document.values():
        d["first_seen_at"] = nine_ten - timedelta(days=3)
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert n.new_items_digest_if_due() == 0
    assert not [r for r in s.notification if r["kind"] == "new_items_digest"]


def test_next_new_items_message_counts_from_the_last_one():
    s, nine_ten = store_with_new_items()
    Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten).new_items_digest_if_due()
    s.notification[-1]["sent_at"] = nine_ten
    next_day = nine_ten + timedelta(days=1)
    did = s.insert_document({"source_id": "mhra-dsu", "external_id": "d", "lang": "en",
                             "url": "https://example.test/d", "title_orig": "d", "doc_type": "other",
                             "published_date": None, "structured": None, "is_backfill": False})
    s.document[did]["first_seen_at"] = next_day - timedelta(hours=1)
    m = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: next_day)
    assert m.new_items_digest_if_due() == 1
    text = s.notification[-1]["summary"]
    assert "since 4 Nov 2026, 09:10 Cairo time:" in text
    assert "United Kingdom: 1" in text and "Germany" not in text



def test_a_dry_run_never_takes_the_days_real_new_items_message(monkeypatch):
    # Audit of 6 Nov 2026: a manual collect run with dry_run at 09:10 wrote a dry-run row, the scheduled run
    # at 11:10 read it as delivered and skipped her real message, and the next day counted from the dry run.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = store_with_new_items()
    dry = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert dry.new_items_digest_if_due() == 1 and s.notification[-1]["dry_run"]
    s.notification[-1]["sent_at"] = nine_ten
    tg = RecordingTelegram()
    live = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                    now=lambda: nine_ten + timedelta(hours=2))
    assert live.new_items_digest_if_due() == 1               # the real message still goes to p1
    assert [c for c, _ in tg.messages] == [111]
    assert "since 3 Nov 2026, 11:10 Cairo time:" in tg.messages[0][1]    # not from the dry run's 09:10
    assert "Germany: 2" in tg.messages[0][1]
    assert dry.new_items_digest_if_due() == 0                # a dry run is still once a day


def test_a_dry_run_never_takes_the_days_real_class_digest(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, iid = store_with_issue(class_only=True)
    nine_ten = datetime(2026, 11, 4, 9, 10, tzinfo=CAIRO).astimezone(timezone.utc)
    s.issue[iid]["created_at"] = nine_ten - timedelta(hours=3)
    dry = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: nine_ten)
    assert dry.digest_if_due() == 1 and s.notification[-1]["dry_run"]
    s.notification[-1]["sent_at"] = nine_ten
    tg = RecordingTelegram()
    live = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                    now=lambda: nine_ten + timedelta(hours=2))
    assert live.digest_due()                                 # the dry run was not today's digest
    assert live.digest_if_due() == 1 and len(tg.messages) == 1
    assert not dry.digest_due()                              # a dry run is still once a day

def test_a_refused_new_items_message_is_tried_again_for_who_missed_it(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, nine_ten = store_with_new_items()
    s.subscription.append({"person_id": "p2", "kind": "new_items_digest", "ingredient_id": None})
    tg = PickyTelegram()                                     # refuses p1 (111) only
    n = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg, now=lambda: nine_ten)
    assert n.new_items_digest_if_due() == 2
    assert [c for c, _ in tg.messages] == [222]
    tg.refuse = None
    later = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg,
                     now=lambda: nine_ten + timedelta(hours=2))
    assert later.new_items_digest_if_due() == 1              # p1 now; p2 is not sent it twice
    assert [c for c, _ in tg.messages] == [222, 111]
    assert later.new_items_digest_if_due() == 0


# ───────────────────────────── the product watch lane (0117) ─────────────────────────────
def store_with_watch_lane() -> tuple[MemoryStore, str, str]:
    """The notice and the paper above, now on Garcinia in the watch lane. p1 is subscribed to lornoxicam by name
    and takes the class digest, p2 (the QPPV's kind of subscription) to every ingredient, p4 to Garcinia by name."""
    s, notice, paper = store_with_case_report()
    s.ingredient["ing-w"] = {"inn_en": "Garcinia cambogia", "active": True, "lane": "watch"}
    s.issue_ingredient[:] = [(i, "ing-w") for i, _ in s.issue_ingredient]
    s.person["p4"] = {"id": "p4", "full_name": "Product Owner", "telegram_chat_id": 444, "role": "admin",
                      "active": True}
    s.subscription.append({"person_id": "p4", "kind": "ingredient", "ingredient_id": "ing-w"})
    return s, notice, paper


def test_a_watch_lane_notice_reaches_only_who_subscribed_to_it_by_name():
    s, notice, _ = store_with_watch_lane()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.issue_alert(notice) == 1
    (row,) = s.notification
    assert row["person_id"] == "p4"                      # never p2, who is subscribed to "every ingredient"
    assert row["summary"].startswith("<b>PHAROS</b> · product watch · new notice")
    assert "<b>Garcinia cambogia</b>" in row["summary"]
    assert [p["person_id"] for p in s.subscribers("ingredient", ["ing-1"])] == ["p1", "p2"]   # as before


def test_a_notice_that_also_names_a_pharmacovigilance_ingredient_stays_pharmacovigilances():
    s, notice, _ = store_with_watch_lane()
    s.add_issue_ingredients(notice, ["ing-1"])
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert n.issue_alert(notice) == 3
    assert {r["person_id"] for r in s.notification} == {"p1", "p2", "p4"}
    assert all(r["summary"].startswith("<b>PHAROS</b> · new notice") for r in s.notification)


def test_a_watch_lane_paper_is_told_at_once_as_a_study_and_is_no_case_for_the_daily_message():
    s, _, paper = store_with_watch_lane()
    n = Notifier(s, s.settings(), telegram=ExplodingTelegram(), now=lambda: NINE_TEN)
    assert n.issue_alert(paper) == 1
    (row,) = s.notification
    assert row["person_id"] == "p4" and row["kind"] == "immediate"
    assert row["summary"].startswith("<b>PHAROS</b> · product watch · new study")
    assert "Lornoxicam after knee surgery" in row["summary"]
    # The paper is flagged a case report, yet it never reaches the class digest's "Possible case reports":
    # that block starts pharmacovigilance's 15-day clock.
    assert s.case_report_papers_since(NINE_TEN - timedelta(days=1)) == []
    assert n.digest_if_due() == 0
    assert [r["kind"] for r in s.notification] == ["immediate"]


def test_a_paper_that_also_names_a_pharmacovigilance_ingredient_reaches_only_the_watch_people():
    s, _, paper = store_with_watch_lane()
    s.add_issue_ingredients(paper, ["ing-1"])
    assert Notifier(s, s.settings(), telegram=ExplodingTelegram()).issue_alert(paper) == 1
    (row,) = s.notification
    assert row["person_id"] == "p4" and row["summary"].startswith("<b>PHAROS</b> · product watch · new study")


def test_a_watch_message_one_person_missed_is_sent_to_that_person_only(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    s, _, _ = store_with_watch_lane()
    s.person["p5"] = {"id": "p5", "full_name": "Second", "telegram_chat_id": 555, "role": "admin", "active": True}
    s.subscription.append({"person_id": "p5", "kind": "ingredient", "ingredient_id": "ing-w"})

    class Flaky(RecordingTelegram):
        refuse = {555}

        def send_message(self, chat_id: int, text: str) -> int:
            from collectors.alerts import TelegramError
            if chat_id in self.refuse:
                raise TelegramError("sendMessage: Bad Gateway")
            return super().send_message(chat_id, text)

    tg = Flaky()
    live = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=tg)
    assert live.watch_message("ing-w", "an update") == 1
    tg.refuse = set()
    assert live.retry_refused_alerts() == 1 and tg.messages[-1] == (555, "an update")
    assert live.retry_refused_alerts() == 0
    tg.refuse = {444, 555}
    assert live.watch_message("ing-w", "nobody got it") == 0
    assert live.retry_refused_alerts() == 0                                       # its reader sends it again


def test_a_watch_lane_paper_in_history_is_never_told():
    s, _, paper = store_with_watch_lane()
    s.issue[paper]["is_backfill"] = True                 # a search's first look-back of 12 months
    assert Notifier(s, s.settings(), telegram=ExplodingTelegram()).issue_alert(paper) == 0
    assert s.notification == []


def test_a_readers_message_goes_to_the_named_subscribers_and_says_whether_it_arrived(monkeypatch):
    s, _, _ = store_with_watch_lane()
    dry = Notifier(s, s.settings(), telegram=ExplodingTelegram())
    assert dry.watch_message("ing-w", "<b>PHAROS</b> · product watch") == 1       # a dry run counts
    assert [(r["person_id"], r["issue_id"], r["dry_run"]) for r in s.notification] == [("p4", None, True)]
    assert dry.watch_message("ing-1", "x") == 2                                   # p1 by name, p2 by "every"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")

    class Refusing(RecordingTelegram):
        def send_message(self, chat_id: int, text: str) -> int:
            from collectors.alerts import TelegramError
            raise TelegramError("sendMessage: Forbidden: bot was blocked by the user")

    live = Notifier(s, {**s.settings(), "telegram_dry_run": False}, telegram=Refusing())
    assert live.watch_message("ing-w", "y") == 0                                  # refused: the caller tries again
    assert s.notification[-1]["error"]
