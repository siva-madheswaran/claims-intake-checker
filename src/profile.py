import duckdb
con = duckdb.connect("data/claims.duckdb", read_only=True)
for t in ["raw_beneficiary_2008", "raw_inpatient", "raw_outpatient"]:
    cols = [r[0] for r in con.execute(f"DESCRIBE {t}").fetchall()]
    n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"\n{t}: {n:,} rows, {len(cols)} columns")
    print(", ".join(cols))
con.close()