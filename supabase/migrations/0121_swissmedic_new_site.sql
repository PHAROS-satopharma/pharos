-- PHAROS — Swissmedic's two pages open again after its website was replaced (2026-12-23).
--
-- Swissmedic replaced its whole website on 1 Dec 2026 and every older address answers 404: Dr Sama's two links
-- (0032, 0038) no longer open, and neither source could read. The sources' own addresses come with the
-- collector's next catalogue sync (collectors/sources.yaml); her links are changed here, and each note keeps the
-- address she gave.
-- Matched on (regulator, her address): a page an admin has since moved is left as it is.

update regulator_page p
   set url = v.url, note = v.note
  from (values
  ('SWISSMEDIC', 'https://www.swissmedic.ch/swissmedic/en/home/humanarzneimittel/market-surveillance/health-professional-communication--hpc-.html', 'https://www.swissmedic.ch/en/product-safety/pharmacovigilance/dhpc.html', 'Read from the list of every letter on this page, in German, French and Italian. The address in the reference list, https://www.swissmedic.ch/swissmedic/en/home/humanarzneimittel/market-surveillance/health-professional-communication--hpc-.html, no longer opens: Swissmedic replaced its website on 1 Dec 2026.'),
  ('SWISSMEDIC', 'https://www.swissmedic.ch/swissmedic/en/home/news/updates.html', 'https://www.swissmedic.ch/en/news-reference/news.html', 'Letters, batch recalls, out-of-stock notices, Vigilance News and announcements. The address in the reference list, https://www.swissmedic.ch/swissmedic/en/home/news/updates.html, no longer opens: Swissmedic replaced its website on 1 Dec 2026.')
  ) as v(regulator_id, old_url, url, note)
 where p.regulator_id = v.regulator_id and p.url = v.old_url;
