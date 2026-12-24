# norway_leads

Two business lead lists from Enhetsregisteret, the Norwegian business register run by the Bronnoysund Register Centre. The data is open ([NLOD 2.0](https://data.norge.no/nlod/no/2.0)) and needs no key.

- **List A:** trades and local services (roofing, exterior cleaning, painting, carpentry, construction, landscaping, moving, cleaning, plumbing, electrical, excavation, drainage, flooring, tiling, heat pumps, ventilation and more).
- **List B:** active businesses in any other industry with no website in the register.

A business is in one list only. A trade with no registered website stays in list A; its `website_status` column says so.

Each row has the company name, org number, industry, services (the industry code texts), municipality, mobile, other phone, email, website and how it was found, a link to the register entry, the last filed accounts year, employees, VAT registration, the date checked and any conflict.

Window cleaning, roof cleaning, bathrooms, solar, tree felling, pest control, garage doors and sun protection have no industry code of their own. The `trade` column says only what the code says, and the `mentioned` column adds these (and drainage, tiling, heat pumps and paving) when the business's own name or activity text names the work. A business whose code is not a trade code stays out of list A even if its text names one.

## Built against

The bulk file, the change feed and the entity endpoints in [Bronnoysund's API documentation](https://data.brreg.no/enhetsregisteret/api/dokumentasjon/no/index.html), run against the live register. The tests use made-up entities and a stand-in server.

The register's industry codes are **SN2025** (NACE Rev. 2.1), not SN2007. In the live file 43.910 is masonry and roofing is 43.410, so an SN2007 table would pick the wrong businesses. The mapping is in [trades.py](trades.py).

## One run on the full register

The file of 24 December 2026 held 1,181,248 entities and gave 88,488 businesses in list A and 788,768 in list B; 24,507 and 169,815 of them have a mobile. 10,629 businesses were dropped as bankrupt, winding up or forced dissolution, and 200 as duplicates. The website check on a random 200 without a registered website verified 13, left 26 unverified and found no candidate domain for 161. The download took about 8 minutes on a slow link, loading the file about 2 minutes and the website check about 6.

## Run it

Python 3.13 and `httpx` (in the repository's `requirements.txt`). From the repository root:

```powershell
python -m norway_leads collect                        # download the bulk file (about 210 MB), build both lists, write the CSV files
python -m norway_leads websites --limit 200           # look for websites on a sample; run again to resume
python -m norway_leads report                         # counts and CSV files again
python -m norway_leads update                         # apply changes since the last run
python -m norway_leads collect --existing mine.csv    # leave out records you already have (columns org_number, phone, name)
```

Everything is written under `norway_leads/data/`, which git ignores: `leads.sqlite`, `list_a.csv`, `list_b.csv`, `run_summary.json` (counts only), `collector.log` and the download. `--data-dir` moves it. The CSV files hold phone numbers and email addresses of real businesses, many of them one person businesses, so keep them out of version control and follow Norway's rules on direct marketing (the reservation register and the Marketing Control Act) before contacting anyone.

## Scheduled updates

Run `update` once a day. On Windows, use `pythonw.exe` so no window opens:

```powershell
$action = New-ScheduledTaskAction -Execute "C:\path\to\repo\.venv\Scripts\pythonw.exe" -Argument "-m norway_leads update" -WorkingDirectory "C:\path\to\repo"
Register-ScheduledTask -TaskName "norway-leads-update" -Action $action -Trigger (New-ScheduledTaskTrigger -Daily -At 07:00)
```

- A network fault, a 429 or a 5xx is retried five times with doubling pauses.
- When the source still fails, the run exits 1, logs `ALERT:` and posts `{"text": ...}` to `NORWAY_LEADS_WEBHOOK` (or `--webhook`) when one is set.
- The feed position moves in the same transaction as the changes, so a failed run changes nothing and the next one picks it up. Running twice gives the same database.
- `collect` keeps the old records when the new file is damaged, or would leave under half as many (`--force` overrides).

## Rules

- **Inactive:** bankrupt, winding up, forced dissolution and dissolved businesses are dropped. Only the organisation forms AS, ASA, ENK, ANS, DA, NUF, SA, BA and KS are kept, so associations, housing co-operatives, public bodies and bankrupt estates are not leads. A business with no accounts, VAT or employees on record is kept and counted as having no activity evidence.
- **Phones:** 8 digits; starting 4 or 9 is a mobile, 2, 3, 5, 6 or 7 a landline. What cannot be read is counted, not guessed.
- **Duplicates:** two org numbers are one business only when phone and company name both match. When only one matches, both stay and the `conflict` column names the other. A shared phone can be an accountant's or a group's, so check that column before calling.
- **Websites:** a site is accepted only when a page shows the org number or the exact registered name. Guesses are the domain of the registered email and `.no` domains built from the name, one request at a time, robots.txt honoured. `unverified` and `not found` do **not** mean the business has no website.

## Limits

- The website check is a sample. It does not use a search engine, so a site on a domain unlike the name and the email address is missed, and a page that only shows its content with JavaScript is read as unverified.
- Exact name matching can accept a namesake's page. `website_evidence` says whether the proof was the org number or the name.
- The register's own `hjemmeside` value is taken as given and not loaded.
- Only main entities are read, not sub-units (underenheter).

## Tests

```powershell
python -m pytest norway_leads/tests -q
python norway_leads/tests/mutation_check.py      # breaks one rule at a time; edits source and restores it
```
