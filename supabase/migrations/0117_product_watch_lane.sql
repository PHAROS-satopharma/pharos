-- PHAROS — the product watch lane (23 December 2026).
--
-- The owner's decision: an ingredient of one of the company's food supplements (Garcinia cambogia) is watched on
-- the same authorities, PubMed, Europe PMC and ClinicalTrials.gov as every other ingredient, but it is not
-- pharmacovigilance. It must stay out of the QPPV's Telegram, her signed weekly report and the five-day clock,
-- and the people who asked for it want to hear of every new study as well as every notice.
--
--   ingredient.lane   'pv' (every ingredient until today, and the default) or 'watch'.
--
-- What 'watch' changes, and nothing else:
--   * "Every ingredient" on Telegram (subscription.ingredient_id null) means every pharmacovigilance ingredient.
--     A notice whose ingredients are all in the watch lane goes only to who subscribed to one of them by name
--     (collectors/core/store.py, subscribers). A notice that also names a pharmacovigilance ingredient is
--     pharmacovigilance's notice as before.
--   * A paper that names only watch ingredients is sent at once to those subscribers (collectors/alerts.py); it is
--     never a "possible case report" of the daily message.
--   * The daily and weekly reports leave a watch ingredient out (collectors/report_weekly.py), the monthly format
--     leaves its notices out (collectors/report.py), and the case reader does not match it (collectors/cases).
--   * A notice of the watch lane takes no decision: review_event refuses it, so it can never start the five-day
--     clock, open a signal or become a proposed deviation.
--   * The list of new items does not mark an item "names one of ours" for a watch ingredient alone, and the
--     literature references' whole-period count leaves a watch ingredient's own searches out.
--   * ingredient_readiness() names, as the people who hear of a watch ingredient, only its own subscribers.
--
-- Two readers of the watch lane keep what they find in their own tables, outside the sources the reports list
-- (collectors/product_watch.py, weekly): LiverTox's chapter on the ingredient (its date of last update, read from
-- its PubMed book record) and the FDA's adverse event reports for food and supplements that name it (openFDA
-- food/event, CAERS).

alter table ingredient
  add column lane text not null default 'pv' check (lane in ('pv', 'watch'));

comment on column ingredient.lane is
  'pv: a pharmacovigilance ingredient. watch: the product watch lane (0117), outside the QPPV''s Telegram, reports and clock.';

-- Every ingredient the notice names is in the watch lane (a notice naming none is not).
create function issue_watch_only(p_issue uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from issue_ingredient ii where ii.issue_id = p_issue)
     and not exists (select 1 from issue_ingredient ii
                       join ingredient g on g.id = ii.ingredient_id
                      where ii.issue_id = p_issue and g.lane <> 'watch')
$$;
revoke all on function issue_watch_only(uuid) from public, anon;
grant execute on function issue_watch_only(uuid) to authenticated, service_role;

-- A notice of the watch lane takes no pharmacovigilance decision. Every clock, signal and proposed deviation
-- starts from a decision (review_event), so this one refusal keeps the lane out of all of them.
create function review_event_not_product_watch() returns trigger
language plpgsql set search_path = public as $$
begin
  if issue_watch_only(new.issue_id) then
    raise exception 'This notice belongs to the product watch, not to pharmacovigilance: it takes no decision.'
      using errcode = '22023';
  end if;
  return new;
end $$;

create trigger review_event_not_product_watch
  before insert on review_event
  for each row execute function review_event_not_product_watch();

-- ───────────────────────────── the list of new items ─────────────────────────────
-- As 0068; an item is marked as naming one of ours only for a pharmacovigilance ingredient or a class.
create or replace function new_items(p_from timestamptz, p_to timestamptz default now())
returns table (
  document_id     uuid,
  source_id       text,
  regulator_id    text,
  regulator_name  text,
  country_name    text,
  country_code    text,
  source_kind     source_kind,
  title_orig      text,
  lang            text,
  link            text,
  published_date  date,
  first_seen_at   timestamptz,
  doc_type        doc_type,
  matched         boolean,
  r2_key          text,
  mime            text,
  email_id        uuid,
  email_r2_key    text
)
language sql stable security invoker set search_path = public as $$
  select d.id, d.source_id, r.id, r.name, r.country_name, r.country_code, s.kind, d.title_orig, d.lang,
         document_link(d, s, r),
         d.published_date, d.first_seen_at, d.doc_type,
         exists (select 1 from match m
                   left join ingredient g on g.id = m.ingredient_id
                  where m.document_id = d.id and (m.ingredient_id is null or g.lane <> 'watch')),
         d.r2_key, d.mime,
         case when d.structured ->> 'inbound_email_id' ~* '^[0-9a-f-]{36}$'
              then (d.structured ->> 'inbound_email_id')::uuid end,
         d.structured ->> 'raw_r2_key'
    from document d
    join source s on s.id = d.source_id
    join regulator r on r.id = s.regulator_id
   where d.first_seen_at >= p_from
     and d.first_seen_at < coalesce(p_to, now())
     and not d.is_backfill
     and s.kind not in ('spc', 'literature')
     and not (s.channel = 'email' and mail_not_a_notice(d.title_orig))
$$;

-- ───────────────────────────── her literature references ─────────────────────────────
-- As 0101; with no ingredient, the searches counted are pharmacovigilance's.
create or replace function literature_refs_week(p_ingredient uuid, p_from date, p_to date) returns jsonb
language plpgsql stable security definer set search_path = public as $$
declare
  v_from    timestamptz := p_from::timestamp at time zone 'Africa/Cairo';
  v_to      timestamptz := (p_to + 1)::timestamp at time zone 'Africa/Cairo';
  v_classes uuid[];
  v_lit     uuid[];
  v_name    text;
  v_words   text[];
begin
  if p_ingredient is not null then
    perform ingredient_screen_check(p_ingredient, p_from, p_to);
    select coalesce(array_agg(ic.class_id), '{}'),
           coalesce(array_agg(ic.class_id) filter (where ic.enabled and ic.literature), '{}')
      into v_classes, v_lit
      from ingredient_class ic where ic.ingredient_id = p_ingredient;
    select lower(regexp_replace(btrim(i.inn_en), '\s+', ' ', 'g')) into v_name from ingredient i where i.id = p_ingredient;
    select array_agg(w) into v_words from (
      select v_name as w
      union
      select lower(regexp_replace(btrim(ct.term), '\s+', ' ', 'g'))
        from class_term ct where ct.class_id = any (v_lit) and ct.lang = 'en') x;
  else
    if not screen_reader() then
      raise exception 'Only a member of the team can read the literature references.' using errcode = '42501';
    end if;
    if p_from is null or p_to is null or p_to < p_from then
      raise exception 'Choose days whose end is on or after their start.' using errcode = '22023';
    end if;
    if p_to - p_from > 365 then
      raise exception 'Choose at most 366 days.' using errcode = '22023';
    end if;
  end if;

  return coalesce((
    with log as (
      select l.db, l.query, l.hits, l.searched_at
        from literature_search_log l
       where l.searched_at >= v_from and l.searched_at < v_to
         and (p_ingredient is null or l.query = any (v_words))
         -- with no ingredient: pharmacovigilance's searches, never a product watch ingredient's own name
         and (p_ingredient is not null
              or not exists (select 1 from ingredient g
                              where g.lane = 'watch'
                                and lower(regexp_replace(btrim(g.inn_en), '\s+', ' ', 'g')) = l.query))
    ),
    -- the reads of the literature sources in those days that failed; each database is read by its parser's source
    fails as (
      select d.db, count(*) as n
        from source_run sr
        join source s on s.id = sr.source_id and s.kind = 'literature'
        join (values ('pubmed', 'pubmed'), ('pmc', 'pubmed'), ('europepmc', 'europepmc')) as d(db, parser)
          on d.parser = s.parser
       where sr.started_at >= v_from and sr.started_at < v_to
         and source_run_failed(sr.error)
       group by d.db
    ),
    papers as (
      select d.structured
        from (select m.document_id as doc_id
                from match m
               where p_ingredient is not null
                 and (m.ingredient_id = p_ingredient or m.class_id = any (v_classes))
               group by m.document_id) h
        join document d on d.id = h.doc_id
        join source s on s.id = d.source_id
       where s.kind = 'literature'
         and d.first_seen_at >= v_from and d.first_seen_at < v_to
    ),
    refs as (
      select r.* from literature_ref r
       where r.active
          or exists (select 1 from literature_check c
                      where c.ref_id = r.id and c.checked_at >= v_from and c.checked_at < v_to)
    )
    select jsonb_agg(jsonb_build_object(
             'id', r.id, 'scope', r.scope, 'name', r.name, 'url', r.url, 'note', r.note, 'active', r.active,
             'by_hand', cardinality(r.searched_in) = 0,
             'searched_in', to_jsonb(r.searched_in), 'journal_like', r.journal_like,
             'searches', (select count(*) from log where log.db = any (r.searched_in)),
             'name_searches', (select count(*) from log where log.db = any (r.searched_in)
                                                          and (p_ingredient is null or log.query = v_name)),
             'last_searched', (select max(log.searched_at) from log where log.db = any (r.searched_in)),
             'hits', (select coalesce(sum(log.hits), 0) from log where log.db = any (r.searched_in)),
             'failed_reads', (select coalesce(sum(f.n), 0) from fails f where f.db = any (r.searched_in)),
             'found', case when p_ingredient is null or cardinality(r.searched_in) = 0 then null else
                        (select count(*) from papers pp
                          where jsonb_typeof(pp.structured -> 'found_in') = 'array'
                            and (pp.structured -> 'found_in') ?| r.searched_in
                            and (r.journal_like is null
                                 or coalesce(pp.structured ->> 'journal', '')
                                    ilike '%' || replace(replace(replace(r.journal_like, '\', '\\'), '%', '\%'),
                                                         '_', '\_') || '%')) end,
             'checks', (select count(*) from literature_check c
                         where c.ref_id = r.id and c.checked_at >= v_from and c.checked_at < v_to),
             'found_checks', (select count(*) from literature_check c
                               where c.ref_id = r.id and c.result = 'found'
                                 and c.checked_at >= v_from and c.checked_at < v_to),
             'check', (select jsonb_build_object('result', c.result, 'note', c.note, 'checked_at', c.checked_at,
                                                 'checked_by', coalesce(p.full_name, 'a former member'))
                         from literature_check c left join person p on p.id = c.checked_by
                        where c.ref_id = r.id and c.checked_at >= v_from and c.checked_at < v_to
                        order by c.result = 'found' desc, c.checked_at desc limit 1))
           order by r.scope, r.sort, lower(r.name))
      from refs r), '[]'::jsonb);
end $$;
revoke all on function literature_refs_week(uuid, date, date) from public, anon;
grant execute on function literature_refs_week(uuid, date, date) to authenticated;

-- ───────────────────────────── how far an ingredient is prepared ─────────────────────────────
-- As 0113; only the people who hear of it changed.
create or replace function ingredient_readiness(p_ingredient uuid) returns jsonb
language plpgsql stable security definer set search_path = public as $$
declare
  v_ing        ingredient%rowtype;
  v_linked     int;         -- classes linked to it, searched or not
  v_classes    uuid[];      -- the linked classes whose words are searched
  v_lit        uuid[];      -- of them, the ones also searched on PubMed and PMC (0051, ingredient_class.literature)
  v_words      text[];      -- the English words searched: the name and the English class words
  v_name       text;        -- the name, as its PubMed search is stored
  v_names      jsonb;
  v_class      jsonb;
  v_past       jsonb;
  v_ncbi       jsonb;
  v_epmc       jsonb;
  v_labels     jsonb;
  v_eurd       jsonb;
  v_telegram   jsonb;
  v_ready      boolean;
begin
  if not screen_reader() then
    raise exception 'Only a member of the team can read how far an ingredient is prepared.' using errcode = '42501';
  end if;
  select * into v_ing from ingredient where id = p_ingredient;
  if not found then
    raise exception 'That ingredient is not on the watchlist.' using errcode = 'P0002';
  end if;
  -- Every class linked to it (made from the ATC code by the daily run, or given by hand), and of them the ones
  -- whose words are searched: a class switched off in its search profile (0049, ingredient_class.enabled; the
  -- class above its group starts off) is searched nowhere, so nothing is waited for on its words. The column is
  -- 0049's: PL/pgSQL reads it when the function runs, so 0045 can be applied before or after 0049.
  select count(*) into v_linked from ingredient_class ic where ic.ingredient_id = p_ingredient;
  select coalesce(array_agg(ic.class_id), '{}') into v_classes
    from ingredient_class ic where ic.ingredient_id = p_ingredient and ic.enabled;
  select coalesce(array_agg(ic.class_id), '{}') into v_lit
    from ingredient_class ic where ic.ingredient_id = p_ingredient and ic.enabled and ic.literature;

  -- names: a name in how many of the languages the authorities write in (a code is not a name)
  with langs as (
    select distinct unnest(r.languages) as lang from regulator r
  ), named as (
    select distinct t.lang from ingredient_term t where t.ingredient_id = p_ingredient and t.kind <> 'code'
  )
  select jsonb_build_object(
           'languages_with_a_name', (select count(*) from named),
           'of',                    (select count(*) from langs),
           'missing', coalesce((select jsonb_agg(l.lang order by l.lang) from langs l
                                 where l.lang not in (select lang from named)), '[]'::jsonb))
    into v_names;

  -- class: the classes linked to it (made from the ATC code or added by hand), and the words of those searched
  select jsonb_build_object(
           'atc',       v_ing.atc_code is not null,
           'classes',   v_linked,
           'words',     (select count(*) from class_term ct where ct.class_id = any (v_classes)),
           'confirmed', coalesce((select bool_and(dc.confirmed_at is not null) from drug_class dc
                                   where dc.id = any (v_classes)), false))
    into v_class;

  -- the check of the past: a word is due while rematched_at is null or older than its last change (0034)
  with due as (
    select count(*) as n
      from (select t.rematched_at, t.changed_at from ingredient_term t
             where t.ingredient_id = p_ingredient and t.kind <> 'code'
            union all
            select ct.rematched_at, ct.changed_at from class_term ct where ct.class_id = any (v_classes)) w
     where w.rematched_at is null or w.rematched_at < w.changed_at
  )
  select jsonb_build_object(
           'done',        (select n from due) = 0,
           'words_due',   (select n from due),
           'job_running', exists (select 1 from rematch_job j where j.finished_at is null))
    into v_past;

  -- the English words searched: the name and the English class words (0035); Europe PMC's count is over all of them
  select coalesce(array_agg(distinct w), '{}') into v_words
    from (select lower(btrim(regexp_replace(v_ing.inn_en, '\s+', ' ', 'g'))) as w
          union all
          select lower(btrim(regexp_replace(ct.term, '\s+', ' ', 'g')))
            from class_term ct where ct.class_id = any (v_lit) and ct.lang = 'en') x
   where w <> '';
  -- NCBI: what holds Ready is the name's own PubMed search (titles and abstracts) and its look-back
  v_name := lower(btrim(regexp_replace(coalesce(v_ing.inn_en, ''), '\s+', ' ', 'g')));
  with runs as (
    select ls.look_back_done_at, ls.last_searched_at
      from literature_search ls
     where ls.db = 'pubmed' and ls.query = v_name and v_name <> ''
  )
  select jsonb_build_object(
           'searches',       (select count(*) from runs),
           'expected',       case when v_name <> '' then 1 else 0 end,
           'look_back_done', v_name <> ''
                             and coalesce((select bool_and(look_back_done_at is not null) from runs), false),
           'last_run',       (select max(last_searched_at) from runs))
    into v_ncbi;

  -- Europe PMC (0066): the same words, once each; its look-back fills in the background and holds nothing (0092)
  with runs as (
    select ls.look_back_done_at, ls.last_searched_at
      from literature_search ls
     where ls.query = any (v_words) and ls.db = 'europepmc'
  )
  select jsonb_build_object(
           'watched',        exists (select 1 from source s where s.id = 'europepmc' and s.enabled),
           'holds_ready',    false,
           'searches',       (select count(*) from runs),
           'expected',       cardinality(v_words),
           'look_back_done', cardinality(v_words) > 0
                             and (select count(*) from runs) = cardinality(v_words)
                             and coalesce((select bool_and(look_back_done_at is not null) from runs), false),
           'last_run',       (select max(last_searched_at) from runs))
    into v_epmc;

  -- the label watch: every switched-on labels source; read when it ran since the ingredient was added and did
  -- not fail (a note is not a failure: source_run_failed, 0018); its products are the active ones it found
  with src as (
    select s.id, r.country_name, r.name as regulator_name,
           (select count(*) from spc_product sp
             where sp.ingredient_id = p_ingredient and sp.source_id = s.id and sp.active) as products,
           (select count(*) from spc_product sp
             where sp.ingredient_id = p_ingredient and sp.source_id = s.id and sp.active
               and sp.checked_at is null) as unread,
           exists (select 1 from source_run sr
                    where sr.source_id = s.id and sr.started_at >= v_ing.created_at
                      and not source_run_failed(sr.error)) as is_read
      from source s join regulator r on r.id = s.regulator_id
     where s.kind = 'spc' and s.enabled
  ), country as (
    select country_name, sum(products) as products, bool_and(is_read) as is_read from src group by country_name
  ), pg as (
    -- her database pages (regulator_page, kind database): read when a switched-on labels source reading the page
    -- has run since the ingredient was added AND has read every one of the ingredient's labels it found at least
    -- once (0113); being read when it has run but labels are still unread; waiting when it has not run yet; not
    -- read when no source reads it
    select coalesce(r.country_name, p.regulator_id) as country, p.label, p.sort,
           exists (select 1 from src where src.id = any(p.read_by)) as has_reader,
           exists (select 1 from src where src.id = any(p.read_by) and src.is_read and src.unread = 0) as is_read,
           exists (select 1 from src where src.id = any(p.read_by) and src.is_read) as has_run
      from regulator_page p
      left join regulator r on r.id = p.regulator_id
     where p.kind = 'database'
  )
  select jsonb_build_object(
           'products',  coalesce((select sum(products) from src), 0),
           'by_source', coalesce((select jsonb_object_agg(id, jsonb_build_object(
                                     'country', country_name, 'regulator', regulator_name,
                                     'products', products, 'read', is_read)) from src), '{}'::jsonb),
           'waiting',   coalesce((select jsonb_agg(country_name order by country_name) from country
                                   where not is_read), '[]'::jsonb),
           'empty',     coalesce((select jsonb_agg(country_name order by country_name) from country
                                   where is_read and products = 0), '[]'::jsonb),
           'first_snapshot', exists (select 1 from spc_snapshot ss join spc_product sp on sp.id = ss.spc_product_id
                                      where sp.ingredient_id = p_ingredient and sp.active),
           'japan_code', exists (select 1 from ingredient_term t
                                  where t.ingredient_id = p_ingredient and t.kind = 'code' and t.country_code = 'JP'),
           'pages', jsonb_build_object(
             'total',    (select count(*) from pg),
             'read',     (select count(*) from pg where is_read),
             'reading',  (select count(*) from pg where has_run and not is_read),
             'waiting',  (select count(*) from pg where has_reader and not has_run),
             'not_read', (select count(*) from pg where not has_reader),
             -- the labels still unread, once per source (one source can read two of her pages)
             'labels_unread', coalesce((select sum(unread) from src
                                         where src.is_read
                                           and exists (select 1 from regulator_page p
                                                        where p.kind = 'database' and src.id = any(p.read_by))), 0),
             'reading_pages', coalesce((select jsonb_agg(country || ': ' || label order by country, sort)
                                          from pg where has_run and not is_read), '[]'::jsonb),
             'waiting_pages', coalesce((select jsonb_agg(country || ': ' || label order by country, sort)
                                          from pg where has_reader and not has_run), '[]'::jsonb)))
    into v_labels;

  -- EMA's EURD list: the row for the substance alone before a combination (0028)
  select jsonb_build_object(
           'found',           e.eurd_id is not null,
           'list_read',       exists (select 1 from eurd_entry),
           'frequency',       e.frequency,
           'dlp',             e.dlp,
           'next_submission', coalesce(e.next_submission_date, e.submission_date))
    into v_eurd
    from (select null) z
    left join lateral (select * from eurd_entry x where x.ingredient_id = p_ingredient
                        order by x.combination, x.eurd_id limit 1) e on true;

  -- who hears of it on Telegram: active people with Telegram linked, subscribed to every ingredient or to this one.
  -- "Every ingredient" is every pharmacovigilance ingredient: a product watch one is heard of only by who
  -- subscribed to it by name (0117).
  select jsonb_build_object('people', coalesce((
           select jsonb_agg(distinct p.full_name order by p.full_name)
             from person p join subscription s on s.person_id = p.id
            where p.active and p.telegram_chat_id is not null and s.kind = 'ingredient'
              and (s.ingredient_id = p_ingredient
                   or (s.ingredient_id is null and v_ing.lane <> 'watch'))), '[]'::jsonb))
    into v_telegram;

  v_ready := (v_names ->> 'languages_with_a_name')::int >= 1
         and (not (v_class ->> 'atc')::boolean or v_linked > 0)
         and (v_past ->> 'done')::boolean
         and (v_ncbi ->> 'look_back_done')::boolean
         and ((v_labels ->> 'products')::int > 0 or v_labels -> 'waiting' = '[]'::jsonb)
         and jsonb_array_length(v_telegram -> 'people') >= 1;

  return jsonb_build_object(
    'names', v_names, 'class', v_class, 'past_check', v_past, 'ncbi', v_ncbi, 'europepmc', v_epmc,
    'label_watch', v_labels,
    'eurd', v_eurd, 'ema_mlm', jsonb_build_object('monitored', exists (select 1 from mlm_entry m
                                                                        where m.ingredient_id = p_ingredient)),
    'telegram', v_telegram, 'ready', v_ready);
end $$;
revoke all on function ingredient_readiness(uuid) from public, anon;
grant execute on function ingredient_readiness(uuid) to authenticated;

-- ───────────────────────────── the watch lane's own readers ─────────────────────────────
-- collectors/product_watch.py writes; a member of the team reads.
--   watch_search     when each reader last read for an ingredient, with which names and how many it found. The
--                    first read of a reader is its baseline: what it finds then is kept and told to nobody.
--   watch_reference  a reference page about the ingredient (LiverTox), with the page's own date of last update.
--                    told_on is the update last told on Telegram; a later updated_on is news.
--   watch_report     one FDA adverse event report for food and supplements naming the ingredient (CAERS), as
--                    openFDA publishes it. baseline: found by the first read. told_at: told on Telegram.
create table watch_search (
  ingredient_id uuid not null references ingredient (id) on delete cascade,
  reader        text not null check (reader in ('livertox', 'caers')),
  names         text[] not null,
  found         int not null check (found >= 0),
  searched_at   timestamptz not null default now(),
  primary key (ingredient_id, reader)
);

create table watch_reference (
  ingredient_id uuid not null references ingredient (id) on delete cascade,
  ref           text not null,               -- 'livertox:NBK548087'
  title         text not null,
  url           text not null check (url ~ '^https://'),
  updated_on    date,
  told_on       date,
  first_seen_at timestamptz not null default now(),
  fetched_at    timestamptz not null default now(),
  primary key (ingredient_id, ref)
);

create table watch_report (
  ingredient_id uuid not null references ingredient (id) on delete cascade,
  report_number text not null,
  created_on    date,
  products      text[] not null default '{}',
  reactions     text[] not null default '{}',
  outcomes      text[] not null default '{}',
  baseline      boolean not null default false,
  told_at       timestamptz,
  first_seen_at timestamptz not null default now(),
  primary key (ingredient_id, report_number)
);

alter table watch_search    enable row level security;
alter table watch_reference enable row level security;
alter table watch_report    enable row level security;
create policy watch_search_read    on watch_search    for select to authenticated using (my_role() is not null);
create policy watch_reference_read on watch_reference for select to authenticated using (my_role() is not null);
create policy watch_report_read    on watch_report    for select to authenticated using (my_role() is not null);

-- ───────────────────────────── Garcinia cambogia, the first watch ingredient ─────────────────────────────
-- Only on a database where an administrator already takes the system's health alerts (production: the people
-- who run PHAROS); on any other database this inserts nothing. Those administrators are subscribed to it by name,
-- never twice. An ingredient's name is searched in every text whatever its language, so the botanical names find
-- it everywhere; the chemical's name is added in the languages whose authorities write it out.
insert into ingredient (inn_en, lane, active)
select 'Garcinia cambogia', 'watch', true
 where exists (select 1 from subscription s join person p on p.id = s.person_id
                where s.kind = 'admin_health' and p.role = 'admin' and p.active)
   and not exists (select 1 from ingredient i where lower(i.inn_en) = 'garcinia cambogia');

insert into ingredient_term (ingredient_id, lang, term, kind, mode, exclusions, source)
select i.id, v.lang, v.term, v.kind::term_kind, v.mode::match_mode, '{}'::text[], 'seed'
  from ingredient i
 cross join (values
    ('en', 'Garcinia cambogia',     'inn',     'stem'),
    ('en', 'Garcinia gummi-gutta',  'synonym', 'stem'),
    ('en', 'hydroxycitric acid',    'synonym', 'stem'),
    ('en', 'hydroxycitrate',        'synonym', 'stem'),
    ('en', 'Malabar tamarind',      'synonym', 'stem'),
    ('fr', 'acide hydroxycitrique', 'synonym', 'stem'),
    ('de', 'Hydroxyzitronensäure',  'synonym', 'stem'),
    ('de', 'Hydroxycitronensäure',  'synonym', 'stem'),
    ('es', 'ácido hidroxicítrico',  'synonym', 'stem'),
    ('it', 'acido idrossicitrico',  'synonym', 'stem'),
    ('ja', 'ガルシニア',              'synonym', 'substring'),
    ('ko', '가르시니아',              'synonym', 'substring'),
    ('ar', 'جارسينيا',              'synonym', 'stem'),
    ('ar', 'غارسينيا',              'synonym', 'stem')
 ) as v(lang, term, kind, mode)
 where i.lane = 'watch' and lower(i.inn_en) = 'garcinia cambogia'
on conflict (ingredient_id, lang, term) do nothing;

insert into subscription (person_id, kind, ingredient_id)
select distinct p.id, 'ingredient'::sub_kind, i.id
  from ingredient i
  join subscription h on h.kind = 'admin_health'
  join person p on p.id = h.person_id and p.role = 'admin' and p.active
 where i.lane = 'watch' and lower(i.inn_en) = 'garcinia cambogia'
   and not exists (select 1 from subscription s
                    where s.person_id = p.id and s.kind = 'ingredient' and s.ingredient_id = i.id);
