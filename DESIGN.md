# Design: daily state-level power data

> **Status:** written before the pipeline was built. Section 10 lists what still has to be confirmed against the downloaded files.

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
| Assam from Grid-India only | The North-Eastern centre's website (nerldc.in) could not be opened on 23 December, and no independent alternative reviewed has daily state shortfalls | Assam rows cannot be cross-checked |
| Required = supplied + shortfall | Grid-India does not publish the requirement by state | The sum cannot be used as a quality check |
| XLS, not PDF, for Grid-India | Easier to parse, and it can hold more decimal places | The PDFs are kept only as a visual reference |
| Saved files as the default input | The project must run without the live websites | New dates need a download first |
| Daily batch | Reports are published once a day, so checking more often adds nothing | No live view |
| SQLite database | One local file, no server, built into Python, and it supports transactions | One writer at a time; no date type, so dates are stored as `YYYY-MM-DD` text |
| Python managed with uv | `uv.lock` fixes every package version, so the reviewer gets the same setup | uv must be installed first |

The state list and dates are settings in `config.yaml`, and can be changed for one run with `--start`, `--end` and `--states`. The demo always uses the fixed week and states, in its own database. Another state needs a parser only if its regional report is new.

## 3. Sources

| Source | Role | Format | Why |
| --- | --- | --- | --- |
| [Grid-India daily PSP report](https://grid-india.in/en/reports/daily-psp-report) | Primary | XLS | Covers every state in one layout, and a spreadsheet is safer to parse than a PDF |
| [NRLDC daily report](https://nrldc.in/daily/daily-psp-report) (North) | Second source for Rajasthan | PDF | Listed for all seven days |
| [SRLDC daily report](https://www.srldc.in/var/ftp/reports/psp/2026/Dec26/16-12-2026-psp.pdf) (South) | Second source for Kerala | PDF | Opened for all seven days |

PSP means Power Supply Position. NRLDC and SRLDC are the Northern and Southern Regional Load Despatch Centres. The regional reports come from different offices in different layouts, so they can expose copying errors and missing days.

That makes 21 files: seven from each source.

**Documented gap:** Assam has no second source. Its rows are marked `single_source`. The gap is reported, not filled with an estimate. If the North-Eastern centre's report becomes available, it can be added as another regional parser.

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
| `quality_flags` | Warnings that apply to the row |
| `revision_no`, `updated_at` | Correction history |

**Field mapping**

| Target | Grid-India XLS | SRLDC PDF | NRLDC PDF |
| --- | --- | --- | --- |
| Supplied | Energy Met (MU) | Demand Met (Net MU) | To confirm |
| Shortfall | Energy Shortage (MU) | Shortage (Net MU) | To confirm |
| Required | Not published by state, so derived | No daily energy column, so derived | To confirm; derived if absent |
| Supply date | File name, checked against "Date of Reporting" minus one day | Date in the report title | To confirm |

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
| **Silver** | `readings` | One row per source, state, date and file version, with standard names and units | Every version is kept; one per source is marked current |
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
- Events are `CREATED`, `CORRECTED`, `SOURCE_CHANGED` and `STATUS_CHANGED`.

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
- Known gaps have the status `accepted`. Assam's missing second source is one entry for the whole project, not one per day.

## 6. Which source wins

1. Use the current valid Grid-India row.
2. If it is missing or fails a blocking check, use the current valid row from that state's regional report. Assam has none, so it goes to step 3.
3. If neither is available, keep the row with empty measures and the status `missing`.

A row always comes from one source. Values are never averaged or mixed.

**When data is missing**, `power` still has a row for every state and date. A missing value is left empty, never set to zero, because zero means no shortfall was reported.

| Situation | Row in `power` | Logged |
| --- | --- | --- |
| Grid-India missing, regional report available | Regional values, `single_source` | `quality_issues`: Grid-India file missing |
| Regional report missing, Grid-India available | Grid-India values, `single_source` | `quality_issues`: regional file missing |
| Both missing | Empty measures, `missing` | `quality_issues`: no data for this state and date |
| Missing file arrives later | Measures filled in, status updated | `power_log`: empty old value and the new value; the issue is marked resolved |

Assam has no regional report by design, so this is logged once as an `accepted` gap, not every day.

When both sources are valid, they are compared. When only one exists, the row is marked `single_source`. Starting tolerances are 0.1 MU for supplied and 0.05 MU for shortfall. Outside these, the Grid-India value stays and the row is marked `conflict`.

Early check: Kerala's figures in the SRLDC reports match Grid-India's on all seven days, allowing for the PDF's rounding to one decimal place. On 16 December both show a 0.71 MU shortfall.

## 7. Data quality

| Check | If it fails |
| --- | --- |
| A file exists for every expected source and date | Log the gap and use the rules in section 6 |
| Expected columns, and every configured state that the source covers, are present | Quarantine the file |
| Date inside the file matches the file name | Quarantine the file |
| No duplicate state rows | Quarantine the file |
| Supplied is above zero and shortfall is not negative | Quarantine the row |
| Shortfall is not blank (a blank is never read as zero) | Quarantine the row |
| State shortfalls add up to the regional total | Publish with a warning |
| The two sources agree within tolerance | Publish as `conflict` |

Columns are found by their header text, not by position, because the layout changes over time.

**Issues already seen in the Grid-India PDFs for this week**

- **18 December:** Northern Region (Rajasthan's region) state shortages add up to 10.25 MU, but the regional total says 10.18. The 0.07 gap equals Uttarakhand's figure.
- **20 December:** the Area Control Error column shows 0/0 for every state checked, unlike the other days. A zero can mean "not filled in".
- **21 December:** the table layout is different and some state names are cut short, such as "Andhra" for Andhra Pradesh.

For Assam, the regional total check is the only comparison available, and it uses figures from the same Grid-India file.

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

**Demonstration:** no replaced daily report was found for this week, so the demo uses a file clearly labelled as synthetic. It changes Rajasthan's shortfall on 18 December from 5.15 to 5.65 MU. Only that row should change, and both values should remain visible.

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

## 10. Limitations and open points

**What the data cannot show**

- A shortfall of zero means none was *reported*. It does not mean nobody had a power cut.
- States may estimate shortage in different ways, so comparisons between them need care.
- The three states were chosen for variety. They do not represent India or their whole regions.
- Assam's figures rest on one source.
- Seven winter days do not represent a full year.

**To confirm once the files are downloaded**

- [ ] NRLDC column names, and whether it reports the requirement directly
- [ ] That the XLS values match the PDF values for this week
- [ ] The comparison tolerances, based on the real differences
