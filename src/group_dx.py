import duckdb
from checks import make_result

DB = "data/claims.duckdb"
DXREF = "data/ccs/$dxref 2015.csv"
DXLABEL = "data/ccs/dxlabel 2015.csv"
KINDS = ["inpatient", "outpatient"]
UNMAPPED_THRESHOLD = 0.0005
TOP_N = 15


def strip_quotes(col):
    return f"""TRIM(REPLACE("{col}", '''', ''))"""


def load_ccs(con):
    con.execute(f"""
        CREATE OR REPLACE TABLE ccs_dx AS
        WITH ref AS (
            SELECT {strip_quotes("'ICD-9-CM CODE'")} AS icd9,
                   CAST({strip_quotes("'CCS CATEGORY'")} AS INTEGER) AS ccs
            FROM read_csv('{DXREF}', skip = 1, header = true, all_varchar = true)),
        labels AS (
            SELECT TRY_CAST(TRIM("CCS DIAGNOSIS CATEGORIES") AS INTEGER) AS ccs,
                   "CCS DIAGNOSIS CATEGORIES LABELS" AS ccs_label
            FROM read_csv('{DXLABEL}', header = true, all_varchar = true))
        SELECT ref.icd9, ref.ccs, labels.ccs_label
        FROM ref JOIN labels USING (ccs)
        WHERE ref.icd9 <> ''
    """)


def claim_level(kind):
    return f"""
        SELECT '{kind}' AS claim_type, CLM_ID,
               MAX(CASE WHEN SEGMENT = '1'
                        THEN NULLIF(TRIM(ICD9_DGNS_CD_1), '') END) AS dx1,
               SUM(CAST(CLM_PMT_AMT AS DECIMAL(12, 2))) AS paid
        FROM {kind}_final GROUP BY CLM_ID
    """


def build_grouped(con):
    claims = " UNION ALL ".join(claim_level(k) for k in KINDS)
    con.execute(f"""
        CREATE OR REPLACE TABLE claims_grouped AS
        SELECT c.*, d.ccs, d.ccs_label
        FROM ({claims}) AS c
        LEFT JOIN ccs_dx AS d ON d.icd9 = c.dx1
    """)


def coverage_check(con, kind):
    total, unmapped = con.execute("""
        SELECT COUNT(*) FILTER (WHERE dx1 IS NOT NULL),
               COUNT(*) FILTER (WHERE dx1 IS NOT NULL AND ccs IS NULL)
        FROM claims_grouped WHERE claim_type = ?
    """, [kind]).fetchone()
    sample_sql = (f"SELECT * FROM claims_grouped WHERE claim_type = '{kind}' "
                  "AND dx1 IS NOT NULL AND ccs IS NULL")
    return make_result("CCS grouper coverage", "conformance", f"{kind}_final",
                       total, unmapped, UNMAPPED_THRESHOLD, sample_sql)


def top_categories(con, kind, order_by):
    return con.execute(f"""
        SELECT ccs, ccs_label, COUNT(*) AS claims,
               SUM(paid) AS total_paid,
               ROUND(100 * SUM(paid) / SUM(SUM(paid)) OVER (), 1) AS pct_paid
        FROM claims_grouped
        WHERE claim_type = ? AND ccs IS NOT NULL
        GROUP BY ccs, ccs_label
        ORDER BY {order_by} DESC
        LIMIT {TOP_N}
    """, [kind]).df()


def main():
    con = duckdb.connect(DB)
    load_ccs(con)
    build_grouped(con)
    for kind in KINDS:
        r = coverage_check(con, kind)
        print(f"\n{kind}: {r['rows_failed']:,} of {r['rows_checked']:,} first "
              f"diagnoses not in CCS ({r['fail_rate']:.4%}), "
              f"threshold {r['threshold']:.2%}: {r['status']}")
        for order_by, title in [("claims", "claim count"), ("total_paid", "total paid")]:
            print(f"\nTop {TOP_N} {kind} categories by {title}")
            print(top_categories(con, kind, order_by).to_string(
                index=False, formatters={"total_paid": "${:,.0f}".format}))
    con.close()


if __name__ == "__main__":
    main()



