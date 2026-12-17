import duckdb
import pandas as pd

DB = "data/claims.duckdb"
HEADER = "SEGMENT = '1'"
ICD9_PATTERN = "([0-9]{3,5}|V[0-9]{2,4}|E[0-9]{3,4})"

THRESHOLDS = {
    "required_id": 0.0,
    "required_header": 0.0,
    "required_dx": 0.001,
    "valid_date": 0.0,
    "dx_format": 0.0005,
    "duplicates": 0.0,
    "orphans": 0.0,
}


def is_blank(col):
    return f"({col} IS NULL OR TRIM({col}) = '')"


def bad_date(col):
    return (f"NOT {is_blank(col)} AND ("
            f"NOT regexp_full_match(TRIM({col}), '[0-9]{{8}}') "
            f"OR TRY_STRPTIME(TRIM({col}), '%Y%m%d') IS NULL)")


def make_result(name, objective, table, total, failed, threshold, sample_sql):
    rate = failed / total if total else 0.0
    return {
        "check": name, "objective": objective, "table": table,
        "rows_checked": total, "rows_failed": failed,
        "fail_rate": round(rate, 5), "threshold": threshold,
        "status": "PASS" if rate <= threshold else "FAIL",
        "sample_sql": sample_sql,
    }


def run_check(con, name, objective, table, fail_sql, threshold, scope_sql="TRUE"):
    total = con.execute(
        f"SELECT COUNT(*) FROM {table} AS t WHERE {scope_sql}").fetchone()[0]
    failed = con.execute(
        f"SELECT COUNT(*) FROM {table} AS t WHERE ({scope_sql}) AND ({fail_sql})"
    ).fetchone()[0]
    sample_sql = f"SELECT * FROM {table} AS t WHERE ({scope_sql}) AND ({fail_sql})"
    return make_result(name, objective, table, total, failed, threshold, sample_sql)


def check_duplicates(con, table, threshold):
    total = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    extra = con.execute(f"""
        SELECT COALESCE(SUM(n - 1), 0) FROM (
            SELECT COUNT(*) AS n FROM {table}
            GROUP BY CLM_ID, SEGMENT HAVING COUNT(*) > 1)
    """).fetchone()[0]
    sample_sql = (f"SELECT * FROM {table} "
                  "QUALIFY COUNT(*) OVER (PARTITION BY CLM_ID, SEGMENT) > 1 "
                  "ORDER BY CLM_ID, SEGMENT")
    return make_result("duplicate claim lines", "plausibility", table,
                       total, int(extra), threshold, sample_sql)


def run_all(con, table):
    th = THRESHOLDS
    results = []
    for col in ["DESYNPUF_ID", "CLM_ID", "CLM_PMT_AMT"]:
        results.append(run_check(con, f"required: {col}", "completeness",
                                 table, is_blank(col), th["required_id"]))
    for col in ["CLM_FROM_DT", "CLM_THRU_DT"]:
        results.append(run_check(con, f"required: {col}", "completeness",
                                 table, is_blank(col), th["required_header"],
                                 scope_sql=HEADER))
    results.append(run_check(con, "required: ICD9_DGNS_CD_1", "completeness",
                             table, is_blank("ICD9_DGNS_CD_1"),
                             th["required_dx"], scope_sql=HEADER))
    for col in ["CLM_FROM_DT", "CLM_THRU_DT"]:
        results.append(run_check(con, f"valid date: {col}", "conformance",
                                 table, bad_date(col), th["valid_date"],
                                 scope_sql=HEADER))
    dx_fail = (f"NOT {is_blank('ICD9_DGNS_CD_1')} AND NOT "
               f"regexp_full_match(TRIM(ICD9_DGNS_CD_1), '{ICD9_PATTERN}')")
    results.append(run_check(con, "diagnosis code format", "conformance",
                             table, dx_fail, th["dx_format"], scope_sql=HEADER))
    results.append(check_duplicates(con, table, th["duplicates"]))
    orphan_fail = (f"NOT {is_blank('t.DESYNPUF_ID')} AND NOT EXISTS ("
                   "SELECT 1 FROM raw_beneficiary_2008 AS b "
                   "WHERE b.DESYNPUF_ID = t.DESYNPUF_ID)")
    results.append(run_check(con, "orphan claims", "plausibility",
                             table, orphan_fail, th["orphans"]))
    return results


def main():
    con = duckdb.connect(DB, read_only=True)
    results = (run_all(con, "raw_inpatient")
               + run_all(con, "raw_outpatient"))
    con.close()
    df = pd.DataFrame(results)
    print(df.drop(columns=["objective", "sample_sql"]).to_string(index=False))


if __name__ == "__main__":
    main()

    