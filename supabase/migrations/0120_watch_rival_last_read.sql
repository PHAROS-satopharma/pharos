-- PHAROS — the product watch: when a rival ingredient was last read (review of 23 December 2026).
--
-- collectors/product_watch.py drafted every review it had not kept yet as new, also an old one that only now came
-- into its list of 60 or was found by a name added to the rival. Now a review is new only when PubMed took it in
-- since the rival's last read; watch_rival kept only the first one.

alter table watch_rival add column last_read_at timestamptz;

update watch_rival set last_read_at = first_read_at where first_read_at is not null;
