import json
import random
import duckdb
import pandas as pd
from faker import Faker

DB = "data/claims.duckdb"
MANIFEST = "data/payer_manifest.json"
SEED = 42
N_A = 20_000
N_SHARED = 12_000
N_B_ONLY = 8_000

NOISE_RATES = {
    "first_name_typo": 0.08,
    "last_name_typo": 0.08,
    "nickname": 0.10,
    "dob_month_day_swap": 0.03,
    "moved_address": 0.15,
    "missing_zip": 0.05,
}


NICKNAMES = {
    "Robert": "Bob", "William": "Bill", "James": "Jim", "John": "Jack",
    "Joseph": "Joe", "Michael": "Mike", "David": "Dave", "Daniel": "Dan",
    "Thomas": "Tom", "Richard": "Rick", "Charles": "Chuck", "Edward": "Ed",
    "Christopher": "Chris", "Matthew": "Matt", "Anthony": "Tony",
    "Steven": "Steve", "Kenneth": "Ken", "Timothy": "Tim", "Donald": "Don",
    "Ronald": "Ron", "Elizabeth": "Liz", "Margaret": "Peggy",
    "Patricia": "Pat", "Jennifer": "Jen", "Katherine": "Kate",
    "Susan": "Sue", "Deborah": "Deb", "Barbara": "Barb", "Jessica": "Jess",
    "Rebecca": "Becky", "Kimberly": "Kim", "Samantha": "Sam",
}
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def make_identity(fake, rng, true_id, birth_dt, sex_code):
    female = sex_code == "2"
    return {
        "true_id": true_id,
        "first_name": fake.first_name_female() if female else fake.first_name_male(),
        "last_name": fake.last_name(),
        "street_address": fake.street_address(),
        "city": fake.city(),
        "zip": fake.zipcode(),
        "birth_year": int(birth_dt[:4]),
        "birth_month": int(birth_dt[4:6]),
        "birth_day": rng.randint(1, 28),
        "sex": "F" if female else "M",
        "noise": [],
    }


def add_typo(name, rng):
    while True:
        i = rng.randrange(len(name) - 1)
        kind = rng.choice(["swap", "drop", "replace"])
        if kind == "swap":
            new = name[:i] + name[i + 1] + name[i] + name[i + 2:]
        elif kind == "drop":
            new = name[:i] + name[i + 1:]
        else:
            new = name[:i] + rng.choice(LETTERS) + name[i + 1:]
        if new.lower() != name.lower():
            return new


def apply_noise(records, fake, rng):
    counts = {}

    def pick(kind, eligible):
        n = min(round(NOISE_RATES[kind] * len(records)), len(eligible))
        chosen = rng.sample(eligible, n)
        for r in chosen:
            r["noise"].append(kind)
        counts[kind] = n
        return chosen

    for r in pick("nickname", [r for r in records if r["first_name"] in NICKNAMES]):
        r["first_name"] = NICKNAMES[r["first_name"]]
    for r in pick("first_name_typo", records):
        r["first_name"] = add_typo(r["first_name"], rng)
    for r in pick("last_name_typo", records):
        r["last_name"] = add_typo(r["last_name"], rng)
    swappable = [r for r in records
                 if r["birth_day"] <= 12 and r["birth_day"] != r["birth_month"]]
    for r in pick("dob_month_day_swap", swappable):
        r["birth_month"], r["birth_day"] = r["birth_day"], r["birth_month"]
    for r in pick("moved_address", records):
        r["street_address"] = fake.street_address()
        r["city"] = fake.city()
        r["zip"] = fake.zipcode()
    for r in pick("missing_zip", records):
        r["zip"] = None
    return counts


def format_a(r):
    return {
        "first_name": r["first_name"],
        "last_name": r["last_name"],
        "street_address": r["street_address"],
        "city": r["city"],
        "zip": r["zip"],
        "birth_date": f"{r['birth_year']:04d}-{r['birth_month']:02d}-{r['birth_day']:02d}",
        "sex": r["sex"],
    }


def format_b(r):
    return {
        "first_name": r["first_name"].upper(),
        "last_name": r["last_name"].upper(),
        "street_address": r["street_address"].upper(),
        "city": r["city"].upper(),
        "zip": r["zip"],
        "birth_date": f"{r['birth_month']:02d}/{r['birth_day']:02d}/{r['birth_year']:04d}",
        "sex": "2" if r["sex"] == "F" else "1",
    }


def build_payer(records, prefix, formatter, rng):
    records = records[:]
    rng.shuffle(records)
    rows, truth = [], []
    for i, r in enumerate(records, start=1):
        member_id = f"{prefix}{i:07d}"
        rows.append({"payer_member_id": member_id, **formatter(r)})
        truth.append({"payer": prefix, "payer_member_id": member_id,
                      "true_id": r["true_id"], "noise": ",".join(r["noise"])})
    return pd.DataFrame(rows), truth


def main():
    rng = random.Random(SEED)
    fake = Faker("en_US")
    fake.seed_instance(SEED)

    con = duckdb.connect(DB)
    members = con.execute("""
        SELECT DESYNPUF_ID, BENE_BIRTH_DT, BENE_SEX_IDENT_CD
        FROM raw_beneficiary_2008 ORDER BY DESYNPUF_ID
    """).fetchall()

    sampled = rng.sample(members, N_A + N_B_ONLY)
    people = [make_identity(fake, rng, *m) for m in sampled]
    in_a = people[:N_A]
    b_only = people[N_A:]
    shared = [dict(p, noise=[]) for p in rng.sample(in_a, N_SHARED)]

    noise_counts = apply_noise(shared, fake, rng)

    df_a, truth_a = build_payer(in_a, "A", format_a, rng)
    df_b, truth_b = build_payer(shared + b_only, "B", format_b, rng)
    df_truth = pd.DataFrame(truth_a + truth_b)

    con.register("df_a", df_a)
    con.register("df_b", df_b)
    con.register("df_truth", df_truth)
    con.execute("CREATE OR REPLACE TABLE payer_a AS SELECT * FROM df_a")
    con.execute("CREATE OR REPLACE TABLE payer_b AS SELECT * FROM df_b")
    con.execute("CREATE OR REPLACE TABLE payer_truth AS SELECT * FROM df_truth")
    con.close()

    manifest = {
        "seed": SEED, "payer_a_rows": len(df_a), "payer_b_rows": len(df_b),
        "true_pairs": N_SHARED, "noise_rates": NOISE_RATES,
        "noise_counts": noise_counts,
    }
    with open(MANIFEST, "w") as f:
        json.dump(manifest, f, indent=2)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()