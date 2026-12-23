-- PHAROS — the reviews the reader refused on 23 December 2026 wait for their draft again.
--
-- Why: the first run of the product watch drafts (collectors/watch_drafts.py, migration 0118) had every one of its
-- 25 requests refused by the reader with HTTP 400, a quarter of a second after a sign-in that worked. A request
-- the reader refuses outright is the request's fault or the account's, never the review's; but the collector
-- marked each review failed for good and kept only the status code, so no draft could ever be made from them and
-- nobody could read why.
--
-- From this release the collector keeps the reader's own reason, stops a run at the second refusal in a row and
-- spends no attempt on a refusal that is not the review's (State.give_back). This migration puts back what that
-- first run failed: every review whose failure is a refused request waits again with its attempts at zero.
--
-- Nothing else changes. A review that failed for a reason of its own (no product set beside its ingredient, a
-- draft the reader declined) stays failed, a draft that was made is untouched, and a baseline review stays out.
-- Safe to run again: it finds nothing the second time.

update watch_paper
   set status = 'waiting', attempts = 0, error = null, started_at = null
 where status = 'failed'
   and error like 'The reader refused the request (HTTP %';
