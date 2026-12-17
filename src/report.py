import json
import re
from datetime import date
from pathlib import Path

import duckdb
import requests

from checks import DB, make_result, run_all
from evaluate_matching import AUTO_MATCH, REJECT_BELOW, label_pairs
from final_versions import MANIFEST as VERSIONS_MANIFEST
from group_dx import coverage_check

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "llama3.1:8b"
REPORT_DIR = Path("data/reports")
VOLUME_LOW, VOLUME_HIGH = 0.40, 1.80
FILES = {"raw_inpatient": "inpatient", "raw_inpatient_broken": "inpatient"}

SYSTEM = (
    "You write data quality reports for a health claims data team. "
    "Use only numbers that appear in the JSON you are given, and copy "
    "percentages exactly as written there. Never calculate new numbers, "
    "and never add dates, names, phone numbers, or addresses. "
    "Write plain text with short paragraphs. Do not use numbered lists."
)
PROMPTS = {
    "payer_letter_accepted": (
        "Write a short letter to the payer that submitted this claims file, "
        "saying it passed all checks and has been accepted. Do not ask for a "
        "resubmission. Keep it under 80 words and sign it 'Data Quality Team'."
    ),
    "payer_letter_failed": (
        "Write a feedback letter to the payer that submitted this claims file. "
        "For each failed check, give the failed and checked counts with their "
        "unit, the fail rate, and the threshold, and say in one sentence why "
        "it matters. Mention any months "
        "flagged for unusual volume. Ask for a corrected resubmission. Keep it "
        "under 250 words and sign it 'Data Quality Team'."
    ),
    "internal_summary": (
        "Write an internal summary for the data team in under 200 words: the "
        "file's overall status, the failed checks, then one sentence each on "
        "person matching, claim versions, and grouper coverage from "
        "pipeline_context."
    ),
}


def pct(rate):
    return f"{rate * 100:.3f}".rstrip("0").rstrip(".") + "%"


def monthly_volume(con, table):
    rows = con.execute(f"""
        WITH m AS (
            SELECT CAST(date_trunc('month', TRY_STRPTIME(CLM_THRU_DT, '%Y%m%d'))
                        AS DATE) AS month, COUNT(*) AS claims
            FROM {table} WHERE SEGMENT = '1'
            GROUP BY 1 HAVING month IS NOT NULL),
        cal AS (
            SELECT CAST(UNNEST(generate_series(MIN(month), MAX(month),
                                               INTERVAL 1 MONTH)) AS DATE) AS month
            FROM m),
        s AS (
            SELECT cal.month, COALESCE(m.claims, 0) AS claims
            FROM cal LEFT JOIN m USING (month)),
        r AS (
            SELECT month, claims,
                   median(claims) OVER w AS prior_median,
                   COUNT(*) OVER w AS prior_months
            FROM s
            WINDOW w AS (ORDER BY month ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING))
        SELECT strftime(month, '%Y-%m'), claims, prior_median,
               ROUND(claims / prior_median, 3) AS ratio
        FROM r WHERE prior_months = 3 ORDER BY month
    """).fetchall()
    flagged = [{"month": m, "claims": c, "median_prior_3_months": p,
                "share_of_median": pct(r)}
               for m, c, p, r in rows if r < VOLUME_LOW or r > VOLUME_HIGH]
    result = make_result("monthly volume", "plausibility", table,
                         len(rows), len(flagged), 0.0, "")
    return result, flagged


VERSION_FIELDS = {
    "claims_received": "claims_before",
    "claims_adjusted": "adjusted_claims",
    "claims_voided": "voided_claims",
    "claims_after_final_version": "expected_claims_final",
}


def pipeline_context(con):
    total, _ = label_pairs(con)
    auto, review, false_auto = con.execute(f"""
        SELECT COUNT(*) FILTER (WHERE match_probability >= {AUTO_MATCH}),
               COUNT(*) FILTER (WHERE match_probability >= {REJECT_BELOW}
                                  AND match_probability < {AUTO_MATCH}),
               COUNT(*) FILTER (WHERE match_probability >= {AUTO_MATCH}
                                  AND NOT is_match)
        FROM labelled
    """).fetchone()
    with open(VERSIONS_MANIFEST) as f:
        versions = json.load(f)
    return {
        "person_matching": {
            "true_pairs": total, "auto_match_cutoff": AUTO_MATCH,
            "auto_matched_pairs": auto, "false_merges_in_auto_matches": false_auto,
            "reject_cutoff": REJECT_BELOW, "review_queue_pairs": review,
        },
        "claim_versions": {
            kind: {new: versions[kind][old] for new, old in VERSION_FIELDS.items()}
            for kind in ["inpatient", "outpatient"]
        },
        "grouper_coverage": {
            kind: payload_check(coverage_check(con, kind))
            for kind in ["inpatient", "outpatient"]
        },
    }


def payload_check(c):
    return {
        "check": c["check"], "objective": c["objective"],
        "failed": c["rows_failed"], "checked": c["rows_checked"],
        "unit": "months" if c["check"] == "monthly volume" else "rows",
        "fail_rate": pct(c["fail_rate"]), "threshold": pct(c["threshold"]),
        "status": c["status"],
    }


def build_payloads(con, table):
    volume, flagged = monthly_volume(con, table)
    checks = [payload_check(c) for c in run_all(con, table) + [volume]]
    failed = [c["check"] for c in checks if c["status"] == "FAIL"]
    rows, source = con.execute(
        f"SELECT COUNT(*), ANY_VALUE(source_file) FROM {table}").fetchone()
    letter = {
        "claims_file": {"table": table, "claim_type": FILES[table],
                        "source_file": source, "rows": rows},
        "checks_run": len(checks),
        "passed_check_count": len(checks) - len(failed),
        "failed_check_count": len(failed),
        "failed_checks": failed,
        "checks": checks,
        "months_flagged_for_volume": flagged,
    }
    internal = {**letter, "pipeline_context": pipeline_context(con)}
    return {"payer_letter": letter, "internal_summary": internal}


def choose_prompt(kind, payload):
    if kind == "payer_letter":
        failed = payload["failed_check_count"] > 0
        return PROMPTS["payer_letter_failed" if failed else "payer_letter_accepted"]
    return PROMPTS[kind]


def ask_model(prompt, payload):
    response = requests.post(OLLAMA_URL, json={
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": prompt + "\n\nJSON:\n"
                                        + json.dumps(payload, indent=2)},
        ],
        "stream": False,
        "options": {"temperature": 0, "seed": 42},
    }, timeout=600)
    response.raise_for_status()
    return response.json()["message"]["content"].strip()


NUMBER = re.compile(r"(?<![\w.])-?\$?\d[\d,]*(?:\.\d+)?%?")
LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)


def json_numbers(obj):
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [(float(obj), False)]
    if isinstance(obj, str):
        return [(float(n), p == "%")
                for n, p in re.findall(r"(\d+(?:\.\d+)?)(%?)", obj)]
    if isinstance(obj, dict):
        obj = list(obj.values())
    if isinstance(obj, list):
        return [n for item in obj for n in json_numbers(item)]
    return []


def unsupported_numbers(text, payload):
    allowed = json_numbers(payload)
    problems = []
    for token in NUMBER.findall(LIST_MARKER.sub("", text)):
        is_pct = token.endswith("%")
        clean = token.replace("$", "").replace(",", "").rstrip("%")
        value = float(clean)
        decimals = len(clean.split(".")[1]) if "." in clean else 0
        tolerance = 0.5 * 10 ** -decimals + 1e-9
        if not any(abs(value - a) <= tolerance and p == is_pct
                   for a, p in allowed):
            problems.append(token)
    return problems


def main():
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(DB, read_only=True)
    for table in FILES:
        payloads = build_payloads(con, table)
        for kind, payload in payloads.items():
            (REPORT_DIR / f"{table}_{kind}.json").write_text(
                json.dumps(payload, indent=2))
            try:
                draft = ask_model(choose_prompt(kind, payload), payload)
            except requests.ConnectionError:
                con.close()
                raise SystemExit("Ollama is not running. Start it, then "
                                 f"run: ollama pull {MODEL}")
            (REPORT_DIR / f"{table}_{kind}.txt").write_text(draft)
            problems = unsupported_numbers(draft, payload)
            status = "numbers OK" if not problems else f"CHECK: {problems}"
            print(f"{table} {kind}: {status}")
    con.close()
    print(f"\nDrafts and JSON saved in {REPORT_DIR}/ on {date.today()}")


if __name__ == "__main__":
    main()