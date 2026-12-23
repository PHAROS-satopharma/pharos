"""A drafted post from a review of a rival ingredient (collectors/watch_drafts.py, migration 0118): the reader is
given the PubMed record alone; the reference, its link and the product's lines are put on by the collector; a post
that carries a refused word is withheld; a draft worth a post reaches only the people subscribed to the watch
ingredient by name. Nothing here reaches Claude or Telegram: both are stubs, and the review is a real one."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from collectors import product_watch as pw
from collectors import watch_drafts as wd
from collectors.alerts import Notifier
from collectors.core.memstore import MemoryStore

FIXTURES = Path(__file__).parent / "fixtures" / "product_watch"
REVIEW, BABIES = pw.parse_papers((FIXTURES / "pubmed-efetch-caffeine-reviews.xml").read_text(encoding="utf-8"))
CLOSING = "مكمل غذائي يدعم التحكم في الوزن، كجزء من نظام غذائي متوازن ونمط حياة صحي. رقم 0000/0000"
NEVER = ["آمن", "أأمن", "أمان", "علاج*", "كيلو*", "هتخس*", "حرق", "دهون*", "شهي*", "بدون أعراض*", "Tulango"]
OPENING = "محتارين تختاروا إيه؟ كل واحد بيرشح لكم نوع."
CARE = "لو عندكم حالة صحية، اسألوا الدكتور الأول."
OFFER = "العلبة 100 ج.م، والدفع لما تستلموا.\nاطلبوا من هنا: https://shop.example.test/p?utm_source=facebook&utm_medium=page"
PRODUCT = {"product_ar": "سليمو", "opening_ar": OPENING, "free_of_ar": "خالي من", "care_ar": CARE, "offer_ar": OFFER,
           "closing_ar": CLOSING, "never": NEVER}
LINES = ("الكافيين: مراجعة علمية لـ 48 دراسة على رياضيين لقت إن اللي أخدوا كافيين اشتكوا من سرعة ضربات القلب "
         "والأرق والقلق أكتر من اللي أخدوا حبوب وهمية، وكل ما الجرعة زادت الأعراض زادت.")
ANSWER = {"verdict": "post", "summary_ar": "مراجعة لـ 48 دراسة عن أعراض الكافيين عند الرياضيين.",
          "reason_ar": "فيها أثر واضح على ناس حقيقيين.", "to_check_ar": "الجرعات المدروسة قد إيه.", "post_ar": LINES}
NOTHING = {"verdict": "nothing", "summary_ar": "مراجعة عن الأطفال المبتسرين.", "reason_ar": "مش عن مكمل بيتبلع.",
           "to_check_ar": "", "post_ar": ""}


@pytest.fixture(autouse=True)
def no_real_token(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token-not-real")
    monkeypatch.delenv("DRY_RUN", raising=False)


class Telegram:
    """Telegram taking every message, or refusing the chats in ``refuse``."""

    def __init__(self, refuse=()) -> None:
        self.refuse, self.sent = set(refuse), []

    def send_message(self, chat_id: int, text: str) -> int:
        if chat_id in self.refuse:
            from collectors.alerts import TelegramError
            raise TelegramError("Forbidden: bot was blocked by the user")
        self.sent.append((chat_id, text))
        return len(self.sent)


def live(store, telegram=None) -> Notifier:
    """A notifier that really sends, to the stub (a dry run reaches nobody, so nothing would count as told)."""
    return Notifier(store, {**store.settings(), "telegram_dry_run": False}, telegram=telegram or Telegram())


class MemoryState:
    """The twin of watch_drafts.State, in memory."""

    def __init__(self, papers=(), product=PRODUCT) -> None:
        self.product = product
        self.rows = {("rv-1", p["pmid"]): {**p, "rival_id": "rv-1", "status": "waiting", "attempts": 0, "baseline": False,
                                           "told_at": None, "post_told_at": None, "post_ar": None, "error": None}
                     for p in papers}

    def waiting(self):
        return [k for k, r in self.rows.items() if self.product is not None
                and not r["baseline"] and r["status"] == "waiting" and r["attempts"] < wd.MAX_ATTEMPTS]

    def release(self, rival_id, pmid, error):
        row = self.rows[(rival_id, pmid)]
        if row["status"] == "drafting":
            row.update(status="failed" if row["attempts"] >= wd.MAX_ATTEMPTS else "waiting", error=error)

    def claim(self, rival_id, pmid):
        row = self.rows.get((rival_id, pmid))
        if row is None or row["baseline"] or row["status"] != "waiting" or row["attempts"] >= wd.MAX_ATTEMPTS:
            return None
        row.update(status="drafting", attempts=row["attempts"] + 1)
        return {**row, "name_en": "caffeine", "name_ar": "الكافيين", **(self.product or {})}

    def save(self, rival_id, pmid, *, status, fields=None, post=None, model=None, error=None):
        f = fields or {}
        self.rows[(rival_id, pmid)].update(
            status=status, verdict=f.get("verdict"), summary_ar=f.get("summary_ar"), reason_ar=f.get("reason_ar"),
            to_check_ar=f.get("to_check_ar"), post_ar=post, model=model, error=error)

    def untold(self):
        return [{"ingredient_id": "ing-w", **r, "name_en": "caffeine", "beside": "Garcinia cambogia"}
                for r in self.rows.values()
                if r["status"] == "ready" and r.get("verdict") == "post"
                and (r["told_at"] is None or (r["post_ar"] and r["post_told_at"] is None))]

    def give_back(self, rival_id, pmid):
        row = self.rows[(rival_id, pmid)]
        if row["status"] == "failed":
            row.update(status="waiting", attempts=max(row["attempts"] - 1, 0))

    def told(self, rival_id, pmid, what):
        self.rows[(rival_id, pmid)]["told_at" if what == "reading" else "post_told_at"] = "now"


def answers(*fields):
    """A reader that gives these answers in turn, and keeps what it was asked."""
    asked, left = [], list(fields)

    def drafter(text):
        asked.append(text)
        return dict(left.pop(0)), "claude-opus-5-5"

    drafter.asked = asked
    return drafter


def lane_store() -> MemoryStore:
    """Garcinia in the watch lane; the owner subscribed to it by name, the QPPV to every ingredient."""
    s = MemoryStore()
    s.ingredient["ing-w"] = {"inn_en": "Garcinia cambogia", "active": True, "lane": "watch"}
    for pid, name, chat in (("owner", "The Owner", 111), ("qppv", "The QPPV", 222)):
        s.person[pid] = {"id": pid, "full_name": name, "telegram_chat_id": chat, "role": "admin", "active": True}
    s.subscription += [{"person_id": "owner", "kind": "ingredient", "ingredient_id": "ing-w"},
                       {"person_id": "qppv", "kind": "ingredient", "ingredient_id": None}]
    return s


# ───────────────────────────── what the reader is given, and its rules ─────────────────────────────
def test_the_reader_is_given_the_pubmed_record_and_nothing_about_the_product():
    text = wd.facts({**REVIEW, "name_en": "caffeine", "name_ar": "الكافيين", **PRODUCT})
    for words in ("The ingredient: caffeine (in Arabic: الكافيين).", "Title: Caffeine Use in Sport",
                  "Journal: Sports Med, 2026.", "Kind: Systematic Review, Meta-Analysis.",
                  "CONCLUSIONS: Caffeine intake in athletes increases the likelihood of side effects",
                  "from this abstract only"):
        assert words in text, words
    for words in ("سليمو", OPENING, CARE, "100 ج.م", "shop.example.test", CLOSING):
        assert words not in text, words                           # the product's words never reach the reader


def test_the_rules_keep_the_draft_to_the_abstract_and_away_from_the_product():
    for words in ("Use only what the abstract says", 'Never turn "may increase" into "increases"',
                  "never names or hints at any product, brand, company or competitor", "never calls anything safe",
                  "Do not write the source, a link, a price or anything about the owner's product",
                  'never address the reader\'s health or body ("if you have ...")', "and never recommend anything",
                  "nothing is published without him"):
        assert words in wd.SYSTEM, words
    assert wd.SCHEMA["properties"]["verdict"]["enum"] == ["post", "nothing"]
    assert set(wd.SCHEMA["required"]) == {"verdict", "summary_ar", "reason_ar", "to_check_ar", "post_ar"}


class FakeMessages:
    def __init__(self, text: str, stop: str = "end_turn"):
        self.text, self.stop, self.calls = text, stop, []

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop, model="claude-opus-5-5",
                               content=[SimpleNamespace(type="text", text=self.text)])


def test_the_reader_is_asked_in_its_schema_and_a_nothing_carries_no_post():
    msgs = FakeMessages(json.dumps(ANSWER, ensure_ascii=False))
    fields, model = wd.call_drafter("facts", client=SimpleNamespace(messages=msgs))
    assert fields == ANSWER and model == "claude-opus-5-5"
    call = msgs.calls[0]
    assert call["model"] == wd.MODEL and call["system"] == wd.SYSTEM
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": wd.SCHEMA}
    assert call["timeout"] == wd.REQUEST_S == 120                  # one request never waits longer
    stray = {**NOTHING, "post_ar": "بوست مش مطلوب", "to_check_ar": "حاجة"}
    fields, _ = wd.call_drafter("facts", client=SimpleNamespace(messages=FakeMessages(json.dumps(stray))))
    assert fields["post_ar"] == "" and fields["to_check_ar"] == ""


@pytest.mark.parametrize("answer,stop,passing", [
    (json.dumps({**ANSWER, "verdict": "maybe"}), "end_turn", True),
    (json.dumps({**ANSWER, "summary_ar": " "}), "end_turn", True),
    (json.dumps({**ANSWER, "post_ar": ""}), "end_turn", True),
    ("{not json", "end_turn", True),
    ("", "refusal", False),
    ("", "max_tokens", True),
])
def test_an_answer_that_cannot_be_used_is_a_failure(answer, stop, passing):
    with pytest.raises(wd.DraftFailed) as e:
        wd.call_drafter("facts", client=SimpleNamespace(messages=FakeMessages(answer, stop)))
    assert e.value.passing is passing and str(e.value)


# ───────────────────────────── a request the reader refuses ─────────────────────────────
def answering(status: int, body, sent: list | None = None):
    """The real library with the service's answer stubbed: what it sends is kept, and nothing reaches Anthropic."""
    def answer(request):
        if sent is not None:
            sent.append(json.loads(request.content))
        return httpx2.Response(status, json=body) if isinstance(body, dict) else httpx2.Response(status, text=body)

    return anthropic.Anthropic(api_key="not-a-key", max_retries=0,
                               http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))


SAID = {"type": "error", "request_id": "req_1",
        "error": {"type": "invalid_request_error", "message": "The service's own words,\n on two lines. " + "x" * 400}}


def test_a_refused_request_keeps_the_readers_own_reason():
    sent: list = []
    with pytest.raises(wd.ReaderRefused) as e:
        wd.call_drafter("facts", client=answering(400, SAID, sent))
    head = "The reader refused the request (HTTP 400): "
    assert str(e.value).startswith(head + "invalid_request_error: The service's own words, on two lines. xxx")
    assert len(str(e.value)) == len(head) + wd.REASON_MAX and e.value.passing is False
    # what left for the service: the request and nothing beside it (23 Dec 2026: all 25 were refused, reason unkept)
    assert sorted(sent[0]) == ["max_tokens", "messages", "model", "output_config", "system"]
    assert sent[0]["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": wd.SCHEMA}}
    with pytest.raises(wd.ReaderRefused, match=r"\(HTTP 403\): \S"):          # an answer that is not JSON still says why
        wd.call_drafter("facts", client=answering(403, "<html>forbidden</html>"))


@pytest.mark.parametrize("status", [429, 500, 503, 504, 529])
def test_a_busy_or_broken_reader_is_tried_again_and_is_not_a_refusal(status):
    with pytest.raises(wd.DraftFailed) as e:
        wd.call_drafter("facts", client=answering(status, SAID))
    assert e.value.passing is True and not isinstance(e.value, wd.ReaderRefused)


def refuses(unless=lambda text: False):
    """A reader that refuses every request but those ``unless`` picks, and keeps what it was asked."""
    asked: list = []

    def drafter(text):
        asked.append(text)
        if unless(text):
            return dict(ANSWER), "claude-opus-5-5"
        raise wd.ReaderRefused("The reader refused the request (HTTP 400): invalid_request_error: no")

    drafter.asked = asked
    return drafter


def titled(*titles):
    return [{**REVIEW, "pmid": str(811 + k), "title": title} for k, title in enumerate(titles)]


def test_two_refusals_in_a_row_stop_the_run_and_spend_no_attempt(caplog):
    s, state = lane_store(), MemoryState(titled("First", "Second", "Third", "Fourth"))
    reader = refuses()
    assert wd.run(state, live(s), drafter=reader) == (
        "0 reviews read, 0 worth a post, 0 drafts told, the reader refused the requests: 2 put back to wait, "
        "2 left for the next run")
    assert len(reader.asked) == wd.REFUSED_STOP == 2                       # never once for every review that waits
    assert all((r["status"], r["attempts"]) == ("waiting", 0) for r in state.rows.values())
    assert "HTTP 400" in state.rows[("rv-1", "811")]["error"]              # the reason stays on the review
    assert caplog.text.count("the reader refused a watch draft") == 2 and "invalid_request_error: no" in caplog.text
    assert wd.run(state, live(s), drafter=answers(*[ANSWER] * 4)).startswith("4 reviews read")
    assert all(r["status"] == "ready" and r["error"] is None for r in state.rows.values())


def test_a_reader_that_starts_refusing_mid_run_stops_it_and_what_was_read_is_kept():
    s, state = lane_store(), MemoryState(titled("First", "Second", "Third", "Fourth"))
    assert wd.run(state, live(s), drafter=refuses(unless=lambda t: "Title: First" in t)) == (
        "1 review read, 1 worth a post, 1 draft told, the reader refused the requests: 2 put back to wait, "
        "1 left for the next run")
    assert [(r["status"], r["attempts"]) for r in state.rows.values()] == [
        ("ready", 1), ("waiting", 0), ("waiting", 0), ("waiting", 0)]


def test_a_lone_refusal_is_the_reviews_own_only_when_the_run_read_others():
    for alone in ("First", "Third"):                                       # refused before the others, or after them
        s, state = lane_store(), MemoryState(titled("First", "Second", "Third"))
        reader = refuses(unless=lambda t, alone=alone: f"Title: {alone}" not in t)
        assert wd.run(state, live(s), drafter=reader) == (
            "2 reviews read, 2 worth a post, 2 drafts told, 1 failed")
        (own,) = [r for r in state.rows.values() if r["title"] == alone]
        assert (own["status"], own["attempts"]) == ("failed", 1) and "HTTP 400" in own["error"]

    s, state = lane_store(), MemoryState(titled("First", "Second", "Third", "Fourth"))
    reader = refuses(unless=lambda t: "Title: Second" in t or "Title: Fourth" in t)
    assert wd.run(state, live(s), drafter=reader) == (   # two refusals, a review read between them
        "2 reviews read, 2 worth a post, 2 drafts told, 2 failed")
    assert len(reader.asked) == 4

    s, state = lane_store(), MemoryState(titled("Only"))                   # nothing says the fault is the review's
    assert wd.run(state, live(s), drafter=refuses()) == (
        "0 reviews read, 0 worth a post, 0 drafts told, the reader refused the requests: 1 put back to wait")
    assert (state.rows[("rv-1", "811")]["status"], state.rows[("rv-1", "811")]["attempts"]) == ("waiting", 0)


def test_a_refused_run_leaves_a_warning_on_its_own_page(monkeypatch, capsys):
    from collectors.core import claude, context, db, store

    monkeypatch.setattr(wd.logging, "basicConfig", lambda **kw: None)
    monkeypatch.setattr(context, "install_log_redaction", lambda: None)
    monkeypatch.setattr(claude, "configured", lambda: True)
    monkeypatch.setattr(db, "Db", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(store, "Store", lambda db: SimpleNamespace(settings=lambda: {}))
    monkeypatch.setattr(wd, "Notifier", lambda store, settings: None)
    said = iter([f"0 reviews read, 0 worth a post, 0 drafts told, {wd.REFUSED_RUN}: 2 put back to wait",
                 "3 reviews read, 1 worth a post, 1 draft told, 1 failed"])
    monkeypatch.setattr(wd, "run", lambda state, notifier, drafter: next(said))
    assert wd.main([]) == 0
    assert "::warning::The reader refused the product watch requests" in capsys.readouterr().out
    assert wd.main([]) == 0
    assert "::warning::" not in capsys.readouterr().out


# ───────────────────────────── the words a post never carries ─────────────────────────────
@pytest.mark.parametrize("text,found", [
    ("ده أأمن لكم", ["أأمن"]),
    ("منتج آمِن تماما", ["آمن"]),                              # vowel marks do not hide it
    ("وبأمان كامل", ["أمان"]),                                 # nor a joined small word
    ("من غير علاجات", ["علاج*"]),                              # an entry with * takes every ending
    ("نزلت 5 كيلوجرام", ["كيلو*"]),
    ("بدون أعراض جانبية", ["بدون أعراض*"]),
    ("بيساعد على حرق الدهون", ["حرق", "دهون*"]),
    ("زي TULANGO بالظبط", ["Tulango"]),                        # Latin letters: anywhere, whatever the case
])
def test_a_refused_word_is_found_however_it_is_written(text, found):
    assert wd.refused(text, NEVER) == found


@pytest.mark.parametrize("text", [
    "حرقان في المعدة بعد الكافيين",                             # heartburn is not "burning"
    "الخطر كامن في الجرعات العالية",                            # "kamin" only looks like "amin"
    "سرعة ضربات القلب والأرق والقلق",
    "أعراض جانبية أكتر من الحبوب الوهمية",                      # naming side effects is the whole point
    LINES,
])
def test_an_honest_line_about_a_side_effect_is_not_refused(text):
    assert wd.refused(text, NEVER) == []


def test_the_products_own_list_refuses_safer_and_better_and_lets_a_side_effect_through():
    """The list the migration gives the first watched product, as it is written there."""
    sql = (Path(__file__).parents[1] / "supabase" / "migrations" / "0118_product_watch_rivals.sql").read_text(
        encoding="utf-8")
    block = sql[sql.index("array[", sql.index("insert into watch_product")):]
    never = re.findall(r"'([^']+)'", block[:block.index("]")])
    assert len(never) > 40 and len(set(never)) == len(never)
    assert set(wd.refused("المنتج ده أأمن لك وأحسن لك", never)) == {"أأمن", "أحسن"}     # never "safer", never "better"
    assert set(wd.refused("ده آمن وبدون أعراض جانبية وهتخسوا 5 كيلو", never)) == {
        "آمن", "بدون أعراض*", "هتخس*", "كيلو*"}
    assert set(wd.refused("بيعالج السمنة وبيحرق الدهون وبيسد الشهية", never)) == {
        "يعالج*", "يحرق*", "دهون*", "شهي*"}                                # with the joined small word before it
    assert wd.refused(LINES, never) == []                                           # the honest line passes
    assert wd.refused("ممكن يسبب حرقان في المعدة وصداع وأرق عند بعض الناس", never) == []


# ───────────────────────────── the post, put together ─────────────────────────────
def test_the_post_sells_opening_finding_product_proof_doctor_price_and_the_fixed_line():
    post = wd.compose("  الكافيين: مراجعة علمية لقت كذا. \n\n وكل ما الجرعة زادت الأعراض زادت. ",
                      {**REVIEW, "name_ar": "الكافيين", **PRODUCT})
    assert post.splitlines() == [
        OPENING,
        "الكافيين: مراجعة علمية لقت كذا.",
        "وكل ما الجرعة زادت الأعراض زادت.",
        "سليمو خالي من الكافيين.",
        "الدليل: Sports Med، 2026. https://pubmed.ncbi.nlm.nih.gov/42033594/",
        CARE,
        "العلبة 100 ج.م، والدفع لما تستلموا.",
        "اطلبوا من هنا: https://shop.example.test/p?utm_source=facebook&utm_medium=page",
        CLOSING]
    bare = {**REVIEW, "journal": None, "published_on": None}
    assert wd.source_line(bare) == "الدليل: https://pubmed.ncbi.nlm.nih.gov/42033594/"     # the link is never left out
    no_care = wd.compose("سطر", {**REVIEW, "name_ar": "الكافيين", **PRODUCT, "care_ar": None})
    assert CARE not in no_care and len(no_care.splitlines()) == 7                          # a product may have none


def test_a_review_worth_a_post_is_drafted_with_its_reference():
    state = MemoryState([REVIEW])
    drafter = answers(ANSWER)
    assert wd.draft_one(state, "rv-1", "42033594", drafter=drafter) == "post"
    row = state.rows[("rv-1", "42033594")]
    assert row["status"] == "ready" and row["verdict"] == "post" and row["model"] == "claude-opus-5-5"
    lines = row["post_ar"].splitlines()
    assert lines[:3] == [OPENING, LINES, "سليمو خالي من الكافيين."] and lines[-1] == CLOSING
    assert lines[3] == "الدليل: Sports Med، 2026. https://pubmed.ncbi.nlm.nih.gov/42033594/"
    assert lines[4:7] == [CARE, *OFFER.splitlines()]                                  # then the doctor line and the price
    assert len(drafter.asked) == 1 and row["error"] is None
    assert wd.draft_one(state, "rv-1", "42033594", drafter=drafter) == "skipped"     # never drafted twice


def test_a_post_with_a_refused_word_is_asked_once_more_and_then_withheld():
    unsafe = {**ANSWER, "post_ar": "الكافيين بيزود ضربات القلب، فالمنتج التاني أأمن لكم."}
    state = MemoryState([REVIEW])
    drafter = answers(unsafe, ANSWER)                                    # the second answer is clean
    assert wd.draft_one(state, "rv-1", "42033594", drafter=drafter) == "post"
    assert "used words the product's advertising rules refuse: أأمن" in drafter.asked[1]
    assert state.rows[("rv-1", "42033594")]["post_ar"].endswith(CLOSING)

    state = MemoryState([REVIEW])
    drafter = answers(unsafe, unsafe)                                    # it will not let go of the word
    assert wd.draft_one(state, "rv-1", "42033594", drafter=drafter) == "post"
    row = state.rows[("rv-1", "42033594")]
    assert row["post_ar"] is None and "أأمن" in row["error"] and len(drafter.asked) == 2
    assert row["status"] == "ready" and row["summary_ar"] == ANSWER["summary_ar"]    # the reading is still kept


def test_a_review_not_worth_a_post_or_without_an_abstract_is_kept_and_makes_no_post():
    state = MemoryState([BABIES, {**REVIEW, "abstract": None}])
    drafter = answers(NOTHING)
    assert wd.draft_one(state, "rv-1", "43152436", drafter=drafter) == "nothing"
    assert state.rows[("rv-1", "43152436")]["post_ar"] is None
    assert wd.draft_one(state, "rv-1", "42033594", drafter=drafter) == "nothing"     # no abstract: nobody is asked
    assert len(drafter.asked) == 1 and state.rows[("rv-1", "42033594")]["reason_ar"] == wd.NO_ABSTRACT


def test_a_passing_failure_waits_and_the_last_attempt_or_no_product_fails():
    def unreachable(text):
        raise wd.DraftFailed("The reader could not be reached (APIConnectionError). Try again.", passing=True)

    state = MemoryState([REVIEW])
    assert [wd.draft_one(state, "rv-1", "42033594", drafter=unreachable) for _ in range(4)] == [
        "waiting", "waiting", "failed", "skipped"]
    assert "could not be reached" in state.rows[("rv-1", "42033594")]["error"]
    state = MemoryState([REVIEW], product=None)
    assert wd.draft_one(state, "rv-1", "42033594", drafter=lambda t: pytest.fail("never asked")) == "failed"
    assert state.rows[("rv-1", "42033594")]["error"] == wd.NO_PRODUCT


# ───────────────────────────── telling ─────────────────────────────
def test_a_draft_reaches_only_the_watch_ingredients_own_people_in_two_messages():
    s, state = lane_store(), MemoryState([REVIEW, BABIES])
    words = wd.run(state, live(s), drafter=answers(ANSWER, NOTHING))
    assert words == "2 reviews read, 1 worth a post, 1 draft told"
    assert [(n["person_id"], n["kind"], n["issue_id"]) for n in s.notification] == [
        ("owner", "immediate", None), ("owner", "immediate", None)]          # never the QPPV, never as a notice
    reading, post = (n["summary"] for n in s.notification)
    assert reading.startswith("<b>PHAROS</b> · product watch · draft post\n<b>caffeine</b> · beside Garcinia cambogia")
    assert "Sports Med · Sep 2026 · Systematic Review, Meta-Analysis" in reading
    assert f"<b>الخلاصة:</b> {ANSWER['summary_ar']}" in reading and "ما تتنشرش غير بموافقتك" in reading
    assert '<a href="https://pubmed.ncbi.nlm.nih.gov/42033594/">Open the reference</a>' in reading
    assert post == state.rows[("rv-1", "42033594")]["post_ar"].replace("&", "&amp;")     # the post alone, ready to copy
    assert "preterm" not in reading + post                                   # the one not worth a post is told to nobody
    assert wd.run(state, live(s), drafter=answers()) == "0 reviews read, 0 worth a post, 0 drafts told"
    assert len(s.notification) == 2 and "caffeine" not in words              # the public log names no ingredient


def test_a_withheld_post_still_tells_the_reading_and_says_why_there_is_no_post():
    unsafe = {**ANSWER, "post_ar": "ده أأمن لكم"}
    s, state = lane_store(), MemoryState([REVIEW])
    wd.run(state, live(s), drafter=answers(unsafe, unsafe))
    (note,) = s.notification
    assert "مفيش بوست جاهز" in note["summary"] and "أأمن" in note["summary"]


class Refusing:
    """Telegram refuses everything, or only the second message."""

    def __init__(self, store, fail_from: int = 1) -> None:
        self.inner, self.fail_from, self.sent = live(store), fail_from, []

    def watch_message(self, ingredient_id, text):
        self.sent.append(text)
        return 0 if len(self.sent) >= self.fail_from else self.inner.watch_message(ingredient_id, text)


def test_what_telegram_refused_is_sent_by_the_next_run_without_asking_the_reader_again():
    s, state = lane_store(), MemoryState([REVIEW])
    assert wd.run(state, Refusing(s), drafter=answers(ANSWER)) == "1 review read, 1 worth a post, 0 drafts told"
    half = Refusing(s, fail_from=2)                                          # the reading goes, the post does not
    assert wd.run(state, half, drafter=answers()).endswith("0 drafts told")
    row = state.rows[("rv-1", "42033594")]
    assert row["told_at"] and row["post_told_at"] is None
    assert wd.run(state, live(s), drafter=answers()).endswith("1 draft told")
    assert s.notification[-1]["summary"] == row["post_ar"].replace("&", "&amp;") and len(s.notification) == 2


def test_a_run_that_cannot_reach_the_reader_drafts_nothing_and_still_tells_what_is_ready():
    s, state = lane_store(), MemoryState([REVIEW, BABIES])
    wd.draft_one(state, "rv-1", "42033594", drafter=answers(ANSWER))
    assert wd.run(state, live(s), drafter=None) == "0 reviews read, 0 worth a post, 1 draft told"
    assert state.rows[("rv-1", "43152436")]["status"] == "waiting" and len(s.notification) == 2


def test_no_more_than_five_drafts_are_told_in_one_run():
    papers = [{**REVIEW, "pmid": str(500 + k), "url": f"https://pubmed.ncbi.nlm.nih.gov/{500 + k}/"} for k in range(7)]
    s, state = lane_store(), MemoryState(papers)
    each = [{**ANSWER, "post_ar": f"{LINES} ({k})"} for k in range(7)]      # seven posts, each its own
    words = wd.run(state, live(s), drafter=answers(*each))
    assert words == "7 reviews read, 7 worth a post, 5 drafts told" and len(s.notification) == 10
    assert wd.run(state, live(s), drafter=answers()).endswith("2 drafts told")


def test_a_run_out_of_time_leaves_the_rest_untouched_for_the_next_run():
    papers = [{**REVIEW, "pmid": str(700 + k)} for k in range(4)]
    s, state = lane_store(), MemoryState(papers)
    ticks = iter([0, 10, 200, 361, 9999])                    # the start, then one look before each review

    words = wd.run(state, live(s), drafter=answers(ANSWER, ANSWER), clock=lambda: next(ticks))
    assert words == "2 reviews read, 2 worth a post, 2 drafts told, 2 left for the next run"
    late = [state.rows[("rv-1", p)] for p in ("702", "703")]
    assert all(r["status"] == "waiting" and r["attempts"] == 0 for r in late)     # no attempt is spent on them
    # the step's ten minutes in the collection: the last review taken makes two requests at most, each tried once
    assert wd.BUDGET_S + 2 * wd.REQUEST_S + 60 < 600
    assert wd.run(state, live(s), drafter=answers(ANSWER, ANSWER)).startswith("2 reviews read")


def test_one_broken_draft_never_stops_the_others(caplog):
    s, state = lane_store(), MemoryState([REVIEW, BABIES])

    def drafter(text):
        if "preterm" in text:
            raise RuntimeError("caffeine must not be printed")
        return dict(ANSWER), "claude-opus-5-5"

    assert wd.run(state, live(s), drafter=drafter) == (
        "1 review read, 1 worth a post, 1 draft told, 1 to try again")
    assert "caffeine" not in caplog.text


def test_the_reader_is_asked_once_a_request_and_never_again_by_the_client(monkeypatch):
    made = []

    class Client:
        def with_options(self, **options):
            made.append(options)
            return self

        @property
        def messages(self):
            return SimpleNamespace(create=lambda **k: (made.append(k["timeout"]), SimpleNamespace(
                stop_reason="end_turn", model="claude-opus-5-5",
                content=[SimpleNamespace(type="text", text=json.dumps(NOTHING))]))[1])

    from collectors.core import claude
    monkeypatch.setattr(claude, "client", lambda: Client())
    wd.call_drafter("x")
    assert made == [{"max_retries": 0}, wd.REQUEST_S]


def test_a_draft_that_keeps_breaking_is_failed_with_its_reason_and_never_left_drafting():
    s, state = lane_store(), MemoryState([REVIEW])

    def broken(text):
        raise RuntimeError("no")

    for _ in range(wd.MAX_ATTEMPTS):
        assert state.rows[("rv-1", "42033594")]["status"] == "waiting"
        wd.run(state, live(s), drafter=broken)
    row = state.rows[("rv-1", "42033594")]
    assert row["status"] == "failed" and row["error"] == "The draft could not be made (RuntimeError)."


def test_a_review_waits_untouched_until_the_products_words_are_set():
    s, state = lane_store(), MemoryState([REVIEW], product=None)
    assert wd.run(state, live(s), drafter=answers()) == "0 reviews read, 0 worth a post, 0 drafts told"
    row = state.rows[("rv-1", "42033594")]
    assert row["status"] == "waiting" and row["attempts"] == 0
    state.product = PRODUCT
    assert wd.run(state, live(s), drafter=answers(ANSWER)).startswith("1 review read, 1 worth a post")


def test_drafts_that_cannot_be_told_never_hold_back_another_ingredients():
    papers = [{**REVIEW, "pmid": str(900 + k)} for k in range(7)]
    s, state = lane_store(), MemoryState(papers)
    for k in range(6):                                       # six drafts of an ingredient nobody is subscribed to
        state.rows[("rv-1", str(900 + k))]["ingredient_id"] = "ing-nobody"
    for p in papers:
        wd.draft_one(state, "rv-1", p["pmid"], drafter=answers(ANSWER))
    inner = live(s)

    class OneIngredient:
        asked = 0

        def watch_message(self, ingredient_id, text):
            self.asked += 1
            return inner.watch_message(ingredient_id, text) if ingredient_id == "ing-w" else 0

    notifier = OneIngredient()
    assert wd.run(state, notifier, drafter=None).endswith("1 draft told")
    assert state.rows[("rv-1", "906")]["post_told_at"] and not state.rows[("rv-1", "900")]["told_at"]
    assert notifier.asked == 3                               # the stuck ingredient is asked once a run, not six times


def test_a_person_telegram_refused_gets_the_draft_from_a_later_run():
    s, state = lane_store(), MemoryState([REVIEW])
    s.person["second"] = {"id": "second", "full_name": "A Second", "telegram_chat_id": 333, "role": "admin",
                          "active": True}
    s.subscription.append({"person_id": "second", "kind": "ingredient", "ingredient_id": "ing-w"})
    tg = Telegram(refuse={333})
    assert wd.run(state, live(s, tg), drafter=answers(ANSWER)).endswith("1 draft told")     # the owner has it
    assert {chat for chat, _ in tg.sent} == {111}
    tg.refuse = set()
    wd.run(state, live(s, tg), drafter=answers())
    assert [chat for chat, _ in tg.sent] == [111, 111, 333, 333]            # both messages, once, to her alone
    wd.run(state, live(s, tg), drafter=answers())
    assert len(tg.sent) == 4


@pytest.mark.parametrize("text, found", [("رقم 12 في القائمة", False), ("رقم 1 في القائمة", True), ("رقم 1.", True)])
def test_a_number_in_a_refused_entry_is_not_a_longer_number(text, found):
    assert bool(wd.refused(text, ["رقم 1"])) is found
