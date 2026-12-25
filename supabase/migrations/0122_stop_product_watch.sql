-- PHAROS — the product watch is stopped (the owner, 25 December 2026).
--
-- The lane of 0117 (Garcinia cambogia) and its rival ingredients and drafted posts of 0118 stop: nothing is searched
-- for them, nothing is drafted and nothing is told on Telegram. The two workflow steps that ran their readers and
-- drafts are removed in the same change (trials.yml, collect.yml).
--
-- Nothing is deleted: the notices, papers, reviews, drafts and subscriptions stay as they are, and no
-- pharmacovigilance ingredient is touched. To start again: active = true on both, and the two steps put back.

update ingredient set active = false where lane = 'watch' and active;

update watch_rival set active = false where active;
