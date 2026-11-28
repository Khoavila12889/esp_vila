# -*- coding: utf-8 -*-
"""
Plugin: set_speaking_speed — chinh toc do doc TTS ngay trong phien.

Nguoi dung noi "doc cham hon mot chut" / "doc nhanh hon" / "doc binh
thuong" -> LLM goi cong cu nay. Nguyen ly: provider TTS cua phien
(conn.tts) doc toc do tu thuoc tinh cua chinh no o moi cau tong hop:
  - EdgeTTS:  self.speech_rate (phan tram) + self.edge_rate ("-10%")
  - OpenAI-type (GoogleTTS / VieNeu / VieNeuCloud): self.speed (0.5 - 1.5)
Sua thuoc tinh tren conn.tts la cac cau tiep theo cham/nhanh ngay,
khong can khoi dong lai. Het phien thi ve mac dinh trong config.
"""
from typing import TYPE_CHECKING

from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

EDGE_STEP = 10
EDGE_MIN, EDGE_MAX = -50, 50
SPEED_STEP = 0.1
SPEED_MIN, SPEED_MAX = 0.5, 1.5


def _log(conn, level, msg):
    try:
        getattr(conn.logger.bind(tag=TAG), level)(msg)
    except Exception:
        pass


def _current_label(tts):
    if hasattr(tts, "speech_rate"):
        v = int(getattr(tts, "speech_rate", 0) or 0)
        return "chậm hơn %d%%" % abs(v) if v < 0 else ("nhanh hơn %d%%" % v if v > 0 else "bình thường")
    if hasattr(tts, "speed"):
        v = float(getattr(tts, "speed", 1.0) or 1.0)
        return "x%.1f" % v
    return ""


set_speaking_speed_function_desc = {
    "type": "function",
    "function": {
        "name": "set_speaking_speed",
        "description": (
            "Chỉnh tốc độ giọng đọc của chính bạn ngay lập tức. Dùng khi người dùng "
            "bảo đọc/nói chậm lại, chậm hơn một chút, đọc nhanh lên, nhanh hơn, hoặc "
            "đọc tốc độ bình thường. Mỗi lần gọi là nhích một nấc (10%)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {
                    "type": "string",
                    "enum": ["slower", "faster", "normal"],
                    "description": "slower = chậm hơn một chút, faster = nhanh hơn một chút, normal = về tốc độ bình thường.",
                }
            },
            "required": ["direction"],
        },
    },
}


@register_function("set_speaking_speed", set_speaking_speed_function_desc, ToolType.SYSTEM_CTL)
async def set_speaking_speed(conn: "ConnectionHandler", direction: str = "normal", **kwargs):
    tts = getattr(conn, "tts", None)
    if tts is None:
        return ActionResponse(action=Action.RESPONSE, result="Không có TTS",
                              response="Dạ, em chưa chỉnh được tốc độ lúc này anh ơi.")
    d = str(direction or "normal").lower()
    if hasattr(tts, "speech_rate"):
        cur = int(getattr(tts, "speech_rate", 0) or 0)
        if d == "slower":
            new = max(EDGE_MIN, cur - EDGE_STEP)
        elif d == "faster":
            new = min(EDGE_MAX, cur + EDGE_STEP)
        else:
            new = 0
        tts.speech_rate = new
        tts.edge_rate = "%+d%%" % new
        _log(conn, "info", f"Toc do EdgeTTS: {cur}% -> {new}%")
        if new == cur and d != "normal":
            text = "Dạ, tốc độ đang ở mức %s rồi, em không chỉnh thêm được nữa anh nhé." % _current_label(tts)
        elif new < 0:
            text = "Dạ, em đọc chậm hơn một chút rồi ạ (chậm hơn %d phần trăm)." % abs(new)
        elif new > 0:
            text = "Dạ, em đọc nhanh hơn một chút rồi ạ (nhanh hơn %d phần trăm)." % new
        else:
            text = "Dạ, em về tốc độ đọc bình thường rồi ạ."
        return ActionResponse(action=Action.RESPONSE, result=f"Tốc độ đọc: {new}%", response=text)
    if hasattr(tts, "speed"):
        cur = float(getattr(tts, "speed", 1.0) or 1.0)
        if d == "slower":
            new = max(SPEED_MIN, round(cur - SPEED_STEP, 2))
        elif d == "faster":
            new = min(SPEED_MAX, round(cur + SPEED_STEP, 2))
        else:
            new = 1.0
        tts.speed = new
        _log(conn, "info", f"Toc do TTS: {cur} -> {new}")
        if new == cur and d != "normal":
            text = "Dạ, tốc độ đang ở mức tối đa theo hướng đó rồi anh nhé."
        elif new < 1.0:
            text = "Dạ, em đọc chậm hơn một chút rồi ạ."
        elif new > 1.0:
            text = "Dạ, em đọc nhanh hơn một chút rồi ạ."
        else:
            text = "Dạ, em về tốc độ đọc bình thường rồi ạ."
        return ActionResponse(action=Action.RESPONSE, result=f"Tốc độ đọc: x{new}", response=text)
    return ActionResponse(action=Action.RESPONSE, result="TTS không hỗ trợ chỉnh tốc độ",
                          response="Dạ, giọng đọc hiện tại không hỗ trợ chỉnh tốc độ anh ơi.")
