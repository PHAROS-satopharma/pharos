-- PHAROS CI — the product watch lane (0117): ingredient.lane, issue_watch_only(), the decision a watch notice
-- refuses, new_items()'s "names one of ours", ingredient_readiness()'s people and the literature references'
-- whole-period count. Runs on the database ci.yml prepared: CI Admin (…a1) exists. Everything here happens in one
-- transaction that is rolled back at the end.

begin;

create function pg_temp.pw_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

create function pg_temp.pw_refused(sql text) returns text language plpgsql as $$
begin
  execute sql;
  return null;
exception when others then
  return sqlstate || ' ' || sqlerrm;
end $$;

-- ───────────── the column ─────────────
select pg_temp.pw_assert(
  (select column_default from information_schema.columns
    where table_schema = 'public' and table_name = 'ingredient' and column_name = 'lane') like '%pv%'
  and not exists (select 1 from ingredient where lane <> 'pv'),
  'every ingredient is pharmacovigilance''s unless it is put in the watch lane; this database has none there');
select pg_temp.pw_assert(
  pg_temp.pw_refused($$insert into ingredient (inn_en, lane) values ('CI wrong lane', 'marketing')$$) like '23514%',
  'a lane is pv or watch, nothing else');

-- ───────────── a watch ingredient, a pharmacovigilance one, one authority, four notices ─────────────
insert into ingredient (id, inn_en, atc_code, lane) values
  ('00000000-0000-0000-0000-0000117a0001', 'CI watchberry', null, 'watch'),
  ('00000000-0000-0000-0000-0000117a0002', 'CI lanamine', 'Z96ZZ01', 'pv');
insert into ingredient_term (id, ingredient_id, lang, term) values
  ('00000000-0000-0000-0000-0000117c0001', '00000000-0000-0000-0000-0000117a0001', 'en', 'CI watchberry'),
  ('00000000-0000-0000-0000-0000117c0002', '00000000-0000-0000-0000-0000117a0002', 'en', 'CI lanamine');
insert into regulator (id, country_code, country_name, name, languages, homepage) values
  ('CI-PW-A', 'XW', 'CI Watchland', 'CI Watchland Agency', '{en}', 'https://watch.example.test/');
insert into source (id, regulator_id, kind, channel, url, parser, languages, page_url, enabled) values
  ('ci-pw-html', 'CI-PW-A', 'safety', 'html', 'https://watch.example.test/alerts', 'generic_html', '{en}',
   'https://watch.example.test/alerts', true);
-- b1: names the watch ingredient only; b2: the pharmacovigilance one only; b3: both; b4: none
insert into document (id, source_id, external_id, url, title_orig, lang, doc_type, first_seen_at) values
  ('00000000-0000-0000-0000-0000117b0001', 'ci-pw-html', 'w1', 'https://watch.example.test/alerts/1',
   'CI watchberry and the liver', 'en', 'safety_alert', now() - interval '1 hour'),
  ('00000000-0000-0000-0000-0000117b0002', 'ci-pw-html', 'w2', 'https://watch.example.test/alerts/2',
   'CI lanamine: a new warning', 'en', 'dhpc', now() - interval '1 hour'),
  ('00000000-0000-0000-0000-0000117b0003', 'ci-pw-html', 'w3', 'https://watch.example.test/alerts/3',
   'CI watchberry taken with CI lanamine', 'en', 'dhpc', now() - interval '1 hour'),
  ('00000000-0000-0000-0000-0000117b0004', 'ci-pw-html', 'w4', 'https://watch.example.test/alerts/4',
   'A notice that names nothing of ours', 'en', 'other', now() - interval '1 hour');
insert into match (document_id, ingredient_id, term_id, field, matched_text) values
  ('00000000-0000-0000-0000-0000117b0001', '00000000-0000-0000-0000-0000117a0001',
   '00000000-0000-0000-0000-0000117c0001', 'title', 'CI watchberry'),
  ('00000000-0000-0000-0000-0000117b0002', '00000000-0000-0000-0000-0000117a0002',
   '00000000-0000-0000-0000-0000117c0002', 'title', 'CI lanamine'),
  ('00000000-0000-0000-0000-0000117b0003', '00000000-0000-0000-0000-0000117a0001',
   '00000000-0000-0000-0000-0000117c0001', 'title', 'CI watchberry'),
  ('00000000-0000-0000-0000-0000117b0003', '00000000-0000-0000-0000-0000117a0002',
   '00000000-0000-0000-0000-0000117c0002', 'title', 'CI lanamine');
insert into issue (id, doc_type, title, anchor_document_id, first_date) values
  ('00000000-0000-0000-0000-0000117e0001', 'safety_alert', 'CI watchberry and the liver',
   '00000000-0000-0000-0000-0000117b0001', current_date),
  ('00000000-0000-0000-0000-0000117e0002', 'dhpc', 'CI lanamine: a new warning',
   '00000000-0000-0000-0000-0000117b0002', current_date),
  ('00000000-0000-0000-0000-0000117e0003', 'dhpc', 'CI watchberry taken with CI lanamine',
   '00000000-0000-0000-0000-0000117b0003', current_date),
  ('00000000-0000-0000-0000-0000117e0004', 'other', 'A notice that names nothing of ours',
   '00000000-0000-0000-0000-0000117b0004', current_date);
insert into issue_document (issue_id, document_id, link, method)
select i.id, i.anchor_document_id, 'anchor', 'auto' from issue i where i.id::text like '00000000-0000-0000-0000-0000117e%';
insert into issue_ingredient (issue_id, ingredient_id) values
  ('00000000-0000-0000-0000-0000117e0001', '00000000-0000-0000-0000-0000117a0001'),
  ('00000000-0000-0000-0000-0000117e0002', '00000000-0000-0000-0000-0000117a0002'),
  ('00000000-0000-0000-0000-0000117e0003', '00000000-0000-0000-0000-0000117a0001'),
  ('00000000-0000-0000-0000-0000117e0003', '00000000-0000-0000-0000-0000117a0002');

-- ───────────── which notices are the watch lane's ─────────────
select pg_temp.pw_assert(
  issue_watch_only('00000000-0000-0000-0000-0000117e0001')
  and not issue_watch_only('00000000-0000-0000-0000-0000117e0002')
  and not issue_watch_only('00000000-0000-0000-0000-0000117e0003')
  and not issue_watch_only('00000000-0000-0000-0000-0000117e0004')
  and not issue_watch_only('00000000-0000-0000-0000-0000117effff'),
  'a notice is the watch lane''s only when every ingredient it names is in it: never one that also names a '
  || 'pharmacovigilance ingredient, names none, or does not exist');

-- ───────────── a watch notice takes no decision; the others take theirs ─────────────
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-0000000000a1","role":"authenticated"}', false);
set role authenticated;
select pg_temp.pw_refused($$insert into review_event (issue_id, from_status, to_status, person_id)
  values ('00000000-0000-0000-0000-0000117e0001', 'new', 'relevant', my_person_id())$$) as pw_watch_decision \gset
insert into review_event (issue_id, from_status, to_status, person_id) values
  ('00000000-0000-0000-0000-0000117e0002', 'new', 'relevant', my_person_id()),
  ('00000000-0000-0000-0000-0000117e0003', 'new', 'relevant', my_person_id());
reset role;
select pg_temp.pw_assert(:'pw_watch_decision' like '22023 This notice belongs to the product watch%',
  'Concerns us on a watch notice is refused, in words a person can read');
select pg_temp.pw_assert(
  (select count(*) from review_event where issue_id::text like '00000000-0000-0000-0000-0000117e%') = 2
  and not exists (select 1 from review_event where issue_id = '00000000-0000-0000-0000-0000117e0001'),
  'the pharmacovigilance notice and the notice naming both took their decisions; the watch notice has none');
select pg_temp.pw_assert(
  not exists (select 1 from v_eda_clock where issue_id = '00000000-0000-0000-0000-0000117e0001')
  and exists (select 1 from v_eda_clock where issue_id = '00000000-0000-0000-0000-0000117e0002')
  and exists (select 1 from v_eda_clock where issue_id = '00000000-0000-0000-0000-0000117e0003'),
  'so the five-day clock runs for the two that concern us and can never start for the watch notice');

-- ───────────── the list of new items: "names one of ours" is pharmacovigilance's ─────────────
set role authenticated;
select string_agg(external_id || ':' || matched::text, ' ' order by external_id) as pw_new
  from (select d.external_id, n.matched
          from new_items(now() - interval '1 day', now() + interval '1 minute') n
          join document d on d.id = n.document_id
         where n.source_id = 'ci-pw-html') x \gset
reset role;
select pg_temp.pw_assert(:'pw_new' = 'w1:false w2:true w3:true w4:false',
  'the four items are all listed; only the two naming a pharmacovigilance ingredient are marked as ours');

-- ───────────── who hears of an ingredient ─────────────
insert into person (id, full_name, email, role, telegram_chat_id) values
  ('00000000-0000-0000-0000-0000117d0001', 'CI Every Ingredient', 'pw-every@example.test', 'admin', 1170001),
  ('00000000-0000-0000-0000-0000117d0002', 'CI Product Owner', 'pw-owner@example.test', 'admin', 1170002);
insert into subscription (person_id, kind, ingredient_id) values
  ('00000000-0000-0000-0000-0000117d0001', 'ingredient', null),
  ('00000000-0000-0000-0000-0000117d0002', 'ingredient', '00000000-0000-0000-0000-0000117a0001');
set role authenticated;
select ingredient_readiness('00000000-0000-0000-0000-0000117a0001') -> 'telegram' -> 'people' as pw_watch_people \gset
select ingredient_readiness('00000000-0000-0000-0000-0000117a0002') -> 'telegram' -> 'people' as pw_pv_people \gset
reset role;
select pg_temp.pw_assert(:'pw_watch_people'::jsonb = '["CI Product Owner"]'::jsonb,
  'a watch ingredient is heard of by who subscribed to it by name, never by "every ingredient"');
select pg_temp.pw_assert(:'pw_pv_people'::jsonb ? 'CI Every Ingredient'
  and not :'pw_pv_people'::jsonb ? 'CI Product Owner',
  'a pharmacovigilance ingredient is heard of by "every ingredient", as before');

-- ───────────── her literature references: the whole period counts pharmacovigilance's searches ─────────────
insert into source (id, regulator_id, kind, channel, url, parser, languages, enabled) values
  ('ci-pw-lit', 'CI-PW-A', 'literature', 'api', 'https://lit.example.test/', 'pubmed', '{en}', true);
insert into literature_ref (id, scope, name, url, searched_in, sort) values
  ('00000000-0000-0000-0000-0000117f0001', 'global', 'CI library for the lane test', 'https://lib.example.test/',
   '{pubmed}', 9999);
set role authenticated;
select (x ->> 'searches')::int as pw_before
  from jsonb_array_elements(literature_refs_week(null, current_date - 1, current_date + 1)) x
 where x ->> 'id' = '00000000-0000-0000-0000-0000117f0001' \gset
reset role;
insert into literature_search_log (source_id, db, query, kind, window_from, window_to, hits) values
  ('ci-pw-lit', 'pubmed', 'ci watchberry', 'name', current_date - 10, current_date, 7);
set role authenticated;
select (x ->> 'searches')::int as pw_after_watch
  from jsonb_array_elements(literature_refs_week(null, current_date - 1, current_date + 1)) x
 where x ->> 'id' = '00000000-0000-0000-0000-0000117f0001' \gset
select (x ->> 'searches')::int as pw_for_watch
  from jsonb_array_elements(literature_refs_week('00000000-0000-0000-0000-0000117a0001', current_date - 1,
                                                 current_date + 1)) x
 where x ->> 'id' = '00000000-0000-0000-0000-0000117f0001' \gset
reset role;
insert into literature_search_log (source_id, db, query, kind, window_from, window_to, hits) values
  ('ci-pw-lit', 'pubmed', 'ci lanamine', 'name', current_date - 10, current_date, 3);
set role authenticated;
select (x ->> 'searches')::int as pw_after_pv
  from jsonb_array_elements(literature_refs_week(null, current_date - 1, current_date + 1)) x
 where x ->> 'id' = '00000000-0000-0000-0000-0000117f0001' \gset
reset role;
select pg_temp.pw_assert(:pw_after_watch = :pw_before,
  'a search for a watch ingredient''s own name is not counted among the period''s searches');
select pg_temp.pw_assert(:pw_for_watch = 1,
  'the same search is counted on the watch ingredient''s own screen');
select pg_temp.pw_assert(:pw_after_pv = :pw_before + 1,
  'a search for a pharmacovigilance ingredient is counted, as before');

-- ───────────── the lane's own tables ─────────────
select pg_temp.pw_assert(
  (select count(*) from pg_tables where schemaname = 'public' and rowsecurity
     and tablename in ('watch_search', 'watch_reference', 'watch_report')) = 3,
  'the three tables of the lane''s readers have row-level security on');
select pg_temp.pw_assert(
  pg_temp.pw_refused($$insert into watch_search (ingredient_id, reader, names, found)
    values ('00000000-0000-0000-0000-0000117a0001', 'another', '{x}', 0)$$) like '23514%',
  'a reader is livertox or caers');
set role authenticated;
select pg_temp.pw_refused($$insert into watch_report (ingredient_id, report_number)
  values ('00000000-0000-0000-0000-0000117a0001', 'X-1')$$) as pw_write \gset
reset role;
select pg_temp.pw_assert(:'pw_write' like '42501%', 'a member of the team reads the lane''s tables and writes none');

rollback;
