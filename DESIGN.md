# Design: daily state-level power data

> **Status:** the downloader, pipeline, demo, analysis and tests are built and match this document. The README is still to come.

## 1. Goal and scope

Build a daily table of electricity **required, supplied and shortfall** for three Indian states over seven days, in which every number can be traced to its source file.

| Item | Choice |
| --- | --- |
| States | Assam (North-East), Kerala (coastal, South), Rajasthan (North) |
| Dates | 16 to 22 December 2026, fixed in `config.yaml` |
| Output | 21 rows: one per state per day |
| Unit | MU (million units); 1 MU = 1 GWh |

## 2. Key decisions

| Decision | Reason | Trade-off |
| --- | --- | --- |
| Assam, Kerala and Rajasthan | One North-East, one coastal and one northern state. They differ in size, and this week in pattern: Rajasthan reports a shortfall on all seven days, Assam on six and Kerala on one | Two regional PDF layouts to parse instead of one |
| One fixed week, 16 to 22 December 2026 | The latest seven published days when the scope was set; fixed dates make every run repeatable | Too short to show trends |
| Grid-India as the primary source | Covers every state, every day, in one layout | Depends on one publisher |
| Assam has one source | The North-Eastern centre's website (nerldc.in) could not be opened on 23 December, and no independent alternative reviewed has daily state shortfalls | Assam rows cannot be cross-checked |
| Required = supplied + shortfall | Grid-India does not publish the requirement by state | The sum cannot be used as a quality check |
| XLS, not PDF, for Grid-India | Easier to parse, and it can hold more decimal places | The PDFs are kept only as a visual reference |
| Saved files as the default input | The project must run without the live websites | New dates need a download first |
| Daily batch | Reports are published once a day, so checking more often adds nothing | No live view |
| SQLite database | One local file, no server, built into Python, and it supports transactions | One writer at a time; no date type, so dates are stored as `YYYY-MM-DD` text |
| Python managed with uv | `uv.lock` fixes every package version, so the reviewer gets the same setup | uv must be installed first |

The dates and states are settings in `config.yaml`, and can be changed for one run with `--start`, `--end` and `--states`. The demo always uses the fixed week and states, in its own database. No state is a special case in the code.

## 3. Sources

| Source | Role | Format | Why |
| --- | --- | --- | --- |
| [Grid-India daily PSP report](https://grid-india.in/en/reports/daily-psp-report) | Primary | XLS | Covers every state in one layout, and a spreadsheet is safer to parse than a PDF |
| [NRLDC daily report](https://nrldc.in/daily/daily-psp-report) (North) | Second source for Rajasthan | PDF | Listed for all seven days |
| [SRLDC daily report](https://www.srldc.in/var/ftp/reports/psp/2026/Dec26/16-12-2026-psp.pdf) (South) | Second source for Kerala | PDF | Opened for all seven days |

PSP means Power Supply Position. NRLDC and SRLDC are the Northern and Southern Regional Load Despatch Centres. The regional reports come from different offices in different layouts, so they can expose copying errors and missing days.

That makes 21 files: seven from each source.

**Which sources cover which state** is decided by `config.yaml`, where each source lists its grid regions. The pipeline counts the sources for each state:

| Sources covering the state | Result | This week |
| --- | --- | --- |
| Two or more | Compared: `agreed` or `conflict` | Kerala, Rajasthan |
| One | `single_source`, logged once as an `accepted` gap | Assam |
| None | The run stops with a clear error | |

Any other state follows the same rule without a code change. If a North-Eastern report becomes available, it needs one entry in `config.yaml`, a parser for its layout, and a way to download it. Assam is then cross-checked and its gap is marked resolved.

**Considered but not used**

- **Central Electricity Authority (CEA) report:** has all three measures, but only by month.
- **[National Power Portal](https://npp.gov.in/publishedReports):** its daily reports cover generation, outages and coal, not state supply or shortfall. Generation cannot stand in for supply, because states also import power. On 21 December Assam was supplied 29.9 MU, and 22.8 MU of grid imports were scheduled for it.
- **[Electricity Maps](https://app.electricitymaps.com/docs):** divides India into five regions, not states, and its documentation lists no shortage data.
- **Other third-party APIs and datasets:** the ones reviewed republish Grid-India's reports, so they are not a separate check.

**Main limitation:** the national and regional reports are not independent measurements. Grid-India states that its demand and shortage data come from the states and utilities. Agreement shows consistent reporting, not that the figure is correct.

## 4. Target data model

Table `power`, with the primary key `state_code` + `supply_date`:

| Column | Meaning |
| --- | --- |
| `state_code`, `supply_date` | State, and the day the power was supplied |
| `energy_required_mu` | Supplied + shortfall |
| `energy_supplied_mu` | Energy met |
| `energy_shortfall_mu` | Energy shortage |
| `shortfall_pct` | Shortfall ÷ required × 100 |
| `requirement_method` | `derived` or `reported` |
| `source_used`, `source_file_hash` | The exact file behind the row |
| `comparison_status` | `agreed`, `conflict`, `single_source` or `missing` |
| `compared_with`, `supplied_diff_mu`, `shortfall_diff_mu` | The second source, and how far it differs |
| `quality_flags` | Warnings that apply to the row |
| `revision_no`, `updated_at` | Correction history |

**Field mapping**

| Target | Grid-India XLS | SRLDC PDF | NRLDC PDF |
| --- | --- | --- | --- |
| Supplied | Energy Met (MU) | Demand Met (Net MU) | Consumption (Net MU) |
| Shortfall | Energy Shortage (MU) | Shortage (Net MU) | Shortage (Net MU) |
| Required | Not published by state, so derived | No daily energy column, so derived | Requirement (Net MU) |
| Supply date | "Date of Reporting" minus one day | Date in the report title | Date in the report title |

State names differ between reports ("UP", "UTTAR PRADESH"), so `states.yaml` lists every spelling.

Deriving the requirement follows the definition in CEA's 2007 statistics regulations, as [described by The Leap Blog](https://blog.theleapjournal.org/2026/10/supply-stress-and-shortfalls-how-india.html): shortage is unrestricted requirement minus energy available.

"Shortage at Maximum Demand (MW)" is not used. It describes one moment and can be 0 on a day with an energy shortage. SRLDC's "Availability" is not used either: it is state generation plus scheduled imports, not the requirement.

## 5. Layers

```
Grid-India XLS ──┐
                 ├─> BRONZE ──> SILVER ──> GOLD ──> analysis
Regional PDFs ───┘   raw files    │        21 rows
                                  └──> quarantine
```

| Layer | SQLite table | Contents | Rule |
| --- | --- | --- | --- |
| **Bronze** | `raw_files` | Original files in a folder, plus URL, publication date, download time and SHA-256 hash | Never edited or overwritten |
| **Silver** | `readings` | One row per source, state, date and file version, with standard names and units | Every version is kept. The `current_readings` view picks the newest usable one |
| **Gold** | `power` | One chosen row per state and day | Only checked values; every change is recorded in `power_log` |

Three supporting tables record what happened:

| Table | Records | New entry when |
| --- | --- | --- |
| `power_log` | Old and new values, event, reason, file hash and run for each `power` row | A row is created or changes |
| `pipeline_runs` | Start time, status, and rows added, changed and unchanged | Every run, even if nothing changed |
| `quality_issues` | Failed checks, rejected files and missing files, with the reason | A problem is found for the first time. Repeats update the same entry |

- `power_log` is add-only: database triggers block edits and deletions.
- A `power` row and its log entry are saved in the same transaction, so neither exists without the other.
- The start of a run is saved in `pipeline_runs` before the data changes, so a failed run is still recorded.
- All tables are created automatically on the first run. An empty `quality_issues` table means no problems were found, and `pipeline_runs` shows that the checks ran.
- Events are `CREATED`, `FILLED`, `CORRECTED`, `SOURCE_CHANGED`, `FILE_REPLACED` and `STATUS_CHANGED`.

**No duplicate issues, but repeats are traceable**

Each problem has one entry in `quality_issues`, identified by an `issue_key` made from the check, source, state or region, and date. For example: `regional_total|grid_india|NR|2026-12-18`. The key is unique in the database, so the same problem cannot be added twice.

| When a run finds | What happens to the entry |
| --- | --- |
| A new problem | It is added as `open`, with `first_run` and `times_seen` = 1 |
| The same problem again | `last_run` is updated and `times_seen` goes up by one per run |
| The problem is gone | It is marked `resolved`, with the run that resolved it |
| A resolved problem returns | The same entry is reopened, so its history continues |

- `times_seen` shows whether a problem is new or keeps coming back.
- A run can only resolve problems for the dates and states it checked.
- The changing details, such as the size of a gap, are stored beside the key and are not part of it.
- Known gaps have the status `accepted`. A state with one source has one such entry, not one per day.

## 6. Which source wins

1. Use the current valid Grid-India row.
2. If it is missing or fails a blocking check, use the current valid row from that state's regional report, if it has one.
3. If neither is available, keep the row with empty measures and the status `missing`.

A row always comes from one source. Values are never averaged or mixed.

**When data is missing**, `power` still has a row for every state and date. A missing value is left empty, never set to zero, because zero means no shortfall was reported.

| Situation | Row in `power` | Logged |
| --- | --- | --- |
| Grid-India missing, regional report available | Regional values, `single_source` | `quality_issues`: Grid-India file missing |
| Regional report missing, Grid-India available | Grid-India values, `single_source` | `quality_issues`: regional file missing |
| Both missing | Empty measures, `missing` | `quality_issues`: no data for this state and date |
| Missing file arrives later | Measures filled in, status updated | `power_log`: empty old value and the new value; the issue is marked resolved |

When both sources are valid, they are compared. When only one exists, the row is marked `single_source`. The tolerances are 0.10 MU for supplied and 0.05 MU for shortfall. Outside these, the Grid-India value stays and the row is marked `conflict`.

**Result for this week:** Kerala and Rajasthan agree on all seven days. Shortfalls are identical, and the largest supplied difference is 0.03 MU, so the tolerances leave room for rounding without hiding a real difference.

## 7. Data quality

| Check | If it fails |
| --- | --- |
| A file exists for every expected source and date | Log the gap and use the rules in section 6 |
| Expected columns are present | Quarantine the file |
| Every chosen state that the source covers is present | Log it; the other states are still used |
| Date inside the file matches the file name | Quarantine the file |
| File is unchanged since it was downloaded | Quarantine the file |
| No duplicate state rows | Quarantine the file |
| Supplied is above zero and shortfall is not negative | Quarantine the row |
| Shortfall is not blank (a blank is never read as zero) | Quarantine the row |
| Generation + imports = supplied (regional PDFs) | Quarantine the row |
| Supplied + shortfall = printed requirement (NRLDC) | Quarantine the row |
| State shortfalls add up to the regional total | Publish with a warning |
| The two sources agree within tolerance | Publish as `conflict` |

Columns are found by their header text, not by position, because the layout changes over time.

**Issues found this week**

- **18 December:** Grid-India's Northern Region state shortages add up to 10.25 MU, but its regional total says 10.18. NRLDC explains the 0.07 gap: Grid-India shows 0.07 MU for Uttarakhand, and NRLDC shows zero. Rajasthan's figure is the same in both, so its row is used and flagged.
- **20 December:** the Area Control Error column in the Grid-India PDF shows 0/0 for every state checked, unlike the other days. A zero can mean "not filled in".
- **21 December:** the Grid-India PDF has a different layout with some state names cut short. The XLS is normal, which supports using it instead.

For a state with one source, the regional total is the only comparison available, and it comes from the same file.

`supplied + shortfall = required` is not counted as a check when required is derived, because it always passes.

## 8. Reruns, failures, late files and corrections

| Situation | What happens |
| --- | --- |
| **Same files run again** | The hash is already known, so `power` and `power_log` do not change. The run is recorded in `pipeline_runs`, and issues still present have `times_seen` increased, with no new entries |
| **Run fails halfway** | Database changes are made in one transaction, so the previous `power` table remains. `pipeline_runs` shows the run as failed |
| **One bad file** | It is quarantined with a reason, and the other files continue |
| **Late file** | Only the affected dates are rebuilt; `missing` or `single_source` can improve. This can be shown by holding back one file |
| **Corrected file** | It becomes the current version, `revision_no` goes up, and `power_log` keeps the old and new values |
| **Older file arrives late** | It is stored but does not replace a newer version |

"Newest" is decided by publication date, then download time. It is never decided by the number at the end of a Grid-India file name, which does not show the order.

**Demonstration:** `uv run demo.py` shows five runs in a separate database and checks each result:

1. First run, with Grid-India's 22 December file held back
2. The same files again: nothing changes
3. The late file arrives: Assam's gap is filled
4. A corrected file arrives for 18 December
5. The same files again: nothing changes

No replaced daily report was found for this week, so the correction in step 4 is a clearly labelled synthetic copy. It changes Rajasthan's shortfall from 5.15 to 5.65 MU, and so its requirement from 346.63 to 347.13. No other figure changes, and both versions are kept. The row becomes `conflict`, because NRLDC still says 5.15. Assam and Kerala are logged as `FILE_REPLACED`, because their unchanged figures now come from the new file.

## 9. Acquisition

The original files are saved in `data/samples/`, so the pipeline runs without internet access. They can be downloaded by hand or with a separate, optional script.

| Source | How the script finds files |
| --- | --- |
| Grid-India | Asks the website's own API for the file list, because file names end in an unpredictable number |
| NRLDC | Reads the links on the report page, because the links contain a random string |
| SRLDC | Builds the link from the date, because the path is predictable |

- The Grid-India API is undocumented and may change without notice. Manual download is the fallback.
- NRLDC and SRLDC use an older form of secure connection that current Python versions refuse by default. The script allows it for those two sites only, and still checks their certificates.
- An automated version would run once a day in the late morning and recheck the last seven days for late or corrected files.
- It should run from India: another developer reports that Grid-India refuses connections from abroad.
- Each site's terms should be checked before scheduling.

## 10. Example analysis

`uv run analysis.py` reads the `power` table and writes `output/analysis.md`. Every figure and finding in it is worked out from the table, so it stays correct after a correction.

- Rajasthan has 31.01 of the 34.42 MU total shortfall (90%).
- As a share of what each state needed, Assam (1.29%) and Rajasthan (1.28%) are practically level. Kerala is at 0.11%.
- The worst day was the highest-requirement day in Assam and Kerala, but not in Rajasthan. Rajasthan's worst day was 19 December, when the requirement rose by 2.21 MU and supply fell by 0.34 MU.

Percentages for the week are total shortfall ÷ total required, not an average of daily percentages.

## 11. Limitations and open points

**What the data cannot show**

- A shortfall of zero means none was *reported*. It does not mean nobody had a power cut.
- States may estimate shortage in different ways, so comparisons between them need care.
- The three states were chosen for variety. They do not represent India or their whole regions.
- Assam's figures rest on one source.
- Seven winter days do not represent a full year.

**Confirmed with the downloaded files**

- NRLDC prints the requirement directly, and it equals consumption plus shortage.
- All 21 XLS values match the Grid-India PDFs.
- The comparison tolerances fit the real differences.

**Known limits of the pipeline**

- A new report layout needs its own parser. Unknown layouts are quarantined, not guessed.
- Other weeks and states run without code changes, but only this week and these three states are fully tested.
