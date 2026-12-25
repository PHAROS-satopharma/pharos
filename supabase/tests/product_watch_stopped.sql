-- PHAROS CI — the product watch is stopped (0122): every ingredient of the watch lane and every rival ingredient is
-- switched off, a pharmacovigilance ingredient is left alone, and nothing is deleted. Runs on the database ci.yml
-- prepared. Everything here happens in one transaction that is rolled back at the end.

begin;

create function pg_temp.ps_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

insert into ingredient (id, inn_en, atc_code, lane, active) values
  ('00000000-0000-0000-0000-0000122a0001', 'CI stoppedberry', null, 'watch', true),
  ('00000000-0000-0000-0000-0000122a0002', 'CI keptamine', 'Z97ZZ02', 'pv', true);
insert into watch_rival (id, ingredient_id, name_en, name_ar, names) values
  ('00000000-0000-0000-0000-0000122b0001', '00000000-0000-0000-0000-0000122a0001', 'CI stopped stimulant', 'منبه',
   '{stimulant}');
insert into watch_paper (rival_id, pmid, title, url, baseline) values
  ('00000000-0000-0000-0000-0000122b0001', '301', 'a review', 'https://pubmed.ncbi.nlm.nih.gov/301/', false);

select pg_temp.ps_assert(
  (select active from watch_rival where id = '00000000-0000-0000-0000-0000122b0001'),
  'the rival ingredient was on before');

\ir ../migrations/0122_stop_product_watch.sql

select pg_temp.ps_assert(not exists (select 1 from ingredient where lane = 'watch' and active),
  'no ingredient of the watch lane is searched any more');
select pg_temp.ps_assert(not exists (select 1 from watch_rival where active),
  'no rival ingredient is read any more');
select pg_temp.ps_assert(
  (select active from ingredient where id = '00000000-0000-0000-0000-0000122a0002'),
  'a pharmacovigilance ingredient stays on');
select pg_temp.ps_assert(
  exists (select 1 from ingredient where id = '00000000-0000-0000-0000-0000122a0001')
  and exists (select 1 from watch_paper where rival_id = '00000000-0000-0000-0000-0000122b0001' and pmid = '301'),
  'the ingredient and its reviews are kept');

rollback;
