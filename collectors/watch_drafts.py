"""PHAROS — a drafted post from a review of a rival ingredient (migration 0118).

    python -m collectors.watch_drafts        every review waiting for its draft, then the drafts not told yet

The product watch lane's weekly reader keeps the reviews of the rival ingredients' unwanted effects in
``watch_paper`` (collectors/product_watch.py). This takes each one that waits, asks the reader — the same Claude
model the case reports use, signed in by federation (collectors/core/claude.py) — what the review found and whether
it is worth a post, and puts the post together:

    <the opening>                         the question the post starts from, from watch_product
    the reader's one or two sentences     what the review found, from its abstract alone
    <the product> <free of> <the rival>.  the product's own line, from watch_product
    الدليل: <journal>، <year>. <link>      the proof: the reference and its link, from the PubMed record
    <who asks the doctor first>           from watch_product
    <the price and how to order>          from watch_product
    <the fixed last line>                 from watch_product

It is a post that sells, and only the second block is the reader's. Everything said about the product, the proof and
the price are the collector's, so a post never leaves without its reference, and never with a claim about the
product that nobody approved. A post that carries a word of ``watch_product.never`` is asked for once more and then
withheld.

A draft worth a post goes on Telegram to the people subscribed to the watch ingredient by name, and to nobody else,
in two messages: the reading (what the review found, why it is worth a post, what to check in the paper first) and
then the post alone, ready to copy. A review not worth a post is kept and told to nobody. Nothing is published from
here: a person decides.

A run stops taking new reviews ``BUDGET_S`` seconds in, and one request to the reader waits ``REQUEST_S`` at most
and is never repeated by the client itself (a draft makes two requests at most), so the step always ends inside its
ten minutes in the collection (a step that ran out of time would turn the whole collection red). What is left waits
for the next run, four hours later.

The run's log is public: it prints counts only. The exit status is 1 only when the database cannot be reached.
"""

from __future__ import annotations

import html
import json
import logging
import re
import sys
import time
from typing import Any, Callable

from collectors.alerts import BRAND, Notifier, esc, esc_cut
from collectors.quality_drafts import MODEL, DraftFailed

log = logging.getLogger("collectors.watch_drafts")

MAX_TOKENS = 3000
MAX_ATTEMPTS = 3
STALE = "20 minutes"          # a draft started this long ago and never finished (the run died) is taken again
TELL_MAX = 5                  # drafts told in one run; the others go with the next runs
BUDGET_S = 280                # a run takes no new review after this long; the step has ten minutes in all
REQUEST_S = 120               # one request to the reader waits this long at most; a draft makes two at most
MAX_ABSTRACT = 12000          # characters of the abstract given to the reader

SYSTEM = """You read the abstract of one published review about an ingredient that some food supplements for \
weight management carry. The owner of another supplement, which does NOT carry that ingredient, wants to tell \
buyers on Facebook and Instagram in Egypt what research says about the ingredient's unwanted effects. You decide \
whether this review is worth a post and write the sentences that say what it found. He reads your draft, checks \
it against the paper and decides; nothing is published without him.

Rules:
- Use only what the abstract says. Never add an effect, a number, a dose or a group of people that is not in it. \
Keep every condition the review gives: who was studied, the dose, "may", "in some people", "at high doses". Never \
turn "may increase" into "increases", and never make a finding about one group sound like everybody's.
- verdict is "post" only when the review itself reports an unwanted effect of the ingredient in people who took it \
by mouth, clearly enough to say in one sentence. Otherwise it is "nothing": the review is about a benefit only, \
about animals, cells, newborn babies or a treatment given in hospital, about the ingredient as a material and not \
as something people swallow, finds no unwanted effect, or is too unsure to quote.
- summary_ar: one or two sentences in Egyptian Arabic for the owner: what the review looked at and what it found.
- reason_ar: one sentence in Egyptian Arabic: why it is, or is not, worth a post.
- to_check_ar: one or two sentences in Egyptian Arabic: what must be checked in the full paper before publishing, \
for one how the doses studied compare with what a capsule carries. Empty when the verdict is "nothing".
- post_ar: only when the verdict is "post"; otherwise empty. One or two sentences in everyday Egyptian Arabic, 45 \
words at most, spoken to buyers as a page speaks to its followers ("اللي أخدوا", "لقت"). Start with the \
ingredient's name. Say what the review found, with its conditions, and what kind of study it is (for example \
"مراجعة علمية لـ 48 دراسة"). Calm and factual: never frighten, never shame, no exclamation marks, no emoji, no \
hashtags. Write numbers as digits.
- The system puts a fixed opening before your sentences (how hard it is to choose and to find an answer one can \
trust) and after them the product's own line, the reference as the proof, the price and how to order. So never \
address the reader's health or body ("if you have ..."), never say who the ingredient or any product suits or does \
not suit, and never recommend anything: only what the review found.
- post_ar never names or hints at any product, brand, company or competitor, never says what any product does, \
never compares products, and never tells anyone to stop a medicine. It never promises or mentions losing weight, \
and never calls anything safe, natural, guaranteed, a medicine or a treatment.
- Do not write the source, a link, a price or anything about the owner's product: the system adds them.
- No markdown, no headings, no bullet symbols."""

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["post", "nothing"],
                    "description": "post: worth a post for buyers. nothing: not worth one."},
        "summary_ar": {"type": "string", "description": "What the review looked at and found, for the owner."},
        "reason_ar": {"type": "string", "description": "Why it is, or is not, worth a post."},
        "to_check_ar": {"type": "string", "description": "What to check in the full paper before publishing."},
        "post_ar": {"type": "string", "description": "The post's opening lines, only when the verdict is post."},
    },
    "required": ["verdict", "summary_ar", "reason_ar", "to_check_ar", "post_ar"],
    "additionalProperties": False,
}

FIELDS = tuple(SCHEMA["required"])

AGAIN = ("\n\nThe post you wrote for this review used words the product's advertising rules refuse: {words}. Write "
         "post_ar again without them and without any word that means the same. Keep the other fields.")
NO_PRODUCT = "No product is set beside this ingredient (watch_product), so no post can be made."
NO_ABSTRACT = "المراجعة منشورة من غير ملخص، فمفيش حاجة تتقري منها."
WITHHELD = "المسودة فيها كلمات قواعد الإعلانات بتمنعها ({words})، فاتحجبت. البوست ده يتكتب بالإيد."


# ───────────────────────────── what the reader is given ─────────────────────────────
def facts(row: dict) -> str:
    """The review as PubMed lists it, as the text the reader is given. Nothing about the product is sent."""
    year = row["published_on"].year if row.get("published_on") else None
    where = ", ".join(str(x) for x in (row.get("journal"), year) if x)
    lines = [
        f"The ingredient: {row['name_en']} (in Arabic: {row['name_ar']}).",
        "The review, as PubMed lists it:",
        f"Title: {row['title']}",
        f"Journal: {where or 'not given'}.",
        f"Kind: {', '.join(row.get('kinds') or []) or 'not given'}.",
        "Abstract:",
        (row.get("abstract") or "")[:MAX_ABSTRACT],
        "",
        "Decide the verdict and write the fields from this abstract only.",
    ]
    return "\n".join(lines)


def call_drafter(text: str, client: Any = None) -> tuple[dict, str]:
    """The reader's fields and the model that wrote them."""
    import anthropic

    from collectors.core import claude

    # No retry by the client itself: it would repeat a request that timed out twice more, each for REQUEST_S,
    # and carry the run past the step's ten minutes. A failure here waits for the next run instead.
    client = client or claude.client().with_options(max_retries=0)
    try:
        message = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM,
            messages=[{"role": "user", "content": text}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            timeout=REQUEST_S,
        )
    except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as exc:
        raise DraftFailed(f"The reader could not be reached ({type(exc).__name__}). Try again.",
                          passing=True) from exc
    except anthropic.WorkloadIdentityError as exc:
        raise DraftFailed("PHAROS could not sign in to the reader.", passing=True) from exc
    except anthropic.APIStatusError as exc:
        raise DraftFailed(f"The reader refused the request (HTTP {exc.status_code}).") from exc
    if message.stop_reason == "refusal":
        raise DraftFailed("The reader declined to draft this.")
    if message.stop_reason == "max_tokens":
        raise DraftFailed("The draft did not finish. Try again.", passing=True)
    body = next((b.text for b in message.content if b.type == "text"), "")
    try:
        draft = json.loads(body)
    except json.JSONDecodeError as exc:
        raise DraftFailed("The reader's answer was not complete. Try again.", passing=True) from exc
    clean = {f: str(draft.get(f) or "").strip() for f in FIELDS}
    if clean["verdict"] not in ("post", "nothing") or not clean["summary_ar"]:
        raise DraftFailed("The reader's answer was not complete. Try again.", passing=True)
    if clean["verdict"] == "post" and not clean["post_ar"]:
        raise DraftFailed("The reader found it worth a post and wrote none. Try again.", passing=True)
    if clean["verdict"] == "nothing":
        clean["post_ar"] = clean["to_check_ar"] = ""
    return clean, getattr(message, "model", None) or MODEL


# ───────────────────────────── the words a post never carries ─────────────────────────────
_LETTERS = "\u0621-\u064a"
_MARKS = re.compile("[\u064b-\u065f\u0670\u0640]")        # the vowel marks and the stretching line
_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
                       **{a: str(k) for k, a in enumerate("٠١٢٣٤٥٦٧٨٩")}})
# the small words Arabic writes joined to the next one: and, so, with, for, the
_JOINED = "(?:[وفبل]{0,2}(?:ال|لل)?)?"


def normal(text: str) -> str:
    """Arabic as it is compared: no vowel marks, one alef, one ha, Western digits, small letters, single spaces."""
    return " ".join(_MARKS.sub("", text or "").translate(_FOLD).lower().split())


def refused(text: str, never: list[str]) -> list[str]:
    """The entries of ``never`` that ``text`` carries, as they are written in the list. An Arabic entry is a whole
    word or phrase, with or without a joined small word before it; one ending in ``*`` is every word that starts
    with it. An entry in Latin letters is found anywhere, whatever its case."""
    hay, out = normal(text), []
    for entry in never or []:
        any_ending = entry.endswith("*")
        needle = normal(entry.rstrip("*"))
        if not needle:
            continue
        if re.search("[a-z]", needle):
            hit = needle in hay
        else:
            pattern = f"(?<![{_LETTERS}]){_JOINED}{re.escape(needle)}" + ("" if any_ending else f"(?![{_LETTERS}0-9])")
            hit = re.search(pattern, hay) is not None
        if hit and entry not in out:
            out.append(entry)
    return out


# ───────────────────────────── the post, put together ─────────────────────────────
def source_line(row: dict) -> str:
    """The proof: the reference and its link, from the PubMed record, never from the reader."""
    year = row["published_on"].year if row.get("published_on") else None
    where = "، ".join(str(x) for x in (row.get("journal"), year) if x)
    return f"الدليل: {where}. {row['url']}" if where else f"الدليل: {row['url']}"


def _lines(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").splitlines() if x.strip()]


def compose(found: str, row: dict) -> str:
    """The whole post, a post that sells: the product's opening, what the review found (the reader's), the
    product's own line, the proof, who asks the doctor first, the price and how to order, the fixed last line."""
    return "\n".join([*_lines(row["opening_ar"]), *_lines(found),
                      f"{row['product_ar']} {row['free_of_ar']} {row['name_ar']}.", source_line(row),
                      *_lines(row.get("care_ar")), *_lines(row["offer_ar"]), *_lines(row["closing_ar"])])


def reading_message(row: dict) -> str:
    """The first message: what the review is and found, in the owner's words, and what to check before posting."""
    day = row.get("published_on")
    head = " · ".join(x for x in (row.get("journal"), f"{day:%b %Y}" if day else None,
                                  ", ".join((row.get("kinds") or [])[:3])) if x)
    lines = [
        f"<b>{BRAND}</b> · product watch · draft post",
        f"<b>{esc(row['name_en'])}</b> · beside {esc(row['beside'])}",
        esc_cut(row["title"], 300),
        esc_cut(head, 200) if head else None,
        "",
        f"<b>الخلاصة:</b> {esc_cut(row.get('summary_ar'), 700)}",
        f"<b>ليه ينفع بوست:</b> {esc_cut(row.get('reason_ar'), 400)}",
        f"<b>يتراجع قبل النشر:</b> {esc_cut(row.get('to_check_ar'), 500)}" if row.get("to_check_ar") else None,
        "",
        ("البوست في الرسالة اللي بعد دي. مسودة: ما تتنشرش غير بموافقتك." if row.get("post_ar")
         else f"مفيش بوست جاهز: {esc_cut(row.get('error'), 400)}"),
        f'<a href="{html.escape(row["url"], quote=True)}">Open the reference</a>',
    ]
    return "\n".join(x for x in lines if x is not None)


# ───────────────────────────── the lane's table ─────────────────────────────
_WAITS = (f"not baseline and attempts < {MAX_ATTEMPTS} and (status = 'waiting' or "
          f"(status = 'drafting' and started_at < now() - interval '{STALE}'))")


class State:
    """``watch_paper`` and what stands beside it, over a ``Db`` (migration 0118). tests/test_watch_drafts.py has its
    twin in memory; tests/test_store_pg.py runs this one on the migrated schema."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def waiting(self) -> list[tuple[str, str]]:
        """The reviews to draft, oldest first. One whose watch ingredient has no product's words yet
        (watch_product) is left alone, with no attempt spent: it is drafted once they are set."""
        rows = self.db.fetchall(
            f"""select p.rival_id::text as rival_id, p.pmid
                  from watch_paper p join watch_rival r on r.id = p.rival_id
                 where exists (select 1 from watch_product w where w.ingredient_id = r.ingredient_id)
                   and {_WAITS}
                 order by p.first_seen_at, p.pmid""")
        return [(r["rival_id"], r["pmid"]) for r in rows]

    def claim(self, rival_id: str, pmid: str) -> dict | None:
        """Takes the review for this run, counting the attempt, with its rival ingredient and the product's words.
        None when it is not waiting."""
        row = self.db.fetchone(
            f"""update watch_paper set status = 'drafting', started_at = now(), attempts = attempts + 1
                 where rival_id = %(r)s::uuid and pmid = %(p)s and {_WAITS}
             returning rival_id::text as rival_id, pmid, title, journal, published_on, kinds, abstract, url,
                       attempts""", {"r": rival_id, "p": pmid})
        if row is None:
            return None
        beside = self.db.fetchone(
            """select r.name_en, r.name_ar, w.name_ar as product_ar, w.opening_ar, w.free_of_ar, w.care_ar,
                      w.offer_ar, w.closing_ar, w.never
                 from watch_rival r left join watch_product w on w.ingredient_id = r.ingredient_id
                where r.id = %(r)s::uuid""", {"r": rival_id})
        return {**row, **(beside or {})}

    def save(self, rival_id: str, pmid: str, *, status: str, fields: dict | None = None, post: str | None = None,
             model: str | None = None, error: str | None = None) -> None:
        f = fields or {}
        self.db.execute(
            """update watch_paper
                  set status = %(s)s, verdict = %(v)s, summary_ar = %(sum)s, reason_ar = %(why)s,
                      to_check_ar = %(chk)s, post_ar = %(post)s, model = %(m)s, error = %(e)s,
                      drafted_at = case when %(s)s = 'ready' then now() end
                where rival_id = %(r)s::uuid and pmid = %(p)s""",
            {"s": status, "v": f.get("verdict"), "sum": f.get("summary_ar") or None, "why": f.get("reason_ar") or None,
             "chk": f.get("to_check_ar") or None, "post": post, "m": model, "e": error, "r": rival_id, "p": pmid})

    def release(self, rival_id: str, pmid: str, error: str) -> None:
        """A draft this run took and could not finish for a reason of its own (not the reader's): it waits again,
        or is failed with the reason once its attempts are spent, never left "drafting" for ever."""
        self.db.execute(
            f"""update watch_paper
                   set status = case when attempts >= {MAX_ATTEMPTS} then 'failed' else 'waiting' end, error = %(e)s
                 where rival_id = %(r)s::uuid and pmid = %(p)s and status = 'drafting'""",
            {"r": rival_id, "p": pmid, "e": error})

    def untold(self) -> list[dict]:
        """The drafts worth a post whose reading, or whose post, has not reached its people yet; oldest first."""
        return self.db.fetchall(
            """select p.rival_id::text as rival_id, p.pmid, p.title, p.journal, p.published_on, p.kinds, p.url,
                      p.summary_ar, p.reason_ar, p.to_check_ar, p.post_ar, p.error, p.told_at, p.post_told_at,
                      r.name_en, r.ingredient_id::text as ingredient_id, g.inn_en as beside
                 from watch_paper p
                 join watch_rival r on r.id = p.rival_id
                 join ingredient g on g.id = r.ingredient_id
                where p.status = 'ready' and p.verdict = 'post'
                  and (p.told_at is null or (p.post_ar is not null and p.post_told_at is null))
                order by p.drafted_at, p.pmid""")

    def told(self, rival_id: str, pmid: str, what: str) -> None:
        column = {"reading": "told_at", "post": "post_told_at"}[what]
        self.db.execute(f"update watch_paper set {column} = now() where rival_id = %(r)s::uuid and pmid = %(p)s",
                        {"r": rival_id, "p": pmid})


# ───────────────────────────── one draft ─────────────────────────────
def draft_one(state: Any, rival_id: str, pmid: str, *,
              drafter: Callable[[str], tuple[dict, str]] = call_drafter) -> str:
    """Makes one draft; returns ``post``, ``nothing``, ``waiting`` (to try again), ``failed`` or ``skipped``."""
    row = state.claim(rival_id, pmid)
    if row is None:
        return "skipped"
    post = error = model = None
    try:
        if not row.get("product_ar"):
            raise DraftFailed(NO_PRODUCT)
        if not (row.get("abstract") or "").strip():
            fields = {"verdict": "nothing", "reason_ar": NO_ABSTRACT}
        else:
            text = facts(row)
            fields, model = drafter(text)
            never = row.get("never") or []
            words = refused(fields["post_ar"], never) if fields["verdict"] == "post" else []
            if words:                 # asked once more, told which words; a post still carrying one is withheld
                fields, model = drafter(text + AGAIN.format(words=", ".join(words)))
                words = refused(fields["post_ar"], never) if fields["verdict"] == "post" else []
            if fields["verdict"] == "post":
                if words:
                    error = WITHHELD.format(words="، ".join(words))
                else:
                    post = compose(fields["post_ar"], row)
    except DraftFailed as exc:
        again = exc.passing and int(row["attempts"]) < MAX_ATTEMPTS
        state.save(rival_id, pmid, status="waiting" if again else "failed", error=str(exc))
        log.warning("a watch draft %s: %s", "waits for the next run" if again else "failed", exc)
        return "waiting" if again else "failed"
    state.save(rival_id, pmid, status="ready", fields=fields, post=post, model=model, error=error)
    return fields["verdict"]


def tell_one(state: Any, notifier: Notifier, row: dict) -> bool:
    """Sends what of the draft has not reached its people: the reading, then the post alone. False when Telegram
    took neither or nobody is subscribed: the next run tries again from where this one stopped."""
    key = (row["rival_id"], row["pmid"])
    if row.get("told_at") is None:
        if notifier.watch_message(row["ingredient_id"], reading_message(row)) == 0:
            return False
        state.told(*key, "reading")
    if row.get("post_ar") and row.get("post_told_at") is None:
        if notifier.watch_message(row["ingredient_id"], esc(row["post_ar"])) == 0:
            return False
        state.told(*key, "post")
    return True


def run(state: Any, notifier: Notifier, *, drafter: Callable[[str], tuple[dict, str]] | None = call_drafter,
        clock: Callable[[], float] = time.monotonic) -> str:
    """Drafts the reviews that wait, for ``BUDGET_S`` seconds at most (``drafter`` None: the reader cannot be
    reached from this run, they wait), then tells the drafts not told yet. What was done, in words: counts only."""
    counts = {"post": 0, "nothing": 0, "waiting": 0, "failed": 0}
    started, left = clock(), 0
    for rival_id, pmid in (state.waiting() if drafter is not None else []):
        if clock() - started > BUDGET_S:          # out of time: untouched, it is the next run's
            left += 1
            continue
        try:
            status = draft_one(state, rival_id, pmid, drafter=drafter)
        except Exception as exc:  # noqa: BLE001 - one draft never stops the others
            log.error("a watch draft could not be made (%s)", type(exc).__name__)
            status = "waiting"
            try:
                state.release(rival_id, pmid, f"The draft could not be made ({type(exc).__name__}).")
            except Exception:  # noqa: BLE001 - left "drafting": it is taken again when stale
                pass
        if status in counts:
            counts[status] += 1
    # Five drafts told a run. A draft that cannot be told (nobody subscribed to its ingredient, Telegram refusing)
    # never holds back the ones behind it: the rest of its ingredient's drafts are passed over in this run, and
    # the other ingredients' go on.
    told, stuck = 0, set()
    for row in state.untold():
        if told >= TELL_MAX:
            break
        if row["ingredient_id"] in stuck:
            continue
        try:
            ok = tell_one(state, notifier, row)
        except Exception as exc:  # noqa: BLE001 - one message never stops the others
            log.error("a watch draft could not be told (%s)", type(exc).__name__)
            ok = False
        told += ok
        if not ok:
            stuck.add(row["ingredient_id"])
    # a person Telegram refused while another got the message (product watch news or a draft) is tried again
    retry = getattr(notifier, "retry_refused_watch", None)
    if retry is not None:
        try:
            again = retry()
            if again:
                log.info("%d product watch message(s) Telegram had refused arrived now", again)
        except Exception as exc:  # noqa: BLE001 - the retry never fails the run
            log.error("the refused product watch messages could not be tried again (%s)", type(exc).__name__)
    read = counts["post"] + counts["nothing"]
    return (f"{read} review{'' if read == 1 else 's'} read, {counts['post']} worth a post, "
            f"{told} draft{'' if told == 1 else 's'} told"
            + (f", {counts['waiting']} to try again" if counts["waiting"] else "")
            + (f", {counts['failed']} failed" if counts["failed"] else "")
            + (f", {left} left for the next run" if left else ""))


def main(argv: list[str] | None = None) -> int:
    import argparse

    argparse.ArgumentParser(prog="python -m collectors.watch_drafts",
                            description=__doc__.split("\n\n")[0]).parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from collectors.core import claude
    from collectors.core.context import install_log_redaction
    from collectors.core.db import Db
    from collectors.core.store import Store

    install_log_redaction()
    can_draft = claude.configured()
    if not can_draft:
        log.warning("no way to sign in to the reader in this run; the reviews wait")
    try:
        db = Db()
    except Exception as exc:  # noqa: BLE001 - no database is the one failure that fails the run
        log.error("the database cannot be reached: %s", type(exc).__name__)
        return 1
    try:
        store = Store(db)
        words = run(State(db), Notifier(store, store.settings()), drafter=call_drafter if can_draft else None)
    finally:
        db.close()
    print("watch drafts:", words)
    return 0


if __name__ == "__main__":
    sys.exit(main())
