-- PHAROS CI — the product watch lane's rival ingredients and drafted posts (0118): watch_product, watch_rival and
-- watch_paper stand beside an ingredient of the watch lane only, keep what a draft may be, and are read, never
-- written, by a member of the team. Runs on the database ci.yml prepared: CI Admin (…a1) exists. Everything here
-- happens in one transaction that is rolled back at the end.

begin;

create function pg_temp.pr_assert(ok boolean, msg text) returns void language plpgsql as $$
begin
  if not coalesce(ok, false) then raise exception 'FAIL: %', msg; end if;
  raise notice 'ok: %', msg;
end $$;

create function pg_temp.pr_refused(sql text) returns text language plpgsql as $$
begin
  execute sql;
  return null;
exception when others then
  return sqlstate || ' ' || sqlerrm;
end $$;

-- ───────────── the seed is production's alone ─────────────
select pg_temp.pr_assert(
  not exists (select 1 from watch_rival r join ingredient g on g.id = r.ingredient_id
               where lower(g.inn_en) = 'garcinia cambogia')
  and not exists (select 1 from watch_product w join ingredient g on g.id = w.ingredient_id
                   where lower(g.inn_en) = 'garcinia cambogia'),
  'a database without the watched ingredient gets no product and no rival ingredient from the migration');

-- ───────────── beside a watch ingredient, never a pharmacovigilance one ─────────────
insert into ingredient (id, inn_en, atc_code, lane) values
  ('00000000-0000-0000-0000-0000118a0001', 'CI rivalberry', null, 'watch'),
  ('00000000-0000-0000-0000-0000118a0002', 'CI rivalamine', 'Z97ZZ01', 'pv');

select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_rival (ingredient_id, name_en, name_ar, names)
    values ('00000000-0000-0000-0000-0000118a0002', 'CI stimulant', 'منبه', '{stimulant}')$$)
    like '22023 This belongs to the product watch%',
  'a rival ingredient is never set beside a pharmacovigilance ingredient');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_product (ingredient_id, opening_ar, name_ar, free_of_ar, offer_ar, closing_ar)
    values ('00000000-0000-0000-0000-0000118a0002', 'سؤال', 'منتج', 'خالي من', 'سعر', 'سطر')$$)
    like '22023 This belongs to the product watch%',
  'nor is a product''s wording');

insert into watch_product (ingredient_id, opening_ar, name_ar, free_of_ar, offer_ar, closing_ar, never) values
  ('00000000-0000-0000-0000-0000118a0001', 'سؤال', 'منتج', 'خالي من', 'السعر واللينك', 'السطر الثابت', '{آمن,علاج*}');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$update watch_product set offer_ar = ' ' where ingredient_id = '00000000-0000-0000-0000-0000118a0001'$$)
    like '23514%'
  and (select care_ar is null from watch_product where ingredient_id = '00000000-0000-0000-0000-0000118a0001'),
  'a product always has its opening, its price and its fixed line; the doctor line is its own to have or not');
insert into watch_rival (id, ingredient_id, name_en, name_ar, names) values
  ('00000000-0000-0000-0000-0000118b0001', '00000000-0000-0000-0000-0000118a0001', 'CI stimulant', 'منبه',
   '{stimulant,stimulants}');

select pg_temp.pr_assert(
  pg_temp.pr_refused($$update watch_rival set ingredient_id = '00000000-0000-0000-0000-0000118a0002'
    where id = '00000000-0000-0000-0000-0000118b0001'$$) like '22023%',
  'and a rival cannot be moved beside a pharmacovigilance ingredient afterwards');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_rival (ingredient_id, name_en, name_ar, names)
    values ('00000000-0000-0000-0000-0000118a0001', 'CI stimulant', 'منبه', '{stimulant}')$$) like '23505%',
  'a rival ingredient stands beside an ingredient once');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_rival (ingredient_id, name_en, name_ar, names)
    values ('00000000-0000-0000-0000-0000118a0001', 'CI nameless', 'بلا اسم', '{}')$$) like '23514%',
  'a rival ingredient has at least one name to look for');

-- ───────────── a rival is no ingredient of the watchlist ─────────────
select pg_temp.pr_assert(
  not exists (select 1 from ingredient where lower(inn_en) in ('ci stimulant', 'stimulant'))
  and not exists (select 1 from ingredient_term where lower(term) in ('stimulant', 'stimulants')),
  'a rival ingredient adds no ingredient and no word to the watchlist: nothing else is read for it');

-- ───────────── a review and its draft ─────────────
insert into watch_paper (rival_id, pmid, title, url) values
  ('00000000-0000-0000-0000-0000118b0001', '101', 'A review of CI stimulants', 'https://pubmed.ncbi.nlm.nih.gov/101/');
select pg_temp.pr_assert(
  (select status = 'waiting' and attempts = 0 and not baseline and verdict is null and told_at is null
     from watch_paper where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101'),
  'a review kept waits for its draft, told to nobody');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_paper (rival_id, pmid, title, url) values
    ('00000000-0000-0000-0000-0000118b0001', 'PMC101', 'x', 'https://pubmed.ncbi.nlm.nih.gov/1/')$$) like '23514%',
  'a review is kept under its PubMed number');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_paper (rival_id, pmid, title, url) values
    ('00000000-0000-0000-0000-0000118b0001', '102', 'x', 'javascript:alert(1)')$$) like '23514%',
  'its link is an https address');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$update watch_paper set verdict = 'publish' where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101'$$) like '23514%'
  and pg_temp.pr_refused($$update watch_paper set status = 'published' where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101'$$) like '23514%',
  'a draft is worth a post or nothing, and is never "published": nothing here publishes');
select pg_temp.pr_assert(
  pg_temp.pr_refused($$insert into watch_paper (rival_id, pmid, title, url) values
    ('00000000-0000-0000-0000-0000118b0001', '101', 'again', 'https://pubmed.ncbi.nlm.nih.gov/101/')$$) like '23505%',
  'a review is kept once for a rival ingredient');

-- ───────────── read by the team, written by the collectors alone ─────────────
select pg_temp.pr_assert(
  (select count(*) from pg_tables where schemaname = 'public' and rowsecurity
     and tablename in ('watch_product', 'watch_rival', 'watch_paper')) = 3,
  'the three tables have row-level security on');
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-0000000000a1","role":"authenticated"}', false);
set role authenticated;
select count(*) as pr_seen from watch_paper where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101' \gset
select pg_temp.pr_refused($$insert into watch_rival (ingredient_id, name_en, name_ar, names)
  values ('00000000-0000-0000-0000-0000118a0001', 'CI other', 'آخر', '{other}')$$) as pr_write_rival \gset
select pg_temp.pr_refused($$insert into watch_product (ingredient_id, opening_ar, name_ar, free_of_ar, offer_ar, closing_ar)
  values ('00000000-0000-0000-0000-0000118a0001', 'سؤال', 'منتج', 'خالي من', 'سعر', 'سطر')$$) as pr_write_product \gset
update watch_paper set post_ar = 'changed by hand' where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101';
update watch_product set closing_ar = 'changed by hand';
reset role;
select pg_temp.pr_assert(:pr_seen = 1, 'a member of the team reads the reviews and their drafts');
select pg_temp.pr_assert(:'pr_write_rival' like '42501%' and :'pr_write_product' like '42501%',
  'and adds no rival ingredient and no product wording');
select pg_temp.pr_assert(
  (select post_ar is null from watch_paper where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101')
  and (select closing_ar = 'السطر الثابت' from watch_product
        where ingredient_id = '00000000-0000-0000-0000-0000118a0001'),
  'nor changes a draft or the fixed line by hand: an update from the screen touches no row');

-- ───────────── gone with its ingredient ─────────────
delete from ingredient where id = '00000000-0000-0000-0000-0000118a0001';
select pg_temp.pr_assert(
  not exists (select 1 from watch_rival where id = '00000000-0000-0000-0000-0000118b0001')
  and not exists (select 1 from watch_paper where rival_id = '00000000-0000-0000-0000-0000118b0001' and pmid = '101')
  and not exists (select 1 from watch_product where ingredient_id = '00000000-0000-0000-0000-0000118a0001'),
  'removing the watch ingredient removes its product wording, its rival ingredients and their reviews');

rollback;
