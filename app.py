import duckdb
import pandas as pd
import streamlit as st
from src.checks import DB, run_all


TABLES = {
    "Inpatient claims (clean)": "raw_inpatient",
    "Inpatient claims (broken test copy)": "raw_inpatient_broken",
    "Outpatient claims (clean)": "raw_outpatient",
}
RESULT_COLS = ["check", "objective", "status", "rows_checked",
               "rows_failed", "fail_rate", "threshold"]
SAMPLE_COLS = ("DESYNPUF_ID, CLM_ID, SEGMENT, CLM_FROM_DT, CLM_THRU_DT, "
               "ICD9_DGNS_CD_1, CLM_PMT_AMT, source_file")


def existing_tables():
    with duckdb.connect(DB, read_only=True) as con:
        rows = con.execute(
            "SELECT table_name FROM information_schema.tables").fetchall()
    return {r[0] for r in rows}
st.set_page_config(page_title="Claims Intake Checker", layout="wide")
st.title("Claims Intake Checker")
st.caption("All data is synthetic (CMS DE-SynPUF Sample 1). "
           "No real patient information is used.")


tabs = st.tabs(["1. Intake checks"])
with tabs[0]:
    available = existing_tables()
    options = {label: t for label, t in TABLES.items() if t in available}
    label = st.selectbox("Claims file", list(options))
    table = options[label]


    if st.button("Run checks", type="primary"):
        with duckdb.connect(DB, read_only=True) as con:
            st.session_state["results"] = (table, run_all(con, table))
    saved = st.session_state.get("results")
    if saved and saved[0] == table:
        results = saved[1]
        df = pd.DataFrame(results)[RESULT_COLS]
        n_failed = int((df["status"] == "FAIL").sum())

        c1, c2, c3 = st.columns(3)
        c1.metric("Checks run", len(df))
        c2.metric("Passed", len(df) - n_failed)
        c3.metric("Failed", n_failed)

        st.dataframe(df, hide_index=True, width="stretch")
        st.download_button("Download results as CSV",
                           df.to_csv(index=False),
                           file_name=f"{table}_check_results.csv",
                           mime="text/csv")
        if n_failed:
            st.subheader("Sample failing rows")
            with duckdb.connect(DB, read_only=True) as con:
                for r in results:
                    if r["status"] != "FAIL":
                        continue
                    sample = con.execute(
                        f"SELECT {SAMPLE_COLS} FROM ({r['sample_sql']}) LIMIT 5"
                    ).df()
                    st.markdown(f"**{r['check']}**: {r['rows_failed']:,} rows failed")
                    st.dataframe(sample, hide_index=True)

                    