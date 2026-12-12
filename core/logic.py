"""순수 로직. streamlit/gspread에 의존하지 않는다."""
import re
import unicodedata
import uuid
from datetime import date, timedelta

import pandas as pd

R10 = "10%(일반/잡화)"
R8 = "8%(식품·음료)"
OLD_R8 = "8%(식품/의약품)"  # 기존 시트 저장값 (읽을 때 R8로 정규화)
RMIX = "혼합(8%+10%)"
RATES = [R10, R8, RMIX]

DONE_OPTIONS = ["yes", "no", "unknown"]
DONE_LABELS = {
    "yes": "예 (면세 처리를 받음)",
    "no": "아니오 (일반 결제)",
    "unknown": "모름 / 기억 안 남",
}

COLS = [
    "id", "created_at", "date", "store", "store_group",
    "total_yen", "tax_yen", "rate_type",
    "include", "ai_taxfree_mark", "source",
    "checked_out", "refunded", "memo", "img_hash", "deleted",
    "tax_estimated", "tax_free_done", "is_service",
    "provider", "provider_registered",
]
BOOL_COLS = ["include", "ai_taxfree_mark", "checked_out", "refunded",
             "deleted", "tax_estimated", "is_service", "provider_registered"]
TEXT_COLS = ["id", "created_at", "date", "store", "store_group", "rate_type",
             "source", "memo", "img_hash", "tax_free_done", "provider"]

ALIASES = {
    "ドンキホーテ": "donki", "donquijote": "donki", "돈키호테": "donki",
    "マツモトキヨシ": "matsukiyo", "matsumotokiyoshi": "matsukiyo",
    "마쓰모토키요시": "matsukiyo", "마츠모토키요시": "matsukiyo",
}


def to_int(v, default: int = 0) -> int:
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return int(round(v))
    s = unicodedata.normalize("NFKC", str(v))
    s = re.sub(r"[,\s¥￥円]", "", s)
    try:
        return int(round(float(s)))
    except ValueError:
        return default


def to_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "1", "1.0", "yes", "y", "참")


def normalize_date(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).strip()
    m = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if not m:
        return ""
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return ""


def normalize_store(name) -> str:
    s = unicodedata.normalize("NFKC", str(name or "")).lower()
    s = re.sub(r"[\s・\-_.,/()\[\]]+", "", s)
    for pat in sorted(ALIASES, key=len, reverse=True):
        s = s.replace(pat, ALIASES[pat])
    return s


def normalize_rate(v) -> str:
    s = str(v or "").strip()
    return R8 if s == OLD_R8 else s


def estimate_tax(total: int, rate_type: str):
    if rate_type == R10:
        return int(round(total - total / 1.10))
    if normalize_rate(rate_type) == R8:
        return int(round(total - total / 1.08))
    return None


def derive_rate_type(t10: int, t8: int) -> str:
    if t10 > 0 and t8 > 0:
        return RMIX
    return R8 if t8 > 0 else R10


def parse_ai_result(raw: dict) -> dict:
    total = to_int(raw.get("total_yen"))
    t10 = to_int(raw.get("tax_10_yen"))
    t8 = to_int(raw.get("tax_8_yen"))
    printed = (t10 + t8) > 0
    if printed:
        tax, rate = t10 + t8, derive_rate_type(t10, t8)
    else:
        rate = R10
        tax = estimate_tax(total, rate) or 0
    return {
        "date": normalize_date(raw.get("date")),
        "store": str(raw.get("store") or "").strip(),
        "total_yen": total,
        "tax_yen": tax,
        "rate_type": rate,
        "tax_estimated": not printed,
        "has_tax_free_mark": to_bool(raw.get("has_tax_free_mark")),
        "is_service_or_dining": to_bool(raw.get("is_service_or_dining")),
        "memo": str(raw.get("items_summary") or "").strip(),
        "provider": str(raw.get("provider") or "").strip(),
        "register_deadline_days": (to_int(raw.get("register_deadline_days"))
                                   if raw.get("register_deadline_days") not in (None, "") else None),
    }


def make_record(*, date, store, store_group, total_yen, tax_yen, rate_type, include,
                ai_taxfree_mark, source, memo, img_hash, now_iso,
                tax_estimated=False, tax_free_done="unknown", is_service=False,
                provider="", provider_registered=False) -> dict:
    store = str(store).strip()
    group = str(store_group or "").strip() or store
    return {
        "id": uuid.uuid4().hex, "created_at": now_iso,
        "date": str(date).strip(), "store": store, "store_group": group,
        "total_yen": int(total_yen), "tax_yen": int(tax_yen),
        "rate_type": normalize_rate(rate_type), "include": bool(include),
        "ai_taxfree_mark": bool(ai_taxfree_mark), "source": source,
        "checked_out": False, "refunded": False,
        "memo": str(memo).strip(), "img_hash": img_hash, "deleted": False,
        "tax_estimated": bool(tax_estimated),
        "tax_free_done": tax_free_done if tax_free_done in DONE_OPTIONS else "unknown",
        "is_service": bool(is_service),
        "provider": str(provider or "").strip(),
        "provider_registered": bool(provider_registered),
    }


def validate_record(rec: dict):
    errors, warns = [], []
    if not rec["date"] or normalize_date(rec["date"]) != rec["date"]:
        errors.append("날짜를 YYYY-MM-DD 형식의 실제 날짜로 입력하세요.")
    if not rec["store"].strip():
        errors.append("매장명을 입력하세요.")
    t, x = rec["total_yen"], rec["tax_yen"]
    if t <= 0:
        errors.append("결제 총액은 0보다 커야 합니다.")
    elif x < 0 or x > t:
        errors.append("소비세가 0 미만이거나 총액보다 큽니다.")
    elif normalize_rate(rec["rate_type"]) == RMIX and x == 0:
        errors.append("혼합 세율은 소비세를 영수증 기준으로 직접 입력하세요.")
    elif t >= 1000 and not (0.06 <= x / t <= 0.092):
        warns.append(f"소비세 비율({x / t:.1%})이 일반적 범위(약 7.4~9.1%)를 벗어났습니다. 영수증과 대조하세요.")
    return errors, warns


def find_semantic_dup(df: pd.DataFrame, rec: dict):
    if df.empty:
        return None
    key = normalize_store(rec["store"])
    m = df[(df["date"] == rec["date"])
           & (df["total_yen"] == rec["total_yen"])
           & (df["tax_yen"] == rec["tax_yen"])
           & (df["store"].map(normalize_store) == key)]
    return m.iloc[0]["id"] if not m.empty else None


def coerce_df(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    for c in COLS:
        if c not in df.columns:
            df[c] = ""
    for c in ("total_yen", "tax_yen"):
        df[c] = df[c].map(to_int)
    for c in BOOL_COLS:
        df[c] = df[c].map(to_bool).astype(bool)
    for c in TEXT_COLS:
        df[c] = df[c].fillna("").astype(str).str.strip()
    df["store_group"] = df["store_group"].where(df["store_group"] != "", df["store"])
    df["rate_type"] = df["rate_type"].map(normalize_rate)
    tfd = df["tax_free_done"].str.lower()
    df["tax_free_done"] = tfd.where(tfd.isin(DONE_OPTIONS), "unknown")
    return df[df["id"] != ""].reset_index(drop=True)


def with_record(df: pd.DataFrame, rec: dict) -> pd.DataFrame:
    tmp = pd.concat([df, pd.DataFrame([rec])], ignore_index=True)
    for c in BOOL_COLS:
        tmp[c] = tmp[c].astype(bool)
    for c in ("total_yen", "tax_yen"):
        tmp[c] = tmp[c].astype(int)
    return tmp


def meets(supply: int, rules) -> bool:
    return supply >= rules.threshold_yen if rules.inclusive else supply > rules.threshold_yen


def shortfall(supply: int, rules) -> int:
    need = rules.threshold_yen - supply if rules.inclusive else rules.threshold_yen + 1 - supply
    return max(0, need)


def judge(row, rules, today=None):
    supply = int(row["group_supply"])
    reasons, todos = [], []
    if not bool(row["include"]):
        return "excluded", ["'면세 대상으로 집계'가 해제된 영수증입니다."], []
    buy = normalize_date(row.get("date", ""))
    eff = normalize_date(getattr(rules, "effective_date", "") or "")
    if buy and eff and buy < eff:
        return "no", [f"구매일 {buy}은(는) 환급형 면세 시행일 {eff} 이전이라 환급형 면세 대상이 아닙니다."], []
    today_s = (today or date.today()).isoformat() if not isinstance(today, str) else today
    is_future = bool(buy and buy > today_s)
    if bool(row["is_service"]):
        return "no", ["물품 구매가 아닌 서비스(식당·숙박·교통·입장권 등)는 일반적으로 면세 대상이 아닙니다. (공식 안내로 확인)"], []
    done = str(row["tax_free_done"]).strip().lower() or "unknown"
    if done == "no":
        return "no", ["매장에서 면세 처리를 받지 않고 일반 결제한 영수증입니다. 사후에 인정되는지는 공식 안내로 확인하세요."], []
    if not meets(supply, rules):
        word = "이상" if rules.inclusive else "초과"
        reasons.append(
            f"같은 날·같은 매장 합산 세전 ¥{supply:,} (기준 ¥{rules.threshold_yen:,} {word}) "
            f"→ ¥{shortfall(supply, rules):,} 부족")
        if is_future:
            todos.append(f"구매일 {buy}이(가) 오늘({today_s})보다 미래입니다. 날짜를 확인하세요.")
        todos.append("같은 날 같은 매장에서 추가 구매하거나, 같은 매장인데 이름이 달라 따로 집계된 영수증이 있으면 '합산 그룹명'을 똑같이 맞추세요.")
        return "wait", reasons, todos
    level = "ok"
    reasons.append(f"같은 날·같은 매장 합산 세전 ¥{supply:,} → 금액 기준 충족")
    if done == "yes":
        reasons.append("매장에서 면세 처리를 받았다고 확인됨")
        if str(row["source"]) == "ai" and not bool(row["ai_taxfree_mark"]):
            reasons.append("AI는 면세 표기를 찾지 못했지만 직접 '면세 처리 받음'으로 확인하셨습니다.")
    else:
        level = "check"
        reasons.append("매장에서 면세 처리를 받았는지 확인되지 않았습니다.")
        todos.append("영수증·매장 안내로 면세 처리(여권 제시 등)를 받았는지 확인한 뒤 '면세 처리 여부'를 수정하세요.")
    if bool(row["tax_estimated"]):
        level = "check"
        reasons.append("소비세가 영수증에서 읽은 값이 아니라 추정값입니다.")
        todos.append("영수증에 인쇄된 실제 소비세액으로 수정하세요. (세전 금액 판정이 달라질 수 있습니다)")
    if is_future:
        level = "check"
        reasons.append(f"구매일 {buy}이(가) 오늘({today_s})보다 미래입니다.")
        todos.append("구매 날짜가 맞는지 영수증과 대조하세요.")
    if 0 <= supply - rules.threshold_yen < 100:
        todos.append("기준 금액에 아슬아슬합니다. 할인·쿠폰·반올림 때문에 달라질 수 있으니 영수증 금액을 다시 확인하세요.")
    return level, reasons, todos


def evaluate(df: pd.DataFrame, rules, today=None) -> pd.DataFrame:
    out = df.copy()
    for c, dv in (("provider", ""), ("provider_registered", False)):
        if c not in out.columns:
            out[c] = dv
    if out.empty:
        for c in ("supply", "group_supply"):
            out[c] = pd.Series(dtype="int64")
        for c in ("gkey", "verdict", "reasons", "todos"):
            out[c] = pd.Series(dtype="object")
        for c in ("qualifies", "pending"):
            out[c] = pd.Series(dtype="bool")
        return out
    out["supply"] = (out["total_yen"] - out["tax_yen"]).clip(lower=0)
    out["gkey"] = out["date"].astype(str) + "|" + out["store_group"].map(normalize_store)
    done = out["tax_free_done"].astype(str).str.strip().str.lower()
    counted = out["include"] & ~out["deleted"] & ~out["is_service"] & (done != "no")
    sums = out[counted].groupby("gkey")["supply"].sum()
    out["group_supply"] = out["gkey"].map(sums).fillna(0).astype(int)
    res = [judge(r, rules, today=today) for _, r in out.iterrows()]
    out["verdict"] = [x[0] for x in res]
    out["reasons"] = [x[1] for x in res]
    out["todos"] = [x[2] for x in res]
    out["qualifies"] = out["verdict"].isin(["ok", "check"])
    out["pending"] = out["verdict"] == "wait"
    return out


def csv_safe(x) -> str:
    s = str(x)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


# ---------- 보관 O/X · 환급 회사 · 세관 기한 ----------
def keep_decision(verdict: str):
    """(O/X, 한 줄 안내). wait는 합산 가능성이 있어 보관."""
    if verdict == "wait":
        return "O", "보관하세요 (같은 날 같은 매장 합산 대기)"
    if verdict in ("ok", "check"):
        return "O", "보관하세요"
    return "X", "면세용 보관 불필요"


_PROVIDER_DEADLINES = [
    (("j-taxrefund", "jtaxrefund", "j&j"), "구매일 포함 181일 이내 등록 (2026-12-12 확인 기준)"),
    (("jprefund",), "구매일로부터 200일 이내 등록 (2026-12-12 확인 기준)"),
]


def provider_deadline_note(provider: str) -> str:
    key = str(provider or "").strip().lower().replace(" ", "")
    for names, note in _PROVIDER_DEADLINES:
        if any(n.replace(" ", "") in key for n in names):
            return note
    return "등록 기한 확인 필요 (회사마다 다름)"


def provider_summary(df: pd.DataFrame) -> dict:
    """환급 회사별 등록 현황. verdict 열이 있으면 충족/확인필요 건만 센다.
    등록은 회사 단위이므로 같은 회사의 한 건이라도 등록 표시면 등록으로 본다."""
    providers, unknown = {}, 0
    if df is None or len(df) == 0:
        return {"providers": [], "unregistered": [], "unknown_count": 0, "all_clear": True}
    rows = df[df["verdict"].isin(["ok", "check"])] if "verdict" in df.columns else df
    for _, r in rows.iterrows():
        name = str(r.get("provider", "") or "").strip()
        if not name:
            unknown += 1
            continue
        key = name.lower()
        e = providers.setdefault(key, {"provider": name, "count": 0, "registered": False,
                                       "deadline_note": provider_deadline_note(name)})
        e["count"] += 1
        if to_bool(r.get("provider_registered", False)):
            e["registered"] = True
    plist = sorted(providers.values(), key=lambda x: x["provider"].lower())
    unreg = [e["provider"] for e in plist if not e["registered"]]
    return {"providers": plist, "unregistered": unreg, "unknown_count": unknown,
            "all_clear": not unreg and unknown == 0}


def customs_deadline(date_s: str) -> str:
    """구매일 + 90일 (세관 확인 기한). 날짜가 잘못되면 ''."""
    d = normalize_date(date_s)
    if not d:
        return ""
    y, m, dd = (int(x) for x in d.split("-"))
    return (date(y, m, dd) + timedelta(days=90)).isoformat()
