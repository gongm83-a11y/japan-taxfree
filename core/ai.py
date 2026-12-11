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
  "items_summary": "구매 품목 한 줄 요약"
}
"""


def _extract_json(text: str):
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.DOTALL)
        return json.loads(m.group(0)) if m else None


def analyze(raw_bytes: bytes, *, api_key: str, model: str,
            timeout_s: int = 45, retries: int = 2) -> dict:
    if not api_key:
        raise AIError("GEMINI_API_KEY가 설정되지 않았습니다.")
    try:
        from google import genai
        from google.genai import types
    except ImportError as e:
        raise AIError("google-genai 패키지가 설치되어 있지 않습니다.") from e
    try:
        img = prepare_for_ai(raw_bytes)
    except Exception as e:
        raise AIError("이미지를 열 수 없습니다(손상 또는 미지원 형식).") from e

    # [버전확인] HttpOptions(timeout=밀리초) 및 GenerateContentConfig 인자명은 SDK 버전별 공식 문서로 확인
    client = genai.Client(api_key=api_key,
                          http_options=types.HttpOptions(timeout=timeout_s * 1000))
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
            last = f"{type(e).__name__}: {str(e)[:120]}"
        if i < retries:
            time.sleep(1.5 * (i + 1))
    raise AIError(last or "알 수 없는 오류")