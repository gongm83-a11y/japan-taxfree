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

COLS = [
    "id", "created_at", "date", "store", "store_group",
    "total_yen", "tax_yen", "rate_type",
    "include", "ai_taxfree_mark", "source",
    "checked_out", "refunded", "memo", "img_hash", "deleted",
]
BOOL_COLS = ["include", "ai_taxfree_mark", "checked_out", "refunded", "deleted"]
TEXT_COLS = ["id", "created_at", "date", "store", "store_group",
             "rate_type", "source", "memo", "img_hash"]

# 표기 흔들림 보정용 별칭 (정규화된 형태로 작성). 필요하면 본인이 추가.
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
    """세율별 소비세 추정. 혼합은 추정 불가(None)."""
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
        "date": normalize_date(raw.get("date")),   # 못 읽으면 "" (오늘로 대체하지 않음)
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
def make_record(*, date, store, store_group, total_yen, tax_yen, rate_type,
                include, ai_taxfree_mark, source, memo, img_hash, now_iso) -> dict:
    store = store.strip()
    return {
        "id": uuid.uuid4().hex, "created_at": now_iso,
        "date": date.strip(), "store": store,
        "store_group": (store_group or "").strip() or store,
        "total_yen": int(total_yen), "tax_yen": int(tax_yen),
        "rate_type": rate_type, "include": bool(include),
        "ai_taxfree_mark": bool(ai_taxfree_mark), "source": source,
        "checked_out": False, "refunded": False,
        "memo": memo.strip(), "img_hash": img_hash, "deleted": False,
    }


def validate_record(rec: dict):
    """(errors, warnings). errors가 있으면 저장 불가."""
    errors, warns = [], []
    if normalize_date(rec["date"]) != rec["date"] or not rec["date"]:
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
    return df[df["id"] != ""].reset_index(drop=True)


# ---------- 합산 판정 ----------
def evaluate(df: pd.DataFrame, rules) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        for c in ("supply", "group_supply"):
            out[c] = pd.Series(dtype="int64")
        out["gkey"] = pd.Series(dtype="object")
        for c in ("qualifies", "pending"):
            out[c] = pd.Series(dtype="bool")
        return out
    out["supply"] = (out["total_yen"] - out["tax_yen"]).clip(lower=0)
    out["gkey"] = out["date"].astype(str) + "|" + out["store_group"].map(normalize_store)
    counted = out["include"] & ~out["deleted"]
    sums = out[counted].groupby("gkey")["supply"].sum()
    out["group_supply"] = out["gkey"].map(sums).fillna(0).astype(int)
    ok = (out["group_supply"] >= rules.threshold_yen) if rules.inclusive \
        else (out["group_supply"] > rules.threshold_yen)
    out["qualifies"] = counted & ok
    out["pending"] = counted & ~ok
    return out


def shortfall(supply: int, rules) -> int:
    need = rules.threshold_yen - supply if rules.inclusive else rules.threshold_yen + 1 - supply
    return max(0, need)


def csv_safe(x) -> str:
    s = str(x)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s