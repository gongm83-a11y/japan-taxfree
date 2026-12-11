"""앱 안에서 실행하는 판정 로직 점검. 각 함수의 docstring이 화면에 표시된다."""
import pandas as pd

from . import logic
from .rules import Rules

D = "2026-05-01"
R_IN = Rules(threshold_yen=5000, inclusive=True)
R_EX = Rules(threshold_yen=5000, inclusive=False)


def mkdf(rows):
    base = dict(include=True, deleted=False, is_service=False, tax_free_done="yes",
                tax_estimated=False, ai_taxfree_mark=True, source="manual")
    recs = []
    for i, r in enumerate(rows):
        d = {**base, "id": f"t{i}", **r}
        d.setdefault("store", d["store_group"])
        recs.append(d)
    return pd.DataFrame(recs)


def t_same_day_same_store_combines():
    """같은 날·같은 매장(표기 차이 포함) 두 장은 합산되어 충족"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="ドン・キホーテ渋谷店", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="ドンキホーテ 渋谷店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["group_supply"].tolist() == [6000, 6000], ev["group_supply"].tolist()
    assert ev["verdict"].tolist() == ["ok", "ok"], ev["verdict"].tolist()


def t_same_day_different_store():
    """같은 날·다른 매장은 합산 안 됨 (둘 다 금액 부족)"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="B店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["group_supply"].tolist() == [3000, 3000], ev["group_supply"].tolist()
    assert ev["verdict"].tolist() == ["wait", "wait"], ev["verdict"].tolist()


def t_different_day_same_store():
    """다른 날·같은 매장은 합산 안 됨"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=4400, tax_yen=400),
        dict(date="2026-05-02", store_group="A店", total_yen=4400, tax_yen=400),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["wait", "wait"], ev["verdict"].tolist()


def t_korean_vs_japanese_needs_same_group():
    """한글/일본어 매장명은 자동 합산 안 되고, 합산 그룹명을 맞추면 합산"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="돈키호테 시부야점", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="ドン・キホーテ渋谷店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["wait", "wait"], ev["verdict"].tolist()
    ev2 = logic.evaluate(mkdf([
        dict(date=D, store_group="ドン・キホーテ渋谷店", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="ドン・キホーテ渋谷店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev2["verdict"].tolist() == ["ok", "ok"], ev2["verdict"].tolist()


def t_boundary_inclusive_and_exclusive():
    """세전 정확히 5,000엔: '이상'이면 충족, '초과'이면 1엔 부족"""
    df = mkdf([dict(date=D, store_group="A店", total_yen=5500, tax_yen=500)])
    assert logic.evaluate(df, R_IN)["verdict"].tolist() == ["ok"]
    ev = logic.evaluate(df, R_EX)
    assert ev["verdict"].tolist() == ["wait"], ev["verdict"].tolist()
    assert logic.shortfall(5000, R_EX) == 1


def t_near_threshold_warns():
    """기준에 아슬아슬하면(100엔 미만 초과) 확인 안내가 붙음"""
    ev = logic.evaluate(mkdf([dict(date=D, store_group="A店", total_yen=5555, tax_yen=505)]), R_IN)
    assert ev.iloc[0]["verdict"] == "ok"
    assert any("아슬아슬" in t for t in ev.iloc[0]["todos"]), ev.iloc[0]["todos"]


def t_service_not_counted_and_rejected():
    """서비스 영수증은 합산에서 빠지고 '대상 아님'"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, is_service=True),
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["no", "wait"], ev["verdict"].tolist()
    assert ev["group_supply"].tolist() == [3000, 3000], ev["group_supply"].tolist()


def t_not_processed_not_counted():
    """면세 처리를 받지 않은(일반 결제) 영수증은 합산에서 빠지고 '대상 아님'"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, tax_free_done="no"),
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["no", "wait"], ev["verdict"].tolist()


def t_unknown_processing_needs_check():
    """면세 처리 여부가 '모름'이면 금액이 충족돼도 '확인 필요'"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, tax_free_done="unknown")]), R_IN)
    assert ev["verdict"].tolist() == ["check"], ev["verdict"].tolist()


def t_estimated_tax_needs_check():
    """소비세가 추정값이면 '확인 필요'"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, tax_estimated=True)]), R_IN)
    assert ev["verdict"].tolist() == ["check"], ev["verdict"].tolist()


def t_excluded():
    """집계 해제한 영수증은 '집계 제외'이고 합산에 안 들어감"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, include=False),
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["excluded", "wait"], ev["verdict"].tolist()


def t_make_record_has_all_columns():
    """새 레코드는 시트 열(COLS)을 빠짐없이 가짐"""
    rec = logic.make_record(date=D, store="A店", store_group="", total_yen=5500, tax_yen=500,
                            rate_type=logic.R10, include=True, ai_taxfree_mark=True,
                            source="manual", memo="", img_hash="", now_iso="x")
    assert set(rec) == set(logic.COLS), set(rec) ^ set(logic.COLS)
    assert rec["store_group"] == "A店"


def t_preview_on_empty_ledger():
    """빈 장부에 가상 레코드를 붙여 판정 (미리보기 경로)"""
    empty = logic.coerce_df(pd.DataFrame(columns=logic.COLS))
    rec = logic.make_record(date=D, store="A店", store_group="", total_yen=5500, tax_yen=500,
                            rate_type=logic.R10, include=True, ai_taxfree_mark=True,
                            source="manual", memo="", img_hash="", now_iso="x",
                            tax_estimated=False, tax_free_done="yes", is_service=False)
    ev = logic.evaluate(logic.with_record(empty, rec), R_IN)
    assert len(ev) == 1 and ev.iloc[0]["verdict"] == "ok", ev["verdict"].tolist()


def t_estimate_tax():
    """세율별 소비세 추정 (8%/10%/혼합)"""
    assert logic.estimate_tax(5400, logic.R8) == 400
    assert logic.estimate_tax(5500, logic.R10) == 500
    assert logic.estimate_tax(5000, logic.RMIX) is None


def t_value_conversion():
    """금액·불리언·날짜 변환 (AI의 지저분한 응답 대비)"""
    assert logic.to_int("¥11,000") == 11000
    assert logic.to_int("11000.0") == 11000
    assert logic.to_int(None) == 0 and logic.to_int("abc") == 0
    assert logic.to_bool("false") is False and logic.to_bool("TRUE") is True
    assert logic.normalize_date("2026/5/3") == "2026-05-03"
    assert logic.normalize_date("2026-13-45") == ""
    assert logic.normalize_date("") == ""


def t_parse_ai_result():
    """AI 응답 파싱: 날짜 없음, 금액 문자열, 8% 세액, 불리언 문자열"""
    p = logic.parse_ai_result({"date": None, "store": "A店", "total_yen": "¥5,400",
                               "tax_8_yen": "400", "has_tax_free_mark": "false"})
    assert p["date"] == "" and p["total_yen"] == 5400
    assert p["tax_yen"] == 400 and p["rate_type"] == logic.R8
    assert p["has_tax_free_mark"] is False and p["tax_estimated"] is False
    assert p["is_service_or_dining"] is False


def t_validate_record():
    """입력 검증: 소비세 0은 경고, 소비세>총액·날짜 없음은 오류"""
    base = dict(date=D, store="A", total_yen=5000, tax_yen=0, rate_type=logic.R10)
    errs, warns = logic.validate_record(base)
    assert not errs and warns, (errs, warns)
    assert logic.validate_record({**base, "tax_yen": 6000})[0]
    assert logic.validate_record({**base, "date": ""})[0]


def t_semantic_duplicate():
    """같은 날·같은 매장·같은 금액이면 중복 후보로 인식"""
    df = pd.DataFrame([{"id": "x", "date": D, "store": "ドン・キホーテ渋谷店",
                        "total_yen": 3300, "tax_yen": 300}])
    rec = {"date": D, "store": "ドンキホーテ渋谷店", "total_yen": 3300, "tax_yen": 300}
    assert logic.find_semantic_dup(df, rec) == "x"


def t_csv_safe():
    """CSV 수식 주입 방지"""
    assert logic.csv_safe("=1+1") == "'=1+1"
    assert logic.csv_safe("abc") == "abc"


TESTS = [
    t_same_day_same_store_combines, t_same_day_different_store, t_different_day_same_store,
    t_korean_vs_japanese_needs_same_group, t_boundary_inclusive_and_exclusive,
    t_near_threshold_warns, t_service_not_counted_and_rejected, t_not_processed_not_counted,
    t_unknown_processing_needs_check, t_estimated_tax_needs_check, t_excluded,
    t_make_record_has_all_columns, t_preview_on_empty_ledger, t_estimate_tax,
    t_value_conversion, t_parse_ai_result, t_validate_record, t_semantic_duplicate, t_csv_safe,
]


def run_all():
    results = []
    for fn in TESTS:
        name = (fn.__doc__ or fn.__name__).strip()
        try:
            fn()
            results.append((name, True, ""))
        except AssertionError as e:
            results.append((name, False, f"기대와 다름: {e}"))
        except Exception as e:
            results.append((name, False, f"{type(e).__name__}: {e}"))
    return results
