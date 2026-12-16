import duckdb
from pathlib import Path
RAW = Path("data/raw")
DB = Path("data/claims.duckdb")
FILES = {
    "raw_beneficiary_2008": "*2008_Beneficiary_Summary*.csv",
    "raw_inpatient": "*Inpatient_Claims*.csv",
    "raw_outpatient": "*Outpatient_Claims*.csv",
}
def main():
    con = duckdb.connect(str(DB))
    for table, pattern in FILES.items():
        matches = sorted(RAW.glob(pattern))
        if len(matches) != 1:
            raise SystemExit(f"Expected 1 file for {pattern}, found {len(matches)}")
        f = matches[0]
        con.execute(f"""
            CREATE OR REPLACE TABLE {table} AS
            SELECT *, '{f.name}' AS source_file, now() AS loaded_at
            FROM read_csv('{f.as_posix()}', header = true, all_varchar = true)
        """)
        n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"{table}: {n:,} rows from {f.name}")
    con.close()
if __name__ == "__main__":
    main()