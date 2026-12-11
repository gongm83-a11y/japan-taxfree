"""순수 로직. streamlit/gspread에 의존하지 않는다."""
import re
import unicodedata
import uuid
from datetime import date

import pandas as pd

R10 = "10%(일반/잡화)"
R8 = "8%(식품/의약품)"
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
]
BOOL_COLS = ["include", "ai_taxfree_mark", "checked_out", "refunded",
             "deleted", "tax_estimated", "is_service"]
TEXT_COLS = ["id", "created_at", "date", "store", "store_group", "rate_type",
             "source", "memo", "img_hash", "tax_free_done"]

# 표기 흔들림 보정용 별칭 (정규화된 형태로 작성). 필요하면 추가.
ALIASES = {
    "ドンキホーテ": "donki", "donquijote": "donki", "돈키호테": "donki",
    "マツモトキヨシ": "matsukiyo", "matsumotokiyoshi": "matsukiyo",
    "마쓰모토키요시": "matsukiyo", "마츠모토키요시": "matsukiyo",
}


# ---------- 값 변환 ----------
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


# ---------- 세금 ----------
def estimate_tax(total: int, rate_type: str):
    if rate_type == R10:
        return int(round(total - total / 1.10))
    if rate_type == R8:
        return int(round(total - total / 1.08))
    return None


def derive_rate_type(t10: int, t8: int) -> str:
    if t10 > 0 and t8 > 0:
        return RMIX
    return R8 if t8 > 0 else R10


# ---------- AI 결과 -> 초안 ----------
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
    }


# ---------- 레코드 ----------
def make_record(*, date, store, store_group, total_yen, tax_yen, rate_type, include,
                ai_taxfree_mark, source, memo, img_hash, now_iso,
                tax_estimated=False, tax_free_done="unknown", is_service=False) -> dict:
    store = str(store).strip()
    group = str(store_group or "").strip() or store
    return {
        "id": uuid.uuid4().hex, "created_at": now_iso,
        "date": str(date).strip(), "store": store, "store_group": group,
        "total_yen": int(total_yen), "tax_yen": int(tax_yen),
        "rate_type": rate_type, "include": bool(include),
        "ai_taxfree_mark": bool(ai_taxfree_mark), "source": source,
        "checked_out": False, "refunded": False,
        "memo": str(memo).strip(), "img_hash": img_hash, "deleted": False,
        "tax_estimated": bool(tax_estimated),
        "tax_free_done": tax_free_done if tax_free_done in DONE_OPTIONS else "unknown",
        "is_service": bool(is_service),
    }


def validate_record(rec: dict):
    """(errors, warnings). errors가 있으면 저장 불가."""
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
    elif rec["rate_type"] == RMIX and x == 0:
        errors.append("혼합 세율은 소비세를 영수증 기준으로 직접 입력하세요.")
    elif t >= 1000 and not (0.06 <= x / t <= 0.092):
        warns.append(f"소비세 비율({x / t:.1%})이 일반적 범위(약 7.4~9.1%)를 벗어났습니다. 영수증과 대조하세요.")
    return errors, warns


def find_semantic_dup(df: pd.DataFrame, rec: dict):
    """같은 날·같은 매장·같은 금액이면 기존 id 반환 (재촬영 중복 경고용)."""
    if df.empty:
        return None
    key = normalize_store(rec["store"])
    m = df[(df["date"] == rec["date"])
           & (df["total_yen"] == rec["total_yen"])
           & (df["tax_yen"] == rec["tax_yen"])
           & (df["store"].map(normalize_store) == key)]
    return m.iloc[0]["id"] if not m.empty else None


# ---------- 시트 -> DataFrame ----------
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
    tfd = df["tax_free_done"].str.lower()
    df["tax_free_done"] = tfd.where(tfd.isin(DONE_OPTIONS), "unknown")
    return df[df["id"] != ""].reset_index(drop=True)


def with_record(df: pd.DataFrame, rec: dict) -> pd.DataFrame:
    """미리보기용: 기존 장부에 가상의 레코드 한 건을 붙인 DataFrame."""
    tmp = pd.concat([df, pd.DataFrame([rec])], ignore_index=True)
    for c in BOOL_COLS:
        tmp[c] = tmp[c].astype(bool)
    for c in ("total_yen", "tax_yen"):
        tmp[c] = tmp[c].astype(int)
    return tmp


# ---------- 판정 ----------
def meets(supply: int, rules) -> bool:
    return supply >= rules.threshold_yen if rules.inclusive else supply > rules.threshold_yen


def shortfall(supply: int, rules) -> int:
    need = rules.threshold_yen - supply if rules.inclusive else rules.threshold_yen + 1 - supply
    return max(0, need)


def judge(row, rules):
    """한 영수증의 판정. (level, reasons, todos) 반환.
    level: ok(충족 추정) / check(확인 필요) / wait(금액 부족) / no(대상 아님 추정) / excluded(집계 제외)"""
    supply = int(row["group_supply"])
    reasons, todos = [], []

    if not bool(row["include"]):
        return "excluded", ["'면세 대상으로 집계'가 해제된 영수증입니다."], []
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
    if 0 <= supply - rules.threshold_yen < 100:
        todos.append("기준 금액에 아슬아슬합니다. 할인·쿠폰·반올림 때문에 달라질 수 있으니 영수증 금액을 다시 확인하세요.")
    return level, reasons, todos


def evaluate(df: pd.DataFrame, rules) -> pd.DataFrame:
    out = df.copy()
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
    res = [judge(r, rules) for _, r in out.iterrows()]
    out["verdict"] = [x[0] for x in res]
    out["reasons"] = [x[1] for x in res]
    out["todos"] = [x[2] for x in res]
    out["qualifies"] = out["verdict"].isin(["ok", "check"])
    out["pending"] = out["verdict"] == "wait"
    return out


def csv_safe(x) -> str:
    s = str(x)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s
