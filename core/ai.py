"""AI viết content & tạo ảnh: Google Gemini hoặc OpenAI (hoặc API tương thích OpenAI)."""
import base64
import os
import re
import time
import uuid

import requests

from . import db
from .log import redact


class AIError(Exception):
    pass


def _gemini(model, parts, want_image=False, aspect=None, retries=3):
    key = db.get("gemini_key")
    if not key:
        raise AIError("Chưa nhập Gemini API key (Cài đặt → AI). Lấy miễn phí tại aistudio.google.com/apikey")
    body = {"contents": [{"parts": parts}]}
    if want_image:
        body["generationConfig"] = {"responseModalities": ["TEXT", "IMAGE"]}
        if aspect:
            body["generationConfig"]["imageConfig"] = {"aspectRatio": aspect}
    for attempt in range(retries + 1):
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key}, json=body, timeout=180)
        except requests.RequestException as e:
            if attempt < retries:
                time.sleep(3 + attempt * 4)
                continue
            raise AIError(redact(f"Gemini lỗi mạng: {e}"))
        try:
            j = r.json() if r.content else {}
        except ValueError:
            j = {"error": {"message": r.text[:300]}}
        msg = (j.get("error") or {}).get("message", "") if isinstance(j, dict) else ""
        if r.status_code == 400 and aspect and "imageConfig" in body.get("generationConfig", {}) and (
                "imageconfig" in msg.lower() or "aspect" in msg.lower() or "unknown name" in msg.lower()):
            body["generationConfig"].pop("imageConfig", None)  # model cũ không hỗ trợ chọn tỉ lệ → tool tự cắt sau
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            time.sleep(_retry_delay(j, attempt))  # hết lượt/phút (gói miễn phí) hoặc Google quá tải → chờ rồi thử lại
            continue
        if r.status_code >= 400:
            if r.status_code == 429:
                raise AIError("Gemini báo hết hạn mức (429) – gói miễn phí giới hạn số ảnh/phút & /ngày. "
                              "Đợi ít phút, giảm số ảnh song song, hoặc bật thanh toán cho API key.")
            raise AIError(redact(f"Gemini lỗi: {msg or r.text[:300]}"))
        try:
            return j["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError):
            fb = (j.get("promptFeedback") or {}).get("blockReason") if isinstance(j, dict) else None
            raise AIError(f"Gemini không trả kết quả{' (bị chặn: ' + fb + ')' if fb else ' (có thể bị chặn nội dung)'}"
                          f": {str(j)[:200]}")
    raise AIError("Gemini không phản hồi")


def _retry_delay(j, attempt):
    """Đọc thời gian chờ Google gợi ý (RetryInfo.retryDelay "12s") – không có thì tăng dần."""
    try:
        for d in (j.get("error") or {}).get("details") or []:
            v = d.get("retryDelay")
            if v:
                return min(60, max(2, float(str(v).rstrip("s"))))
    except (AttributeError, ValueError, TypeError):
        pass
    return min(60, 6 * (attempt + 1))


def _imagen(model, prompt, aspect="1:1"):
    """Model Imagen (imagen-4.0-...) dùng endpoint :predict."""
    key = db.get("gemini_key")
    if not key:
        raise AIError("Chưa nhập Gemini API key (Cài đặt → AI)")
    body = {"instances": [{"prompt": prompt}], "parameters": {"sampleCount": 1, "aspectRatio": aspect or "1:1"}}
    for attempt in range(4):
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:predict",
                              headers={"x-goog-api-key": key}, json=body, timeout=180)
        except requests.RequestException as e:
            if attempt < 3:
                time.sleep(3 + attempt * 4)
                continue
            raise AIError(redact(f"Imagen lỗi mạng: {e}"))
        j = r.json() if r.content else {}
        if r.status_code in (429, 500, 503) and attempt < 3:
            time.sleep(_retry_delay(j, attempt))
            continue
        if r.status_code >= 400:
            raise AIError(redact(f"Imagen lỗi: {(j.get('error') or {}).get('message', r.text[:300])}"))
        for p in j.get("predictions") or []:
            if p.get("bytesBase64Encoded"):
                return base64.b64decode(p["bytesBase64Encoded"])
        raise AIError("Imagen không trả ảnh (có thể bị bộ lọc an toàn chặn mô tả)")
    raise AIError("Imagen không phản hồi")


def _openai(path, payload):
    key = db.get("openai_key")
    if not key:
        raise AIError("Chưa nhập OpenAI API key (Cài đặt → AI)")
    base = (db.get("openai_base") or "https://api.openai.com/v1").rstrip("/")
    try:
        r = requests.post(f"{base}/{path}", json=payload, timeout=240, headers={"Authorization": f"Bearer {key}"})
    except requests.RequestException as e:
        raise AIError(redact(f"OpenAI lỗi mạng: {e}"))
    j = r.json() if r.content else {}
    if r.status_code >= 400:
        raise AIError(redact(f"OpenAI lỗi: {j.get('error', {}).get('message', r.text[:300])}"))
    return j


def text(prompt, system="Bạn là chuyên gia viết content mạng xã hội tiếng Việt."):
    if db.get("ai_provider") == "openai":
        j = _openai("chat/completions", {"model": db.get("openai_model"), "temperature": 0.9, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        return j["choices"][0]["message"]["content"].strip()
    parts = _gemini(db.get("gemini_model"), [{"text": system + "\n\n" + prompt}])
    return "".join(p.get("text", "") for p in parts).strip()


RATIO = {"vuông 1:1": "1:1", "ngang 16:9": "16:9", "dọc 4:5": "4:5", "bìa 21:9": "21:9", "dọc 9:16": "9:16"}


def image(prompt, ratio_hint="vuông 1:1", out_dir=None, aspect=None):
    """Trả về đường dẫn file ảnh PNG đã lưu. aspect: '1:1', '16:9', '21:9', '4:5'… (mặc định theo ratio_hint)."""
    aspect = aspect or RATIO.get(ratio_hint, "1:1")
    out_dir = out_dir or db.AI_IMG
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.png")
    if db.get("ai_provider") == "openai":
        size = {"1:1": "1024x1024", "16:9": "1536x1024", "21:9": "1536x1024", "4:5": "1024x1536", "9:16": "1024x1536"}
        j = _openai("images/generations", {"model": db.get("openai_image_model"), "prompt": prompt,
                                           "size": size.get(aspect, "1024x1024"), "n": 1})
        d = j["data"][0]
        if d.get("b64_json"):
            raw = base64.b64decode(d["b64_json"])
        else:
            raw = requests.get(d["url"], timeout=120).content
    else:
        model = db.get("gemini_image_model") or "gemini-2.5-flash-image"
        if model.startswith("imagen"):
            raw = _imagen(model, prompt, aspect)
        else:
            parts = _gemini(model, [{"text": f"Generate one high-quality image, aspect ratio {aspect}, "
                                              f"no text, no letters, no watermark, no logo text. {prompt}"}],
                            want_image=True, aspect=aspect)
            raw = None
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    raw = base64.b64decode(inline["data"])
                    break
            if raw is None:
                txt = " ".join(p.get("text", "") for p in parts)[:160]
                raise AIError("Model Gemini không trả ảnh" + (f" ({txt})" if txt else "") +
                              ". Kiểm tra tên model tạo ảnh trong Cài đặt (VD: gemini-2.5-flash-image).")
    with open(out, "wb") as f:
        f.write(raw)
    return out


STYLE = {
    "ban_hang": "giọng bán hàng thân thiện, có kêu gọi hành động (inbox/comment), nêu lợi ích rõ ràng",
    "chia_se": "giọng chia sẻ kinh nghiệm, gần gũi, hữu ích",
    "hai_huoc": "giọng hài hước, bắt trend, ngắn gọn",
    "chuyen_gia": "giọng chuyên gia, đáng tin cậy, có số liệu/mẹo cụ thể",
}


def write_post(topic, style="ban_hang", length="vừa (80-150 chữ)", hashtags=True, extra=""):
    p = (f"Viết 1 bài đăng Facebook/Instagram về chủ đề: {topic}.\n"
         f"Phong cách: {STYLE.get(style, style)}. Độ dài: {length}.\n"
         "Chuẩn SEO mạng xã hội: câu mở đầu gây chú ý, chèn từ khoá chính tự nhiên, xuống dòng dễ đọc, dùng emoji vừa phải.\n"
         + ("Cuối bài thêm 3-6 hashtag liên quan.\n" if hashtags else "Không dùng hashtag.\n")
         + (f"Yêu cầu thêm: {extra}\n" if extra else "")
         + "Chỉ trả về nội dung bài đăng, không giải thích, không dùng markdown (**).")
    return clean(text(p))


def image_prompt_for(post_text):
    return text("Viết 1 câu mô tả ảnh minh hoạ (bằng tiếng Anh, tối đa 40 từ, không có chữ trong ảnh) "
                f"phù hợp với bài đăng sau. Chỉ trả về câu mô tả:\n\n{post_text[:1200]}")


def write_bio(page_name, category="", keyword="", n_chars=100, kind="bio", tone=""):
    """kind='bio': tiểu sử ngắn (phần Giới thiệu hiện ngay dưới tên Page – Facebook giới hạn ~101 ký tự).
    kind='desc': mô tả chi tiết (phần Thông tin → Mô tả), dài hơn, nhiều từ khoá hơn."""
    what = ("1 câu tiểu sử ngắn gọn, ấn tượng (phần Giới thiệu hiện dưới tên Fanpage)" if kind == "bio"
            else "1 đoạn mô tả chi tiết về Fanpage (giới thiệu, sản phẩm/dịch vụ, lý do nên theo dõi)")
    t = text(f"Viết {what} cho Fanpage tên '{page_name}'"
             f"{', lĩnh vực ' + category if category else ''}{', từ khoá chính: ' + keyword if keyword else ''}."
             f"{' Giọng văn: ' + tone + '.' if tone else ''} "
             f"BẮT BUỘC tối đa {n_chars} ký tự (tính cả dấu cách). Chèn từ khoá tự nhiên, không hashtag, "
             "không số điện thoại/link bịa, không ngoặc kép, không markdown. Chỉ trả về nội dung.")
    return fit(clean(t), n_chars)


def fit(s, n):
    """Cắt gọn theo ranh giới từ để không vượt giới hạn ký tự của Facebook."""
    s = re.sub(r"\s+", " ", s or "").strip()
    if len(s) <= n:
        return s
    cut = s[:n]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > n * 0.6 else cut).rstrip(" ,;:-–")


def comment_variants(context, n=10):
    t = text(f"Viết {n} bình luận ngắn (5-20 chữ), tự nhiên, khác nhau, tiếng Việt, cho bài đăng: {context}. "
             "Mỗi bình luận 1 dòng, không đánh số.")
    return [clean(l).lstrip("-•0123456789. ") for l in t.splitlines() if l.strip()][:n]


def clean(s):
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s or "")
    return s.strip().strip('"').strip()
