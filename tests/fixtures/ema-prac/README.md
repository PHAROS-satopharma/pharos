# ema-prac (PHAROS fixture)

* `signals.html` — https://www.ema.europa.eu/en/human-regulatory-overview/post-authorisation/pharmacovigilance-post-authorisation/signal-management/prac-recommendations-safety-signals
  saved 4 November 2026, **truncated at 986,191 bytes** (the 1 MB fixture limit); the page is larger. The
  truncation falls after the first PRAC recommendation blocks, which is all the tests need.
* `committee_page.html` — https://www.ema.europa.eu/en/committees/pharmacovigilance-risk-assessment-committee-prac
* `highlight_detail.html` — one PRAC meeting-highlights news page.
English; translations are linked per language in `div.file-translations`.
* `meetings.html` — https://www.ema.europa.eu/en/committees/prac/prac-agendas-minutes-highlights, saved
  5 November 2026: the three latest agendas (`data-ema-document-type="agenda"`, "Draft") and minutes.
  EMA replaced that page on 14 December 2026; the file is kept for `parse_meetings`, whose blocks are the same.
* `events.json` — https://www.ema.europa.eu/en/documents/report/events-json-report_en.json, saved 31 December 2026,
  cut to the PRAC meetings of 2026 and 2027 and three other events.
* `meeting_november.html`, `meeting_september.html` — the pages of the PRAC meetings of 23-26 November and
  31 August - 3 September 2026, saved 31 December 2026, cut to their document blocks.
