import duckdb
import splink.comparison_library as cl
import splink.comparison_level_library as cll
from splink import DuckDBAPI, Linker, SettingsCreator, block_on

DB = "data/claims.duckdb"
MODEL = "data/splink_model.json"
SEED = 42

SEX_A = "CASE sex WHEN 'M' THEN 'M' WHEN 'F' THEN 'F' END"
SEX_B = "CASE sex WHEN '1' THEN 'M' WHEN '2' THEN 'F' END"


def clean(col):
    return f"NULLIF(regexp_replace(lower(TRIM({col})), '[^a-z]', '', 'g'), '')"


def standardize(con, source, target, dob_format, sex_sql):
    con.execute(f"""
        CREATE OR REPLACE TABLE {target} AS
        WITH s AS (
            SELECT payer_member_id AS unique_id,
                   {clean('first_name')} AS first_name,
                   {clean('last_name')} AS last_name,
                   NULLIF(TRIM(zip), '') AS zip,
                   TRY_STRPTIME(birth_date, '{dob_format}')::DATE AS dob,
                   {sex_sql} AS sex
            FROM {source})
        SELECT *, year(dob) AS dob_year, month(dob) AS dob_month,
               day(dob) AS dob_day
        FROM s
    """)


DOB_COMPARISON = cl.CustomComparison(
    output_column_name="dob",
    comparison_levels=[
        cll.NullLevel("dob"),
        cll.ExactMatchLevel("dob"),
        cll.CustomLevel(
            "dob_year_l = dob_year_r AND dob_month_l = dob_day_r "
            "AND dob_day_l = dob_month_r",
            label_for_charts="Month and day swapped"),
        cll.CustomLevel(
            "dob_year_l = dob_year_r AND dob_month_l = dob_month_r",
            label_for_charts="Same year and month"),
        cll.CustomLevel("dob_year_l = dob_year_r", label_for_charts="Same year"),
        cll.ElseLevel(),
    ],
)


SETTINGS = SettingsCreator(
    link_type="link_only",
    blocking_rules_to_generate_predictions=[
        block_on("dob"),
        block_on("last_name", "dob_year"),
    ],
    comparisons=[
        cl.JaroWinklerAtThresholds("first_name", [0.92, 0.80])
          .configure(term_frequency_adjustments=True),
        cl.JaroWinklerAtThresholds("last_name", [0.92, 0.80])
          .configure(term_frequency_adjustments=True),
        DOB_COMPARISON,
        cl.ExactMatch("zip"),
        cl.ExactMatch("sex"),
    ],
    retain_intermediate_calculation_columns=True,
)


def main():
    con = duckdb.connect(DB)
    standardize(con, "payer_a", "payer_a_std", "%Y-%m-%d", SEX_A)
    standardize(con, "payer_b", "payer_b_std", "%m/%d/%Y", SEX_B)
    df_a = con.sql("SELECT * FROM payer_a_std").to_arrow_table()
    df_b = con.sql("SELECT * FROM payer_b_std").to_arrow_table()

    
    db_api = DuckDBAPI()
    sdf_a = db_api.register(df_a, dataset_display_name="payer_a")
    sdf_b = db_api.register(df_b, dataset_display_name="payer_b")
    linker = Linker([sdf_a, sdf_b], SETTINGS)

    linker.training.estimate_probability_two_random_records_match(
        [block_on("first_name", "last_name", "dob")], recall=0.7)
    linker.training.estimate_u_using_random_sampling(max_pairs=5e6, seed=SEED)
    linker.training.estimate_parameters_using_expectation_maximisation(
        block_on("dob"))
    linker.training.estimate_parameters_using_expectation_maximisation(
        block_on("first_name", "last_name"))

    predictions = linker.inference.predict()
    con.register("pred", predictions.as_pyarrow_table())
    con.execute("CREATE OR REPLACE TABLE match_predictions AS SELECT * FROM pred")
    linker.misc.save_model_to_json(MODEL, overwrite=True)

    n = con.execute("SELECT COUNT(*) FROM match_predictions").fetchone()[0]
    print(f"\nScored {n:,} candidate pairs. Model saved to {MODEL}")
    con.close()


if __name__ == "__main__":
    main()

    