import json
import sys
from datetime import datetime

import duckdb
import pandas as pd
import requests
import streamlit as st

sys.path.append("src")

from src.checks import DB, run_all
from src.evaluate_matching import AUTO_MATCH, REJECT_BELOW, label_pairs
from src.final_versions import MANIFEST as VERSIONS_MANIFEST, totals
from src.group_dx import coverage_check, top_categories
from src.report import (FILES as REPORT_FILES, MODEL, REPORT_DIR, ask_model,
                        build_payloads, choose_prompt, unsupported_numbers)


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


tabs = st.tabs(["1. Intake checks", "2. Person matching",
               "3. Versioning and grouping", "4. AI quality report"])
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


with tabs[1]:
    if "match_predictions" not in existing_tables():
        st.info("Run make_payers.py, match.py and evaluate_matching.py first.")
        st.stop()

    reject, auto = st.slider("Reject below / auto-match from (match probability)",
                             0.01, 1.0, (REJECT_BELOW, AUTO_MATCH), step=0.01)

    with duckdb.connect(DB, read_only=True) as con:
        total, found = label_pairs(con)
        tp, fp, review, review_true = con.execute("""
            SELECT
              COUNT(*) FILTER (WHERE match_probability >= $auto AND is_match),
              COUNT(*) FILTER (WHERE match_probability >= $auto AND NOT is_match),
              COUNT(*) FILTER (WHERE match_probability >= $reject
                                 AND match_probability < $auto),
              COUNT(*) FILTER (WHERE match_probability >= $reject
                                 AND match_probability < $auto AND is_match)
            FROM labelled
        """, {"auto": auto, "reject": reject}).fetchone()

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Auto-matched pairs", f"{tp + fp:,}")
    c2.metric("False merges", fp)
    c3.metric("Precision", f"{tp / (tp + fp):.2%}" if tp + fp else "n/a")
    c4.metric("Recall", f"{tp / total:.2%}")
    c5.metric("Review queue", f"{review:,}")
    st.caption(f"{total:,} people are in both payer files. Blocking never compared "
               f"{total - found} of them. The review queue holds {review_true} true "
               f"and {review - review_true} false pairs. These scores use the hidden "
               "true IDs, which exist only because the data is synthetic.")

    band = st.radio("Show sample pairs from",
                    ["Review queue", "Auto-matched", "Rejected"], horizontal=True)
    band_sql, params = {
        "Review queue": ("l.match_probability >= $reject "
                         "AND l.match_probability < $auto",
                         {"reject": reject, "auto": auto}),
        "Auto-matched": ("l.match_probability >= $auto", {"auto": auto}),
        "Rejected": ("l.match_probability < $reject", {"reject": reject}),
    }[band]

    with duckdb.connect(DB, read_only=True) as con:
        label_pairs(con)
        sample = con.execute(f"""
            SELECT
              ROUND(m.match_probability, 3) AS probability,
              concat_ws(' ', m.first_name_l, m.last_name_l, m.dob_l,
                        m.zip_l, m.sex_l) AS payer_a,
              concat_ws(' ', m.first_name_r, m.last_name_r, m.dob_r,
                        m.zip_r, m.sex_r) AS payer_b,
              ROUND(m.mw_first_name + m.mw_tf_adj_first_name, 1) AS w_first,
              ROUND(m.mw_last_name + m.mw_tf_adj_last_name, 1) AS w_last,
              ROUND(m.mw_dob, 1) AS w_dob,
              ROUND(m.mw_zip, 1) AS w_zip,
              ROUND(m.mw_sex, 1) AS w_sex,
              l.is_match AS true_match
            FROM labelled AS l
            JOIN match_predictions AS m USING (unique_id_l, unique_id_r)
            WHERE {band_sql}
            ORDER BY hash(l.unique_id_l || l.unique_id_r)
            LIMIT 10
        """, params).df()

    st.dataframe(sample, hide_index=True, width="stretch")
    st.caption("w_ columns are match weights per field: positive pushes toward a "
               "match, negative away. They add up, with a fixed starting weight of "
               "about -15, to each pair's total match weight.")

@st.cache_data
def versioning_summary():
    with open(VERSIONS_MANIFEST) as f:
        manifest = json.load(f)
    rows = []
    with duckdb.connect(DB, read_only=True) as con:
        for kind in ["inpatient", "outpatient"]:
            _, v_claims, v_paid = totals(con, f"{kind}_versions")
            _, f_claims, f_paid = totals(con, f"{kind}_final")
            m = manifest[kind]
            rows.append({
                "claim type": kind,
                "adjusted": m["adjusted_claims"],
                "voided": m["voided_claims"],
                "claims, all versions": v_claims,
                "claims, final": f_claims,
                "paid, all versions": float(v_paid),
                "paid, final": float(f_paid),
                "matches manifest": (
                    f_claims == m["expected_claims_final"]
                    and round(float(f_paid), 2) == round(m["expected_paid_final"], 2)),
            })
    return pd.DataFrame(rows)


@st.cache_data
def grouping_summary(kind, order_by):
    with duckdb.connect(DB, read_only=True) as con:
        return coverage_check(con, kind), top_categories(con, kind, order_by)


with tabs[2]:
    if "claims_grouped" not in existing_tables():
        st.info("Run make_versions.py, final_versions.py and group_dx.py first.")
    else:
        st.subheader("Claim versions")
        money = st.column_config.NumberColumn(format="dollar")
        st.dataframe(versioning_summary(), hide_index=True, width="stretch",
                     column_config={"paid, all versions": money,
                                    "paid, final": money})
        st.caption("Each claim keeps only its latest version, and voided claims "
                   "are dropped. Summing every version would count adjusted "
                   "claims twice and keep voided ones.")

        st.subheader("Diagnosis groups (CCS)")
        c1, c2 = st.columns(2)
        kind = c1.radio("Claim type", ["inpatient", "outpatient"], horizontal=True)
        order_by = c2.radio("Rank by", ["claims", "total_paid"], horizontal=True,
                            format_func=lambda x: x.replace("_", " "))
        cov, top = grouping_summary(kind, order_by)
        st.caption(f"Grouper coverage: {cov['rows_failed']:,} of "
                   f"{cov['rows_checked']:,} first diagnoses have no CCS category "
                   f"({cov['fail_rate']:.4%}). {cov['status']}")
        st.dataframe(top, hide_index=True, width="stretch", column_config={
            "ccs_label": st.column_config.TextColumn("category"),
            "total_paid": money,
            "pct_paid": st.column_config.ProgressColumn(
                "share of paid", format="%.1f%%", min_value=0,
                max_value=float(top["pct_paid"].max())),
        })


APPROVALS = REPORT_DIR / "approvals.jsonl"

with tabs[3]:
    st.caption(f"A local model ({MODEL} through Ollama) drafts the report from "
               "aggregate results only. It never sees member-level rows, and "
               "nothing is sent automatically.")
    files = {label: t for label, t in TABLES.items() if t in REPORT_FILES}
    c1, c2 = st.columns(2)
    table = files[c1.selectbox("Claims file", list(files), key="report_file")]
    kind = c2.radio("Draft", ["payer_letter", "internal_summary"], horizontal=True,
                    format_func=lambda k: k.replace("_", " "))
    slot = f"{table}:{kind}"

    if st.button("Generate draft", type="primary"):
        with duckdb.connect(DB, read_only=True) as con:
            payload = build_payloads(con, table)[kind]
        try:
            with st.spinner(f"{MODEL} is writing the draft..."):
                draft = ask_model(choose_prompt(kind, payload), payload)
        except requests.ConnectionError:
            st.error("Ollama is not running. Start it and try again.")
        else:
            st.session_state[slot] = {"payload": payload, "draft": draft}
            st.session_state[f"text:{slot}"] = draft

    saved = st.session_state.get(slot)
    if saved:
        with st.expander("What the model saw"):
            st.json(saved["payload"])
        editing = st.toggle("Edit draft", key=f"edit:{slot}")
        text = st.text_area("Draft", key=f"text:{slot}", height=320,
                            disabled=not editing)
        problems = unsupported_numbers(text, saved["payload"])
        if problems:
            st.error("Numbers not found in the summary data: "
                     + ", ".join(problems) + ". Edit the draft before approving.")
        else:
            st.success("Every number in the draft matches the summary data.")

        if st.button("Approve", disabled=bool(problems)):
            record = {
                "approved_at": datetime.now().isoformat(timespec="seconds"),
                "file": table,
                "draft_type": kind,
                "model": MODEL,
                "edited": text != saved["draft"],
                "text": text,
            }
            REPORT_DIR.mkdir(parents=True, exist_ok=True)
            with open(APPROVALS, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
            st.success(f"Approved and logged at {record['approved_at']}. "
                       "Nothing was sent.")

    if APPROVALS.exists():
        st.subheader("Approval log")
        log = pd.read_json(APPROVALS, lines=True)
        st.dataframe(log[["approved_at", "file", "draft_type", "edited"]].tail(10),
                     hide_index=True, width="stretch")
