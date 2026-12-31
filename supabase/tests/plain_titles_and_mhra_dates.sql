-- PHAROS CI — paper titles without character codes, and MHRA notices on the day they were published (0123). Runs on
-- the database ci.yml prepared. Everything here happens in one transaction that is rolled back at the end.

begin;

create function pg_temp.pt_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

insert into regulator (id, country_code, country_name, name, languages)
  values ('CI-0123', 'GB', 'United Kingdom', 'CI 0123', '{en}') on conflict do nothing;
insert into source (id, regulator_id, kind, channel, url, parser, languages) values
  ('europepmc', 'CI-0123', 'literature', 'api', 'https://example.test/epmc', 'europepmc', '{en}'),
  ('mhra-dsu', 'CI-0123', 'safety', 'api', 'https://example.test/dsu', 'govuk', '{en}'),
  ('mhra-alerts', 'CI-0123', 'safety', 'api', 'https://example.test/alerts', 'govuk', '{en}')
  on conflict do nothing;

insert into document (id, source_id, external_id, url, title_orig, lang, published_date, structured) values
  ('00000000-0000-0000-0000-0000123d0001', 'europepmc', 'ci-1', 'https://example.test/1',
   'Symptoms Following &lt;i&gt;Garcinia cambogia&lt;/i&gt; Use:&amp;nbsp;A Case', 'en', '2026-12-18', '{}'),
  ('00000000-0000-0000-0000-0000123d0002', 'europepmc', 'ci-2', 'https://example.test/2',
   'FKRP c.1100T&gt;C &amp; CO&lt;sub&gt;2&lt;/sub&gt;', 'en', '2026-12-18', '{}'),
  ('00000000-0000-0000-0000-0000123d0003', 'mhra-dsu', 'ci-3', 'https://example.test/3', 'swapped', 'en',
   '2026-05-11', '{"first_published_at": "2026-11-05T12:00:11+00:00"}'),
  ('00000000-0000-0000-0000-0000123d0004', 'mhra-alerts', 'ci-4', 'https://example.test/4', 'last year', 'en',
   '2025-10-01', '{"first_published_at": "2026-10-01T10:00:00+01:00"}'),
  ('00000000-0000-0000-0000-0000123d0005', 'mhra-alerts', 'ci-5', 'https://example.test/5', 'future', 'en',
   '2028-12-22', '{"first_published_at": "2026-12-22T16:59:28+00:00"}'),
  ('00000000-0000-0000-0000-0000123d0006', 'mhra-alerts', 'ci-6', 'https://example.test/6', 'a week before', 'en',
   '2026-11-02', '{"first_published_at": "2026-11-10T11:26:47+00:00"}'),
  ('00000000-0000-0000-0000-0000123d0007', 'mhra-alerts', 'ci-7', 'https://example.test/7', 'moved in 2014', 'en',
   '2009-05-12', '{"first_published_at": "2014-12-17T00:00:00+00:00"}'),
  ('00000000-0000-0000-0000-0000123d0008', 'mhra-alerts', 'ci-8', 'https://example.test/8', 'a letter, no stamp', 'en',
   '2026-11-26', '{"roundup": "https://example.test/r"}');
insert into issue (id, doc_type, title, anchor_document_id) values
  ('00000000-0000-0000-0000-0000123e0001', 'literature',
   'Symptoms Following &lt;i&gt;Garcinia cambogia&lt;/i&gt; Use:&amp;nbsp;A Case', '00000000-0000-0000-0000-0000123d0001'),
  ('00000000-0000-0000-0000-0000123e0002', 'literature', 'A title of its own &amp; kept', '00000000-0000-0000-0000-0000123d0002');

\i supabase/migrations/0123_plain_titles_and_mhra_dates.sql
\i supabase/migrations/0123_plain_titles_and_mhra_dates.sql

select pg_temp.pt_assert(
  (select title_orig from document where id = '00000000-0000-0000-0000-0000123d0001')
    = 'Symptoms Following Garcinia cambogia Use: A Case', 'a paper title is plain words');
select pg_temp.pt_assert(
  (select title_orig from document where id = '00000000-0000-0000-0000-0000123d0002')
    = 'FKRP c.1100T>C & CO2', 'a greater-than sign and an ampersand stay, a subscript joins its word');
select pg_temp.pt_assert(
  (select title from issue where id = '00000000-0000-0000-0000-0000123e0001')
    = 'Symptoms Following Garcinia cambogia Use: A Case', 'the finding takes the clean title');
select pg_temp.pt_assert(
  (select title from issue where id = '00000000-0000-0000-0000-0000123e0002') = 'A title of its own &amp; kept',
  'a finding whose title is not the paper''s is left alone');
select pg_temp.pt_assert(
  (select array_agg(published_date order by id) from document where id::text like '%-0000123d000_' and source_id like 'mhra%')
    = array['2026-11-05', '2026-10-01', '2026-12-22', '2026-11-02', '2009-05-12', '2026-11-26']::date[],
  'mistyped and swapped MHRA dates take GOV.UK''s day; the others stay');

rollback;
