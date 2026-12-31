"""PHAROS — e-mail newsletters as a source (Fimea, TGA, FDA MedWatch, famhp VIG-news): reads ``inbound_email``.

Sources: ``fimea-email``, ``tga-email``, ``fda-email``, ``famhp-email`` and ``hc-email``, and ``tga-alerts`` and
``tga-updates``, which read their part of ``tga-email``'s mail (below). Fimea's web site sits behind a Cloudflare check that
PHAROS never tries to pass, and TGA drops non-browser clients, so both regulators' e-mail
newsletters are subscribed to by the PHAROS mailbox. ``collectors.core.imap_inbox`` (A1) stores each
message whose From domain is on the source's ``options.from_domains`` in ``inbound_email``
(``source_id``, ``received_at``, ``from_addr``, ``subject``, ``r2_key`` of the raw message,
``text_body``, ``html_body``, ``processed_at``). This parser turns those rows into items.

One item per message by default: title = the subject exactly as sent (Finnish/Swedish for Fimea),
``body_text`` = the plain text (or the HTML converted to text), the published date = the date it
was received. With ``split_links`` set, every link in the HTML body whose href matches that regex
becomes its own item instead (title = link text, the message subject kept in ``structured``) — for
digests that list several notices.

``Item.url`` is the first link to ``web_domain`` in the message (the notice on the regulator's
site), else an address on it printed as a link's text (TGA's links all run through its mail service, whose
robots.txt refuses automated readers, so they are never followed), else ``options.web_url``, else
``email:<row id>``, which the Sources screen opens as the stored e-mail. Links into a blocked site are kept as
URLs only — never fetched (``fetch_attachments`` false). A GovDelivery click-tracking link
(``links-N.govdelivery.com/CL0/<address>/…``) is read as the address it leads to.

A message that is not a notice gives no item: a reply ("RE: Inscription VIG-news"), an automatic
reply ("automatisch antwoord - ADR - réponse automatique") or a subscription mail ("Welcome to FDA's
Email Updates"), the three kinds the mailbox received on 5 Nov 2026 (``NOT_A_NOTICE``), and any subject
matching the source's ``exclude_subjects`` regex. It stays archived and is marked processed.

Rows are read when unprocessed, or received within ``reread_days`` (14) — the runner's
``(source_id, external_id)`` dedupe makes a re-read harmless. ``processed_at`` is set only once a
row is done: at once when it gives no item (filtered out), else by ``after_store`` when every item
it gave is stored. A message whose item failed, or waits for the next run, stays unprocessed and is
read again however old it is.

One regulator, several lists: a source with ``mailbox`` reads the messages stored for that other source whose
subject matches its ``subjects`` regex. The mailbox source leaves those messages alone through ``hand_over``
(``{source id: the same regex}``), but only while the other source is switched on, so switching one off never
loses its notices: they stay with the mailbox source. A message one of them has stored is never stored again by
another, whichever way the switches are moved.

Options: ``from_domains`` (read by imap_inbox), ``mailbox``, ``subjects``, ``hand_over``, ``doc_type_rules`` (as in
``generic_html``, on the title), ``web_domain`` (``fimea.fi`` / ``tga.gov.au``),
``web_url``, ``split_links``, ``doc_type`` (``newsletter``), ``fetch_attachments`` (false),
``reread_days`` (14), ``include_keywords`` / ``exclude_keywords``, ``exclude_subjects``; ``lang``
(source language).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import unquote, urlsplit

from collectors.parsers._html_util import absolute, block_text, clean, keep, node_text
from collectors.parsers.base import Item, SourceConfig, soup
from collectors.parsers.generic_html import doc_type_for

SQL = """select id, received_at, from_addr, subject, r2_key, text_body, html_body, processed_at
           from inbound_email
          where source_id = %(sid)s
            and (processed_at is null or received_at > now() - make_interval(days => %(days)s))
          order by received_at desc
          limit 500"""
MARK = "update inbound_email set processed_at = now() where id = any(%(ids)s::uuid[]) and processed_at is null"
SWITCHED_ON = "select id from source where enabled and id = any(%(ids)s)"
STORED = "select external_id from document where source_id = any(%(sids)s) and external_id = any(%(ids)s)"
# The same rule as not_a_notice in migration 0068_mail_not_a_notice.sql.
NOT_A_NOTICE = re.compile(
    r"^\s*(re|aw|sv|antw|antwort|réf|ref|tr|fw|fwd|wg)\s*:"              # a reply or a forward
    r"|automatic reply|auto[- ]?reply|automatisch antwoord|réponse automatique|abwesenheitsnotiz"
    r"|out of office|automaattinen vastaus"                             # an automatic reply
    r"|^\s*welcome to\b|subscription (confirmed|confirmation)|confirm your subscription"
    r"|you are (now )?(subscribed|registered)",                         # a subscription mail
    re.I)
_GOVDELIVERY_CLICK = re.compile(r"^https?://links(?:-\d+)?\.govdelivery\.com/CL0/([^/]+)/", re.I)


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _body(row: dict) -> str:
    text = (row.get("text_body") or "").strip()
    if text:
        return "\n".join(clean(ln) for ln in text.splitlines() if clean(ln))
    if row.get("html_body"):
        return block_text(soup(row["html_body"]))
    return ""


def unwrap(url: str) -> str:
    """The address behind a GovDelivery click-tracking link; any other link unchanged."""
    m = _GOVDELIVERY_CLICK.match(url)
    if m:
        target = unquote(m.group(1))
        if target.startswith(("http://", "https://")):
            return target
    return url


def not_a_notice(subject: str, source: SourceConfig) -> bool:
    """A reply, an automatic reply or a subscription mail, or a subject the source excludes."""
    if NOT_A_NOTICE.search(subject or ""):
        return True
    extra = (source.options or {}).get("exclude_subjects")
    return bool(extra) and re.search(extra, subject or "", re.I) is not None


def _links(row: dict) -> list[tuple[str, str]]:
    if not row.get("html_body"):
        return [(unwrap(u), "") for u in re.findall(r"https?://[^\s<>\")']+", row.get("text_body") or "")]
    doc = soup(row["html_body"])
    out = []
    for a in doc.select("a[href]"):
        href = a["href"].strip()
        if href.startswith(("http://", "https://")):
            out.append((unwrap(absolute(href, href)), node_text(a)))
    return out


def _printed_address(links: list[tuple[str, str]], domain: str) -> str | None:
    """An address on ``domain`` that a link shows as its own text."""
    for _, text in links:
        if re.fullmatch(r"https?://\S+", text):
            host = (urlsplit(text).hostname or "").lower()
            if host == domain or host.endswith("." + domain):
                return text
    return None


def _own_rows(ctx, source: SourceConfig, rows: list[dict]) -> list[dict]:
    """The rows this source is to read, where one regulator's mail is shared by several sources."""
    opts = source.options or {}
    mailbox, others = opts.get("mailbox"), opts.get("hand_over") or {}
    if mailbox:
        rows = [r for r in rows if re.search(opts["subjects"], r.get("subject") or "", re.I)]
    elif others:
        on = {r["id"] for r in ctx.db.fetchall(SWITCHED_ON, {"ids": list(others)})}
        rows = [r for r in rows if not any(re.search(rx, r.get("subject") or "", re.I)
                                           for sid, rx in others.items() if sid in on)]
    else:
        return rows
    if rows:
        held = {r["external_id"] for r in ctx.db.fetchall(
            STORED, {"sids": [mailbox] if mailbox else list(others), "ids": [f"email:{r['id']}" for r in rows]})}
        rows = [r for r in rows if f"email:{r['id']}" not in held]
    return rows


def items_from_rows(rows: list[dict], source: SourceConfig) -> list[Item]:
    opts = source.options or {}
    lang = source.lang
    domain = (opts.get("web_domain") or "").lower()
    split = re.compile(opts["split_links"]) if opts.get("split_links") else None
    kind = {"doc_type": "newsletter", **opts}
    fetch_att = bool(opts.get("fetch_attachments", False))
    items: list[Item] = []
    for row in rows:
        rid = str(row["id"])
        subject = clean(row.get("subject")) or "(no subject)"
        if not_a_notice(subject, source):
            continue                     # a reply, an automatic reply or a subscription mail
        received = _day(row.get("received_at"))
        body = _body(row)
        links = _links(row)
        meta = {"inbound_email_id": rid, "from": row.get("from_addr"), "subject": subject,
                "raw_r2_key": row.get("r2_key")}
        if split is not None:
            seen: set[str] = set()
            for url, text in links:
                if not split.search(url) or url in seen or not text:
                    continue
                seen.add(url)
                if not keep(source, text, subject):
                    continue
                items.append(Item(external_id=url, url=url, title=text, published=received,
                                  doc_type=doc_type_for(text, kind), lang=lang, body_text=text,
                                  attachment_urls=[url] if fetch_att else [],
                                  structured=meta))
            if seen:
                continue
        if not keep(source, subject, body):
            continue
        web = next((u for u, _ in links if domain and domain in u.lower()), None) \
            or (_printed_address(links, domain) if domain else None)
        url = web or opts.get("web_url") or f"email:{rid}"
        pdfs = [u for u, _ in links if u.lower().split("?")[0].endswith(".pdf")] if fetch_att \
            else []
        items.append(Item(external_id=f"email:{rid}", url=url, title=subject, published=received,
                          doc_type=doc_type_for(subject, kind), lang=lang, body_text=body or None,
                          attachment_urls=pdfs, structured=meta))
    return items


def list_items(ctx, source: SourceConfig) -> list[Item]:
    if ctx.db is None:
        return []
    days = int((source.options or {}).get("reread_days", 14))
    box = (source.options or {}).get("mailbox") or source.id
    rows = _own_rows(ctx, source, ctx.db.fetchall(SQL, {"sid": box, "days": days}))
    items = items_from_rows(rows, source)
    giving = {(it.structured or {}).get("inbound_email_id") for it in items}
    nothing = [str(r["id"]) for r in rows if r.get("processed_at") is None and str(r["id"]) not in giving]
    if nothing and not getattr(ctx, "dry_run", False):
        ctx.db.execute(MARK, {"ids": nothing})       # filtered out: nothing to store
    return items


def after_store(ctx, source: SourceConfig, items: list[Item], stored: set[str]) -> None:
    """Mark a message processed only when every item it gave is stored (called by the runner)."""
    if ctx.db is None or getattr(ctx, "dry_run", False):
        return
    pending: dict[str, bool] = {}
    for it in items:
        rid = (it.structured or {}).get("inbound_email_id")
        if rid:
            pending[rid] = pending.get(rid, True) and it.external_id in stored
    done = [rid for rid, ok in pending.items() if ok]
    if done:
        ctx.db.execute(MARK, {"ids": done})
