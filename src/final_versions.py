import json
import duckdb

DB = "data/claims.duckdb"
MANIFEST = "data/versions_manifest.json"
KINDS = ["inpatient", "outpatient"]


def build_final(con, kind):
    con.execute(f"""
        CREATE OR REPLACE TABLE {kind}_final AS
        SELECT * EXCLUDE (rn)
        FROM (
            SELECT c.*,
                   ROW_NUMBER() OVER (
                       PARTITION BY CLM_ID, SEGMENT
                       ORDER BY processed_date DESC, version_no DESC
                   ) AS rn
            FROM {kind}_versions AS c
        ) AS t
        WHERE rn = 1 AND claim_status <> 'VOID'
    """)


def totals(con, table):
    return con.execute(f"""
        SELECT COUNT(*), COUNT(DISTINCT CLM_ID),
               SUM(CAST(CLM_PMT_AMT AS DECIMAL(12, 2)))
        FROM {table}
    """).fetchone()


def main():
    with open(MANIFEST) as f:
        manifest = json.load(f)
    con = duckdb.connect(DB)
    all_ok = True
    for kind in KINDS:
        build_final(con, kind)
        v_rows, v_claims, v_paid = totals(con, f"{kind}_versions")
        f_rows, f_claims, f_paid = totals(con, f"{kind}_final")
        m = manifest[kind]
        claims_ok = f_claims == m["expected_claims_final"]
        paid_ok = round(float(f_paid), 2) == round(m["expected_paid_final"], 2)
        all_ok = all_ok and claims_ok and paid_ok
        print(f"\n{kind}")
        print(f"  all versions:   {v_rows:>9,} rows  {v_claims:>8,} claims  "
              f"${v_paid:>15,.2f}  (summing every version overcounts)")
        print(f"  final version:  {f_rows:>9,} rows  {f_claims:>8,} claims  "
              f"${f_paid:>15,.2f}")
        print(f"  manifest:                       {m['expected_claims_final']:>8,} claims  "
              f"${m['expected_paid_final']:>15,.2f}  "
              f"{'OK' if claims_ok and paid_ok else 'MISMATCH'}")
    con.close()
    print("\nFINAL VERSIONS MATCH THE MANIFEST" if all_ok
          else "\nFINAL VERSIONS DO NOT MATCH")


if __name__ == "__main__":
    main()


    