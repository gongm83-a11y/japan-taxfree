import base64
import hashlib
import hmac
import json
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from core import logic
from core.ai import AIError, analyze
from core.images import make_thumb_b64
from core.rules import load_rules
from core.storage import SheetStore

st.set_page_config(page_title="일본 면세 트래커(개인용)", page_icon="🧾", layout="centered")
JST = timezone(timedelta(hours=9))
rules = load_rules()


# ---------- 접근 보호 ----------
def gate():
    pw = st.secrets.get("APP_PASSWORD", "")
    if not pw or st.session_state.get("authed"):
        return
    entered = st.text_input("비밀번호", type="password")
    if st.button("열기"):
        if hmac.compare_digest(entered, pw):
            st.session_state.authed = True
            st.rerun()
        else:
            st.error("비밀번호가 다릅니다.")
    st.stop()


gate()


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


for k, v in (("drafts", {}), ("up_key", 0), ("edit_id", None), ("show_thumb", None), ("del_id", None)):
    st.session_state.setdefault(k, v)

try:
    db = get_store()
    df_all = load_df()
except Exception as e:
    st.error(f"구글 시트에 연결/읽기를 하지 못했습니다. 데이터 보호를 위해 모든 저장 기능을 중지합니다. ({type(e).__name__})")
    st.stop()

df = df_all[~df_all["deleted"]].reset_index(drop=True)
ev = logic.evaluate(df, rules)


# ---------- 사이드바 ----------
if "fx" not in st.session_state:
    try:
        st.session_state.fx = int(round(fetch_fx()))
        st.session_state.fx_note = "자동 조회값(중간환율 기준, 실제 카드 환율과 다름)"
    except Exception:
        st.session_state.fx = 900                       # 임의 기본값
        st.session_state.fx_note = "⚠️ 자동 조회 실패 — 직접 입력하세요(임의 기본값)"
st.sidebar.number_input("환율 (100엔당 원)", 100, 3000, step=5, key="fx")
st.sidebar.caption(st.session_state.fx_note)
if st.sidebar.button("🔄 시트 새로고침"):
    load_df.clear()
    st.rerun()
st.sidebar.markdown("**규정 설정**")
st.sidebar.write(f"기준: 세전 ¥{rules.threshold_yen:,} {'이상' if rules.inclusive else '초과'}")
st.sidebar.write(f"시행일: {rules.effective_date or '미입력'} / 검증일: {rules.verified_on or '미입력'}")
if not st.secrets.get("APP_PASSWORD", ""):
    st.sidebar.warning("APP_PASSWORD가 없어 누구나 접근할 수 있습니다.")

st.title("🧾 일본 면세 트래커")
if not rules.verified_on:
    st.warning("규정 값(금액 기준·시행일 등)이 아직 공식 자료로 검증되지 않았습니다. "
               "rules.toml을 확인하고 verified_on을 입력하면 이 경고가 사라집니다. "
               "이 앱의 충족 여부는 '추정'입니다.")
for kind, msg in st.session_state.pop("flash", []):
    getattr(st, kind)(msg)

# ---------- 요약 ----------
q = ev[ev["qualifies"]] if not ev.empty else ev
refund = int(q["tax_yen"].sum()) if not q.empty else 0
c1, c2, c3, c4 = st.columns(4)
c1.metric("충족 구매", f"¥{int(q['total_yen'].sum()) if not q.empty else 0:,}", f"{len(q)}건")
c2.metric("예상 환급(세액)", f"¥{refund:,}", f"약 {int(refund * st.session_state.fx / 100):,}원")
c3.metric("세관 확인", f"{int(q['checked_out'].sum()) if not q.empty else 0}/{len(q)}")
c4.metric("입금 완료", f"{int(q['refunded'].sum()) if not q.empty else 0}/{len(q)}")
st.caption("예상 환급은 세액 전액 기준이며 수수료·환율에 따라 실제 입금액은 다를 수 있습니다.")

tab_add, tab_ledger, tab_guide = st.tabs(["📸 등록", "📒 장부", "ℹ️ 안내"])


# ---------- 공용 ----------
def now_iso():
    return datetime.now(JST).isoformat(timespec="seconds")


def finalize_tax(total, tax, rate):
    if tax > 0:
        return tax
    return logic.estimate_tax(total, rate) or 0


def try_save(rec: dict, dup_ok: bool, dup_id) -> bool:
    errs, warns = logic.validate_record(rec)
    if dup_id and not dup_ok:
        errs.append("같은 날·매장·금액의 영수증이 이미 있습니다. 다른 영수증이면 '그래도 저장'을 체크하세요.")
    for w in warns:
        st.warning(w)
    if errs:
        for e in errs:
            st.error(e)
        return False
    try:
        db.append(rec)
    except Exception as e:
        st.error(f"시트 저장 실패({type(e).__name__}). 입력 내용은 유지됩니다. 잠시 후 다시 시도하세요.")
        return False
    return True


def on_flag(rid, field, key):
    try:
        db.update_fields(rid, {field: bool(st.session_state[key])})
        load_df.clear()
    except Exception as e:
        flash("error", f"저장 실패({type(e).__name__}): 체크 상태가 시트에 반영되지 않았습니다.")


# ---------- 탭1: 등록 ----------
with tab_add:
    files = st.file_uploader("영수증 사진 (여러 장 가능)", type=["jpg", "jpeg", "png", "webp"],
                             accept_multiple_files=True, key=f"up_{st.session_state.up_key}")
    if files and st.button(f"🤖 {len(files)}장 AI 판독", type="primary"):
        known = set(df["img_hash"])
        prog = st.progress(0.0)
        for i, f in enumerate(files):
            b = f.getvalue()
            h = hashlib.sha256(b).hexdigest()
            if h in known or h in st.session_state.drafts:
                flash("info", f"{f.name}: 이미 등록/판독된 사진이라 건너뜀")
            else:
                try:
                    raw = analyze(b, api_key=st.secrets.get("GEMINI_API_KEY", ""),
                                  model=st.secrets.get("GEMINI_MODEL", "gemini-3.8-flash"))
                    st.session_state.drafts[h] = {"name": f.name, "bytes": b,
                                                  "parsed": logic.parse_ai_result(raw)}
                except AIError as e:
                    flash("error", f"{f.name}: 판독 실패 — {e}")
                except Exception as e:
                    flash("error", f"{f.name}: 처리 오류 — {type(e).__name__}")
            prog.progress((i + 1) / len(files))
        st.session_state.up_key += 1
        st.rerun()

    for h, d in list(st.session_state.drafts.items()):
        p = d["parsed"]
        with st.container(border=True):
            st.markdown(f"**🧾 확인 대기: {d['name']}**")
            with st.expander("사진 보기", expanded=True):
                st.image(d["bytes"], use_container_width=True)
            if p["is_service_or_dining"]:
                st.info("AI: 식당·숙박·교통 등 서비스 영수증으로 보입니다.")
            if not p["has_tax_free_mark"]:
                st.info("AI: 면세 관련 표기를 찾지 못했습니다. (오판일 수 있으니 영수증을 직접 확인하세요)")
            if p["tax_estimated"]:
                st.warning("소비세가 영수증에서 읽히지 않아 10%로 추정했습니다. 확인하세요.")
            if not p["date"]:
                st.warning("날짜를 읽지 못했습니다. 직접 입력하세요.")
            dup_id = logic.find_semantic_dup(df, {**p, "store": p["store"]})
            if dup_id:
                st.warning("같은 날·매장·금액의 기록이 이미 있습니다(재촬영 중복일 수 있음).")
            with st.form(f"draft_{h[:16]}"):
                f_date = st.text_input("날짜 (YYYY-MM-DD)", p["date"])
                f_store = st.text_input("매장명(영수증 표기 그대로)", p["store"])
                f_group = st.text_input("합산 그룹명 (비우면 매장명과 동일. 같은 곳이면 똑같이 적기)", "")
                f_total = st.number_input("결제 총액(¥)", 0, step=100, value=int(p["total_yen"]))
                f_tax = st.number_input("소비세(¥) (0이면 세율로 자동 계산)", 0, step=10, value=int(p["tax_yen"]))
                f_rate = st.selectbox("세율", logic.RATES, index=logic.RATES.index(p["rate_type"]))
                f_inc = st.checkbox("면세 대상으로 집계", value=p["has_tax_free_mark"] and not p["is_service_or_dining"])
                f_memo = st.text_input("메모", p["memo"])
                f_dup = st.checkbox("중복 가능성을 확인했고 그래도 저장") if dup_id else False
                b_save = st.form_submit_button("💾 저장", type="primary")
                b_drop = st.form_submit_button("🗑️ 버리기")
            if b_drop:
                del st.session_state.drafts[h]
                st.rerun()
            if b_save:
                tax = finalize_tax(int(f_total), int(f_tax), f_rate)
                rec = logic.make_record(
                    date=f_date, store=f_store, store_group=f_group, total_yen=f_total,
                    tax_yen=tax, rate_type=f_rate, include=f_inc,
                    ai_taxfree_mark=p["has_tax_free_mark"], source="ai", memo=f_memo,
                    img_hash=h, now_iso=now_iso())
                saved = try_save(rec, f_dup, dup_id)
                if saved:
                    thumb = make_thumb_b64(d["bytes"])
                    try:
                        if thumb:
                            db.put_thumb(rec["id"], thumb)
                        else:
                            flash("warning", "썸네일을 만들지 못했습니다(기록은 저장됨). 종이 영수증을 보관하세요.")
                    except Exception:
                        flash("warning", "썸네일 저장 실패(기록은 저장됨).")
                    del st.session_state.drafts[h]
                    load_df.clear()
                    flash("success", f"저장 완료: {rec['store']} ¥{rec['total_yen']:,}")
                    st.rerun()

    with st.expander("✍️ 수기 등록"):
        with st.form("manual"):
            m_date = st.date_input("구매일", value=datetime.now(JST).date())
            m_store = st.text_input("매장명(영수증 표기 그대로)")
            m_group = st.text_input("합산 그룹명 (비우면 매장명과 동일)")
            m_total = st.number_input("결제 총액(¥)", 0, step=100)
            m_tax = st.number_input("소비세(¥) (0이면 세율로 자동 계산)", 0, step=10)
            m_rate = st.selectbox("세율", logic.RATES)
            m_inc = st.checkbox("면세 대상으로 집계", value=True)
            m_memo = st.text_input("메모")
            if st.form_submit_button("✅ 추가"):
                tax = finalize_tax(int(m_total), int(m_tax), m_rate)
                rec = logic.make_record(
                    date=m_date.isoformat(), store=m_store, store_group=m_group,
                    total_yen=m_total, tax_yen=tax, rate_type=m_rate, include=m_inc,
                    ai_taxfree_mark=False, source="manual", memo=m_memo,
                    img_hash="", now_iso=now_iso())
                dup = logic.find_semantic_dup(df, rec)
                if try_save(rec, True, dup):
                    load_df.clear()
                    flash("success", "수기 내역을 추가했습니다.")
                    st.rerun()


# ---------- 탭2: 장부 ----------
def edit_panel():
    rid = st.session_state.edit_id
    if not rid:
        return
    rows = df[df["id"] == rid]
    if rows.empty:
        st.session_state.edit_id = None
        return
    r = rows.iloc[0]
    with st.container(border=True):
        st.markdown("### ✏️ 수정")
        with st.form("edit_form"):
            e_date = st.text_input("날짜", r["date"])
            e_store = st.text_input("매장명", r["store"])
            e_group = st.text_input("합산 그룹명", r["store_group"])
            e_total = st.number_input("결제 총액(¥)", 0, step=100, value=int(r["total_yen"]))
            e_tax = st.number_input("소비세(¥)", 0, step=10, value=int(r["tax_yen"]))
            e_rate = st.selectbox("세율", logic.RATES,
                                  index=logic.RATES.index(r["rate_type"]) if r["rate_type"] in logic.RATES else 0)
            e_inc = st.checkbox("면세 대상으로 집계", value=bool(r["include"]))
            e_memo = st.text_input("메모", r["memo"])
            s = st.form_submit_button("💾 저장", type="primary")
            c = st.form_submit_button("취소")
        if c:
            st.session_state.edit_id = None
            st.rerun()
        if s:
            fields = {"date": e_date.strip(), "store": e_store.strip(),
                      "store_group": e_group.strip() or e_store.strip(),
                      "total_yen": int(e_total), "tax_yen": int(e_tax),
                      "rate_type": e_rate, "include": bool(e_inc), "memo": e_memo.strip()}
            errs, warns = logic.validate_record({**fields})
            for w in warns:
                st.warning(w)
            if errs:
                for e in errs:
                    st.error(e)
            else:
                try:
                    db.update_fields(rid, fields)
                except Exception as e:
                    st.error(f"저장 실패({type(e).__name__}).")
                else:
                    st.session_state.edit_id = None
                    load_df.clear()
                    flash("success", "수정했습니다.")
                    st.rerun()


def render_row(r):
    rid = r["id"]
    st.markdown(f"**¥{int(r['total_yen']):,}** (소비세 ¥{int(r['tax_yen']):,}) · {r['store']} · {r['rate_type']}")
    if r["memo"]:
        st.caption(r["memo"])
    if r["qualifies"]:
        a, b = st.columns(2)
        a.checkbox("🛫 공항 세관 확인 완료", value=bool(r["checked_out"]), key=f"co_{rid}",
                   on_change=on_flag, args=(rid, "checked_out", f"co_{rid}"))
        b.checkbox("💸 환급 입금 완료", value=bool(r["refunded"]), key=f"rf_{rid}",
                   on_change=on_flag, args=(rid, "refunded", f"rf_{rid}"))
        if r["refunded"] and not r["checked_out"]:
            st.caption("⚠️ 세관 확인 없이 입금 완료로 표시되어 있습니다. 확인하세요.")
    x, y, z = st.columns(3)
    if x.button("✏️ 수정", key=f"ed_{rid}"):
        st.session_state.edit_id = rid
        st.rerun()
    if r["img_hash"] and y.button("🖼️ 사진", key=f"th_{rid}"):
        st.session_state.show_thumb = None if st.session_state.show_thumb == rid else rid
        st.rerun()
    if z.button("🗑️ 삭제", key=f"dl_{rid}"):
        st.session_state.del_id = rid
        st.rerun()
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
            try:
                db.update_fields(rid, {"deleted": True})
            except Exception as e:
                st.error(f"삭제 실패({type(e).__name__}).")
            else:
                st.session_state.del_id = None
                load_df.clear()
                st.rerun()
        if k2.button("아니오", key=f"dn_{rid}"):
            st.session_state.del_id = None
            st.rerun()


with tab_ledger:
    edit_panel()
    if ev.empty:
        st.info("아직 기록이 없습니다.")
    else:
        opts = ["all", "ok", "pending", "excluded", "unscanned"]
        labels = {"all": f"전체 ({len(ev)})", "ok": f"✅ 충족 ({int(ev['qualifies'].sum())})",
                  "pending": f"⏳ 대기 ({int(ev['pending'].sum())})",
                  "excluded": f"🧾 제외 ({int((~ev['include']).sum())})",
                  "unscanned": f"🛫 미확인 ({int((ev['qualifies'] & ~ev['checked_out']).sum())})"}
        flt = st.radio("필터", opts, format_func=labels.get, horizontal=True)
        masks = {"all": pd.Series(True, index=ev.index), "ok": ev["qualifies"],
                 "pending": ev["pending"], "excluded": ~ev["include"],
                 "unscanned": ev["qualifies"] & ~ev["checked_out"]}
        view = ev[masks[flt]].sort_values(["date", "gkey"], ascending=[False, True])

        exp = ev[["date", "store", "store_group", "total_yen", "tax_yen", "rate_type",
                  "qualifies", "checked_out", "refunded", "memo"]].copy()
        for col in ("store", "store_group", "memo"):
            exp[col] = exp[col].map(logic.csv_safe)
        st.download_button("📥 CSV 내보내기", exp.to_csv(index=False).encode("utf-8-sig"),
                           file_name="japan_taxfree.csv", mime="text/csv")

        for _, g in view.groupby("gkey", sort=False):
            first = g.iloc[0]
            sup = int(first["group_supply"])
            if g["qualifies"].any():
                badge = f"✅ 충족 (세전 ¥{sup:,})"
            elif g["pending"].any():
                badge = f"⏳ 대기 (세전 ¥{sup:,} · ¥{logic.shortfall(sup, rules):,} 부족)"
            else:
                badge = "🧾 집계 제외"
            with st.container(border=True):
                st.markdown(f"**📅 {first['date']} · 🏬 {first['store_group']}** — {badge}")
                for _, r in g.iterrows():
                    render_row(r)
                    st.divider()


# ---------- 탭3: 안내 ----------
with tab_guide:
    st.subheader("이 앱이 하는 일 / 하지 않는 일")
    st.markdown(
        "- 하는 일: 영수증을 기록하고, 같은 날·같은 매장(합산 그룹) 세전 합계가 설정 기준을 넘는지 **추정**합니다.\n"
        "- 하지 않는 일: 면세 가능 여부의 **확정 판정**. 실제 면세 처리 여부와 절차는 매장·세관·환급사업자의 공식 안내를 따릅니다.\n"
        f"- 현재 설정: 세전 ¥{rules.threshold_yen:,} {'이상' if rules.inclusive else '초과'} "
        f"(검증일: {rules.verified_on or '미검증'}, 출처: {rules.source_url or '미입력'})"
    )
    st.subheader("출국 전 공식 안내에서 직접 확인할 항목")
    st.markdown(
        "- [ ] 금액 기준(세전/세후, 이상/초과)과 합산 범위(같은 매장·같은 날)\n"
        "- [ ] 환급 수단 등록 방법과 기한\n"
        "- [ ] 공항 세관 확인 절차와 **위탁수하물을 맡기기 전/후 순서**\n"
        "- [ ] 고가품·특정 품목에 대한 별도 규정\n"
        "- [ ] 구입한 물품을 일본 안에서 개봉·사용해도 되는지\n"
        "- [ ] 환급 수수료와 입금까지 걸리는 기간\n"
        "- [ ] 종이 영수증·여권은 절차가 끝날 때까지 보관"
    )
st.caption("AI 판독 결과는 반드시 영수증 원본과 대조하세요. 종이 영수증은 환급이 끝날 때까지 보관하세요.")
