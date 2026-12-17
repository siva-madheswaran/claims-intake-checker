import json
import random
import duckdb
from checks import DB, HEADER, ICD9_PATTERN, is_blank, bad_date

SEED = 42
SOURCE = "raw_inpatient"
BROKEN = "raw_inpatient_broken"
MANIFEST = "data/break_manifest.json"
DROP_MONTH = "200903"

COUNTS = {"bad_from_dates": 100, "bad_dx_codes": 150,
          "duplicates": 200, "orphans": 50}
BAD_DATES = ["20091345", "20090230", "2009-03-15", "200913"]
BAD_DX = ["XYZ12", "12", "4O19", "V1", "E88", "123456"]


def main():
    con = duckdb.connect(DB)

    # 1. Copy the clean table and give every row a stable id.
    con.execute(f"""
        CREATE OR REPLACE TABLE {BROKEN} AS
        SELECT *, ROW_NUMBER() OVER (ORDER BY CLM_ID, SEGMENT) AS rid
        FROM {SOURCE}
    """)
        # 2. Delete every claim that ends in the dropped month.
    before = con.execute(f"SELECT COUNT(*) FROM {BROKEN}").fetchone()[0]
    con.execute(f"""
        DELETE FROM {BROKEN} WHERE CLM_ID IN (
            SELECT CLM_ID FROM {BROKEN}
            WHERE {HEADER} AND CLM_THRU_DT LIKE '{DROP_MONTH}%')
    """)
    after = con.execute(f"SELECT COUNT(*) FROM {BROKEN}").fetchone()[0]
        # 3. Pick defect rows from clean header rows only, with no overlap.
    pool = [r[0] for r in con.execute(f"""
        SELECT rid FROM {BROKEN}
        WHERE {HEADER}
          AND NOT {is_blank('ICD9_DGNS_CD_1')}
          AND regexp_full_match(TRIM(ICD9_DGNS_CD_1), '{ICD9_PATTERN}')
          AND NOT ({bad_date('CLM_FROM_DT')})
        ORDER BY rid
    """).fetchall()]
    rng = random.Random(SEED)
    picked = rng.sample(pool, sum(COUNTS.values()))
    groups, start = {}, 0
    for defect, n in COUNTS.items():
        groups[defect] = picked[start:start + n]
        start += n
            # 4. Corrupt values in place.
    con.executemany(
        f"UPDATE {BROKEN} SET CLM_FROM_DT = ? WHERE rid = ?",
        [(BAD_DATES[i % len(BAD_DATES)], rid)
         for i, rid in enumerate(groups["bad_from_dates"])])
    con.executemany(
        f"UPDATE {BROKEN} SET ICD9_DGNS_CD_1 = ? WHERE rid = ?",
        [(BAD_DX[i % len(BAD_DX)], rid)
         for i, rid in enumerate(groups["bad_dx_codes"])])
        # 5. Add rows: exact copies, and claims for members who don't exist.
    con.execute(f"""
        INSERT INTO {BROKEN}
        SELECT * FROM {BROKEN} WHERE rid IN (SELECT UNNEST(?::BIGINT[]))
    """, [groups["duplicates"]])
    con.execute(f"""
        INSERT INTO {BROKEN}
        SELECT * REPLACE ('ORPHAN' || LPAD(rid::VARCHAR, 10, '0') AS DESYNPUF_ID,
                          'ORPHANCLM' || rid::VARCHAR AS CLM_ID)
        FROM {BROKEN} WHERE rid IN (SELECT UNNEST(?::BIGINT[]))
    """, [groups["orphans"]])

    con.execute(f"ALTER TABLE {BROKEN} DROP COLUMN rid")
    total = con.execute(f"SELECT COUNT(*) FROM {BROKEN}").fetchone()[0]
    con.close()

    manifest = {
        "source": SOURCE, "broken": BROKEN, "seed": SEED,
        "injected": COUNTS,
        "dropped_month": DROP_MONTH, "rows_dropped": before - after,
        "rows_before": before, "rows_after": total,
    }
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()