-- PHAROS — TGA's safety alerts and safety updates are read from the mail TGA sends (2026-12-31).
--
-- tga.gov.au drops every automated reader, so tga-alerts and tga-updates failed all their reads and Australia always
-- said "check it by hand", while the same notices were already arriving in the PV mailbox. Both now read their part of
-- that mail (collectors/sources.yaml); recalls, product corrections and shortages stay with tga-email.
--
-- 1. Her two pages name the sources that now read them.
-- 2. Both lists have been read, through tga-email, since the first mail. Their state starts from there, so the next
--    alert is news (a source's first read is filed as history and never alerts) and neither waits for a first e-mail.
--    Nothing is stored twice: a message tga-email holds is left with it.
--
-- No notice, match or finding is touched. Running it again changes nothing.

update regulator_page
   set read_by = '{tga-alerts,tga-email}'::text[],
       note = 'By e-mail subscription: TGA sends each safety alert, recall and product correction the day it is published.'
 where regulator_id = 'TGA' and url = 'https://www.tga.gov.au/safety' and read_by = '{tga-email}'::text[];

update regulator_page
   set read_by = '{tga-updates}'::text[],
       note = 'By e-mail subscription: TGA lists its safety updates in the Health Professional Update, every few weeks.'
 where regulator_id = 'TGA' and url = 'https://www.tga.gov.au/news/safety-updates' and read_by = '{tga-email}'::text[];

with held as (
  select v.id,
         (select max(d.published_date) from document d
           where d.source_id = 'tga-email' and d.title_orig ~* v.subjects)::timestamp at time zone 'UTC' as newest
    from (values ('tga-alerts', '^\s*safety (alert|advisor(y|ies))\M'),
                 ('tga-updates', '\mhealth professional update\M')) v(id, subjects)
)
update source s
   set health = 'ok', consecutive_failures = 0, last_ok_at = m.last_ok_at, last_item_at = held.newest
  from held, source m
 where s.id = held.id and s.last_ok_at is null
   and m.id = 'tga-email' and m.last_ok_at is not null and held.newest is not null;
