-- PHAROS — the product watch lane: rival ingredients and drafted posts (23 December 2026).
--
-- The owner's decision: the posts of a watched product are made from what published research says about the
-- ingredients that other products of its kind carry and it does not, each with its reference and its link.
--
--   watch_product   the watched product's own words, beside its ingredient of the watch lane: the opening of a
--                   post, its name as its posts write it, the words that say it is free of something, the line
--                   that sends a person with a health condition to the doctor, the price and how to order, the
--                   fixed last line of every post, and the words its advertising rules never allow in a post.
--   watch_rival     an ingredient other products carry and the watched product does not. It is NOT an ingredient
--                   of the watchlist: no authority, no label, no trial and no general literature search is read
--                   for it, and it reaches no report, no screen and no pharmacovigilance message. Only the lane's
--                   own reader looks for it (collectors/product_watch.py, weekly): the reviews of its unwanted
--                   effects that PubMed lists.
--   watch_paper     one such review as PubMed lists it, and the draft made from it (collectors/watch_drafts.py):
--                   what it found, in Egyptian Arabic; whether it is worth a post; and the post. The reader writes
--                   only what the review found, from the abstract alone. The opening, the product's own line, the
--                   reference with its link (the proof), the doctor line, the price and the fixed last line are
--                   put together by the collector, never by the reader, and a post that carries a word of
--                   watch_product.never is withheld.
--
-- Nothing here publishes anything. A draft is a Telegram message to the people subscribed to the watch ingredient
-- by name; a person decides whether it is ever posted.

-- A row of the lane's own tables stands beside an ingredient of the watch lane, never beside a pharmacovigilance one.
create function watch_lane_only() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if not exists (select 1 from ingredient g where g.id = new.ingredient_id and g.lane = 'watch') then
    raise exception 'This belongs to the product watch: its ingredient must be in the watch lane.'
      using errcode = '22023';
  end if;
  return new;
end $$;

create table watch_product (
  ingredient_id uuid primary key references ingredient (id) on delete cascade,
  opening_ar    text not null check (btrim(opening_ar) <> ''),     -- the first line of every post
  name_ar       text not null check (btrim(name_ar) <> ''),
  free_of_ar    text not null check (btrim(free_of_ar) <> ''),
  care_ar       text,                                              -- who asks the doctor first
  offer_ar      text not null check (btrim(offer_ar) <> ''),       -- the price and how to order; may be two lines
  closing_ar    text not null check (btrim(closing_ar) <> ''),
  -- a word, or a phrase; one ending in * stands for every word that starts with it
  never         text[] not null default '{}',
  updated_at    timestamptz not null default now()
);

create table watch_rival (
  id            uuid primary key default gen_random_uuid(),
  ingredient_id uuid not null references ingredient (id) on delete cascade,
  name_en       text not null check (btrim(name_en) <> ''),
  name_ar       text not null check (btrim(name_ar) <> ''),
  -- the English names looked for in the titles of the reviews
  names         text[] not null check (cardinality(names) between 1 and 10),
  active        boolean not null default true,
  -- empty until its first read; that read is its baseline but for the newest few (collectors/product_watch.py)
  first_read_at timestamptz,
  created_at    timestamptz not null default now(),
  unique (ingredient_id, name_en)
);

create trigger watch_product_lane before insert or update of ingredient_id on watch_product
  for each row execute function watch_lane_only();
create trigger watch_rival_lane before insert or update of ingredient_id on watch_rival
  for each row execute function watch_lane_only();

create table watch_paper (
  rival_id      uuid not null references watch_rival (id) on delete cascade,
  pmid          text not null check (pmid ~ '^[0-9]{1,12}$'),
  title         text not null,
  journal       text,
  published_on  date,
  kinds         text[] not null default '{}',
  abstract      text,
  url           text not null check (url ~ '^https://'),
  baseline      boolean not null default false,      -- found by the first read and left alone: never drafted
  -- the draft
  status        text not null default 'waiting' check (status in ('waiting', 'drafting', 'ready', 'failed')),
  attempts      int not null default 0 check (attempts >= 0),
  started_at    timestamptz,
  verdict       text check (verdict in ('post', 'nothing')),
  summary_ar    text,
  reason_ar     text,
  to_check_ar   text,
  post_ar       text,                                -- the whole post, as put together by the collector
  model         text,
  error         text,                                -- why there is no draft, or no post in it
  drafted_at    timestamptz,
  told_at       timestamptz,                         -- the reading reached its people on Telegram
  post_told_at  timestamptz,                         -- the post, in a message of its own, reached them
  first_seen_at timestamptz not null default now(),
  primary key (rival_id, pmid)
);

create index watch_paper_waiting on watch_paper (status) where not baseline;

alter table watch_product enable row level security;
alter table watch_rival   enable row level security;
alter table watch_paper   enable row level security;
create policy watch_product_read on watch_product for select to authenticated using (my_role() is not null);
create policy watch_rival_read   on watch_rival   for select to authenticated using (my_role() is not null);
create policy watch_paper_read   on watch_paper   for select to authenticated using (my_role() is not null);

-- ───────────────────────────── the first watched product and its rival ingredients ─────────────────────────────
-- Only on a database that holds Garcinia cambogia in the watch lane (production, since 0117); on any other this
-- inserts nothing. The words never allowed are the product's own advertising rules of 7 December 2026 and its post
-- guide of 23 December 2026: no medicine or treatment, no promised result, no "safe" in any form, nothing about
-- the buyer's weight or body. The price and the order address are the store's own, read there on 23 December 2026:
-- a change of price is a migration that changes offer_ar.
insert into watch_product (ingredient_id, opening_ar, name_ar, free_of_ar, care_ar, offer_ar, closing_ar, never)
select i.id,
       'محتارين تختاروا إيه؟ كل واحد بيرشح لكم نوع، وخايفين تسألوا وما توصلكمش إجابة تثقوا فيها.',
       'ساتوسليم', 'خالي من',
       'لو عندكم حالة صحية أو بتاخدوا أدوية، اسألوا الدكتور الأول.',
       'علبة 330 ج.م، علبتين 495، و3 علب 660. الشحن 75 لأي محافظة، والدفع لما تستلموا.' || E'\n' ||
       'اطلبوا من هنا: https://satoslim.myeasyorders.com/products/SatoSlim?utm_source=facebook&utm_medium=page&utm_campaign=page_posts',
       'مكمل غذائي يدعم التحكم في الوزن، كجزء من نظام غذائي متوازن ونمط حياة صحي. هيئة سلامة الغذاء المصرية، رقم 2025/12088',
       array[
         'دواء', 'علاج*', 'يعالج*', 'تعالج*', 'يشفي*', 'شفاء',
         'هتخس*', 'تخس*', 'خسيت*', 'كيلو*', 'أسرع', 'أضعاف', 'يضمن*', 'هيضمن*', 'مضمون*',
         'إنقاص الوزن', 'نزول الوزن', 'خسارة الوزن', 'فقدان الوزن', 'شهي*',
         'أقوى', 'أفضل', 'أحسن', 'رقم 1', 'رقم واحد',
         'سكر الدم', 'السكر في الدم', 'الأنسولين', 'السيروتونين', 'مناسب*',
         'آمن', 'آمنة', 'أأمن', 'أمان', 'بدون أعراض*', 'من غير أعراض*', 'بلا أعراض*',
         'قبل وبعد', 'كرش*', 'تخن', 'تخين*', 'وزنك',
         'كورس*', 'حرق', 'يحرق*', 'تحرق*', 'دهون*', 'طبيعي*', 'لفترة محدودة'
       ]
  from ingredient i
 where i.lane = 'watch' and lower(i.inn_en) = 'garcinia cambogia'
on conflict (ingredient_id) do nothing;

-- What the other products of its kind on the Egyptian market carry and it does not (the owner's study of the
-- market, read 23 December 2026). Chromium is not here: the product carries it.
insert into watch_rival (ingredient_id, name_en, name_ar, names)
select i.id, v.name_en, v.name_ar, v.names
  from ingredient i
 cross join (values
    ('caffeine',                 'الكافيين',                      array['caffeine']),
    ('green coffee',             'القهوة الخضراء',                array['green coffee']),
    ('green tea',                'الشاي الأخضر',                  array['green tea', 'epigallocatechin gallate']),
    ('Gymnema',                  'الجيمنيما',                     array['Gymnema']),
    ('glucomannan',              'الجلوكومانان',                  array['glucomannan', 'konjac']),
    ('conjugated linoleic acid', 'حمض اللينوليك المترافق (CLA)',  array['conjugated linoleic acid']),
    ('chitosan',                 'الكيتوزان',                     array['chitosan']),
    ('L-carnitine',              'الكارنيتين',                    array['L-carnitine', 'acetyl-L-carnitine', 'levocarnitine']),
    ('raspberry ketones',        'كيتونات التوت',                 array['raspberry ketone', 'raspberry ketones']),
    ('Coleus forskohlii',        'الكوليوس',                      array['Coleus forskohlii', 'forskolin'])
 ) as v(name_en, name_ar, names)
 where i.lane = 'watch' and lower(i.inn_en) = 'garcinia cambogia'
on conflict (ingredient_id, name_en) do nothing;
