"""앱 안에서 실행하는 판정 로직 점검."""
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
    """같은 날·같은 매장 두 장은 합산되어 충족"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="ドン・キホーテ渋谷店", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="ドンキホーテ 渋谷店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["group_supply"].tolist() == [6000, 6000]
    assert ev["verdict"].tolist() == ["ok", "ok"]


def t_same_day_different_store():
    """같은 날·다른 매장은 합산 안 됨"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
        dict(date=D, store_group="B店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["wait", "wait"]


def t_different_day_same_store():
    """다른 날·같은 매장은 합산 안 됨"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=4400, tax_yen=400),
        dict(date="2026-05-02", store_group="A店", total_yen=4400, tax_yen=400),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["wait", "wait"]


def t_boundary():
    """세전 정확히 5,000엔 경계"""
    df = mkdf([dict(date=D, store_group="A店", total_yen=5500, tax_yen=500)])
    assert logic.evaluate(df, R_IN)["verdict"].tolist() == ["ok"]
    assert logic.evaluate(df, R_EX)["verdict"].tolist() == ["wait"]
    assert logic.shortfall(5000, R_EX) == 1


def t_service():
    """서비스 영수증은 대상 아님"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, is_service=True),
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["no", "wait"]


def t_unknown_check():
    """면세 처리 모름이면 확인 필요"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, tax_free_done="unknown")]), R_IN)
    assert ev["verdict"].tolist() == ["check"]


def t_estimated_check():
    """소비세 추정값이면 확인 필요"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, tax_estimated=True)]), R_IN)
    assert ev["verdict"].tolist() == ["check"]


def t_excluded():
    """집계 해제 영수증"""
    ev = logic.evaluate(mkdf([
        dict(date=D, store_group="A店", total_yen=5500, tax_yen=500, include=False),
        dict(date=D, store_group="A店", total_yen=3300, tax_yen=300),
    ]), R_IN)
    assert ev["verdict"].tolist() == ["excluded", "wait"]


def t_record_cols():
    """새 레코드는 시트 열을 빠짐없이 가짐"""
    rec = logic.make_record(date=D, store="A店", store_group="", total_yen=5500, tax_yen=500,
                            rate_type=logic.R10, include=True, ai_taxfree_mark=True,
                            source="manual", memo="", img_hash="", now_iso="x")
    assert set(rec) == set(logic.COLS)


def t_parse_ai():
    """AI 응답 파싱"""
    p = logic.parse_ai_result({"date": None, "store": "A店", "total_yen": "¥5,400",
                               "tax_8_yen": "400", "has_tax_free_mark": "false"})
    assert p["date"] == "" and p["total_yen"] == 5400 and p["tax_yen"] == 400
    assert p["rate_type"] == logic.R8 and p["has_tax_free_mark"] is False


def t_csv_safe():
    """CSV 수식 주입 방지"""
    assert logic.csv_safe("=1+1") == "'=1+1"
    assert logic.csv_safe("abc") == "abc"


R_EFF = Rules(threshold_yen=5000, inclusive=True, effective_date="2026-11-01")


def t_before_effective_date():
    """시행일(2026-11-01) 이전 구매는 대상 아님"""
    ev = logic.evaluate(mkdf([dict(date="2026-10-31", store_group="A店", total_yen=11000, tax_yen=1000)]),
                        R_EFF, today="2026-12-12")
    assert ev["verdict"].tolist() == ["no"], ev["verdict"].tolist()
    assert logic.keep_decision("no")[0] == "X"


def t_future_date_check():
    """미래 날짜는 확인 필요"""
    ev = logic.evaluate(mkdf([dict(date="2027-01-01", store_group="A店", total_yen=11000, tax_yen=1000)]),
                        R_EFF, today="2026-12-12")
    assert ev["verdict"].tolist() == ["check"], ev["verdict"].tolist()


def t_keep_decision():
    """보관 O/X: 충족·확인필요·대기는 O, 대상아님·제외는 X"""
    assert logic.keep_decision("ok")[0] == "O"
    assert logic.keep_decision("check")[0] == "O"
    assert logic.keep_decision("wait")[0] == "O"
    assert logic.keep_decision("no")[0] == "X"
    assert logic.keep_decision("excluded")[0] == "X"


def t_provider_summary():
    """환급 회사별 등록 현황과 all_clear"""
    df = pd.DataFrame([
        {"provider": "J-TaxRefund", "provider_registered": True, "verdict": "ok"},
        {"provider": "J-TaxRefund", "provider_registered": False, "verdict": "ok"},
        {"provider": "Global Blue", "provider_registered": False, "verdict": "check"},
        {"provider": "", "provider_registered": False, "verdict": "ok"},
        {"provider": "PIE VAT", "provider_registered": False, "verdict": "no"},
    ])
    sm = logic.provider_summary(df)
    assert sm["unregistered"] == ["Global Blue"], sm
    assert sm["unknown_count"] == 1 and sm["all_clear"] is False
    df2 = df.copy(); df2.loc[2, "provider_registered"] = True; df2.loc[3, "provider"] = "JPrefund"
    df2.loc[3, "provider_registered"] = True
    assert logic.provider_summary(df2)["all_clear"] is True
    assert "181" in logic.provider_deadline_note("J-TaxRefund")
    assert "200" in logic.provider_deadline_note("JPrefund")
    assert "확인 필요" in logic.provider_deadline_note("Global Blue")


def t_old_r8_label_normalized():
    """옛 8% 라벨(식품/의약품)이 새 라벨로 정규화"""
    assert logic.R8 == "8%(식품·음료)"
    raw = pd.DataFrame([{"id": "x1", "date": "2026-12-24", "store": "A", "rate_type": logic.OLD_R8,
                         "total_yen": "5400", "tax_yen": "400"}])
    df = logic.coerce_df(raw)
    assert df.iloc[0]["rate_type"] == logic.R8
    assert logic.estimate_tax(5400, logic.OLD_R8) == 400


def t_parse_ai_provider():
    """AI 응답에서 환급 회사·등록 기한 파싱"""
    p = logic.parse_ai_result({"date": "2026-11-17", "store": "A", "total_yen": 6804,
                               "tax_8_yen": 504, "provider": "J-TaxRefund",
                               "register_deadline_days": 181})
    assert p["provider"] == "J-TaxRefund" and p["register_deadline_days"] == 181
    assert p["tax_yen"] == 504 and p["rate_type"] == logic.R8


def t_customs_deadline():
    """세관 확인 기한 = 구매일 + 90일"""
    assert logic.customs_deadline("2026-12-24") == "2027-03-24"
    assert logic.customs_deadline("bad") == ""


TESTS = [t_before_effective_date, t_future_date_check, t_keep_decision, t_provider_summary,
         t_old_r8_label_normalized, t_parse_ai_provider, t_customs_deadline,t_same_day_same_store_combines, t_same_day_different_store, t_different_day_same_store,
         t_boundary, t_service, t_unknown_check, t_estimated_check, t_excluded,
         t_record_cols, t_parse_ai, t_csv_safe]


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
