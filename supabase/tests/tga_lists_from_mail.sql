-- PHAROS CI — TGA's alerts and updates read from its mail (0124). Runs on the database ci.yml prepared. Everything here
-- happens in one transaction that is rolled back at the end.

begin;

create function pg_temp.tg_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

select pg_temp.tg_assert(exists (select 1 from regulator_page
                                  where regulator_id = 'TGA' and url = 'https://www.tga.gov.au/safety'
                                    and read_by = '{tga-alerts,tga-email}' and note like 'By e-mail subscription%'),
  'the alerts and recalls page is read by tga-alerts and tga-email');
select pg_temp.tg_assert(exists (select 1 from regulator_page
                                  where regulator_id = 'TGA' and url = 'https://www.tga.gov.au/news/safety-updates'
                                    and read_by = '{tga-updates}' and note like 'By e-mail subscription%'),
  'the safety updates page is read by tga-updates');

insert into regulator (id, country_code, country_name, name, languages)
  values ('CI-0124', 'AU', 'Australia', 'CI 0124', '{en}');
insert into source (id, regulator_id, kind, channel, url, parser, languages) values
  ('tga-email', 'CI-0124', 'safety', 'email', 'https://example.test/m', 'email_inbox', '{en}'),
  ('tga-alerts', 'CI-0124', 'safety', 'browser', 'https://example.test/a', 'tga', '{en}'),
  ('tga-updates', 'CI-0124', 'safety', 'browser', 'https://example.test/u', 'tga', '{en}')
  on conflict do nothing;
update source set health = 'ok', consecutive_failures = 0, last_ok_at = '2026-12-31 05:08+00', last_item_at = '2026-12-23'
 where id = 'tga-email';
update source set health = 'blocked', consecutive_failures = 97, last_ok_at = null, last_item_at = null
 where id in ('tga-alerts', 'tga-updates');

-- with no mail held yet, nothing is claimed
\i supabase/migrations/0124_tga_lists_from_mail.sql
select pg_temp.tg_assert((select count(*) from source where id in ('tga-alerts', 'tga-updates')
                                                       and health = 'blocked' and last_ok_at is null) = 2,
  'a list with no mail yet is left as it was');

insert into document (id, source_id, external_id, url, title_orig, lang, doc_type, published_date) values
  ('00000000-0000-0000-0000-0000124d0001', 'tga-email', 'email:ci-1', 'email:ci-1',
   'Safety advisory: TGA testing finds unapproved peptides', 'en', 'newsletter', '2026-12-18'),
  ('00000000-0000-0000-0000-0000124d0002', 'tga-email', 'email:ci-2', 'email:ci-2',
   'TGA Health Professional Update - 27 November 2026', 'en', 'newsletter', '2026-11-26'),
  ('00000000-0000-0000-0000-0000124d0003', 'tga-email', 'email:ci-3', 'email:ci-3',
   'Medicine shortage alert: Shortages of inhaled mannitol products', 'en', 'newsletter', '2026-12-23');

\i supabase/migrations/0124_tga_lists_from_mail.sql

select pg_temp.tg_assert((select health = 'ok' and consecutive_failures = 0 and last_ok_at = '2026-12-31 05:08+00'
                                 and last_item_at = '2026-12-18 00:00+00' from source where id = 'tga-alerts'),
  'tga-alerts starts from the newest safety alert held');
select pg_temp.tg_assert((select health = 'ok' and last_item_at = '2026-11-26 00:00+00' from source where id = 'tga-updates'),
  'tga-updates starts from the newest Health Professional Update held');
select pg_temp.tg_assert((select count(*) from document where source_id = 'tga-email'
                                                          and id::text like '%0000124d%') = 3,
  'no stored notice moves');

-- a later run never winds a source back
update source set last_ok_at = '2027-01-02 05:00+00', last_item_at = '2027-01-02', health = 'degraded' where id = 'tga-alerts';
\i supabase/migrations/0124_tga_lists_from_mail.sql
select pg_temp.tg_assert((select health = 'degraded' and last_item_at = '2027-01-02 00:00+00' from source where id = 'tga-alerts'),
  'running it again changes nothing');

rollback;
