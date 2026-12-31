-- PHAROS — paper titles without character codes, and MHRA notices on the day they were published (2026-12-31).
--
-- 1. Europe PMC writes the mark-up of a title as character codes ("&lt;i&gt;Garcinia cambogia&lt;/i&gt;"). The
--    collector stored them as they came, so 1,183 papers showed the codes on the screens and in the reports. It now
--    reads them as plain words; this does the same to the titles stored before, on the paper and on its finding.
-- 2. MHRA's Drug Safety Updates stored on 4 and 5 Nov 2026 by the first reader have day and month swapped (Duvyzat,
--    5 November, as 11 May): 14 of 872. GOV.UK's own stamp is their day.
-- 3. MHRA types the year of an alert wrong a few times a year, mostly in January. The collector now keeps the typed
--    day only when it is at most a day after, or a month before, GOV.UK's stamp (collectors/parsers/govuk.py,
--    issued_on); this applies the same rule to the alerts stored before. Notices moved to GOV.UK in 2014 are left.
--
-- What was matched, decided or signed is not touched. Running it again changes nothing.

with plain as (
  select d.id, d.title_orig as old,
         btrim(regexp_replace(regexp_replace(
           replace(replace(replace(replace(d.title_orig,
             '&amp;', '&'), '&lt;', '<'), '&gt;', '>'), '&nbsp;', ' '),
           '</?(i|b|u|em|strong|sup|sub|sc|span|italic|bold)(\s[^>]*)?>', '', 'gi'), '\s+', ' ', 'g')) as new
    from document d
   where d.source_id = 'europepmc' and d.title_orig ~ '&(amp|lt|gt|nbsp);'
), papers as (
  update document d set title_orig = p.new from plain p where d.id = p.id and p.new <> '' and p.new <> p.old
)
update issue i set title = p.new
  from plain p
 where i.anchor_document_id = p.id and i.title = p.old and p.new <> '' and p.new <> p.old;

update document d
   set published_date = left(d.structured ->> 'first_published_at', 10)::date
 where d.source_id = 'mhra-dsu'
   and d.structured ->> 'first_published_at' ~ '^\d{4}-\d\d-\d\d'
   and d.published_date <> left(d.structured ->> 'first_published_at', 10)::date;

update document d
   set published_date = left(d.structured ->> 'first_published_at', 10)::date
 where d.source_id = 'mhra-alerts'
   and d.structured ->> 'first_published_at' ~ '^\d{4}-\d\d-\d\d'
   and left(d.structured ->> 'first_published_at', 4)::int > 2014
   and left(d.structured ->> 'first_published_at', 10)::date - d.published_date not between -1 and 31;
