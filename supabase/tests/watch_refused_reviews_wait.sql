-- PHAROS CI — the reviews the reader refused wait again (0119): a review failed by a refused request goes back to
-- waiting with its attempts at zero, and nothing else is touched. Runs on the database ci.yml prepared. Everything
-- here happens in one transaction that is rolled back at the end.

begin;

create function pg_temp.wr_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

insert into ingredient (id, inn_en, atc_code, lane) values
  ('00000000-0000-0000-0000-0000119a0001', 'CI refusedberry', null, 'watch');
insert into watch_rival (id, ingredient_id, name_en, name_ar, names) values
  ('00000000-0000-0000-0000-0000119b0001', '00000000-0000-0000-0000-0000119a0001', 'CI refused stimulant', 'منبه',
   '{stimulant}');

-- as the first run of 23 December 2026 left them (201, 202), and four the migration must leave alone
insert into watch_paper (rival_id, pmid, title, url, baseline, status, attempts, started_at, verdict, post_ar, error)
values
  ('00000000-0000-0000-0000-0000119b0001', '201', 'refused, the old words', 'https://pubmed.ncbi.nlm.nih.gov/201/',
   false, 'failed', 1, now(), null, null, 'The reader refused the request (HTTP 400).'),
  ('00000000-0000-0000-0000-0000119b0001', '202', 'refused, with its reason', 'https://pubmed.ncbi.nlm.nih.gov/202/',
   false, 'failed', 3, now(), null, null, 'The reader refused the request (HTTP 403): permission_error: no'),
  ('00000000-0000-0000-0000-0000119b0001', '203', 'failed for a reason of its own', 'https://pubmed.ncbi.nlm.nih.gov/203/',
   false, 'failed', 1, now(), null, null, 'The reader declined to draft this.'),
  ('00000000-0000-0000-0000-0000119b0001', '204', 'a draft that was made', 'https://pubmed.ncbi.nlm.nih.gov/204/',
   false, 'ready', 1, now(), 'post', 'البوست', null),
  ('00000000-0000-0000-0000-0000119b0001', '205', 'waiting for a later try', 'https://pubmed.ncbi.nlm.nih.gov/205/',
   false, 'waiting', 2, null, null, null, 'The reader could not be reached (APIConnectionError). Try again.'),
  ('00000000-0000-0000-0000-0000119b0001', '206', 'a baseline review', 'https://pubmed.ncbi.nlm.nih.gov/206/',
   true, 'waiting', 0, null, null, null, null);

\ir ../migrations/0119_watch_refused_reviews_wait.sql

select pg_temp.wr_assert(
  (select count(*) = 2 and bool_and(status = 'waiting' and attempts = 0 and error is null and started_at is null)
     from watch_paper where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid in ('201', '202')),
  'a review failed by a refused request waits again, with no attempt spent and no old reason on it');
select pg_temp.wr_assert(
  (select status = 'failed' and attempts = 1 and error = 'The reader declined to draft this.'
     from watch_paper where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '203'),
  'a review that failed for a reason of its own stays failed');
select pg_temp.wr_assert(
  (select status = 'ready' and attempts = 1 and verdict = 'post' and post_ar = 'البوست'
     from watch_paper where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '204')
  and (select status = 'waiting' and attempts = 2 and error like 'The reader could not be reached%'
         from watch_paper where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '205')
  and (select baseline and status = 'waiting' and attempts = 0
         from watch_paper where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '206'),
  'a draft that was made, a review already waiting and a baseline review are untouched');

-- safe to run again: a review that fails afterwards for its own reason is not swept up with the old ones
update watch_paper set status = 'failed', attempts = 1, error = 'The reader declined to draft this.'
 where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '201';
\ir ../migrations/0119_watch_refused_reviews_wait.sql
select pg_temp.wr_assert(
  (select status = 'failed' and attempts = 1 from watch_paper
    where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '201')
  and (select status = 'waiting' and attempts = 0 from watch_paper
        where rival_id = '00000000-0000-0000-0000-0000119b0001' and pmid = '202'),
  'run again, it changes nothing');

rollback;
