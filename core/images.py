import base64
import io

from PIL import Image, ImageOps

_LANCZOS = getattr(Image, "Resampling", Image).LANCZOS


def prepare_for_ai(raw: bytes, max_side: int = 1800) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))  # 폰 사진 회전 보정
    img = img.convert("RGB")
    w, h = img.size
    scale = max_side / float(max(w, h))
    if scale < 1:
        img = img.resize((int(w * scale), int(h * scale)), _LANCZOS)
    return img


def make_thumb_b64(raw: bytes, limit: int = 45000) -> str:
    """셀 글자 수 한도(제 기억: 50,000자, 확인 필요) 안에 들어갈 때까지 줄인다. 실패 시 ''."""
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("L")
        for width, quality in ((720, 60), (560, 50), (420, 45), (320, 40)):
            im = img
            if img.width > width:
                im = img.resize((width, int(img.height * width / img.width)), _LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            if len(b64) <= limit:
                return b64
    except Exception:
        pass
    return ""