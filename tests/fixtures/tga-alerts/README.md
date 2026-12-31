# tga-alerts (PHAROS fixture)

Source: TGA's safety alerts and advisories (Australia; English), https://www.tga.gov.au/news/safety-alerts.

tga.gov.au drops every automated reader: a plain request on 4 November 2026, the headless browser on 126 of 126 reads
in December 2026, its RSS feeds from GitHub, and PHAROS under its own name from another network. The page is never read
by a program; the alerts are read from the e-mail TGA sends for each one (`tga-email`'s mail, parser `email_inbox`).
The mail's links run through tgacomms.health.gov.au, whose robots.txt refuses automated readers: never followed.

`tests/test_tga_mail.py` holds the subjects of the first 22 mails exactly as sent. On 31 December 2026 the page, opened
by a person, listed three alerts published since the first mail (1, 15 and 18 December); all three were among them.
