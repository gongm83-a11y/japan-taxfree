import pandas as pd
from core import logic
from core.rules import Rules

COLS = ["date", "store_group", "total_yen", "tax_yen", "include", "deleted"]


def mk(rows):
    return pd.DataFrame(rows, columns=COLS)


D = "2026-05-01"
R = Rules(threshold_yen=5000, inclusive=True)


def test_same_day_same_store_combines():
    df = mk([(D, "ドン・キホーテ渋谷店", 3300, 300, True, False),
             (D, "ドンキホーテ 渋谷店", 3300, 300, True, False)])
    ev = logic.evaluate(df, R)
    assert ev["group_supply"].tolist() == [6000, 6000]
    assert ev["qualifies"].all()


def test_same_day_different_store_does_not_combine():
    ev = logic.evaluate(mk([(D, "A店", 3300, 300, True, False),
                            (D, "B店", 3300, 300, True, False)]), R)
    assert not ev["qualifies"].any() and ev["pending"].all()


def test_different_day_does_not_combine():
    ev = logic.evaluate(mk([(D, "A店", 4400, 400, True, False),
                            ("2026-05-02", "A店", 4400, 400, True, False)]), R)
    assert not ev["qualifies"].any()


def test_korean_vs_japanese_name_needs_manual_group():
    rows = [(D, "돈키호테 시부야점", 3300, 300, True, False),
            (D, "ドン・キホーテ渋谷店", 3300, 300, True, False)]
    assert not logic.evaluate(mk(rows), R)["qualifies"].any()      # 자동 합산 안 됨(한계 문서화)
    rows[0] = (D, "ドン・キホーテ渋谷店", 3300, 300, True, False)   # 사용자가 그룹명을 맞추면
    assert logic.evaluate(mk(rows), R)["qualifies"].all()


def test_boundary_inclusive_and_exclusive():
    df = mk([(D, "A店", 5500, 500, True, False)])                   # 세전 5,000
    assert logic.evaluate(df, Rules(5000, True))["qualifies"].all()
    assert not logic.evaluate(df, Rules(5000, False))["qualifies"].any()


def test_excluded_and_deleted_not_counted():
    df = mk([(D, "A店", 5500, 500, False, False), (D, "A店", 5500, 500, True, True)])
    assert not logic.evaluate(df, R)["qualifies"].any()


def test_estimate_tax():
    assert logic.estimate_tax(5400, logic.R8) == 400
    assert logic.estimate_tax(5500, logic.R10) == 500
    assert logic.estimate_tax(5000, logic.RMIX) is None


def test_to_int_to_bool_date():
    assert logic.to_int("¥11,000") == 11000
    assert logic.to_int("11000.0") == 11000
    assert logic.to_int(None) == 0 and logic.to_int("abc") == 0
    assert logic.to_bool("false") is False and logic.to_bool("TRUE") is True
    assert logic.normalize_date("2026/5/3") == "2026-05-03"
    assert logic.normalize_date("2026-13-45") == ""
    assert logic.normalize_date("") == ""


def test_parse_ai_result_handles_messy_output():
    p = logic.parse_ai_result({"date": None, "store": "A店", "total_yen": "¥5,400",
                               "tax_8_yen": "400", "has_tax_free_mark": "false"})
    assert p["date"] == "" and p["total_yen"] == 5400
    assert p["tax_yen"] == 400 and p["rate_type"] == logic.R8
    assert p["has_tax_free_mark"] is False and p["tax_estimated"] is False


def test_validate_flags_bad_values():
    base = dict(date=D, store="A", total_yen=5000, tax_yen=0, rate_type=logic.R10)
    errs, warns = logic.validate_record(base)
    assert not errs and warns                                   # 소비세 0 -> 경고
    errs, _ = logic.validate_record({**base, "tax_yen": 6000})
    assert errs
    errs, _ = logic.validate_record({**base, "date": ""})
    assert errs


def test_semantic_duplicate():
    df = pd.DataFrame([{"id": "x", "date": D, "store": "ドン・キホーテ渋谷店", "total_yen": 3300, "tax_yen": 300}])
    rec = {"date": D, "store": "ドンキホーテ渋谷店", "total_yen": 3300, "tax_yen": 300}
    assert logic.find_semantic_dup(df, rec) == "x"