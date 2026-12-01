from app.evals import compare


def test_exact_match_ignores_names_and_order():
    c = compare(["store", "sales"], [["A", 10.5], ["B", 7.0]], ["amount", "name"], [[7.0, "b"], [10.5, "A"]])
    assert c["rows_match"] and c["result_score"] == 1.0


def test_extra_columns_still_pass():
    c = compare(["n"], [[622]], ["orders", "extra"], [[622, "x"]])
    assert c["rows_match"] and any("extra" in n for n in c["notes"])


def test_percent_vs_fraction_and_rounding():
    c = compare(["rate"], [[0.064201]], ["rate_pct"], [[6.4]])
    assert c["rows_match"] and any("percent" in n for n in c["notes"])


def test_rounded_model_value_matches_exact_truth():
    assert compare(["revenue"], [[97175.4712]], ["revenue"], [[97175.47]])["rows_match"]


def test_wrong_number_fails():
    c = compare(["revenue"], [[97175.47]], ["revenue"], [[97200.00]])
    assert not c["rows_match"] and c["result_score"] == 0.0


def test_row_count_mismatch_is_partial_not_pass():
    c = compare(["cat", "amt"], [["Electronics", 47770.43]], ["cat", "amt"], [["Electronics", 47770.43], ["Apparel", 1.0]])
    assert not c["rows_match"] and any("row count" in n for n in c["notes"])


def test_missing_column_reported():
    c = compare(["a", "b"], [[1, 2]], ["a"], [[1]])
    assert not c["rows_match"] and c["columns_matched"] == 1 and any("not reproduced" in n for n in c["notes"])


def test_precise_model_value_matches_rounded_truth():
    c = compare(["share_pct"], [[63.2]], ["share"], [[0.6322751322751323]])
    assert c["rows_match"]
