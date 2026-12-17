import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

DB = "data/claims.duckdb"
CHART = "docs/matching_threshold.png"
AUTO_MATCH = 0.99
REJECT_BELOW = 0.10
THRESHOLDS = [round(0.01 * i, 2) for i in range(5, 100)]

BLUE, ORANGE = "#257de0", "#f47230"
INK, INK_2, GRID = "#191919", "#666666", "#e6e6e6"


def label_pairs(con):
    con.execute("""
        CREATE OR REPLACE TEMP TABLE labelled AS
        SELECT m.unique_id_l, m.unique_id_r, m.match_probability,
               ta.true_id = tb.true_id AS is_match, tb.noise
        FROM match_predictions m
        JOIN payer_truth ta ON ta.payer_member_id = m.unique_id_l
        JOIN payer_truth tb ON tb.payer_member_id = m.unique_id_r
    """)
    total = con.execute("""
        SELECT COUNT(*) FROM (
            SELECT true_id FROM payer_truth
            GROUP BY true_id HAVING COUNT(DISTINCT payer) = 2)
    """).fetchone()[0]
    found = con.execute(
        "SELECT COUNT(*) FROM labelled WHERE is_match").fetchone()[0]
    return total, found


def build_metrics(con, total):
    con.execute(f"""
        CREATE OR REPLACE TABLE match_metrics AS
        WITH counts AS (
            SELECT t.threshold,
                   COUNT(l.unique_id_l) FILTER (WHERE l.is_match) AS true_matches,
                   COUNT(l.unique_id_l) FILTER (WHERE NOT l.is_match) AS false_merges
            FROM (SELECT UNNEST(?::DOUBLE[]) AS threshold) AS t
            LEFT JOIN labelled AS l ON l.match_probability >= t.threshold
            GROUP BY t.threshold)
        SELECT threshold, true_matches, false_merges,
               {total} - true_matches AS missed_matches,
               true_matches / (true_matches + false_merges) AS precision,
               true_matches / {total} AS recall,
               2 * true_matches / (2 * true_matches + false_merges
                                   + {total} - true_matches) AS f1
        FROM counts ORDER BY threshold
    """, [THRESHOLDS])
    return con.execute("SELECT * FROM match_metrics").df()


def summarize_cutoffs(con, total, found):
    auto_tp, auto_fp, rev_tp, rev_fp, rej_tp = con.execute(f"""
        SELECT
          COUNT(*) FILTER (WHERE match_probability >= {AUTO_MATCH} AND is_match),
          COUNT(*) FILTER (WHERE match_probability >= {AUTO_MATCH} AND NOT is_match),
          COUNT(*) FILTER (WHERE match_probability >= {REJECT_BELOW}
                             AND match_probability < {AUTO_MATCH} AND is_match),
          COUNT(*) FILTER (WHERE match_probability >= {REJECT_BELOW}
                             AND match_probability < {AUTO_MATCH} AND NOT is_match),
          COUNT(*) FILTER (WHERE match_probability < {REJECT_BELOW} AND is_match)
        FROM labelled
    """).fetchone()
    print(f"\nTrue pairs: {total:,}   found by blocking: {found:,}   "
          f"lost to blocking: {total - found}")
    print(f"Auto-match (>= {AUTO_MATCH}):  {auto_tp:,} true, {auto_fp} false merges")
    print(f"Review ({REJECT_BELOW} to {AUTO_MATCH}):  {rev_tp + rev_fp} pairs "
          f"({rev_tp} true, {rev_fp} false)")
    print(f"Rejected (< {REJECT_BELOW}):  {rej_tp} true matches lost")

    print("\nTrue matches not auto-matched, by noise:")
    rows = con.execute(f"""
        SELECT noise, COUNT(*) AS n FROM labelled
        WHERE is_match AND match_probability < {AUTO_MATCH}
        GROUP BY noise ORDER BY n DESC LIMIT 6
    """).fetchall()
    for noise, n in rows:
        print(f"  {n:>4}  {noise}")


def plot(m):
    fig, (left, right) = plt.subplots(1, 2, figsize=(11, 4.2), dpi=150)
    panels = [
        (left, "precision", "recall", "Precision and recall", "{:.1%}"),
        (right, "false_merges", "missed_matches", "False merges and missed matches", "{:,.0f}"),
    ]
    for ax, a, b, title, fmt in panels:
        for col, color, name in [(a, BLUE, a), (b, ORANGE, b)]:
            ax.plot(m["threshold"], m[col], color=color, linewidth=2,
                    solid_capstyle="round")
            end = m.iloc[-1]
            ax.annotate(f"{name.replace('_', ' ')} {fmt.format(end[col])}",
                        (end["threshold"], end[col]), xytext=(6, 0),
                        textcoords="offset points", va="center",
                        fontsize=9, color=INK)
        for x, text in [(REJECT_BELOW, f"reject below {REJECT_BELOW}"),
                        (AUTO_MATCH, f"auto-match from {AUTO_MATCH}")]:
            ax.axvline(x, color=INK_2, linewidth=1.5, linestyle=(0, (6, 4)))
            ax.annotate(text, (x, 1.0), xycoords=("data", "axes fraction"),
                        xytext=(0, 4), textcoords="offset points",
                        ha="center", va="bottom", fontsize=8, color=INK_2)
        ax.set_title(title, loc="left", fontsize=11, color=INK, pad=20)
        ax.set_xlabel("Match probability threshold", fontsize=9, color=INK_2)
        ax.grid(axis="y", color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        for side in ["top", "right"]:
            ax.spines[side].set_visible(False)
        for side in ["left", "bottom"]:
            ax.spines[side].set_color(GRID)
        ax.tick_params(colors=INK_2, labelsize=8)
        ax.set_xlim(0, 1.25)
        ax.set_xticks([0, 0.2, 0.4, 0.6, 0.8, 1.0])
    left.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    fig.text(0.01, 0.01, "Synthetic data. 12,000 true pairs between payer A "
             "and payer B.", fontsize=8, color=INK_2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(CHART)
    print(f"\nChart saved to {CHART}")


def main():
    con = duckdb.connect(DB)
    total, found = label_pairs(con)
    m = build_metrics(con, total)
    summarize_cutoffs(con, total, found)
    con.close()

    show = m[m["threshold"].isin([0.1, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 0.99])]
    print("\n" + show.to_string(index=False, formatters={
        "precision": "{:.4f}".format, "recall": "{:.4f}".format,
        "f1": "{:.4f}".format}))
    plot(m)


if __name__ == "__main__":
    main()