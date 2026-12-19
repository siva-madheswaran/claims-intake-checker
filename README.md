# claims-intake-checker

Intake checks for health claims files. The tool loads a payer's claims
extract into DuckDB, runs completeness, conformance, and plausibility
checks, and shows the results in a Streamlit app with sample failing rows.
It also links the same person across two payer files with Splink and
measures the links against known true IDs, keeps the final version of
adjusted and voided claims, and groups diagnoses into CCS categories.
Finally, a local language model drafts a quality report from aggregate
results, every number in the draft is checked against the data, and a
person approves it before anything is used.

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

For diagnosis grouping, download the Single Level CCS file for ICD-9-CM
from the HCUP Clinical Classifications Software page and unzip it into
`data/ccs/`.

The `data/` folder is not committed.

## How to run

Requires Python 3.11 or newer. The AI report also needs
[Ollama](https://ollama.com) running locally with the model pulled:
`ollama pull llama3.1:8b`.

```
python -m venv .venv
.venv\Scripts\activate        # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt

python src/load.py            # load the raw CSVs into DuckDB
python src/checks.py          # run the checks in the terminal
python src/break_file.py      # build a test copy with known defects
python src/verify_broken.py   # confirm the checks find every defect
python src/make_payers.py     # build two synthetic payer files
python src/match.py           # train Splink and score candidate pairs
python src/evaluate_matching.py  # precision, recall, and the chart
python src/make_versions.py   # simulate adjusted and voided claim versions
python src/final_versions.py  # keep the final version of each claim
python src/group_dx.py        # group first diagnoses into CCS categories
python src/report.py          # draft reports with the local model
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

## Person matching

Links the same person across two payer files with Splink 5, a probabilistic
record linkage library, and measures the result against hidden true IDs.

### Test data

`make_payers.py` builds two synthetic payer files from the beneficiary file.
Names and addresses come from Faker with a fixed seed. Birth year, birth
month, and sex come from DE-SynPUF.

- Payer A: 20,000 members. Payer B: 20,000 members, 12,000 of them also
  in A, so there are exactly 12,000 true pairs.
- Each record gets its own payer member ID. The true ID is kept in a
  separate truth table that the matching code never reads.
- The two payers use different formats (case, date layout, sex codes),
  so the files have to be standardized before matching.
- DE-SynPUF stores every birth date as the 1st of the month. Real payer
  files have full dates, so a seeded random day from 1 to 28 is added.

Noise was added to the 12,000 shared B records at fixed counts:

| Noise | Records |
|---|---|
| Nickname (Robert to Bob) | 1,200 |
| First-name typo | 960 |
| Last-name typo | 960 |
| Birth month and day swapped | 360 |
| Moved address | 1,800 |
| Missing ZIP | 600 |

### Model

- Standardization: lowercase, remove non-letters from names, parse each
  payer's date format, and map both sex codings to one.
- Blocking: a pair is scored only if it shares a birth date, or a last
  name and birth year. This cuts 400 million possible pairs to 83,625.
- Comparisons: Jaro-Winkler levels for first and last name with term
  frequency adjustments, a custom birth date comparison with a
  "month and day swapped" level, and exact match on ZIP and sex.
- Training: u probabilities from 5 million random pairs, then m
  probabilities from two EM sessions (blocking on birth date, then on
  name) so every field gets trained.

### Results

![Precision, recall, false merges and missed matches by threshold](docs/matching_threshold.png)

| Threshold | Precision | Recall | False merges | Missed matches |
|---|---|---|---|---|
| 0.50 | 99.84% | 99.47% | 19 | 64 |
| 0.90 | 99.99% | 98.90% | 1 | 132 |
| 0.99 | 100.00% | 98.30% | 0 | 204 |

### Cutoffs

| Band | Pairs | True matches | False matches |
|---|---|---|---|
| Auto-match, 0.99 and above | 11,796 | 11,796 | 0 |
| Human review, 0.10 to 0.99 | 240 | 170 | 70 |
| Reject, below 0.10 | 71,589 | 4 | 71,585 |

- **Auto-match at 0.99** is the lowest threshold with no false merges.
  A false merge joins two people's medical records, which is a privacy
  problem and hard to undo, so automatic links require certainty. At
  0.95 one false merge appears.
- **Reject below 0.10.** Below this, 4 true matches sit among 71,585
  non-matches. Raising it to 0.30 would shrink the review queue to 191
  pairs but reject 15 more true matches. A missed match splits one
  person into two and undercounts their care.
- **The review queue is 240 pairs**, about 1.2% of payer B. If
  reviewers decide correctly, final recall is 99.7% with no false merges.
- Every auto-match is one-to-one: no record has two links at 0.99 or
  above. In the review band, 41 payer A records have more than one
  candidate, which is another reason a person should decide those.

### What the misses show

- 30 true pairs were never scored. Every one had both a last-name typo
  and a swapped birth date, so it failed both blocking rules.
- Most true matches below 0.99 combine a nickname with a moved address
  or a missing ZIP, which breaks two fields at once. A nickname lookup
  as an extra first-name level is the clearest next improvement.
- The highest-scoring false pair is Charles King (born April 7, 1943)
  and Chris King (born July 4, 1943). The level built to catch swapped
  dates gave credit to a coincidence. Every level that catches an error
  can also reward a look-alike.

## Versioning and grouping

### Claim versions

DE-SynPUF has one version of every claim, so `make_versions.py`
simulates the changes a payer sends later. With a fixed seed, 5% of
claims get an adjusted version with a new payment, and 1% get a void.
Each change applies to every segment of the claim and is processed 30
to 120 days after the original.

`final_versions.py` keeps the latest version of each claim line and then
drops voids. The order matters: filtering voids first would make a voided
claim's original look like its latest version and bring it back. The
result is checked against an answer key worked out separately from the
raw file, without version numbers or dates.

| | Inpatient | Outpatient |
|---|---|---|
| Adjusted claims | 3,335 | 38,977 |
| Voided claims | 667 | 7,795 |
| Paid, summing every version | $676,976,431 | $238,059,350 |
| Paid, final versions | $632,567,621 | $222,092,680 |
| Matches the answer key | Yes | Yes |

Summing every version would overstate inpatient payments by $44.4M (7%).

### Diagnosis grouping

`group_dx.py` maps each claim's first diagnosis to a category in HCUP's
Clinical Classifications Software (CCS) for ICD-9-CM. HCUP's ICD-9 tools
are for discharges before October 2015, which fits these 2008 to 2010
claims. Grouping runs on the final versions, so voided claims are gone
and adjusted claims use their latest payment.

Grouper coverage is reported as a check of its own, in the same format as
the intake checks:

| Claim type | First diagnoses | Not in CCS | Threshold | Result |
|---|---|---|---|---|
| Inpatient | 66,011 | 0 | 0.05% | PASS |
| Outpatient | 771,719 | 19 (`OTHER`) | 0.05% | PASS |

Ranking by claim count and by payment tells different stories:

- **Inpatient:** congestive heart failure has the most claims (3,165),
  but septicemia has the most payment ($38.3M, 6.1%).
- **Outpatient:** essential hypertension has the most claims (37,494)
  but only 1.4% of payment. Chronic kidney disease, mostly dialysis,
  takes 21.6% of all outpatient payment from 3% of claims.

### What the data showed

- Segment 2 rows carry their own payment, so a claim's total is the sum
  of its segments, and an adjustment must version every segment.
- 278 outpatient claims have a segment 2 row but no header row, so they
  have no service dates or diagnosis.

## AI quality report

`report.py` turns the pipeline's results into two drafts for each claims
file: a feedback letter to the payer that submitted it, and an internal
summary for the data team. A local model, Llama 3.1 8B running through
Ollama, writes the drafts. The app's fourth tab lets a person read, edit,
and approve each one.

### Privacy design

- **The model sees aggregates only:** check names, counts, rates,
  thresholds, statuses, and monthly totals. It never sees member IDs,
  names, birth dates, or claim rows.
- **Fields are chosen, not filtered.** Every payload is built from an
  explicit list of fields, so a field added later can't reach the model
  by accident.
- **Each draft gets only what it needs.** The payer letter sees results
  for its own file. Only the internal summary adds pipeline context
  (matching, versions, grouping).
- **Nothing leaves the machine.** The model runs on `localhost`, and the
  exact JSON sent to it is saved next to each draft for audit.
- **Nothing is sent automatically.** Approval writes a timestamped line
  to `data/reports/approvals.jsonl`, recording whether a person edited
  the draft.

### Monthly volume check

The report adds a check the intake layer didn't have. It flags a month
whose header-claim count is below 40% or above 180% of the median of the
three months before it. On the clean files, months range from 45% to 152%
of that median, so the check never fires there. In the broken copy,
March 2009 has 0 claims against a median of 2,336 and is flagged.

### Checking every number

A script pulls every number out of each draft and matches it against the
payload. An approved draft can't contain a number the data doesn't
support: the Approve button stays disabled until every number checks out.

Testing it against real drafts from the model shaped the design:

| What happened | What changed |
|---|---|
| The model wrote 33,335 adjusted claims (true: 3,335) and 6,667 voided (true: 667). | The check caught both. |
| The model wrote a 0.05% threshold as "0.0005%", and the first version of the check passed it because 0.0005 was in the data as a fraction. | Rates now go to the model as ready-made percentage strings, and the check matches a "%" number only against percentages. |
| The model wrote "66,705 claims were adjusted to 3,335" (66,705 were received). Every number was real; the sentence was false. | Fields were renamed (`claims_received`, `claims_adjusted`), and a person still approves every draft. |
| The clean file's letter said it was accepted and then asked for a resubmission. | The code now decides which letter to write and gives the model a separate "accepted" prompt. |

The lesson: the number check proves every number came from the data,
not that every sentence is true. So all arithmetic and decisions happen
in code, the model only does the wording, and a person reviews the result.

## Limitations

- Thresholds come from one clean sample. On real data, they should come
  from each submitter's history of files.
- The monthly volume check runs in the report step but isn't yet part
  of the intake tab or `verify_broken.py`.
- Real intake would parse 837 files and reconcile against the
  submitter's control totals.
- Faker draws ZIP codes uniformly, so two random people almost never
  share one. Real ZIPs cluster, which makes ZIP agreement weaker evidence.
- Precision and recall here rely on hidden true IDs. On real data the
  review queue and a sample of audited links would play that role.
- Claim versions are simulated. Real feeds carry adjustment and void
  indicators and original claim references, which the final-version
  logic would use in place of the simulated version number.
- Current claims use ICD-10-CM, which CCS doesn't cover. The same join
  would use HCUP's CCSR.
- An 8B model still makes wording mistakes the number check can't see,
  such as calling unmapped rows "failed checks". Human review is part
  of the design, not an optional extra.
