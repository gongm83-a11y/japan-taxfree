import json
import re
import time

from .images import prepare_for_ai


class AIError(Exception):
    pass


PROMPT = """
이 일본 영수증 사진을 읽고 아래 JSON 객체 하나로만 답하세요. 설명 문장은 쓰지 마세요.
보이지 않는 값은 추측하지 말고 null로 두세요.
{
  "date": "구매일 YYYY-MM-DD (연호는 서력으로 변환, 안 보이면 null)",
  "store": "영수증에 인쇄된 매장명+지점명 원문 그대로 (번역 금지)",
  "total_yen": "실제 지불 총액(세금 포함, 숫자만)",
  "tax_10_yen": "10% 소비세액(내세 표기 포함, 안 보이면 null)",
  "tax_8_yen": "8% 소비세액(안 보이면 null)",
  "has_tax_free_mark": "Tax-Free/Tax Refund/免税 등 면세 관련 표기나 환급용 QR이 보이면 true, 아니면 false",
  "is_service_or_dining": "식당·카페·숙박·교통·입장권이면 true, 상품 구매면 false",
  "provider": "환급 회사명 (예: J-TaxRefund, Global Blue, JPrefund, PIE VAT. 영수증에 인쇄된 그대로, 안 보이면 null)",
  "register_deadline_days": "환급 등록 기한 일수 숫자만 (예: 181일 이내면 181, 안 보이면 null)",
  "items_summary": "구매 품목 한 줄 요약"
}
"""

_EXCLUDE = ("tts", "image", "audio", "embedding", "embed", "live", "veo", "imagen", "aqa")


def list_models(api_key: str) -> list:
    from google import genai
    client = genai.Client(api_key=api_key)
    out = []
    for m in client.models.list():
        name = (getattr(m, "name", "") or "").replace("models/", "")
        actions = getattr(m, "supported_actions", None) or []
        if actions and "generateContent" not in actions:
            continue
        if not name or any(x in name for x in _EXCLUDE):
            continue
        out.append(name)
    return sorted(set(out))


def _extract_json(text: str):
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.DOTALL)
        return json.loads(m.group(0)) if m else None


def _model_unavailable(msg: str) -> bool:
    u = msg.upper()
    return "NOT_FOUND" in u or "404" in u


def friendly_error(msg: str) -> str:
    if msg.startswith(("GEMINI_API_KEY", "사용할 모델", "이미지를 열 수", "google-genai")):
        return msg
    u = msg.upper()
    if "404" in u or "NOT_FOUND" in u:
        return "AI 모델을 사용할 수 없습니다(종료되었거나 이름 오류). 사이드바 'AI 모델'에서 다시 선택하거나 Secrets의 GEMINI_MODEL을 확인하세요."
    if "429" in u or "RESOURCE_EXHAUSTED" in u or "QUOTA" in u:
        return "무료 사용 한도를 초과했습니다. 잠시 후 다시 시도하거나 내일 이용하세요."
    if "401" in u or "403" in u or "PERMISSION" in u or "API_KEY" in u:
        return "API 키가 잘못되었거나 권한이 없습니다. 키를 확인하세요."
    if "TIMEOUT" in u or "DEADLINE" in u:
        return "응답 시간이 초과되었습니다. 잠시 후 다시 시도하세요."
    return "판독 중 오류가 발생했습니다. (오류 상세 참고)"


def analyze(raw_bytes: bytes, *, api_key: str, models: list,
            timeout_s: int = 45, retries: int = 2) -> dict:
    if not api_key:
        raise AIError("GEMINI_API_KEY가 설정되지 않았습니다.")
    if not models:
        raise AIError("사용할 모델이 지정되지 않았습니다. 사이드바 'AI 모델'에서 조회 후 선택하세요.")
    try:
        from google import genai
        from google.genai import types
    except ImportError as e:
        raise AIError("google-genai 패키지가 설치되어 있지 않습니다.") from e
    try:
        img = prepare_for_ai(raw_bytes)
    except Exception as e:
        raise AIError("이미지를 열 수 없습니다(손상 또는 미지원 형식).") from e

    client = genai.Client(api_key=api_key,
                          http_options=types.HttpOptions(timeout=timeout_s * 1000))
    errors = []
    for model in models:
        last = ""
        for i in range(retries + 1):
            try:
                resp = client.models.generate_content(
                    model=model, contents=[img, PROMPT],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json", temperature=0),
                )
                data = _extract_json(resp.text or "")
                if isinstance(data, list) and data:
                    data = data[0]
                if isinstance(data, dict):
                    return data
                last = "응답이 JSON 객체가 아닙니다."
            except Exception as e:
                last = f"{type(e).__name__}: {str(e)[:150]}"
                if _model_unavailable(last):
                    break
            if i < retries:
                time.sleep(1.5 * (i + 1))
        errors.append(f"[{model}] {last}")
    raise AIError(" / ".join(errors))
