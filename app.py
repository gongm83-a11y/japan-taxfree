import base64
import hashlib
import json
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from core import logic
from core.ai import AIError, analyze, friendly_error, list_models
from core.images import make_thumb_b64
from core.rules import load_rules
from core.selftest import run_all
from core.storage import SheetStore

st.set_page_config(page_title="일본 면세 트래커(개인용)", page_icon="🧾", layout="centered")
JST = timezone(timedelta(hours=9))
rules = load_rules()


# ---------- 저장소 / 캐시 ----------
@st.cache_resource
def get_store():
    return SheetStore(dict(st.secrets["gcp_service_account"]), st.secrets["SPREADSHEET_KEY"])


@st.cache_data(ttl=30, show_spinner=False)
def load_df():
    return logic.coerce_df(get_store().list_all())


@st.cache_data(ttl=600, show_spinner=False)
def get_thumb(rid: str) -> str:
    return get_store().get_thumb(rid)


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_fx() -> float:                      # 예외는 캐시되지 않는다
    url = "https://open.er-api.com/v6/latest/JPY"   # 이용 조건은 공식 문서로 확인 필요
    with urllib.request.urlopen(url, timeout=4) as r:
        return float(json.loads(r.read().decode("utf-8"))["rates"]["KRW"]) * 100


def flash(kind: str, msg: str):
    st.session_state.setdefault("flash", []).append((kind, msg))


for _k, _v in (("drafts", {}), ("failed", {}), ("up_key", 0), ("man_n", 0),
               ("edit_id", None), ("show_thumb", None), ("del_id", None)):
    st.session_state.setdefault(_k, _v)

try:
    db = get_store()
    df_all = load_df()
except Exception as e:
    st.error("구글 시트에 연결/읽기를 하지 못했습니다. 데이터 보호를 위해 모든 저장 기능을 중지합니다.")
    st.code(f"{type(e).__name__}: {str(e)[:500]}")
    st.caption("위 오류 내용을 확인하세요.")
    st.stop()

df = df_all[~df_all["deleted"]].reset_index(drop=True)
ev = logic.evaluate(df, rules)

# ---------- 공용 도구 ----------
LEVEL_UI = {
    "ok": ("✅ 면세 충족 추정", "success"),
    "check": ("⚠️ 확인 필요", "warning"),
    "wait": ("⏳ 금액 부족 (합산 대기)", "info"),
    "no": ("❌ 면세 대상 아님 (추정)", "error"),
    "excluded": ("🧾 집계 제외", "info"),
}


def now_iso():
    return datetime.now(JST).isoformat(timespec="seconds")


def show_keep(level):
    """보관 O/X를 크게 표시. 사진 올리고 바로 판단하기 위한 것."""
    ox, msg = logic.keep_decision(level)
    if ox == "O":
        st.success(f"# ⭕ O — {msg}")
    else:
        st.error(f"# ❌ X — {msg}")


def show_verdict(level, reasons, todos, note=True):
    show_keep(level)
    title, kind = LEVEL_UI[level]
    body = f"**{title}**\n\n" + "\n".join(f"- {x}" for x in reasons)
    if todos:
        body += "\n\n**👉 확인할 것**\n" + "\n".join(f"- {x}" for x in todos)
    getattr(st, kind)(body)
    if note:
        st.caption("※ 앱의 판정은 설정된 규정(rules.toml)과 입력값에 따른 '추정'입니다. 실제 면세 여부는 매장·세관의 공식 절차로 확정됩니다.")


def preview(rec, base=None):
    """장부에 이 영수증을 넣었을 때의 판정. (level, reasons, todos, group_supply)"""
    base_df = df if base is None else base
    e2 = logic.evaluate(logic.with_record(base_df, rec), rules)
    row = e2[e2["id"] == rec["id"]].iloc[0]
    return row["verdict"], row["reasons"], row["todos"], int(row["group_supply"])


def record_inputs(key, d):
    """입력 위젯 묶음. 값을 바꾸면 바로 판정 미리보기에 반영된다."""
    c1, c2 = st.columns(2)
    date_s = c1.text_input("날짜 (YYYY-MM-DD)", value=d["date"], key=f"{key}_date")
    store = c2.text_input("매장명 (영수증 표기 그대로)", value=d["store"], key=f"{key}_store")
    group = st.text_input("합산 그룹명 (비우면 매장명과 동일 · 같은 매장인데 이름이 다르면 똑같이 맞추세요)",
                          value=d["store_group"], key=f"{key}_group")
    c3, c4, c5 = st.columns(3)
    total = c3.number_input("결제 총액(¥)", min_value=0, step=100, value=int(d["total_yen"]), key=f"{key}_total")
    tax = c4.number_input("소비세(¥) (0이면 자동 계산)", min_value=0, step=10, value=int(d["tax_yen"]), key=f"{key}_tax")
    rate = c5.selectbox("세율", logic.RATES,
                        index=logic.RATES.index(logic.normalize_rate(d["rate_type"]))
                        if logic.normalize_rate(d["rate_type"]) in logic.RATES else 0,
                        key=f"{key}_rate")
    dv = d["tax_free_done"] if d["tax_free_done"] in logic.DONE_OPTIONS else "unknown"
    done = st.radio("매장에서 면세 처리를 받았나요? (여권 제시 등 면세 절차)", logic.DONE_OPTIONS,
                    index=logic.DONE_OPTIONS.index(dv), format_func=logic.DONE_LABELS.get,
                    horizontal=True, key=f"{key}_done")
    c6, c7 = st.columns(2)
    is_service = c6.checkbox("식당·숙박·교통 등 서비스 영수증", value=bool(d["is_service"]), key=f"{key}_svc")
    include = c7.checkbox("장부에 면세 대상으로 집계", value=bool(d["include"]), key=f"{key}_inc")
    c8, c9 = st.columns(2)
    provider = c8.text_input("환급 회사 (예: J-TaxRefund, Global Blue · 모르면 비움)",
                             value=d.get("provider", ""), key=f"{key}_provider")
    provider_registered = c9.checkbox("이 환급 회사에 등록 완료",
                                      value=bool(d.get("provider_registered", False)),
                                      key=f"{key}_preg")
    memo = st.text_input("메모", value=d["memo"], key=f"{key}_memo")
    return {"date": date_s, "store": store, "store_group": group, "total_yen": int(total),
            "tax_yen": int(tax), "rate_type": rate, "tax_free_done": done,
            "is_service": is_service, "include": include, "memo": memo,
            "provider": provider, "provider_registered": provider_registered}


def build_rec(v, d, *, source, img_hash):
    total, tax_in = int(v["total_yen"]), int(v["tax_yen"])
    if tax_in > 0:
        tax = tax_in
        est = bool(d.get("tax_estimated", False)) and tax_in == int(d["tax_yen"])
    else:
        tax = logic.estimate_tax(total, v["rate_type"]) or 0
        est = tax > 0
    return logic.make_record(
        date=logic.normalize_date(v["date"]) or str(v["date"]).strip(),
        store=v["store"], store_group=v["store_group"], total_yen=total, tax_yen=tax,
        rate_type=v["rate_type"], include=v["include"],
        ai_taxfree_mark=bool(d.get("ai_taxfree_mark", False)), source=source,
        memo=v["memo"], img_hash=img_hash, now_iso=now_iso(), tax_estimated=est,
        tax_free_done=v["tax_free_done"], is_service=v["is_service"],
        provider=v.get("provider", ""), provider_registered=v.get("provider_registered", False))


def save_record(rec, img_bytes=None) -> bool:
    try:
        db.append(rec)
    except Exception as e:
        st.error(f"시트 저장 실패({type(e).__name__}). 입력 내용은 유지됩니다. 잠시 후 다시 시도하세요.")
        return False
    if img_bytes:
        thumb = make_thumb_b64(img_bytes)
        try:
            if thumb:
                db.put_thumb(rec["id"], thumb)
            else:
                flash("warning", "썸네일을 만들지 못했습니다(기록은 저장됨). 종이 영수증을 보관하세요.")
        except Exception:
            flash("warning", "썸네일 저장 실패(기록은 저장됨).")
    load_df.clear()
    return True


def on_flag(rid, field, key):
    try:
        db.update_fields(rid, {field: bool(st.session_state[key])})
        load_df.clear()
        st.toast("저장됨", icon="✅")
    except Exception as e:
        flash("error", f"저장 실패({type(e).__name__}): 체크 상태가 시트에 반영되지 않았습니다.")


def model_chain():
    chosen = st.session_state.get("model_choice")
    if chosen and chosen.startswith("("):
        chosen = None
    cfg = st.secrets.get("GEMINI_MODELS") or st.secrets.get("GEMINI_MODEL", "")
    cfg = [cfg] if isinstance(cfg, str) else list(cfg or [])
    return ([chosen] if chosen else []) + [m for m in cfg if m and m != chosen]


def process_files(items):
    known = set(df["img_hash"])
    prog = st.progress(0.0, text="AI 판독 준비 중...")
    for i, (name, b) in enumerate(items):
        h = hashlib.sha256(b).hexdigest()
        prog.progress(i / len(items), text=f"AI 판독 중 ({i + 1}/{len(items)}): {name}")
        if h in known or h in st.session_state.drafts:
            flash("info", f"{name}: 이미 등록/판독된 사진이라 건너뜀")
            continue
        try:
            raw = analyze(b, api_key=st.secrets.get("GEMINI_API_KEY", ""), models=model_chain())
            st.session_state.drafts[h] = {"name": name, "bytes": b, "parsed": logic.parse_ai_result(raw)}
            st.session_state.failed.pop(h, None)
        except AIError as e:
            st.session_state.failed[h] = {"name": name, "bytes": b, "msg": str(e)}
        except Exception as e:
            st.session_state.failed[h] = {"name": name, "bytes": b,
                                          "msg": f"{type(e).__name__}: {str(e)[:120]}"}
    prog.progress(1.0, text="완료")


# ---------- 사이드바 ----------
with st.sidebar.expander("🤖 AI 모델", expanded=not model_chain()):
    st.caption("사용 순서: " + (" → ".join(model_chain()) or "없음"))
    if st.button("사용 가능 모델 조회"):
        try:
            st.session_state.model_list = list_models(st.secrets.get("GEMINI_API_KEY", ""))
        except Exception as e:
            st.error(f"조회 실패: {type(e).__name__}")
    if st.session_state.get("model_list"):
        st.selectbox("판독에 사용할 모델", ["(Secrets 설정 사용)"] + st.session_state.model_list,
                     key="model_choice")

if "fx" not in st.session_state:
    try:
        st.session_state.fx = int(round(fetch_fx()))
        st.session_state.fx_note = "자동 조회값(중간환율 기준, 실제 카드 환율과 다름)"
    except Exception:
        st.session_state.fx = 900
        st.session_state.fx_note = "⚠️ 자동 조회 실패 — 직접 입력하세요(임의 기본값)"
st.sidebar.number_input("환율 (100엔당 원)", 100, 3000, step=5, key="fx")
st.sidebar.caption(st.session_state.fx_note)

departure = st.sidebar.date_input("✈️ 출국일", value=date(2026, 12, 26), key="departure")
st.sidebar.caption("세관 확인은 구매일로부터 90일 이내, 출국 전 공항에서 합니다.")

if st.sidebar.button("🔄 시트 새로고침"):
    load_df.clear()
    st.rerun()

st.sidebar.markdown("**규정 설정**")
st.sidebar.write(f"기준: 세전 ¥{rules.threshold_yen:,} {'이상' if rules.inclusive else '초과'}")
st.sidebar.write(f"시행일: {rules.effective_date or '미입력'} / 검증일: {rules.verified_on or '미입력'}")

with st.sidebar.expander("🧪 자가 점검"):
    st.caption("판정 로직이 의도대로 동작하는지 앱 안에서 점검합니다.")
    if st.button("판정 로직 점검 실행"):
        results = run_all()
        passed = sum(1 for _, p, _ in results if p)
        (st.success if passed == len(results) else st.error)(f"{passed}/{len(results)} 통과")
        for name, ok, detail in results:
            st.write(("✅ " if ok else "❌ ") + name + (f" — {detail}" if detail else ""))

# ---------- 상단 ----------
st.title("🧾 일본 면세 트래커")
if not rules.verified_on:
    st.warning("규정 값(금액 기준·시행일 등)이 아직 공식 자료로 검증되지 않았습니다. "
               "rules.toml을 확인하고 verified_on을 입력하면 이 경고가 사라집니다. "
               "이 앱의 판정은 '추정'입니다.")
for kind, msg in st.session_state.pop("flash", []):
    getattr(st, kind)(msg)
if st.session_state.drafts:
    st.info(f"💡 저장하지 않은 판독 결과가 {len(st.session_state.drafts)}건 있습니다. "
            "새로고침하면 사라지니 '등록' 탭에서 저장하거나 버리세요.")

ok_df = ev[ev["verdict"] == "ok"]
q = ev[ev["qualifies"]]
check_n = int((ev["verdict"] == "check").sum())
refund_ok = int(ok_df["tax_yen"].sum())
c1, c2, c3, c4 = st.columns(4)
c1.metric("면세 충족 추정", f"¥{int(ok_df['total_yen'].sum()):,}")
c1.caption(f"{len(ok_df)}건" + (f" · 확인 필요 {check_n}건" if check_n else ""))
c2.metric("예상 환급(세액)", f"¥{refund_ok:,}")
c2.caption(f"약 {int(refund_ok * st.session_state.fx / 100):,}원")
c3.metric("세관 확인", f"{int(q['checked_out'].sum())}/{len(q)}")
c3.caption("충족+확인필요 기준")
c4.metric("입금 완료", f"{int(q['refunded'].sum())}/{len(q)}")
st.caption("예상 환급은 '충족 추정' 건의 세액 합계이며, 수수료·환율에 따라 실제 입금액은 다를 수 있습니다.")

# 환급 회사 등록 현황 (한눈에)
psum = logic.provider_summary(ev)
if len(q):
    if psum["all_clear"]:
        st.success("✅ 환급 회사 등록 ALL CLEAR — 모든 환급 회사에 등록 완료로 표시돼 있습니다.")
    else:
        lines = []
        for e in psum["providers"]:
            mark = "✅ 등록 완료" if e["registered"] else "❌ 미등록"
            lines.append(f"- {mark} · **{e['provider']}** ({e['count']}건) — {e['deadline_note']}")
        if psum["unknown_count"]:
            lines.append(f"- ⚠️ 환급 회사 미확인 {psum['unknown_count']}건 — 영수증에서 회사명을 확인해 입력하세요.")
        st.warning("**환급 회사 등록 현황** (회사마다 따로 등록해야 합니다)\n\n" + "\n".join(lines))

tab_add, tab_ledger, tab_sim, tab_guide = st.tabs(["📸 등록", "📒 장부", "🧮 판정 계산기", "ℹ️ 안내"])


# ---------- 탭1: 등록 ----------
with tab_add:
    if not model_chain():
        st.warning("AI 모델이 지정되지 않았습니다. 왼쪽 사이드바 'AI 모델'에서 조회·선택하거나 Secrets에 GEMINI_MODEL을 설정하세요. (수기 등록은 가능합니다)")

    files = st.file_uploader("영수증 사진 (여러 장 가능)", type=["jpg", "jpeg", "png", "webp"],
                             accept_multiple_files=True, key=f"up_{st.session_state.up_key}")
    if files and st.button(f"🤖 {len(files)}장 AI 판독", type="primary", disabled=not model_chain()):
        process_files([(f.name, f.getvalue()) for f in files])
        st.session_state.up_key += 1
        st.rerun()

    if st.session_state.failed:
        st.error(f"판독 실패 {len(st.session_state.failed)}건")
        for fh, fl in st.session_state.failed.items():
            st.write(f"• **{fl['name']}**: {friendly_error(fl['msg'])}")
            with st.expander(f"오류 상세 — {fl['name']}"):
                st.code(fl["msg"])
        k1, k2 = st.columns(2)
        if k1.button("🔁 실패한 사진 다시 판독"):
            retry = [(fl["name"], fl["bytes"]) for fl in st.session_state.failed.values()]
            process_files(retry)
            st.rerun()
        if k2.button("🗑️ 실패 목록 비우기"):
            st.session_state.failed.clear()
            st.rerun()

    for h, dr in list(st.session_state.drafts.items()):
        p = dr["parsed"]
        key = f"dr_{h[:16]}"
        memo = p["memo"]
        if p.get("register_deadline_days"):
            memo = (memo + f" [등록 기한 {p['register_deadline_days']}일]").strip()
        dflt = {
            "date": p["date"], "store": p["store"], "store_group": "",
            "total_yen": p["total_yen"], "tax_yen": p["tax_yen"], "rate_type": p["rate_type"],
            "include": not p["is_service_or_dining"], "is_service": p["is_service_or_dining"],
            "tax_free_done": "yes" if p["has_tax_free_mark"] else "unknown",
            "memo": memo, "ai_taxfree_mark": p["has_tax_free_mark"],
            "tax_estimated": p["tax_estimated"],
            "provider": p.get("provider", ""), "provider_registered": False,
        }
        with st.container(border=True):
            st.markdown(f"**🧾 확인 대기: {dr['name']}**")
            with st.expander("사진 보기", expanded=True):
                st.image(dr["bytes"], width=360)
            if p["is_service_or_dining"]:
                st.info("AI: 식당·숙박·교통 등 서비스 영수증으로 보여 '서비스'로 체크하고 집계에서 뺐습니다. 아니라면 해제하세요.")
            if not p["has_tax_free_mark"]:
                st.info("AI: 면세 관련 표기를 찾지 못했습니다. 매장에서 면세 처리를 받았다면 아래에서 '예'로 바꾸세요.")
            if p["tax_estimated"]:
                st.warning("소비세가 영수증에서 읽히지 않아 10%로 추정했습니다. 영수증과 대조하세요.")
            if not p["date"]:
                st.warning("날짜를 읽지 못했습니다. 직접 입력하세요.")
            if p.get("provider"):
                st.info(f"AI: 환급 회사 '{p['provider']}'로 읽었습니다. "
                        f"{logic.provider_deadline_note(p['provider'])}. 등록했으면 아래에서 체크하세요.")

            v = record_inputs(key, dflt)
            rec = build_rec(v, dflt, source="ai", img_hash=h)
            errs, warns = logic.validate_record(rec)
            for w in warns:
                st.warning(w)
            for e in errs:
                st.error(e)
            lv = None
            if not errs:
                lv, rs, td, _gs = preview(rec)
                show_verdict(lv, rs, td)
            dup_id = logic.find_semantic_dup(df, rec)
            dup_ok = True
            if dup_id:
                st.warning("같은 날·매장·금액의 기록이 이미 있습니다(재촬영 중복일 수 있음).")
                dup_ok = st.checkbox("중복 가능성을 확인했고 그래도 저장", key=f"{key}_dupok")
            b1, b2 = st.columns(2)
            if b1.button("💾 저장", type="primary", key=f"{key}_save", disabled=bool(errs) or not dup_ok):
                status = LEVEL_UI[lv][0] if lv else ""
                if save_record(rec, dr["bytes"]):
                    del st.session_state.drafts[h]
                    flash("success", f"저장 완료: {rec['store']} ¥{rec['total_yen']:,} → {status}")
                    st.rerun()
            if b2.button("🗑️ 버리기", key=f"{key}_drop"):
                del st.session_state.drafts[h]
                st.rerun()

    with st.expander("✍️ 수기 등록"):
        mk = f"man{st.session_state.man_n}"
        md = {"date": datetime.now(JST).date().isoformat(), "store": "", "store_group": "",
              "total_yen": 0, "tax_yen": 0, "rate_type": logic.R10, "include": True,
              "is_service": False, "tax_free_done": "yes", "memo": "",
              "ai_taxfree_mark": False, "tax_estimated": False,
              "provider": "", "provider_registered": False}
        mv = record_inputs(mk, md)
        mrec = build_rec(mv, md, source="manual", img_hash="")
        m_errs, m_warns = logic.validate_record(mrec)
        started = mv["total_yen"] > 0 or bool(mv["store"].strip())
        if started:
            for w in m_warns:
                st.warning(w)
            for e in m_errs:
                st.error(e)
            if not m_errs:
                mlv, mrs, mtd, _g = preview(mrec)
                show_verdict(mlv, mrs, mtd)
        m_dup = logic.find_semantic_dup(df, mrec) if not m_errs else None
        m_ok = True
        if m_dup:
            st.warning("같은 날·매장·금액의 기록이 이미 있습니다.")
            m_ok = st.checkbox("확인했고 그래도 저장", key=f"{mk}_dupok")
        if st.button("✅ 장부에 추가", key=f"{mk}_add", disabled=bool(m_errs) or not m_ok):
            if save_record(mrec):
                st.session_state.man_n += 1
                flash("success", f"수기 내역을 추가했습니다: {mrec['store']} ¥{mrec['total_yen']:,}")
                st.rerun()


# ---------- 탭2: 장부 ----------
def render_edit(r):
    rid = r["id"]
    d = {"date": r["date"], "store": r["store"], "store_group": r["store_group"],
         "total_yen": int(r["total_yen"]), "tax_yen": int(r["tax_yen"]), "rate_type": r["rate_type"],
         "include": bool(r["include"]), "is_service": bool(r["is_service"]),
         "tax_free_done": r["tax_free_done"], "memo": r["memo"],
         "ai_taxfree_mark": bool(r["ai_taxfree_mark"]), "tax_estimated": bool(r["tax_estimated"]),
         "provider": str(r.get("provider", "") or ""),
         "provider_registered": bool(r.get("provider_registered", False))}
    st.markdown("##### ✏️ 수정")
    v = record_inputs(f"ed_{rid}", d)
    rec = build_rec(v, d, source=str(r["source"]), img_hash=str(r["img_hash"]))
    rec["id"] = rid
    errs, warns = logic.validate_record(rec)
    for w in warns:
        st.warning(w)
    for e in errs:
        st.error(e)
    if not errs:
        lv, rs, td, _g = preview(rec, base=df[df["id"] != rid])
        show_verdict(lv, rs, td)
    s1, s2 = st.columns(2)
    if s1.button("💾 저장", type="primary", key=f"es_{rid}", disabled=bool(errs)):
        keys = ["date", "store", "store_group", "total_yen", "tax_yen", "rate_type", "include",
                "memo", "tax_estimated", "tax_free_done", "is_service",
                "provider", "provider_registered"]
        saved = False
        try:
            db.update_fields(rid, {k: rec[k] for k in keys})
            saved = True
        except Exception as e:
            st.error(f"저장 실패({type(e).__name__}).")
        if saved:
            st.session_state.edit_id = None
            load_df.clear()
            flash("success", "수정했습니다.")
            st.rerun()
    if s2.button("취소", key=f"ec_{rid}"):
        st.session_state.edit_id = None
        st.rerun()


def render_row(r):
    rid = r["id"]
    ox, keep_msg = logic.keep_decision(r["verdict"])
    st.markdown(f"## {'⭕ O' if ox == 'O' else '❌ X'} — {keep_msg}")
    st.markdown(f"**¥{int(r['total_yen']):,}** (소비세 ¥{int(r['tax_yen']):,}) · {r['store']} · {r['rate_type']}  \n"
                f"{LEVEL_UI[r['verdict']][0]}")
    if r["memo"]:
        st.caption(r["memo"])
    st.caption(f"면세 처리: {logic.DONE_LABELS.get(r['tax_free_done'], '모름')}"
               + (" · ⚠️ 소비세 추정값" if r["tax_estimated"] else ""))
    provider = str(r.get("provider", "") or "").strip()
    if r["qualifies"]:
        if provider:
            reg = "✅ 등록 완료" if bool(r.get("provider_registered", False)) else "❌ 미등록"
            st.caption(f"환급 회사: {provider} · {reg} · {logic.provider_deadline_note(provider)}")
        else:
            st.caption("환급 회사: ⚠️ 미확인 — 영수증에서 회사명을 확인해 수정에서 입력하세요.")
        dl = logic.customs_deadline(str(r["date"]))
        if dl:
            st.caption(f"🛫 세관 확인 기한: 구매일 + 90일 = {dl} (출국일 {departure.isoformat()})")
            if departure.isoformat() > dl:
                st.warning(f"출국일({departure.isoformat()})이 세관 확인 기한({dl})을 넘습니다. "
                           "이 영수증은 기한 안에 세관 확인을 받을 수 없습니다.")
    with st.expander("판정 근거 보기"):
        for x in r["reasons"]:
            st.write(f"- {x}")
        for x in r["todos"]:
            st.write(f"👉 {x}")
    if r["qualifies"]:
        a, b, c = st.columns(3)
        a.checkbox("🛫 공항 세관 확인 완료", value=bool(r["checked_out"]), key=f"co_{rid}",
                   on_change=on_flag, args=(rid, "checked_out", f"co_{rid}"))
        b.checkbox("💸 환급 입금 완료", value=bool(r["refunded"]), key=f"rf_{rid}",
                   on_change=on_flag, args=(rid, "refunded", f"rf_{rid}"))
        c.checkbox("🏢 환급 회사 등록 완료", value=bool(r.get("provider_registered", False)),
                   key=f"pr_{rid}", on_change=on_flag, args=(rid, "provider_registered", f"pr_{rid}"))
        if r["refunded"] and not r["checked_out"]:
            st.caption("⚠️ 세관 확인 없이 입금 완료로 표시되어 있습니다. 확인하세요.")
    x, y, z = st.columns(3)
    if x.button("✏️ 수정", key=f"eb_{rid}"):
        st.session_state.edit_id = rid
        st.rerun()
    if r["img_hash"] and y.button("🖼️ 사진", key=f"th_{rid}"):
        st.session_state.show_thumb = None if st.session_state.show_thumb == rid else rid
        st.rerun()
    if z.button("🗑️ 삭제", key=f"dl_{rid}"):
        st.session_state.del_id = rid
        st.rerun()
    if st.session_state.edit_id == rid:
        render_edit(r)
    if st.session_state.show_thumb == rid:
        b64 = get_thumb(rid)
        if b64:
            st.image(base64.b64decode(b64), caption="대조용 썸네일(원본 아님)")
        else:
            st.caption("저장된 썸네일이 없습니다.")
    if st.session_state.del_id == rid:
        st.error("정말 삭제할까요? (시트에는 삭제 표시로 남아 복구할 수 있습니다)")
        k1, k2 = st.columns(2)
        if k1.button("예, 삭제", key=f"dy_{rid}"):
            done = False
            try:
                db.update_fields(rid, {"deleted": True})
                done = True
            except Exception as e:
                st.error(f"삭제 실패({type(e).__name__}).")
            if done:
                st.session_state.del_id = None
                load_df.clear()
                st.rerun()
        if k2.button("아니오", key=f"dn_{rid}"):
            st.session_state.del_id = None
            st.rerun()


def group_badge(g, sup):
    lvs = set(g["verdict"])
    if "ok" in lvs:
        return f"✅ 충족 추정 (세전 ¥{sup:,})"
    if "check" in lvs:
        return f"⚠️ 확인 필요 (세전 ¥{sup:,})"
    if "wait" in lvs:
        return f"⏳ 대기 (세전 ¥{sup:,} · ¥{logic.shortfall(sup, rules):,} 부족)"
    if "no" in lvs:
        return "❌ 면세 대상 아님(추정)"
    return "🧾 집계 제외"


with tab_ledger:
    if ev.empty:
        st.info("아직 기록이 없습니다.")
    else:
        w = ev[ev["verdict"] == "wait"]
        if not w.empty:
            with st.expander(f"⏳ 합산 대기 {w['gkey'].nunique()}곳 — 얼마 더 사야 하나?"):
                for _, g in w.groupby("gkey", sort=False):
                    f0 = g.iloc[0]
                    sup = int(f0["group_supply"])
                    st.write(f"• {f0['date']} {f0['store_group']}: 세전 ¥{sup:,} → ¥{logic.shortfall(sup, rules):,} 더 필요")
        if check_n:
            st.warning(f"⚠️ 확인 필요 {check_n}건이 있습니다. 각 항목의 '판정 근거'에서 확인할 것을 확인하세요.")

        opts = ["all", "ok", "check", "wait", "no", "excluded", "unscanned"]
        labels = {
            "all": f"전체 ({len(ev)})",
            "ok": f"✅ 충족 ({int((ev['verdict'] == 'ok').sum())})",
            "check": f"⚠️ 확인필요 ({check_n})",
            "wait": f"⏳ 대기 ({int((ev['verdict'] == 'wait').sum())})",
            "no": f"❌ 대상아님 ({int((ev['verdict'] == 'no').sum())})",
            "excluded": f"🧾 제외 ({int((ev['verdict'] == 'excluded').sum())})",
            "unscanned": f"🛫 세관 미확인 ({int((ev['qualifies'] & ~ev['checked_out']).sum())})",
        }
        flt = st.radio("필터", opts, format_func=labels.get, horizontal=True)
        masks = {
            "all": pd.Series(True, index=ev.index),
            "ok": ev["verdict"] == "ok", "check": ev["verdict"] == "check",
            "wait": ev["verdict"] == "wait", "no": ev["verdict"] == "no",
            "excluded": ev["verdict"] == "excluded",
            "unscanned": ev["qualifies"] & ~ev["checked_out"],
        }
        view = ev[masks[flt]].sort_values(["date", "gkey"], ascending=[False, True])

        exp = ev[["date", "store", "store_group", "total_yen", "tax_yen", "rate_type", "verdict",
                  "tax_free_done", "provider", "provider_registered",
                  "checked_out", "refunded", "memo"]].copy()
        exp["verdict"] = exp["verdict"].map(lambda x: LEVEL_UI[x][0])
        exp["tax_free_done"] = exp["tax_free_done"].map(lambda x: logic.DONE_LABELS.get(x, "모름"))
        for c in ("provider_registered", "checked_out", "refunded"):
            exp[c] = exp[c].map(lambda b: "O" if b else "X")
        for c in ("store", "store_group", "provider", "memo"):
            exp[c] = exp[c].map(logic.csv_safe)
        exp.columns = ["구매일", "매장명", "합산그룹", "결제총액(엔)", "소비세(엔)", "세율", "판정",
                       "면세처리여부", "환급회사", "회사등록", "세관확인", "환급입금", "메모"]
        st.download_button("📥 CSV 내보내기", exp.to_csv(index=False).encode("utf-8-sig"),
                           file_name="japan_taxfree.csv", mime="text/csv")

        if view.empty:
            st.info("선택한 필터에 해당하는 영수증이 없습니다.")
        for _, g in view.groupby("gkey", sort=False):
            first = g.iloc[0]
            sup = int(first["group_supply"])
            with st.container(border=True):
                st.markdown(f"**📅 {first['date']} · 🏬 {first['store_group']}** — {group_badge(g, sup)}")
                for _, r in g.iterrows():
                    render_row(r)
                    st.divider()


# ---------- 탭3: 판정 계산기 ----------
with tab_sim:
    st.subheader("🧮 면세 판정 계산기 (저장되지 않음)")
    st.caption("쇼핑 전에 '이 가게에서 이만큼 사면 기준을 넘는지' 미리 확인합니다. "
               "장부에 있는 같은 날·같은 매장 영수증과 자동으로 합산됩니다.")
    sd = {"date": datetime.now(JST).date().isoformat(), "store": "", "store_group": "",
          "total_yen": 0, "tax_yen": 0, "rate_type": logic.R10, "include": True,
          "is_service": False, "tax_free_done": "yes", "memo": "",
          "ai_taxfree_mark": False, "tax_estimated": False,
          "provider": "", "provider_registered": False}
    sv = record_inputs("sim", sd)
    srec = build_rec(sv, sd, source="manual", img_hash="")
    s_errs, s_warns = logic.validate_record(srec)
    if sv["total_yen"] == 0:
        st.info("총액을 입력하면 판정이 표시됩니다.")
    else:
        for w2 in s_warns:
            st.warning(w2)
        if s_errs:
            for e2 in s_errs:
                st.warning(e2)
        else:
            slv, srs, std, _sg = preview(srec)
            show_verdict(slv, srs, std)


# ---------- 탭4: 안내 ----------
with tab_guide:
    st.subheader("보관 O/X의 의미")
    st.markdown(
        "- ⭕ **O 보관하세요**: 면세 충족 추정·확인 필요·합산 대기 영수증. 환급이 끝날 때까지 종이 영수증을 보관하세요.\n"
        "- ❌ **X 면세용 보관 불필요**: 면세 대상 아님(추정)·집계 제외 영수증. 지출 기록용으로만 필요하면 따로 보관하세요."
    )
    st.subheader("판정 표시의 의미")
    st.markdown(
        "- ✅ **면세 충족 추정**: 같은 날·같은 매장 합산 세전 금액이 기준을 넘고, 매장에서 면세 처리를 받았다고 확인한 상태\n"
        "- ⚠️ **확인 필요**: 금액은 충족하지만 면세 처리 여부가 불확실하거나 소비세가 추정값이거나 구매일이 미래인 상태\n"
        "- ⏳ **금액 부족**: 같은 날·같은 매장 합산 세전 금액이 아직 기준 미달\n"
        "- ❌ **대상 아님(추정)**: 서비스 영수증, 면세 처리를 받지 않은 일반 결제, 또는 시행일 이전 구매\n"
        "- 🧾 **집계 제외**: 사용자가 장부 집계에서 뺀 영수증"
    )
    st.subheader("환급 방법 가이드 (2026-12-12 확인 기준)")
    st.markdown(
        "- **환급 방법·수수료·입금 시기는 법으로 고정돼 있지 않습니다.** 매장 또는 환급 회사가 정하므로, 영수증과 매장 안내를 따르세요.\n"
        "- **환급 회사가 다르면 회사마다 각각 등록**해야 합니다. 같은 회사면 여러 매장 영수증도 한 번의 등록으로 됩니다.\n"
        "- 등록은 **영수증·매장 QR로 열린 페이지에서만** 하세요. 검색으로 찾은 사이트에 여권·카드 정보를 넣지 마세요.\n"
        "- 알려진 등록 기한(2026-12-12 확인 기준, 바뀔 수 있음): J-TaxRefund는 구매일 포함 181일, JPrefund는 구매일로부터 200일. 그 외 회사는 기한 확인이 필요합니다.\n"
        "- 구매한 날 바로 등록하는 것이 가장 안전합니다. 카드 환급은 본인 명의 카드가 필요할 수 있고, 환율·수수료로 실제 입금액이 줄 수 있습니다."
    )
    st.subheader("공항 세관 확인 (출국 전)")
    st.markdown(
        f"- 세관 확인은 **구매일로부터 90일 이내**에 합니다. 현재 출국일 설정: {departure.isoformat()}\n"
        "- **위탁수하물을 맡기기 전**에, 구매한 물품을 모두 소지한 상태로 세관 확인 단말·창구에서 여권을 제시하세요. 맡긴 뒤에는 꺼낼 수 없습니다.\n"
        "- 확인은 **영수증 단위**입니다. 그 영수증의 물품 중 하나라도 소지하지 않으면 그 영수증 전체가 확인·환급 불가입니다.\n"
        "- 일본 안에서 먹거나 사용한 물품은 확인·환급 대상이 아닙니다. 해당하면 단말로 진행하지 말고 세관 직원에게 신고하세요.\n"
        "- 절차 때문에 비행기를 놓쳐도 보상은 없습니다. 공항에 여유 있게 도착하세요."
    )
    st.subheader("이 앱이 하는 일 / 하지 않는 일")
    st.markdown(
        "- 하는 일: 영수증을 기록하고 설정된 기준으로 면세 충족 여부를 **추정**하며, 그 근거와 확인할 것을 보여줍니다.\n"
        "- 하지 않는 일: 면세 가능 여부의 **확정 판정**. 품목별 제외 여부, 실제 면세 절차 완료 여부, 환급 가능 여부는 매장·세관·환급사업자의 공식 안내를 따릅니다.\n"
        f"- 현재 설정: 세전 ¥{rules.threshold_yen:,} {'이상' if rules.inclusive else '초과'} "
        f"(시행일: {rules.effective_date or '미입력'}, 검증일: {rules.verified_on or '미검증'})"
    )
    if rules.source_url:
        st.markdown(f"[확인한 공식 자료 열기]({rules.source_url})")
    st.subheader("출국 전 공식 안내에서 직접 확인할 항목")
    st.markdown(
        "- [ ] 금액 기준(세전/세후, 이상/초과)과 합산 범위(같은 매장·같은 날)\n"
        "- [ ] 환급 회사별 등록 방법과 기한 (이 앱 상단의 등록 현황이 ALL CLEAR인지)\n"
        "- [ ] 공항 세관 확인 절차와 **위탁수하물을 맡기기 전/후 순서**\n"
        "- [ ] 고가품·특정 품목에 대한 별도 규정\n"
        "- [ ] 구입한 물품을 일본 안에서 개봉·사용해도 되는지\n"
        "- [ ] 환급 수수료와 입금까지 걸리는 기간\n"
        "- [ ] 종이 영수증·여권은 절차가 끝날 때까지 보관"
    )
st.caption("AI 판독 결과는 반드시 영수증 원본과 대조하세요. 종이 영수증은 환급이 끝날 때까지 보관하세요.")
