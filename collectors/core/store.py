"""Every SQL statement the pipeline runs, behind one small interface.

``Store`` talks to Postgres through ``Db``. ``collectors.core.memstore.MemoryStore`` implements the same
methods in memory for fixture tests and ``--no-db`` local runs, so the runner, merging and alerts never
contain SQL themselves.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from typing import Any, Iterable

from collectors.core.db import Db, jsonb
from collectors.core.models import SourceConfig
from collectors.matching import Term

DEFAULT_SETTINGS: dict[str, Any] = {
    "telegram_dry_run": True,
    "digest_hour_cairo": 9,
    "backfill_months": 12,
}


def _decode(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _job(row: dict) -> dict:
    return {**row, "id": str(row["id"]),
            "ingredient_term_ids": [str(x) for x in row.get("ingredient_term_ids") or []],
            "class_term_ids": [str(x) for x in row.get("class_term_ids") or []],
            "cursor_document_id": str(row["cursor_document_id"]) if row.get("cursor_document_id") else None}


# the only note of a label run after which nothing is left to read (collectors/spc/run.py, SpcStats.error_text)
NONE_PUBLISHED_ONLY = r"^[0-9]+ product\(s\) without label text: the regulator publishes none for them$"


class Store:
    def __init__(self, db: Db) -> None:
        self.db = db

    def transaction(self):
        return self.db.transaction()

    def lock_issue_merge(self) -> None:
        """Until this transaction ends, no other run places a document among the issues (merge.merge_document): a
        backfill runs beside a collection (backfill.yml), and two runs each reading the other's anchor or copy
        before it was committed would give one event two issues."""
        self.db.execute("select pg_advisory_xact_lock(hashtext('pharos.merge_document'))")

    # ───────────────────────────── settings ─────────────────────────────
    def settings(self) -> dict[str, Any]:
        out = dict(DEFAULT_SETTINGS)
        for row in self.db.fetchall("select key, value from app_setting"):
            out[row["key"]] = _decode(row["value"])
        return out

    # ───────────────────────────── catalogue ─────────────────────────────
    def upsert_regulator(self, reg: dict) -> None:
        self.db.execute(
            """insert into regulator (id, country_code, country_name, name, languages, homepage)
               values (%(id)s, %(country_code)s, %(country_name)s, %(name)s, %(languages)s, %(homepage)s)
               on conflict (id) do update set country_code = excluded.country_code,
                 country_name = excluded.country_name, name = excluded.name,
                 languages = excluded.languages, homepage = excluded.homepage""",
            reg)

    def upsert_catalogue_source(self, src: SourceConfig, notes: str | None) -> None:
        """Insert or refresh an origin='catalogue' row. Rows a person added (origin='user') are never
        touched, and ``enabled`` is only set on insert: switching a source off is an admin's call."""
        self.db.execute(
            """insert into source (id, regulator_id, kind, channel, url, parser, languages, schedule,
                                   enabled, origin, expected_max_gap_days, notes, page_url)
               values (%(id)s, %(regulator_id)s, %(kind)s, %(channel)s, %(url)s, %(parser)s,
                       %(languages)s, %(schedule)s, %(enabled)s, 'catalogue', %(gap)s, %(notes)s,
                       %(page)s)
               on conflict (id) do update set regulator_id = excluded.regulator_id,
                 kind = excluded.kind, channel = excluded.channel, url = excluded.url,
                 parser = excluded.parser, languages = excluded.languages,
                 schedule = excluded.schedule, expected_max_gap_days = excluded.expected_max_gap_days,
                 notes = excluded.notes, page_url = excluded.page_url
               where source.origin = 'catalogue'""",
            {"id": src.id, "regulator_id": src.regulator_id, "kind": src.kind,
             "channel": src.channel, "url": src.url, "parser": src.parser,
             "languages": src.languages, "schedule": src.schedule, "enabled": src.enabled,
             "gap": src.expected_max_gap_days, "notes": notes, "page": src.page_url})

    def list_sources(self) -> list[dict]:
        return self.db.fetchall("select * from source order by id")

    def get_source(self, source_id: str) -> dict | None:
        return self.db.fetchone("select * from source where id = %(id)s", {"id": source_id})

    def country_code(self, regulator_id: str) -> str | None:
        row = self.db.fetchone("select country_code from regulator where id = %(i)s",
                               {"i": regulator_id})
        return row["country_code"] if row else None

    # ───────────────────────────── runs ─────────────────────────────
    def create_run(self, trigger: str, git_sha: str | None, schedule: str | None = None) -> str:
        row = self.db.fetchone(
            "insert into run (trigger, git_sha, schedule) values (%(t)s, %(g)s, %(s)s) returning id",
            {"t": trigger, "g": git_sha, "s": schedule})
        return str(row["id"])

    def finish_run(self, run_id: str, ok: bool) -> None:
        self.db.execute("update run set finished_at = now(), ok = %(ok)s where id = %(id)s",
                        {"ok": ok, "id": run_id})

    def label_watch_done(self, source_id: str, days: int = 3) -> bool:
        """This label source's weekly job finished well in the last ``days`` days, with nothing left to read
        again (a product whose regulator publishes no label is not left over)."""
        row = self.db.fetchone(
            """select exists (select 1 from source_run sr join run r on r.id = sr.run_id
                               where sr.source_id = %(s)s and r.schedule = 'weekly' and r.ok
                                 and sr.finished_at is not null and (sr.error is null or sr.error ~ %(n)s)
                                 and sr.started_at > now() - make_interval(days => %(d)s)) as done""",
            {"s": source_id, "d": days, "n": NONE_PUBLISHED_ONLY})
        return bool(row["done"])

    def start_source_run(self, run_id: str, source_id: str) -> str:
        row = self.db.fetchone(
            "insert into source_run (run_id, source_id) values (%(r)s, %(s)s) returning id",
            {"r": run_id, "s": source_id})
        return str(row["id"])

    def finish_source_run(self, source_run_id: str, *, http_status: int | None, items_seen: int,
                          items_new: int, items_matched: int, error: str | None,
                          duration_ms: int) -> None:
        self.db.execute(
            """update source_run set finished_at = now(), http_status = %(h)s, items_seen = %(s)s,
                 items_new = %(n)s, items_matched = %(m)s, error = %(e)s, duration_ms = %(d)s
               where id = %(id)s""",
            {"h": http_status, "s": items_seen, "n": items_new, "m": items_matched,
             "e": error, "d": duration_ms, "id": source_run_id})

    def set_source_state(self, source_id: str, *, health: str, consecutive_failures: int,
                         ok: bool = False, last_item_at: datetime | None = None) -> None:
        # Written only when a value changes (0116): a read that changes nothing leaves no new row version.
        # A complete read always writes, since last_ok_at moves to now() (the watchdog reads it).
        self.db.execute(
            """update source set health = %(h)s, consecutive_failures = %(f)s,
                 last_ok_at = case when %(ok)s then now() else last_ok_at end,
                 last_item_at = greatest(last_item_at, %(li)s)
               where id = %(id)s
                 and (%(ok)s
                      or health is distinct from %(h)s::source_health
                      or consecutive_failures is distinct from %(f)s
                      or last_item_at is distinct from greatest(last_item_at, %(li)s))""",
            {"h": health, "f": consecutive_failures, "ok": ok, "li": last_item_at, "id": source_id})

    # ───────────────────────────── documents ─────────────────────────────
    def record_filtered(self, source_id: str, dropped: list[tuple[str, str]]) -> None:
        """What a source's keyword or category filters left out this run (filtered_item, 0074)."""
        for title, why in dict(dropped).items():
            if title:
                self.db.execute(
                    """insert into filtered_item (source_id, title, reason) values (%(s)s, %(t)s, %(r)s)
                       on conflict (source_id, title) do update
                          set reason = excluded.reason, last_seen_at = now(),
                              times_seen = filtered_item.times_seen + 1""",
                    {"s": source_id, "t": title, "r": why})

    def known_external_ids(self, source_id: str) -> set[str]:
        rows = self.db.fetchall("select external_id from document where source_id = %(s)s",
                                {"s": source_id})
        return {r["external_id"] for r in rows}

    def literature_known_ids(self, source_id: str) -> set[str]:
        """The source's stored ids plus the PMC id of every stored paper (NCBI literature)."""
        rows = self.db.fetchall(
            "select external_id, structured->>'pmcid' as pmcid from document where source_id = %(s)s",
            {"s": source_id})
        return {r["external_id"] for r in rows} | {r["pmcid"] for r in rows if r["pmcid"]}

    def literature_papers(self, source_id: str) -> list[dict]:
        """The papers every OTHER literature source stored, with their ids: one paper is one document, whichever
        source found it first (collectors/parsers/_literature.py)."""
        return self.db.fetchall(
            """select d.id::text as id, d.external_id, d.structured ->> 'pmid' as pmid,
                      d.structured ->> 'pmcid' as pmcid, d.structured ->> 'doi' as doi
                 from document d join source s on s.id = d.source_id
                where s.kind = 'literature' and d.source_id <> %(s)s""",
            {"s": source_id})

    def literature_found_also(self, found: dict[str, dict[str, str]], db: str) -> None:
        """Record that ``db`` found these stored papers too (document id → search words → kind): ``found_in`` and
        ``queries`` of each, nothing else. A paper already saying so is left as it is."""
        from collectors.parsers._literature import found_also

        if not found:
            return
        rows = self.db.fetchall("select id::text as id, structured from document where id = any(%(ids)s::uuid[])",
                                {"ids": list(found)})
        changed = []
        for r in rows:
            old = _decode(r["structured"]) or {}
            new = found_also(old, db, found[r["id"]])
            if new != old:
                changed.append({"id": r["id"], "structured": new})
        if changed:
            self.db.execute(
                """update document d set structured = x.structured
                     from jsonb_to_recordset(%(rows)s) as x(id uuid, structured jsonb)
                    where d.id = x.id""",
                {"rows": jsonb(changed)})

    def literature_searches(self) -> dict[tuple[str, str], dict]:
        """Every literature search run so far (migration 0035; Europe PMC's since 0066), by (database, words)."""
        rows = self.db.fetchall(
            """select db, query, kind, look_back_from, history_until, look_back_done_at, last_searched_at
                 from literature_search""")
        return {(r["db"], r["query"]): r for r in rows}

    def save_literature_searches(self, rows: list[dict]) -> None:
        """Record this run's searches. A look-back finished once keeps its first finishing time; a new
        look-back (another start) starts unfinished."""
        if not rows:
            return
        self.db.execute(
            """insert into literature_search as ls (db, query, kind, look_back_from, history_until,
                 look_back_done_at, last_searched_at)
               select x.db, x.query, x.kind, x.look_back_from, x.history_until,
                      case when x.done then now() end, now()
                 from jsonb_to_recordset(%(rows)s) as x(db text, query text, kind text, look_back_from date,
                                                        history_until date, done boolean)
               on conflict (db, query) do update set
                 kind = excluded.kind,
                 look_back_from = excluded.look_back_from,
                 history_until = excluded.history_until,
                 look_back_done_at = case
                   when excluded.look_back_done_at is null then null
                   when ls.look_back_done_at is not null and ls.look_back_from = excluded.look_back_from
                     then ls.look_back_done_at
                   else excluded.look_back_done_at end,
                 last_searched_at = excluded.last_searched_at""",
            {"rows": jsonb([{**r, "look_back_from": r["look_back_from"].isoformat(),
                             "history_until": r["history_until"].isoformat(), "done": bool(r["done"])}
                            for r in rows])})

    def log_literature_searches(self, run_id: str | None, source_id: str, rows: list[dict]) -> None:
        """Every search this run sent, with the number of papers the database returned (migration 0101)."""
        if not rows:
            return
        try:
            run_id = str(uuid.UUID(str(run_id))) if run_id else None
        except ValueError:
            run_id = None
        self.db.execute(
            """insert into literature_search_log (run_id, source_id, db, query, kind, window_from, window_to, hits)
               select (select id from run where id = %(run)s::uuid), %(src)s, x.db, x.query, x.kind,
                      x.window_from, x.window_to, x.hits
                 from jsonb_to_recordset(%(rows)s) as x(db text, query text, kind text, window_from date,
                                                        window_to date, hits int)""",
            {"run": run_id, "src": source_id,
             "rows": jsonb([{**r, "window_from": r["window_from"].isoformat(),
                             "window_to": r["window_to"].isoformat()} for r in rows])})

    def insert_document(self, doc: dict) -> str | None:
        row = self.db.fetchone(
            """insert into document (source_id, external_id, url, title_orig, lang, doc_type,
                 published_date, sha256, r2_key, mime, bytes, extraction, structured, is_backfill)
               values (%(source_id)s, %(external_id)s, %(url)s, %(title_orig)s, %(lang)s,
                 %(doc_type)s, %(published_date)s, %(sha256)s, %(r2_key)s, %(mime)s, %(bytes)s,
                 %(extraction)s, %(structured)s, %(is_backfill)s)
               on conflict (source_id, external_id) do nothing returning id""",
            {**doc, "structured": jsonb(doc.get("structured")) if doc.get("structured") is not None
             else None})
        return str(row["id"]) if row else None

    def insert_attachment(self, att: dict) -> str:
        row = self.db.fetchone(
            """insert into attachment (document_id, url, filename, sha256, r2_key, mime, bytes,
                 extraction, words)
               values (%(document_id)s, %(url)s, %(filename)s, %(sha256)s, %(r2_key)s, %(mime)s,
                 %(bytes)s, %(extraction)s, %(words)s)
               on conflict (document_id, url) do update set sha256 = excluded.sha256
               returning id""", att)
        return str(row["id"])

    def insert_document_text(self, document_id: str, attachment_id: str | None, text: str) -> None:
        self.db.execute(
            "insert into document_text (document_id, attachment_id, text) values (%(d)s, %(a)s, %(t)s)",
            {"d": document_id, "a": attachment_id, "t": text.replace("\x00", "")})

    def insert_match(self, m: dict) -> None:
        self.db.execute(
            """insert into match (document_id, attachment_id, ingredient_id, class_id, term_id,
                 class_term_id, field, start_offset, end_offset, matched_text, snippet, confidence)
               values (%(document_id)s, %(attachment_id)s, %(ingredient_id)s, %(class_id)s,
                 %(term_id)s, %(class_term_id)s, %(field)s, %(start_offset)s, %(end_offset)s,
                 %(matched_text)s, %(snippet)s, %(confidence)s)""", m)

    # ───────────────────────────── watchlist ─────────────────────────────
    def load_terms(self) -> list[Term]:
        rows = self.db.fetchall(
            """select t.id, t.term, t.lang, t.mode::text as mode, t.exclusions, t.ingredient_id,
                      t.kind::text as kind
                 from ingredient_term t join ingredient i on i.id = t.ingredient_id
                where i.active""")
        terms = [Term(id=str(r["id"]), term=r["term"], lang=r["lang"], mode=r["mode"],
                      exclusions=tuple(r["exclusions"] or ()), ingredient_id=str(r["ingredient_id"]),
                      kind=r["kind"]) for r in rows]
        rows = self.db.fetchall(
            """select ct.id, ct.term, ct.lang, ct.mode::text as mode, ct.exclusions, ct.class_id
                 from class_term ct
                where exists (select 1 from ingredient_class ic join ingredient i
                                on i.id = ic.ingredient_id
                               where ic.class_id = ct.class_id and ic.enabled and i.active)""")
        terms += [Term(id=str(r["id"]), term=r["term"], lang=r["lang"], mode=r["mode"],
                       exclusions=tuple(r["exclusions"] or ()), class_id=str(r["class_id"]),
                       kind="class") for r in rows]
        return terms

    def class_ingredients(self) -> dict[str, list[str]]:
        rows = self.db.fetchall(
            """select ic.class_id, ic.ingredient_id from ingredient_class ic
                 join ingredient i on i.id = ic.ingredient_id where ic.enabled and i.active""")
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(str(r["class_id"]), []).append(str(r["ingredient_id"]))
        return out

    def active_ingredients(self) -> list[dict]:
        return self.db.fetchall(
            "select id, inn_en, atc_code, lane from ingredient where active order by inn_en")

    def watch_ingredient_ids(self) -> set[str]:
        """The active ingredients of the product watch lane (ingredient.lane = 'watch', migration 0117): watched
        for a product's own people, outside pharmacovigilance. Their notices and papers reach only the people
        subscribed to them by name."""
        rows = self.db.fetchall("select id from ingredient where active and lane = 'watch'")
        return {str(r["id"]) for r in rows}

    def watch_names(self, lang: str = "en") -> dict[str, list[str]]:
        """Each product watch ingredient's names in ``lang`` that a reader may search a source for, by its English
        name: the name itself first, then its other names matched as words (kind inn, salt or synonym, mode
        stem), as literature_names() gives them. Only the product watch readers call it."""
        rows = self.db.fetchall(
            """select i.inn_en, t.term
                 from ingredient i
                 left join ingredient_term t on t.ingredient_id = i.id and t.lang = %(l)s
                      and t.kind in ('inn', 'salt', 'synonym') and t.mode = 'stem'
                where i.active and i.lane = 'watch'
                order by i.inn_en, lower(t.term)""", {"l": lang})
        out: dict[str, list[str]] = {}
        for r in rows:
            names = out.setdefault(r["inn_en"], [r["inn_en"]])
            if r["term"] and r["term"].lower() not in {n.lower() for n in names}:
                names.append(r["term"])
        return out

    def class_words(self, lang: str = "en") -> dict[str, list[str]]:
        """Each active ingredient's words of the drug classes it searches in the literature (links enabled and
        literature, 0051) in ``lang``, by its English INN. Only the PubMed watch reads it."""
        rows = self.db.fetchall(
            """select i.inn_en, ct.term
                 from ingredient i
                 join ingredient_class ic on ic.ingredient_id = i.id and ic.enabled and ic.literature
                 join class_term ct on ct.class_id = ic.class_id and ct.lang = %(l)s
                where i.active
                order by i.inn_en, ct.term""", {"l": lang})
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(r["inn_en"], []).append(r["term"])
        return out

    def literature_names(self, lang: str = "en") -> dict[str, list[str]]:
        """Each active ingredient's other names in ``lang`` that the literature watch searches with its INN, by its
        English INN: kind inn, salt or synonym matched as a word (mode stem). Never a brand, a code, or an
        exact-only word (an acronym such as APAP, which titles also use for other things)."""
        rows = self.db.fetchall(
            """select i.inn_en, t.term
                 from ingredient i
                 join ingredient_term t on t.ingredient_id = i.id and t.lang = %(l)s
                where i.active and t.kind in ('inn', 'salt', 'synonym') and t.mode = 'stem'
                order by i.inn_en, lower(t.term)""", {"l": lang})
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(r["inn_en"], []).append(r["term"])
        return out

    def ingredients_without_spc(self) -> list[str]:
        """The pharmacovigilance ingredients still owed their first label look-up: no product found, and a working
        label source that has not been asked for them (spc_listing, 0091). After that the weekly watch asks."""
        rows = self.db.fetchall(
            """select i.id from ingredient i
                where i.active and i.lane <> 'watch'
                  and not exists (select 1 from spc_product p where p.ingredient_id = i.id)
                  and exists (select 1 from source s
                               where s.kind = 'spc' and s.enabled and s.health in ('unknown', 'ok')
                                 and not exists (select 1 from spc_listing l
                                                  where l.source_id = s.id and l.ingredient_id = i.id))""")
        return [str(r["id"]) for r in rows]

    def mah_names(self, ingredient_ids: Iterable[str]) -> list[str]:
        ids = list(ingredient_ids)
        if not ids:
            return []
        rows = self.db.fetchall(
            """select distinct mah from spc_product
                where ingredient_id = any(%(ids)s::uuid[]) and mah is not null and mah <> ''""",
            {"ids": ids})
        return [r["mah"] for r in rows]

    # ───────────────────────────── issues ─────────────────────────────
    def candidate_issues(self, ingredient_ids: Iterable[str], date_from: date,
                         date_to: date) -> list[dict]:
        """Issues sharing an ingredient whose first date falls in the window, with their documents
        (and each document's stored text) for scoring."""
        ids = list(ingredient_ids)
        if not ids:
            return []
        issues = self.db.fetchall(
            """select i.id, i.doc_type::text as doc_type, i.first_date, i.class_only,
                      i.anchor_document_id
                 from issue i
                where i.first_date between %(f)s and %(t)s
                  and i.doc_type <> 'literature'      -- a paper merges with nothing (merge.compatible)
                  and exists (select 1 from issue_ingredient ii
                               where ii.issue_id = i.id and ii.ingredient_id = any(%(ids)s::uuid[]))""",
            {"f": date_from, "t": date_to, "ids": ids})
        out = []
        for iss in issues:
            docs = self.db.fetchall(
                """select d.id, d.source_id, d.url, d.title_orig, d.doc_type::text as doc_type,
                          d.published_date, d.structured, r.country_code, idd.link::text as link,
                          idd.method::text as method,
                          coalesce((select string_agg(dt.text, E'\n') from document_text dt
                                     where dt.document_id = d.id), '') as text
                     from issue_document idd
                     join document d on d.id = idd.document_id
                     join source s on s.id = d.source_id
                     join regulator r on r.id = s.regulator_id
                    where idd.issue_id = %(i)s and idd.method <> 'suggested'""",
                {"i": iss["id"]})
            out.append({**iss, "id": str(iss["id"]),
                        "anchor_document_id": str(iss["anchor_document_id"])
                        if iss["anchor_document_id"] else None,
                        "documents": [{**d, "id": str(d["id"])} for d in docs]})
        return out

    def create_issue(self, *, doc_type: str, title: str, anchor_document_id: str,
                     first_date: date | None, class_only: bool, is_backfill: bool) -> str:
        row = self.db.fetchone(
            """insert into issue (doc_type, title, anchor_document_id, first_date, class_only,
                 is_backfill)
               values (%(dt)s, %(t)s, %(a)s, %(f)s, %(c)s, %(b)s) returning id""",
            {"dt": doc_type, "t": title, "a": anchor_document_id, "f": first_date,
             "c": class_only, "b": is_backfill})
        return str(row["id"])

    def link_document(self, issue_id: str, document_id: str, *, link: str, method: str,
                      score: int | None) -> None:
        self.db.execute(
            """insert into issue_document (issue_id, document_id, link, method, score)
               values (%(i)s, %(d)s, %(l)s, %(m)s, %(s)s)
               on conflict (issue_id, document_id) do nothing""",
            {"i": issue_id, "d": document_id, "l": link, "m": method, "s": score})

    def set_issue_anchor(self, issue_id: str, document_id: str, *, title: str, doc_type: str,
                         first_date: date | None, is_backfill: bool = True) -> None:
        """An EMA anchor arrived after its national copies: it becomes the issue's anchor (a fresh one
        takes the issue out of the backfill, so it alerts)."""
        self.db.execute(
            """update issue_document set link = 'copy'
                where issue_id = %(i)s and link = 'anchor' and document_id <> %(d)s""",
            {"i": issue_id, "d": document_id})
        self.db.execute(
            """update issue set anchor_document_id = %(d)s, title = %(t)s, doc_type = %(dt)s,
                 first_date = least(first_date, %(f)s), is_backfill = is_backfill and %(b)s,
                 current_since = case when is_backfill and not %(b)s then now() else current_since end,
                 updated_at = now() where id = %(i)s""",
            {"d": document_id, "t": title, "dt": doc_type, "f": first_date, "b": is_backfill,
             "i": issue_id})

    def mark_issue_current(self, issue_id: str) -> None:
        """A fresh document joined a history issue: it leaves the history, so it alerts and shows."""
        self.db.execute(
            """update issue set is_backfill = false, current_since = now(), updated_at = now()
                where id = %(i)s and is_backfill""",
            {"i": issue_id})

    def add_issue_ingredients(self, issue_id: str, ingredient_ids: Iterable[str]) -> None:
        for ing in ingredient_ids:
            self.db.execute(
                """insert into issue_ingredient (issue_id, ingredient_id) values (%(i)s, %(g)s)
                   on conflict do nothing""", {"i": issue_id, "g": ing})

    # ───────────────────────────── alerts ─────────────────────────────
    def issue_for_alert(self, issue_id: str) -> dict | None:
        row = self.db.fetchone(
            """select i.id, i.title, i.doc_type::text as doc_type, i.first_date, i.class_only,
                      i.is_backfill, d.id as document_id, d.url, d.title_orig, d.lang,
                      r.country_name, r.name as regulator_name, s.kind::text as source_kind,
                      (select array_agg(g.inn_en order by g.inn_en) from issue_ingredient ii
                         join ingredient g on g.id = ii.ingredient_id where ii.issue_id = i.id)
                        as ingredients
                 from issue i
                 join document d on d.id = i.anchor_document_id
                 join source s on s.id = d.source_id
                 join regulator r on r.id = s.regulator_id
                where i.id = %(i)s""", {"i": issue_id})
        if not row:
            return None
        row = dict(row)
        row["ingredient_ids"] = [str(r["ingredient_id"]) for r in self.db.fetchall(
            "select ingredient_id from issue_ingredient where issue_id = %(i)s", {"i": issue_id})]
        row["attachments"] = self.db.fetchall(
            """select url, filename, r2_key, mime, bytes from attachment
                where document_id = %(d)s order by bytes nulls last""", {"d": row["document_id"]})
        row["ingredients"] = row.get("ingredients") or []
        # every ingredient it names is in the product watch lane (0117): never pharmacovigilance's notice
        lanes = self.db.fetchall(
            "select id, lane from ingredient where id = any(%(ids)s::uuid[])", {"ids": row["ingredient_ids"]})
        row["watch_ids"] = [str(r["id"]) for r in lanes if r["lane"] == "watch"]
        row["watch_only"] = bool(lanes) and all(r["lane"] == "watch" for r in lanes)
        return row

    def subscribers(self, kind: str, ingredient_ids: Iterable[str] | None = None) -> list[dict]:
        ids = list(ingredient_ids or [])
        sql = """select distinct p.id as person_id, p.full_name, p.telegram_chat_id, p.role::text as role
                   from subscription s join person p on p.id = s.person_id
                  where s.kind = %(k)s and p.active and p.telegram_chat_id is not null"""
        params: dict[str, Any] = {"k": kind}
        if kind == "ingredient":
            # "Every ingredient" (ingredient_id null) is every pharmacovigilance ingredient: a notice whose
            # ingredients are all in the product watch lane (0117) reaches only who subscribed to one by name.
            sql += """ and (s.ingredient_id = any(%(ids)s::uuid[])
                            or (s.ingredient_id is null
                                and (not exists (select 1 from ingredient g where g.id = any(%(ids)s::uuid[]))
                                     or exists (select 1 from ingredient g
                                                 where g.id = any(%(ids)s::uuid[]) and g.lane <> 'watch'))))"""
            params["ids"] = ids
        if kind == "admin_health":
            sql += " and p.role = 'admin'"
        rows = self.db.fetchall(sql, params)
        return [{**r, "person_id": str(r["person_id"])} for r in rows]

    def admins(self) -> list[dict]:
        """Every active admin with Telegram linked, whatever they subscribed to (the monthly report)."""
        rows = self.db.fetchall(
            """select p.id as person_id, p.full_name, p.telegram_chat_id, p.role::text as role
                 from person p
                where p.role = 'admin' and p.active and p.telegram_chat_id is not null
                order by p.created_at""")
        return [{**r, "person_id": str(r["person_id"])} for r in rows]

    def reminder_people(self) -> list[dict]:
        """Every active reviewer and administrator with Telegram linked: who hears of the five-day clock."""
        rows = self.db.fetchall(
            """select p.id as person_id, p.full_name, p.telegram_chat_id, p.role::text as role
                 from person p
                where p.role in ('admin', 'reviewer') and p.active and p.telegram_chat_id is not null
                order by p.created_at""")
        return [{**r, "person_id": str(r["person_id"])} for r in rows]

    def eda_reminders(self, today: date, within_days: int = 2) -> list[dict]:
        """The findings whose clock to the Egyptian Drug Authority is late or due within ``within_days`` of
        ``today`` (v_eda_clock, 0041: the same computation as finding_state()), most late first."""
        rows = self.db.fetchall(
            """select issue_id::text as issue_id, ingredient_id::text as ingredient_id, ingredient, title, country,
                      day_zero, due, days_left, clock
                 from v_eda_clock
                where due <= %(d)s + %(w)s
                order by due, lower(title), issue_id""", {"d": today, "w": within_days})
        return [{**r, "days_left": int(r["days_left"])} for r in rows]

    def signal_reminders(self, today: date, within_days: int = 2) -> list[dict]:
        """The open signals whose current step is late or due within ``within_days`` of ``today``, most late
        first (0042). Read through overdue_items() (0029, kind 'signal'), asked for the last day in reach: it is
        security invoker and lists every signal on the collectors' own connection."""
        rows = self.db.fetchall(
            """select s.id::text as signal_id, s.ref, s.title, s.ingredient, s.ingredient_id::text as ingredient_id,
                      s.stage::text as stage, o.due as next_due, (o.due - %(d)s) as days_left
                 from overdue_items(%(d)s + %(w)s + 1) o
                 join v_signal_table s on s.id = o.ref_id
                where o.kind = 'signal'
                order by o.due, s.ref""", {"d": today, "w": within_days})
        return [{**r, "days_left": int(r["days_left"])} for r in rows]

    def capa_reminders(self, today: date, within_days: int = 2) -> list[dict]:
        """The CAPAs (0107) not done or effective whose due day is within ``within_days`` of ``today`` or past,
        and the done ones whose effectiveness check (0110, ``check`` true, ``due_on`` the check day) is, oldest
        first, with where each comes from and its owner. Read on the collectors' own connection (the tables'
        owner): the service key holds no right on them."""
        rows = self.db.fetchall(
            """select c.id::text as capa_id, c.ref, c.year, c.serial, c.status,
                      case when c.deviation_id is not null then 'deviation' else 'audit' end as source,
                      d.ref as deviation_ref, a.title as audit_title, o.number as observation_number,
                      coalesce(p.full_name, c.owner_other) as owner, n.due_on, (n.due_on - %(d)s) as days_left,
                      n.is_check
                 from capa c
                 cross join lateral (
                   select case when c.status = 'done' then c.effectiveness_due_on else c.due_on end as due_on,
                          c.status = 'done' as is_check) n
                 left join deviation d on d.id = c.deviation_id
                 left join audit_observation o on o.id = c.observation_id
                 left join audit a on a.id = o.audit_id
                 left join person p on p.id = c.owner_id
                where c.status <> 'effective'
                  and n.due_on is not null and n.due_on <= %(d)s + %(w)s
                order by n.due_on, c.year, c.serial""", {"d": today, "w": within_days})
        return [{**r, "days_left": int(r["days_left"]), "check": bool(r.pop("is_check"))} for r in rows]

    def audit_deadline_reminders(self, today: date, within_days: int = 2) -> list[dict]:
        """For each audit (0107) with a report received and not closed, its next deadline (collectors/quality.py,
        as quality_audit_deadlines() counts them) when it is within ``within_days`` of ``today`` or late."""
        from collectors.quality import due_audit_deadlines

        rows = self.db.fetchall(
            """select id::text as audit_id, kind, title, auditor, report_received_on, reviewed_on, meeting_on,
                      capa_drafted_on, capa_approved_on, capa_submitted_on
                 from audit
                where report_received_on is not null and status <> 'closed'""")
        return due_audit_deadlines(rows, today, within_days)

    def find_deviation_proposals(self, today: date) -> int:
        """Writes a proposed deviation (0108) for every deadline PHAROS keeps that passed unmet before ``today``
        (the five-day clock, a signal step, a CAPA, an audit deadline), once each; returns how many were new.
        The SQL is deviation_proposals_find(), granted to nobody but the owner this connection is."""
        row = self.db.fetchone("select deviation_proposals_find(%(d)s) as n", {"d": today})
        return int((row or {}).get("n") or 0)

    def deviation_proposals_waiting(self) -> int:
        """How many proposed deviations (0108) wait for a reviewer to record or dismiss them."""
        row = self.db.fetchone("select count(*) as n from deviation_proposal where status = 'proposed'")
        return int((row or {}).get("n") or 0)

    # ───────────────────────────── packs on request (0048) ─────────────────────────────
    REPORT_STALE = "2 hours"   # a build started this long ago and never finished (the run died) is taken again

    def report_requests_waiting(self) -> int:
        """How many packs wait to be made: queued, or a build that started over two hours ago and never ended."""
        row = self.db.fetchone(
            f"""select count(*) as n from report_request
                 where status = 'queued'
                    or (status = 'building' and started_at < now() - interval '{self.REPORT_STALE}')""")
        return int((row or {}).get("n") or 0)

    def claim_report_request(self) -> dict | None:
        """Takes the oldest waiting request for this run (a run in parallel skips it), marks it building and
        counts the attempt. Returns it with the name of the person who asked, or None."""
        row = self.db.fetchone(
            f"""with next as (
                  select id from report_request
                   where status = 'queued'
                      or (status = 'building' and started_at < now() - interval '{self.REPORT_STALE}')
                   order by requested_at, id
                   limit 1
                   for update skip locked)
                update report_request r
                   set status = 'building', attempts = r.attempts + 1, started_at = now()
                  from next
                 where r.id = next.id
             returning r.id::text as id, r.kind, r.ingredient_id::text as ingredient_id, r.from_day, r.to_day,
                       r.requested_by::text as requested_by, r.requested_at, r.attempts, r.error,
                       (select p.full_name from person p where p.id = r.requested_by) as requested_by_name,
                       (select i.inn_en from ingredient i where i.id = r.ingredient_id) as ingredient_name""")
        return dict(row) if row else None

    def finish_report_request(self, request_id: str, *, pdf_r2_key: str, pdf_sha256: str, xlsx_r2_key: str,
                              xlsx_sha256: str, git_sha: str | None, made_by_run: str | None) -> None:
        self.db.execute(
            """update report_request
                  set status = 'done', error = null, made_at = now(), pdf_r2_key = %(pk)s, pdf_sha256 = %(ps)s,
                      xlsx_r2_key = %(xk)s, xlsx_sha256 = %(xs)s, git_sha = %(g)s, made_by_run = %(r)s
                where id = %(id)s::uuid""",
            {"id": request_id, "pk": pdf_r2_key, "ps": pdf_sha256, "xk": xlsx_r2_key, "xs": xlsx_sha256,
             "g": git_sha, "r": made_by_run})

    def fail_report_request(self, request_id: str, error: str) -> None:
        self.db.execute("update report_request set status = 'failed', error = %(e)s where id = %(id)s::uuid",
                        {"id": request_id, "e": error[:1000]})

    def requeue_report_request(self, request_id: str, note: str) -> None:
        """A build cut short by its time budget waits for the next run, with the note shown on Reports."""
        self.db.execute("update report_request set status = 'queued', error = %(e)s where id = %(id)s::uuid",
                        {"id": request_id, "e": note[:1000]})

    def notified(self, person_id: str, issue_id: str, kind: str, *, real_only: bool = False) -> bool:
        """Delivered, or at least its text was: a PDF refused after the text went out still has a
        message id, and sending the text again would repeat it. With ``real_only`` a dry-run row does not
        count (the daily digest: a manual dry run never takes a notice out of the real one)."""
        return self.db.fetchone(
            """select 1 from notification where person_id = %(p)s and issue_id = %(i)s
                 and kind = %(k)s and (error is null or tg_message_id is not null)
                 and (not %(r)s or not dry_run) limit 1""",
            {"p": person_id, "i": issue_id, "k": kind, "r": real_only}) is not None

    def notified_since(self, person_id: str, kind: str, since: datetime, *, dry_run: bool = False) -> bool:
        """A ``kind`` message (with no issue) really reached this person since ``since``. A dry-run row counts
        only with ``dry_run``, so a manual dry run never takes the day's real message (audit, 6 Nov 2026)."""
        return self.db.fetchone(
            """select 1 from notification where person_id = %(p)s and kind = %(k)s and sent_at >= %(s)s
                 and (error is null or tg_message_id is not null)
                 and (not dry_run or %(d)s) limit 1""",
            {"p": person_id, "k": kind, "s": since, "d": dry_run}) is not None

    def told_since(self, kind: str, since: datetime, *, dry_run: bool = False) -> set[str]:
        """The people a ``kind`` message (with no notice) really reached since ``since``: delivered, not a dry
        run, never a refused one — the morning reminder's once-a-day gate. With ``dry_run`` the dry-run rows
        count too, so a dry run is once a day like the real thing. A message in parts reached them only when no
        part was refused after a delivered one (audit, 6 Nov 2026): the refused part is tried again."""
        rows = self.db.fetchall(
            """select distinct n.person_id::text as person_id from notification n
                where n.kind = %(k)s and n.issue_id is null and n.person_id is not null and n.sent_at >= %(s)s
                  and (n.error is null or n.tg_message_id is not null)
                  and (not n.dry_run or %(d)s)
                  and not exists (select 1 from notification m
                                   where m.kind = n.kind and m.person_id = n.person_id and m.issue_id is null
                                     and m.sent_at >= n.sent_at and m.id <> n.id
                                     and m.error is not null and m.tg_message_id is null
                                     and (not m.dry_run or %(d)s))""",
            {"k": kind, "s": since, "d": dry_run})
        return {r["person_id"] for r in rows}

    def delivered_texts(self, person_id: str, kind: str, since: datetime, *, dry_run: bool = False) -> set[str]:
        """The texts of the ``kind`` messages (with no notice) that really reached this person since ``since``:
        a retry sends only the parts they do not have."""
        rows = self.db.fetchall(
            """select summary from notification
                where person_id = %(p)s and kind = %(k)s and issue_id is null and sent_at >= %(s)s
                  and (error is null or tg_message_id is not null) and (not dry_run or %(d)s)""",
            {"p": person_id, "k": kind, "s": since, "d": dry_run})
        return {r["summary"] for r in rows if r["summary"]}

    def new_item_counts(self, since: datetime, until: datetime) -> list[dict]:
        """Per country, how many items the authorities published in [since, until) — new_items() in
        0032_sources_horizontal.sql, the very list the Sources screen shows."""
        rows = self.db.fetchall(
            """select country_name, count(*)::int as n from new_items(%(f)s, %(t)s)
                group by country_name order by country_name""", {"f": since, "t": until})
        return [{"country_name": r["country_name"], "n": int(r["n"])} for r in rows]

    def insert_notification(self, *, person_id: str | None, issue_id: str | None, kind: str,
                            dry_run: bool, tg_message_id: int | None, error: str | None,
                            summary: str, sent_at: datetime | None = None) -> None:
        self.db.execute(
            """insert into notification (person_id, issue_id, kind, dry_run, tg_message_id, error,
                 summary, sent_at)
               values (%(p)s, %(i)s, %(k)s, %(d)s, %(m)s, %(e)s, %(s)s, coalesce(%(t)s, now()))""",
            {"p": person_id, "i": issue_id, "k": kind, "d": dry_run, "m": tg_message_id,
             "e": error, "s": summary, "t": sent_at})

    def last_notification_at(self, kind: str, *, delivered_only: bool = False,
                             before: datetime | None = None, dry_run: bool = False) -> datetime | None:
        """With ``delivered_only``: the last one that really went out; a dry-run row counts only with
        ``dry_run``."""
        params: dict[str, Any] = {"k": kind}
        if before is not None:
            params["b"] = before
        row = self.db.fetchone(
            "select max(sent_at) as at from notification where kind = %(k)s"
            + (" and error is null" if delivered_only else "")
            + (" and not dry_run" if delivered_only and not dry_run else "")
            + (" and sent_at < %(b)s" if before is not None else ""), params)
        return row["at"] if row else None

    def refused_people(self, kind: str, since: datetime) -> list[str]:
        """People with a ``kind`` message refused since ``since`` whose issue has not reached them since
        (per issue: a digest delivered only partway still owes them the rest)."""
        rows = self.db.fetchall(
            """select distinct n.person_id from notification n
                where n.kind = %(k)s and n.error is not null and n.tg_message_id is null
                  and n.sent_at >= %(s)s and n.person_id is not null
                  and not exists (select 1 from notification m
                                   where m.kind = n.kind and m.person_id = n.person_id
                                     and m.issue_id is not distinct from n.issue_id
                                     and (m.error is null or m.tg_message_id is not null)
                                     and m.sent_at >= %(s)s)""",
            {"k": kind, "s": since})
        return [str(r["person_id"]) for r in rows]

    def refused_alerts(self, since: datetime) -> dict[str, set[str]]:
        """Issue -> the people whose immediate alert was first refused since ``since`` and who never got
        it. The window counts from the FIRST refusal: every retry writes a new refused row, and counting
        from the latest one would retry a blocked bot for ever."""
        rows = self.db.fetchall(
            """select n.issue_id, n.person_id from notification n
                where n.kind = 'immediate' and n.issue_id is not null and n.person_id is not null
                group by n.issue_id, n.person_id
               having bool_and(n.error is not null and n.tg_message_id is null)
                  and min(n.sent_at) >= %(s)s""",
            {"s": since})
        out: dict[str, set[str]] = {}
        for r in rows:
            out.setdefault(str(r["issue_id"]), set()).add(str(r["person_id"]))
        return out

    def refused_watch(self, since: datetime) -> list[dict]:
        """The product watch messages (immediate, with no notice) first refused since ``since`` that their person
        never got: {person_id, telegram_chat_id, summary}, for people still active with Telegram linked. The
        window counts from the first refusal, as for refused_alerts."""
        rows = self.db.fetchall(
            """select n.person_id::text as person_id, p.telegram_chat_id, n.summary
                 from notification n
                 join person p on p.id = n.person_id and p.active and p.telegram_chat_id is not null
                where n.kind = 'immediate' and n.issue_id is null and n.summary is not null and not n.dry_run
                group by n.person_id, p.telegram_chat_id, n.summary
               having bool_and(n.error is not null and n.tg_message_id is null)
                  and min(n.sent_at) >= %(s)s
                order by min(n.sent_at)""", {"s": since})
        return [dict(r) for r in rows]

    def class_only_issues_since(self, since: datetime) -> list[str]:
        rows = self.db.fetchall(
            """select i.id from issue i
                 join document d on d.id = i.anchor_document_id
                 join source s on s.id = d.source_id
                where i.class_only and not i.is_backfill
                  and (i.created_at > %(s)s or i.current_since > %(s)s)
                  and i.doc_type <> 'literature' and s.kind <> 'literature'   -- papers: never on Telegram
                order by coalesce(i.current_since, i.created_at) desc""", {"s": since})
        return [str(r["id"]) for r in rows]

    def case_reports_unchecked(self, limit: int) -> list[dict]:
        """The literature papers flagged as possible case reports whose title and abstract have not been checked
        for their ingredient's name yet (collectors/case_names.py), the oldest first: {id, structured}."""
        rows = self.db.fetchall(
            """select d.id::text as id, d.structured
                 from document d
                 join source s on s.id = d.source_id and s.kind = 'literature'
                where jsonb_typeof(d.structured -> 'case_report') = 'object'
                  and d.structured -> 'names_checked' is null
                order by d.first_seen_at, d.id
                limit %(n)s""", {"n": limit})
        return [{"id": r["id"], "structured": _decode(r["structured"]) or {}} for r in rows]

    def mark_case_names(self, kept: list[str], cleared: list[str], day: str) -> None:
        """Record the check of collectors/case_names.py: ``kept`` name their ingredient and keep the flag;
        ``cleared`` do not, so their flag is cleared (kept as ``case_report_was``). Both are marked checked."""
        if kept:
            self.db.execute(
                """update document set structured = structured || jsonb_build_object('names_checked', %(d)s::text)
                    where id = any(%(ids)s::uuid[])""", {"ids": kept, "d": day})
        if cleared:
            self.db.execute(
                """update document
                      set structured = structured || jsonb_build_object(
                            'case_report', 'null'::jsonb, 'case_report_was', structured -> 'case_report',
                            'names_checked', %(d)s::text)
                    where id = any(%(ids)s::uuid[])""", {"ids": cleared, "d": day})

    def case_report_papers_since(self, since: datetime) -> list[dict]:
        """Papers naming one of our ingredients that look like case reports, found since ``since``, newest
        first: for the daily message (collectors/alerts.py). The flag is ``structured.case_report`` as the
        parser stores it; a paper stored before the flag existed counts when PubMed types it Case Reports or
        its title says so (the words of v_case_report). Class-only papers and history never."""
        rows = self.db.fetchall(
            """select i.id, d.title_orig, d.structured ->> 'journal' as journal,
                      (d.first_seen_at at time zone 'Africa/Cairo')::date as day_zero,
                      coalesce((select array_agg(ii.ingredient_id::text order by g.inn_en) from issue_ingredient ii
                                  join ingredient g on g.id = ii.ingredient_id where ii.issue_id = i.id),
                               '{}') as ingredient_ids,
                      coalesce((select array_agg(g.inn_en order by g.inn_en) from issue_ingredient ii
                                  join ingredient g on g.id = ii.ingredient_id where ii.issue_id = i.id),
                               '{}') as ingredients
                 from issue i
                 join document d on d.id = i.anchor_document_id
                 join source s on s.id = d.source_id
                where (i.doc_type = 'literature' or s.kind = 'literature')
                  and not i.class_only and not i.is_backfill
                  and (i.created_at > %(s)s or i.current_since > %(s)s)
                  -- a product watch ingredient's paper (0117) is no case for pharmacovigilance's daily message
                  and (not exists (select 1 from issue_ingredient ii where ii.issue_id = i.id)
                       or exists (select 1 from issue_ingredient ii join ingredient g on g.id = ii.ingredient_id
                                   where ii.issue_id = i.id and g.lane <> 'watch'))
                  and (d.structured -> 'case_report' is not null and d.structured -> 'case_report' <> 'null'::jsonb
                       or d.structured -> 'case_report' is null
                          and (coalesce(d.structured -> 'pubtype', '[]'::jsonb) ? 'Case Reports'
                               or d.title_orig ~* '\\m(case report|case reports|case series|a case of)\\M'))
                order by coalesce(i.current_since, i.created_at) desc""", {"s": since})
        return [{**r, "id": str(r["id"]), "ingredient_ids": list(r["ingredient_ids"] or []),
                 "ingredients": list(r["ingredients"] or [])} for r in rows]

    # ───────────────────────────── drug classes (collectors/classes.py) ─────────────────────────────
    def ingredients_for_classes(self) -> list[dict]:
        """Active ingredients with an ATC code, and the codes of the classes they belong to."""
        rows = self.db.fetchall(
            """select i.id, i.inn_en, i.atc_code,
                      coalesce(array_agg(c.code) filter (where c.code is not null), '{}') as class_codes
                 from ingredient i
                 left join ingredient_class ic on ic.ingredient_id = i.id
                 left join drug_class c on c.id = ic.class_id
                where i.active and i.atc_code is not null
                group by i.id order by i.inn_en""")
        return [{**r, "id": str(r["id"]), "class_codes": list(r["class_codes"] or [])} for r in rows]

    def drug_class_id(self, code: str) -> str | None:
        row = self.db.fetchone("select id from drug_class where code = %(c)s", {"c": code})
        return str(row["id"]) if row else None

    def create_drug_class(self, *, code: str, name_en: str, wikidata_qid: str | None,
                          terms: Iterable[dict]) -> str:
        """A class made from the ATC code, with its words. An existing class (same code) is never
        changed: its id is returned as it is."""
        with self.db.transaction():
            row = self.db.fetchone(
                """insert into drug_class (code, name_en, origin, wikidata_qid)
                   values (%(c)s, %(n)s, 'atc', %(q)s) on conflict (code) do nothing returning id""",
                {"c": code, "n": name_en, "q": wikidata_qid})
            if row is None:
                return self.drug_class_id(code) or ""
            class_id = str(row["id"])
            for t in terms:
                self.db.execute(
                    """insert into class_term (class_id, lang, term, mode, source)
                       values (%(c)s, %(l)s, %(t)s, %(m)s, %(s)s) on conflict (class_id, lang, term) do nothing""",
                    {"c": class_id, "l": t["lang"], "t": t["term"], "m": t["mode"], "s": t["source"]})
            return class_id

    def link_ingredient_class(self, ingredient_id: str, class_id: str, *, relation: str = "group",
                              enabled: bool = True) -> None:
        """Links the ingredient to the class as its 'group' (searched), its 'parent' (shown, not searched until
        an administrator switches it on) or a 'manual' group. A link that exists is never changed."""
        self.db.execute(
            """insert into ingredient_class (ingredient_id, class_id, relation, enabled)
               values (%(i)s, %(c)s, %(r)s, %(e)s)
               on conflict do nothing""", {"i": ingredient_id, "c": class_id, "r": relation, "e": enabled})

    # ───────────────────────────── the check of the past (collectors/rematch.py) ─────────────────────────────
    def rematch_open_job(self) -> dict | None:
        row = self.db.fetchone("select * from rematch_job where finished_at is null")
        return _job(row) if row else None

    def rematch_due_terms(self) -> tuple[list[str], list[str]]:
        """Words added or changed since they were last checked against the past (rematched_at older than
        changed_at, or never), of watched ingredients and of the classes those search (enabled links)."""
        ing = self.db.fetchall(
            """select t.id from ingredient_term t join ingredient i on i.id = t.ingredient_id
                where i.active and (t.rematched_at is null or t.rematched_at < t.changed_at)
                order by t.id""")
        cls = self.db.fetchall(
            """select ct.id from class_term ct
                where (ct.rematched_at is null or ct.rematched_at < ct.changed_at)
                  and exists (select 1 from ingredient_class ic join ingredient i on i.id = ic.ingredient_id
                               where ic.class_id = ct.class_id and ic.enabled and i.active)
                order by ct.id""")
        return [str(r["id"]) for r in ing], [str(r["id"]) for r in cls]

    def rematch_create_job(self, *, since: date, ingredient_term_ids: list[str], class_term_ids: list[str],
                           trigger: str) -> dict:
        row = self.db.fetchone(
            """insert into rematch_job (trigger, since, ingredient_term_ids, class_term_ids)
               values (%(t)s, %(s)s, %(i)s::uuid[], %(c)s::uuid[]) returning *""",
            {"t": trigger, "s": since, "i": ingredient_term_ids, "c": class_term_ids})
        return _job(row)

    def rematch_terms(self, ingredient_term_ids: list[str], class_term_ids: list[str]) -> list[Term]:
        """The job's words as they are now (a word removed meanwhile is simply not there)."""
        rows = self.db.fetchall(
            """select t.id, t.term, t.lang, t.mode::text as mode, t.exclusions, t.ingredient_id,
                      t.kind::text as kind
                 from ingredient_term t join ingredient i on i.id = t.ingredient_id
                where i.active and t.id = any(%(ids)s::uuid[])""", {"ids": ingredient_term_ids})
        terms = [Term(id=str(r["id"]), term=r["term"], lang=r["lang"], mode=r["mode"],
                      exclusions=tuple(r["exclusions"] or ()), ingredient_id=str(r["ingredient_id"]),
                      kind=r["kind"]) for r in rows]
        rows = self.db.fetchall(
            """select ct.id, ct.term, ct.lang, ct.mode::text as mode, ct.exclusions, ct.class_id
                 from class_term ct where ct.id = any(%(ids)s::uuid[])""", {"ids": class_term_ids})
        terms += [Term(id=str(r["id"]), term=r["term"], lang=r["lang"], mode=r["mode"],
                       exclusions=tuple(r["exclusions"] or ()), class_id=str(r["class_id"]),
                       kind="class") for r in rows]
        return terms

    def rematch_documents(self, *, since: date, before: datetime, after_id: str | None,
                          limit: int) -> list[dict]:
        """The next stored notices to check, in id order after ``after_id``: dated ``since`` or later (the
        publication date, else the Cairo day it was first seen), first seen before the job started, not a
        label (SPC) or a literature record. Each comes with its kept text, its attachments, the words that
        already matched it and the issue it belongs to (with the ingredients it names)."""
        docs = self.db.fetchall(
            """select d.id, d.source_id, d.url, d.title_orig, d.lang, d.doc_type::text as doc_type,
                      d.published_date, d.structured, d.r2_key, d.mime, s.parser,
                      r.country_code
                 from document d
                 join source s on s.id = d.source_id
                 join regulator r on r.id = s.regulator_id
                where s.kind not in ('spc', 'literature')
                  and d.first_seen_at < %(b)s
                  and coalesce(d.published_date, (d.first_seen_at at time zone 'Africa/Cairo')::date) >= %(s)s
                  and (%(a)s::uuid is null or d.id > %(a)s::uuid)
                order by d.id
                limit %(n)s""",
            {"s": since, "b": before, "a": after_id, "n": limit})
        return self._with_context(docs)

    def _with_context(self, docs: list[dict]) -> list[dict]:
        """Each notice with its kept text, its attachments, the words that already matched it and its issue."""
        if not docs:
            return []
        ids = [str(d["id"]) for d in docs]
        texts: dict[str, list[dict]] = {}
        for r in self.db.fetchall(
                """select document_id, attachment_id, text from document_text
                    where document_id = any(%(ids)s::uuid[])""", {"ids": ids}):
            texts.setdefault(str(r["document_id"]), []).append(
                {"attachment_id": str(r["attachment_id"]) if r["attachment_id"] else None, "text": r["text"]})
        atts: dict[str, list[dict]] = {}
        for r in self.db.fetchall(
                """select id, document_id, url, r2_key, mime, extraction::text as extraction from attachment
                    where document_id = any(%(ids)s::uuid[]) order by document_id, id""", {"ids": ids}):
            atts.setdefault(str(r["document_id"]), []).append(
                {**r, "id": str(r["id"]), "document_id": str(r["document_id"])})
        matched: dict[str, set[str]] = {}
        for r in self.db.fetchall(
                """select document_id, coalesce(term_id, class_term_id) as term from match
                    where document_id = any(%(ids)s::uuid[]) and coalesce(term_id, class_term_id) is not null""",
                {"ids": ids}):
            matched.setdefault(str(r["document_id"]), set()).add(str(r["term"]))
        issues: dict[str, dict] = {}
        for r in self.db.fetchall(
                """select distinct on (idd.document_id) idd.document_id, i.id, i.class_only,
                          (select coalesce(array_agg(ii.ingredient_id::text), '{}') from issue_ingredient ii
                            where ii.issue_id = i.id) as ingredients
                     from issue_document idd join issue i on i.id = idd.issue_id
                    where idd.document_id = any(%(ids)s::uuid[]) and idd.method <> 'suggested'
                    order by idd.document_id, coalesce(i.anchor_document_id = idd.document_id, false) desc,
                             i.created_at""",
                {"ids": ids}):
            issues[str(r["document_id"])] = {"id": str(r["id"]), "class_only": r["class_only"],
                                             "ingredients": set(r["ingredients"] or ())}
        # An original several notices share (one list page for all its rows) is not a notice's own text.
        keys = sorted({d["r2_key"] for d in docs if d["r2_key"]})
        shared = {r["r2_key"] for r in self.db.fetchall(
            """select r2_key from document where r2_key = any(%(k)s) group by r2_key having count(*) > 1""",
            {"k": keys})} if keys else set()
        out = []
        for d in docs:
            k = str(d["id"])
            out.append({**d, "id": k, "texts": texts.get(k, []), "attachments": atts.get(k, []),
                        "matched_terms": matched.get(k, set()), "issue": issues.get(k),
                        "shared_original": d["r2_key"] in shared})
        return out

    # ───────────────────────────── the matching audit (0075) ─────────────────────────────
    def audit_terms(self) -> list[Term]:
        """The words that name a watched ingredient itself: its INN in every language, its salts, brands and
        codes (not the synonyms a lookup proposed)."""
        rows = self.db.fetchall(
            """select t.id, t.term, t.lang, t.mode::text as mode, t.exclusions, t.ingredient_id, t.kind::text as kind
                 from ingredient_term t join ingredient i on i.id = t.ingredient_id
                where i.active and t.kind::text in ('inn', 'salt', 'brand', 'code')""")
        return [Term(id=str(r["id"]), term=r["term"], lang=r["lang"], mode=r["mode"],
                     exclusions=tuple(r["exclusions"] or ()), ingredient_id=str(r["ingredient_id"]),
                     kind=r["kind"]) for r in rows]

    def audit_candidates(self, words: list[str]) -> list[str]:
        """Stored notices (not labels or literature) whose title, fields or kept text contain any of ``words``,
        found in the database so no notice's text is downloaded to look; the matcher then decides."""
        if not words:
            return []
        pats = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in words]
        rows = self.db.fetchall(
            """select d.id from document d join source s on s.id = d.source_id
                where s.kind not in ('spc', 'literature')
                  and (d.title_orig ilike any(%(p)s) or d.structured::text ilike any(%(p)s)
                       or exists (select 1 from document_text t where t.document_id = d.id and t.text ilike any(%(p)s)))
                order by d.id""", {"p": pats})
        return [str(r["id"]) for r in rows]

    def audit_documents(self, ids: list[str]) -> list[dict]:
        docs = self.db.fetchall(
            """select d.id, d.source_id, d.url, d.title_orig, d.lang, d.doc_type::text as doc_type,
                      d.published_date, d.structured, d.r2_key, d.mime, s.parser, r.country_code
                 from document d join source s on s.id = d.source_id join regulator r on r.id = s.regulator_id
                where d.id = any(%(ids)s::uuid[]) order by d.id""", {"ids": ids})
        return self._with_context(docs)

    def audit_names(self) -> list[dict]:
        """English synonyms and brands a lookup proposed (Wikidata, PubChem), with their ingredient's RxNorm id."""
        return self.db.fetchall(
            """select t.id::text as id, t.ingredient_id::text as ingredient_id, t.term, t.kind::text as kind,
                      t.source, i.rxcui
                 from ingredient_term t join ingredient i on i.id = t.ingredient_id
                where i.active and i.rxcui is not null and t.lang = 'en'
                  and t.kind::text in ('synonym', 'brand') and t.source in ('wikidata', 'pubchem')""")

    def record_match_audit(self, rows: list[dict]) -> None:
        for r in rows:
            self.db.execute(
                """insert into match_audit (ingredient_id, names_checked, notices_named, unlinked_found,
                                            linked_now, left_over, flagged_names, unchecked_names)
                   values (%(ingredient_id)s, %(names_checked)s, %(notices_named)s, %(unlinked_found)s,
                           %(linked_now)s, %(left_over)s::jsonb, %(flagged_names)s::jsonb, %(unchecked_names)s)""",
                {**r, "left_over": json.dumps(r["left_over"]), "flagged_names": json.dumps(r["flagged_names"])})

    def record_list_check(self, rows: list[dict]) -> None:
        """The weekly list check's rows, one per source (list_check, 0096)."""
        for r in rows:
            self.db.execute(
                """insert into list_check (source_id, listed, stored, older, missing, filtered, missing_items,
                                           complete, error)
                   values (%(source_id)s, %(listed)s, %(stored)s, %(older)s, %(missing)s, %(filtered)s,
                           %(missing_items)s::jsonb, %(complete)s, %(error)s)""",
                {**r, "missing_items": json.dumps(r["missing_items"])})

    def rematch_advance(self, job_id: str, *, cursor: str, checked: int = 0, reread: int = 0,
                        matched: int = 0, issues_created: int = 0) -> None:
        self.db.execute(
            """update rematch_job set cursor_document_id = %(c)s,
                 documents_checked = documents_checked + %(k)s, documents_reread = documents_reread + %(r)s,
                 documents_matched = documents_matched + %(m)s, issues_created = issues_created + %(i)s
               where id = %(j)s""",
            {"c": cursor, "k": checked, "r": reread, "m": matched, "i": issues_created, "j": job_id})

    def rematch_finish(self, job_id: str, *, mark_checked: bool = True) -> None:
        """The job's words are checked as they were when it started; one changed since stays due. A job that
        checked only part of the past (``mark_checked`` false) leaves every word due."""
        with self.db.transaction():
            job = self.db.fetchone(
                "update rematch_job set finished_at = now() where id = %(j)s returning *", {"j": job_id})
            if not job or not mark_checked:
                return
            self.db.execute(
                """update ingredient_term set rematched_at = %(at)s
                    where id = any(%(ids)s::uuid[]) and changed_at <= %(at)s""",
                {"at": job["started_at"], "ids": job["ingredient_term_ids"]})
            self.db.execute(
                """update class_term set rematched_at = %(at)s
                    where id = any(%(ids)s::uuid[]) and changed_at <= %(at)s""",
                {"at": job["started_at"], "ids": job["class_term_ids"]})

    def set_issue_names_ingredient(self, issue_id: str) -> None:
        """A class-only issue whose notice turns out to name a watched ingredient is no longer class-only."""
        self.db.execute("update issue set class_only = false, updated_at = now() where id = %(i)s and class_only",
                        {"i": issue_id})

    # ───────────────────────────── probe ─────────────────────────────
    def get_probe(self, probe_id: str) -> dict | None:
        return self.db.fetchone("select * from probe_result where id = %(i)s", {"i": probe_id})

    def update_probe(self, probe_id: str, **fields: Any) -> None:
        allowed = {"status", "channel_detected", "parser_detected", "items", "error", "finished_at"}
        sets, params = [], {"id": probe_id}
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(k)
            sets.append(f"{k} = %({k})s")
            params[k] = jsonb(v) if k == "items" else v
        if sets:
            self.db.execute(f"update probe_result set {', '.join(sets)} where id = %(id)s", params)
