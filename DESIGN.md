# Design: daily state-level power data

Setup, commands and results are in [README.md](README.md). This document explains the choices behind them.

## 1. Scope and key decisions

The goal is a daily table of electricity **required, supplied and shortfall** for three states over seven days, in which every number can be traced to its source file.

| Decision | Reason | Trade-off |
| --- | --- | --- |
| Assam, Kerala and Rajasthan | One North-East, one coastal and one northern state, of very different sizes | Two regional PDF layouts to read |
| 16–22 December 2026, fixed | The latest seven published days when the scope was set. Fixed dates make every run repeatable | Too short to show trends |
| Grid-India as the main source | Every state, every day, in one layout | Depends on one publisher |
| Its XLS, not its PDF | Easier to read reliably. One PDF this week had a different layout, but its XLS was normal | None found: all 21 values match the PDFs |
| Saved reports as the input | Runs without the live websites | New dates need a download first |
| One batch a day | Reports are published once a day | No live view |
| SQLite | One local file, no server, and it supports transactions | One writer at a time |
| Rules to read reports, not AI | Same input always gives the same output, and errors can be traced | A new layout needs new code |

## 2. Sources

| Source | Role | Format |
| --- | --- | --- |
| [Grid-India daily report](https://grid-india.in/en/reports/daily-psp-report) | Main source, all states | XLS |
| [NRLDC daily report](https://nrldc.in/daily/daily-psp-report) (northern grid centre) | Second source for Rajasthan | PDF |
| [SRLDC daily report](https://www.srldc.in/var/ftp/reports/psp/2026/Dec26/16-12-2026-psp.pdf) (southern grid centre) | Second source for Kerala | PDF |

**No state is a special case.** Each source lists its grid regions in `config.yaml`, and the pipeline works out which sources cover each state. With two, they are compared. With one, the row is marked `single_source` and the gap is logged once.

**Documented gap:** Assam has one source. The North-Eastern centre's website (nerldc.in) could not be opened on 23 December, and no other source reviewed has daily state shortfalls. If its report becomes available, it needs a config entry, a parser and a way to download it.

**Main limitation:** the sources are not independent measurements. Grid-India states that its demand and shortage data come from the states and utilities. Agreement can expose copying errors and missing days, but does not prove a figure.

**Considered but not used**

- **Central Electricity Authority report:** has all three measures, but only by month.
- **[National Power Portal](https://npp.gov.in/publishedReports):** daily generation, outages and coal. Generation is not supply, because states also import power.
- **[Electricity Maps](https://app.electricitymaps.com/docs):** covers five Indian regions, not states, and lists no shortage data.
- **Other APIs and datasets reviewed:** they republish Grid-India's reports.

## 3. Field mapping

| Target (MU) | Grid-India XLS | NRLDC PDF | SRLDC PDF |
| --- | --- | --- | --- |
| Supplied | Energy Met | Consumption | Demand Met |
| Shortfall | Energy Shortage | Shortage | Shortage |
| Required | Supplied + shortfall | Requirement | Supplied + shortfall |
| Supply date | "Date of Reporting" minus one day | Date in the title | Date in the title |

- **Required is derived for Grid-India,** which does not publish it by state. The formula follows the official definition: shortage is requirement minus energy available ([The Leap Blog](https://blog.theleapjournal.org/2026/10/supply-stress-and-shortfalls-how-india.html) describes it). NRLDC prints the requirement, and it matches for Rajasthan on all seven days.
- **Not used:** "Shortage at Maximum Demand", which describes one moment, and SRLDC's "Availability", which is not the requirement.
- Columns are found by their headings, not their position. `states.yaml` lists every spelling of a state's name.

## 4. Layers

| Layer | Table | Contents |
| --- | --- | --- |
| **Bronze** | `raw_files` | Each original file's link, dates and SHA-256 hash. Files are never edited |
| **Silver** | `readings` | Every state in every version of every report, with standard names and units |
| **Gold** | `power` | One chosen row per state and day |

| Log table | Purpose |
| --- | --- |
| `power_log` | Old and new values, reason and source file for every change to `power`. Database triggers block edits and deletions |
| `pipeline_runs` | Every run, including failed ones |
| `quality_issues` | Each problem once, with first and last run, times seen, and status: `open`, `resolved` or `accepted` |

A repeated problem updates its existing entry, so nothing is logged twice but a recurring problem is still visible. Each row in `power` also records its source file, comparison result, warnings and revision number.

## 5. Choosing between sources

1. Use the newest valid Grid-India figure.
2. If there is none, use the state's regional report.
3. If neither exists, keep the row with **empty** figures and the status `missing`. Zero would wrongly mean that no shortfall was reported.

A row always comes from one source; figures are never averaged or mixed. When both sources exist and differ by more than 0.10 MU supplied or 0.05 MU shortfall, Grid-India's figure stays and the row is marked `conflict`.

**This week:** Kerala and Rajasthan agree on all seven days. Shortfalls are identical, and supplied differs by at most 0.03 MU.

## 6. Data quality

| Check | If it fails |
| --- | --- |
| The file can be read, has the expected columns, matches its date and is unchanged since download | The file is rejected and logged |
| No state appears twice | The file is rejected and logged |
| Supplied is above zero; shortfall is present and not negative | The row is rejected and logged |
| Generation + imports = supplied, and supplied + shortfall = printed requirement (where the report has them) | The row is rejected and logged |
| State shortfalls add up to the printed regional total | The row is used, with a warning |
| Both sources agree | The row is used, marked `conflict` |

**Found this week:** on 18 December, Grid-India's northern states add up to 10.25 MU, but its printed total is 10.18. The 0.07 gap is Uttarakhand, which NRLDC shows as zero. Rajasthan's figure is the same in both reports, so its row is used and flagged.

## 7. Reruns, failures, late files and corrections

| Situation | What happens |
| --- | --- |
| **Same files again** | Files are recognised by hash, so `power` and `power_log` do not change |
| **Run fails halfway** | All data changes are in one transaction, so the previous table stays. The run is recorded as failed |
| **One bad file** | It is rejected with a reason, and the others continue |
| **Late file** | It fills the gap or replaces the regional figure, and the issue is marked resolved |
| **Corrected file** | The new version is used, the revision number goes up, and the old and new values are logged |
| **Older version arrives late** | It is stored, but does not replace the newer one |

"Newest" means the latest publication date, then the latest download. The number at the end of a Grid-India file name is not used, because it does not show the order.

`demo.py` shows a rerun, a late file and a correction. The correction is synthetic, because no corrected report was found for this week.

## 8. Automating the downloads

| Source | How `download.py` finds files |
| --- | --- |
| Grid-India | Asks the website's own API, because file names end in an unpredictable number |
| NRLDC | Reads the report list, because links contain a random string |
| SRLDC | Builds the link from the date |

- **Schedule:** once a day in the late morning, rechecking the last seven days for late or corrected files. It is not set up here.
- **Risks:** the Grid-India API is undocumented and may change, and it reportedly refuses connections from outside India. Saving files by hand is the fallback.
- **Security:** NRLDC and SRLDC need an older type of secure connection. It is allowed for those two sites only, and their certificates are still checked.
- **Before scheduling:** check each site's terms of use.

## 9. Question-answering agent (optional)

`ask.py` lets Gemini answer questions about `power`. The model chooses a lookup and writes the sentence; the code does everything that must be right.

| Risk | How it is handled |
| --- | --- |
| Invented figures | The model gets figures only from four lookups. Each number in its answer is checked against them, sent back once if it is not there, and then flagged |
| Limitations left out | The code adds them from the rows used: one source, conflict, missing day, warning, correction |
| Damage to the data | The database is opened read-only, and the model cannot write SQL |
| Questions the data cannot answer | The model is told what the table lacks, and a lookup for another state or date returns an error |

**Trade-offs:** fixed lookups allow fewer questions than free SQL, but each one can be tested. The number check cannot catch a correct number used in the wrong sentence. The wording varies between runs.

## 10. Limitations

- Zero shortfall means none was *reported*, not that nobody lost power.
- States may estimate shortage in different ways, so small differences between them mean little.
- Assam's figures cannot be cross-checked.
- Three states and one winter week do not represent India or a full year.
- Other states and dates run without code changes, but only this week and these states have been fully checked.
