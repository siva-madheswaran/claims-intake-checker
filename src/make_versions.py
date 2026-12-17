import json
import random
import duckdb
import pandas as pd

DB = "data/claims.duckdb"
MANIFEST = "data/versions_manifest.json"
SEED = 42
ADJUST_SHARE = 0.05
VOID_SHARE = 0.01
SOURCES = {"inpatient": "raw_inpatient", "outpatient": "raw_outpatient"}

NEW_PAY = ("ROUND(CAST(r.CLM_PMT_AMT AS DECIMAL(12, 2)) "
           "* CAST(p.pay_factor AS DECIMAL(4, 2)), 2)")


def plan_actions(con, source, rng):
    claim_ids = [r[0] for r in con.execute(f"""
        SELECT DISTINCT CLM_ID FROM {source}
        WHERE SEGMENT = '1' ORDER BY CLM_ID
    """).fetchall()]
    n_adjust = round(ADJUST_SHARE * len(claim_ids))
    n_void = round(VOID_SHARE * len(claim_ids))
    picked = rng.sample(claim_ids, n_adjust + n_void)
    rows = []
    for i, clm_id in enumerate(picked):
        adjusted = i < n_adjust
        rows.append({
            "CLM_ID": clm_id,
            "action": "ADJUSTED" if adjusted else "VOID",
            "pay_factor": round(rng.uniform(0.5, 1.5), 2) if adjusted else 1.0,
            "lag_days": rng.randint(30, 120),
        })
    return pd.DataFrame(rows)


def build_versions(con, kind, source, plan):
    con.register("plan", plan)
    con.execute(f"""
        CREATE OR REPLACE TABLE {kind}_versions AS
        WITH base AS (
            SELECT *,
                   CAST(MAX(TRY_STRPTIME(CLM_THRU_DT, '%Y%m%d'))
                        OVER (PARTITION BY CLM_ID) AS DATE) + 14 AS first_processed
            FROM {source})
        SELECT * EXCLUDE (first_processed),
               1 AS version_no,
               first_processed AS processed_date,
               'ORIGINAL' AS claim_status
        FROM base
        UNION ALL BY NAME
        SELECT r.* EXCLUDE (first_processed, CLM_PMT_AMT),
               CASE WHEN p.action = 'ADJUSTED'
                    THEN CAST({NEW_PAY} AS VARCHAR)
                    ELSE r.CLM_PMT_AMT END AS CLM_PMT_AMT,
               2 AS version_no,
               r.first_processed + CAST(p.lag_days AS INTEGER) AS processed_date,
               p.action AS claim_status
        FROM base AS r JOIN plan AS p USING (CLM_ID)
    """)


def expected_final(con, source):
    return con.execute(f"""
        SELECT
            COUNT(DISTINCT r.CLM_ID)
              - COUNT(DISTINCT r.CLM_ID) FILTER (WHERE p.action = 'VOID'),
            SUM(CASE WHEN p.action = 'VOID' THEN 0
                     WHEN p.action = 'ADJUSTED' THEN {NEW_PAY}
                     ELSE CAST(r.CLM_PMT_AMT AS DECIMAL(12, 2)) END)
        FROM {source} AS r LEFT JOIN plan AS p USING (CLM_ID)
    """).fetchone()


def main():
    rng = random.Random(SEED)
    con = duckdb.connect(DB)
    manifest = {"seed": SEED, "adjust_share": ADJUST_SHARE, "void_share": VOID_SHARE}
    for kind, source in SOURCES.items():
        plan = plan_actions(con, source, rng)
        build_versions(con, kind, source, plan)
        claims_before, paid_before = con.execute(f"""
            SELECT COUNT(DISTINCT CLM_ID),
                   SUM(CAST(CLM_PMT_AMT AS DECIMAL(12, 2))) FROM {source}
        """).fetchone()
        claims_after, paid_after = expected_final(con, source)
        manifest[kind] = {
            "claims_before": claims_before,
            "paid_before": float(paid_before),
            "adjusted_claims": int((plan["action"] == "ADJUSTED").sum()),
            "voided_claims": int((plan["action"] == "VOID").sum()),
            "version_rows": con.execute(
                f"SELECT COUNT(*) FROM {kind}_versions").fetchone()[0],
            "expected_claims_final": claims_after,
            "expected_paid_final": float(paid_after),
        }
    con.close()
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()

    