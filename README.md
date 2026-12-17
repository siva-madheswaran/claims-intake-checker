# claims-intake-checker

Intake checks for health claims files. The tool loads a payer's claims
extract into DuckDB, runs completeness, conformance, and plausibility
checks, and shows the results in a Streamlit app with sample failing rows.

![Intake checks on the broken test file](docs/layer1.png)

**All data in this project is synthetic.** It uses the CMS 2008 to 2010
Data Entrepreneurs' Synthetic Public Use File (DE-SynPUF), Sample 1.
No real patient information is included.

## Data

Download these from the DE-SynPUF Sample 1 page on cms.gov and unzip
them into `data/raw/`:

- 2008 Beneficiary Summary File
- 2008 to 2010 Inpatient Claims
- 2008 to 2010 Outpatient Claims

The `data/` folder is not committed.

## How to run

Requires Python 3.11 or newer.

```
python -m venv .venv
.venv\Scripts\activate        # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt

python src/load.py            # load the raw CSVs into DuckDB
python src/checks.py          # run the checks in the terminal
python src/break_file.py      # build a test copy with known defects
python src/verify_broken.py   # confirm the checks find every defect
streamlit run app.py
```

## Intake checks

Every column loads as text, so a malformed value still lands and gets
caught by a check instead of crashing the load. Each row also records its
source file and load time for lineage.

Every check returns the same result: rows checked, rows failed, fail rate,
threshold, and PASS or FAIL. Thresholds were set by running each check on
the clean files first and placing the threshold just above that baseline.

| Check | Objective | Fails when | Threshold | Why |
|---|---|---|---|---|
| Required member ID, claim ID, payment | Completeness | Null or blank | 0 | Every row needs these. The clean baseline is 0, so any blank is a real defect. |
| Required from and thru dates | Completeness | Blank on a header row | 0 | Clean baseline is 0 on header rows. |
| Required first diagnosis | Completeness | Blank on a header row | 0.1% | Clean baselines are 0.04% inpatient (27 rows) and 0.003% outpatient (23 rows). The threshold allows that noise and still catches a systematic gap. |
| Valid dates | Conformance | Not 8 digits, or not a real calendar date | 0 | Clean baseline is 0. A malformed date is never acceptable. |
| Diagnosis code format | Conformance | First diagnosis is not a valid ICD-9 shape: 3 to 5 digits, V plus 2 to 4 digits, or E plus 3 to 4 digits | 0.05% | Clean baselines are 0 inpatient and 0.002% outpatient (19 rows of the placeholder `OTHER`). |
| Duplicate claim lines | Plausibility | The same claim ID and segment appear more than once | 0 | A duplicate double counts payment. |
| Orphan claims | Plausibility | Member ID is missing from the beneficiary file | 0 | A claim that can't be tied to a member can't be used. |

### What profiling the data showed

- Every `SEGMENT = 2` row has blank dates, and most have no diagnosis.
  These rows continue a claim, so date and diagnosis checks run on
  `SEGMENT = 1` header rows only. Checking every row would fail on a
  feature of the file layout, not a defect.
- 536 claims start in December 2007 and end in 2008. They are valid, so
  the date check tests format and calendar validity, not a 2008 to 2010
  range.
- `OTHER` appears 5,675 times as a first diagnosis in outpatient claims,
  but only 19 times on header rows.
- Every claim matches a member in the 2008 beneficiary file, so the 2009
  and 2010 files are not needed for the orphan check.

### Testing the checks

A clean file passing only shows the checks don't raise false alarms.
To show they catch real defects, `break_file.py` copies the inpatient
table and injects defects at fixed counts with a fixed random seed,
each defect on its own rows, and records the counts in a manifest.
`verify_broken.py` then confirms each check finds exactly the clean
baseline plus the injected count.

| Defect | Injected | Found |
|---|---|---|
| Malformed from dates | 100 | 100 |
| Invalid first diagnosis codes | 150 | 150 |
| Duplicate claim lines | 200 | 200 |
| Claims for unknown members | 50 | 50 |
| March 2009 deleted (2,214 rows) | 0 rows left | 0 rows left |

Every check without injected defects stayed at its clean count, so no
defect triggered a check it wasn't meant for.

## Limitations

- Thresholds come from one clean sample. On real data, they should come
  from each submitter's history of files.
- There is no volume check yet. The deleted month is confirmed directly
  by `verify_broken.py`.
- Real intake would parse 837 files and reconcile against the
  submitter's control totals.