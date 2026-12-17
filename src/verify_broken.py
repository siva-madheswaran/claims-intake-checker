import json
import duckdb
from checks import DB, run_all

MANIFEST = "data/break_manifest.json"
CHECK_FOR_DEFECT = {
    "bad_from_dates": "valid date: CLM_FROM_DT",
    "bad_dx_codes": "diagnosis code format",
    "duplicates": "duplicate claim lines",
    "orphans": "orphan claims",
}


def failures(con, table):
    return {r["check"]: r["rows_failed"] for r in run_all(con, table)}


def main():
    with open(MANIFEST) as f:
        manifest = json.load(f)
    con = duckdb.connect(DB, read_only=True)
    clean = failures(con, manifest["source"])
    broken = failures(con, manifest["broken"])
    month_rows = con.execute(f"""
        SELECT COUNT(*) FROM {manifest['broken']}
        WHERE CLM_THRU_DT LIKE '{manifest['dropped_month']}%'
    """).fetchone()[0]
    con.close()

    all_ok = True
    for check in clean:
        defect = next((d for d, c in CHECK_FOR_DEFECT.items() if c == check), None)
        injected = manifest["injected"][defect] if defect else 0
        expected = clean[check] + injected
        ok = broken[check] == expected
        all_ok = all_ok and ok
        print(f"{check:26} expected {expected:>4}  found {broken[check]:>4}  "
              f"{'OK' if ok else 'MISMATCH'}")

    ok = month_rows == 0
    all_ok = all_ok and ok
    print(f"{'rows in ' + manifest['dropped_month']:26} expected    0  "
          f"found {month_rows:>4}  {'OK' if ok else 'MISMATCH'}")
    print("\nALL CHECKS MATCH THE MANIFEST" if all_ok else "\nSOME CHECKS ARE WRONG")


if __name__ == "__main__":
    main()