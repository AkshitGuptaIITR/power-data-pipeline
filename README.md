# Power data pipeline

This project builds a daily table of electricity **required, supplied and shortfall** for three Indian states over one week, from public reports. The downloaded reports are included, so everything runs without internet after setup.

| | |
| --- | --- |
| **States** | Assam (North-East), Kerala (coastal), Rajasthan (North) |
| **Dates** | 16–22 December 2026 |
| **Sources** | Grid-India daily report (XLS, all states), NRLDC report (PDF, Rajasthan), SRLDC report (PDF, Kerala) |
| **Result** | SQLite table `power`: one row per state and day, 21 rows |

## Setup

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs the right Python version and packages for you.

```
git clone https://github.com/AkshitGuptaIITR/power-data-pipeline.git
cd power-data-pipeline
uv sync
```

## Run it

Run these in order:

| Command | What it does |
| --- | --- |
| `uv run run_pipeline.py` | Reads the reports, checks them and builds `data/power.db` |
| `uv run show_db.py` | Prints the tables in the database |
| `uv run analysis.py` | Writes the example analysis |
| `uv run demo.py` | Demonstrates reruns, a late file and a correction |
| `uv run pytest` | Runs the tests |

## Results

- [`output/power.csv`](output/power.csv): the final table
- [`output/analysis.md`](output/analysis.md): the example analysis

| State | Required (MU) | Supplied (MU) | Shortfall (MU) | Shortfall % | Second source |
| --- | --- | --- | --- | --- | --- |
| Rajasthan | 2,423.60 | 2,392.59 | 31.01 | 1.28 | Agrees on all 7 days |
| Assam | 208.82 | 206.12 | 2.70 | 1.29 | None |
| Kerala | 625.67 | 624.96 | 0.71 | 0.11 | Agrees on all 7 days |

Rajasthan has 90% of the shortfall in energy terms, but Assam's rate is practically the same. One MU (million units) is one GWh.

## Demonstration: reruns and a correction

`uv run demo.py` works on a copy of the reports in `data/demo`, with its own database, so your data is not touched. It checks its own results and gives the same outcome every time.

| Step | What happens | Result |
| --- | --- | --- |
| 1. First run | One Grid-India file is held back | Assam's figures for that day are empty, not zero. Kerala and Rajasthan use their regional reports |
| 2. Rerun | Same files again | Nothing changes and nothing is logged twice |
| 3. Late file | The held-back file arrives | Assam's gap is filled |
| 4. Correction | A new file for 18 December arrives | Rajasthan's shortfall goes from 5.15 to 5.65 MU. The old value stays in `power_log` |
| 5. Rerun | Same files again | Nothing changes |

The corrected file is **synthetic** and labelled as such, because no corrected report was published for this week. To see the history afterwards:

```
uv run show_db.py power_log --db data/demo/power.db
```

## Ask a question (optional)

`ask.py` answers questions about the table in plain English, using Google's Gemini. It needs an API key and internet; nothing else in the project does.

1. Copy `.env.example` to `.env` and fill in `GEMINI_API_KEY` and `GEMINI_MODEL`. Git ignores `.env`.
2. Ask:

```
uv run ask.py "Which state had the worst shortfall?"
uv run ask.py --examples
```

The second command answers five set questions and saves them in `output/ask_examples.md`.

- The model can only use four read-only lookups. It cannot see or change the database itself.
- Every number in an answer is checked against the lookup results. A number that is not there is flagged. This check cannot catch a correct number used in the wrong sentence.
- The data limitations under each answer are added by the code, not the model.
- Your question and the lookup results are sent to Google.

## How it works

```
reports ──> raw_files (bronze) ──> readings (silver) ──> power (gold) ──> analysis
```

- **Choosing a source:** Grid-India comes first. If its figure is missing or fails a check, the state's regional report is used. Figures from two sources are never mixed in one row.
- **Comparing sources:** each row is marked `agreed`, `conflict`, `single_source` or `missing`.
- **Logging:** `power_log` keeps old and new values, `pipeline_runs` records every run, and `quality_issues` lists each problem once and counts how often it is seen.

[`DESIGN.md`](DESIGN.md) explains the source choices, field mapping, checks and trade-offs.

## Project files

| Path | Purpose |
| --- | --- |
| `config.yaml` | Dates, states, sources and tolerances |
| `states.yaml` | Each state's region and the spellings used in reports |
| `pipeline/` | The pipeline: settings, report readers, database tables and build steps |
| `run_pipeline.py`, `show_db.py`, `analysis.py`, `demo.py`, `download.py`, `ask.py` | The commands |
| `data/samples/` | The 21 original reports. `manifest.csv` lists where and when each was downloaded, and its hash |
| `tests/` | Tests, using the real reports |

## Other dates or states

The reports in this project cover every state in the Grid-India file, so other states work for the same week:

```
uv run run_pipeline.py --states Punjab,Bihar --out output/other.csv
```

Other dates need their reports first:

```
uv run download.py --start 2026-12-10 --end 2026-12-12
uv run run_pipeline.py --start 2026-12-10 --end 2026-12-12 --out output/other.csv
```

Only the week and states above have been fully checked.

## Downloading reports

This is optional. `uv run download.py` fetches any reports in `config.yaml` that are not saved yet, and keeps corrected versions beside the originals. The sites may refuse connections from outside India. If a site changes or fails, save the report by hand in the matching folder under `data/samples/`, keeping its original file name.

To automate this, a scheduler would run `download.py` and then `run_pipeline.py` once a day, rechecking the last seven days for late or corrected reports. No schedule is set up in this project.

## Limitations

- A shortfall of zero means none was **reported**, not that nobody lost power.
- Assam has one source, so its figures cannot be cross-checked.
- The sources are not independent measurements. Agreement shows consistent reporting, not that a figure is correct.
- One winter week does not represent a year, and three states do not represent India.
- A report with a new layout is rejected and logged until its reader is updated.

## If something goes wrong

| Message | What to do |
| --- | --- |
| `No database at ...` | Run `uv run run_pipeline.py` first |
| `A demo file is open in another program` | Close the program that has a file in `data/demo` open, and run it again |
| `set GEMINI_API_KEY and GEMINI_MODEL` | Create the `.env` file described under "Ask a question" |
| `file_rejected` in the quality issues | The message gives the reason. The other reports are still used |
| `file_missing` in the quality issues | Save or download that report, then run the pipeline again |
