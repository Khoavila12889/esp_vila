# -*- coding: utf-8 -*-
"""
Plugin: play_radio / stop_radio — nghe dai FM Viet Nam truc tiep tren mach.

Vi sao phai cat doan (segment): duong phat FILE cua xiaozhi
(audio_to_data_stream) dung pydub AudioSegment.from_file — no doc TOAN BO
file vao RAM roi moi phat, nen khong dua thang URL stream vo han duoc.
Plugin nay dung ffmpeg ghi stream dai thanh cac doan MP3 10 giay lien tiep
(data/radio/<kenh>/seg-*.mp3), mot feeder task day tung doan da ghi xong
vao conn.tts.tts_text_queue theo dung mau cua play_music_online.
Phat se tre hon truc tiep khoang 10-25 giay (chuyen binh thuong cua radio
online). Dung phat khi: phien ket thuc (stop_event), nguoi dung ngat loi
(client_abort), mo dai/bai khac (generation thay doi), hoac qua 2 gio.

Danh muc dai: chi gom cac dai da kiem chung stream chay that tu VPS.
VOH chua co vi CDN vnns.net chan IP ngoai Viet Nam (403 tu Sydney,
200 tu IP Viet Nam) — can relay qua may mail, chua lam.
"""
import asyncio
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import unicodedata
import uuid
from typing import TYPE_CHECKING

from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType, ContentType
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

RADIO_DIR = "/opt/xiaozhi-esp32-server/data/radio"
SEGMENT_SECONDS = 10
MAX_SESSION_SECONDS = 2 * 3600

# key -> (ten hien thi, url stream, cac cum tu nhan dien da chuan hoa)
STATIONS = {
    "vov1": (
        "VOV1",
        "https://audio-lss.vov.vn/live/vov1.m3u8",
        ["vov1", "vov 1"],
    ),
    "vov2": (
        "VOV2",
        "https://audio-lss.vov.vn/live/vov2.m3u8",
        ["vov2", "vov 2"],
    ),
    "vov3": (
        "VOV3",
        "https://audio-lss.vov.vn/live/vov3.m3u8",
        ["vov3", "vov 3"],
    ),
    "vov5": (
        "VOV5",
        "https://audio-lss.vov.vn/live/vov5.m3u8",
        ["vov5", "vov 5"],
    ),
    "gt_hn": (
        "VOV Giao thông Hà Nội",
        "https://play.vovgiaothong.vn/live/gthn/playlist.m3u8",
        ["giao thong ha noi", "gt ha noi", "gthn"],
    ),
    "gt_hcm": (
        "VOV Giao thông TP.HCM",
        "https://play.vovgiaothong.vn/live/gthcm/playlist.m3u8",
        ["giao thong ho chi minh", "giao thong sai gon", "giao thong tphcm",
         "giao thong tp hcm", "gt sai gon", "gthcm"],
    ),
}

STATION_LIST_TEXT = ", ".join(name for name, _, _ in STATIONS.values())


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D").lower()
    return re.sub(r"\s+", " ", s).strip()


def _resolve_station(query: str):
    q = _norm(query)
    if not q:
        return None
    # Giao thong phai xet truoc VOV thuong; dai cu the xet truoc mac dinh.
    if "giao thong" in q:
        if "ha noi" in q:
            return "gt_hn"
        return "gt_hcm"
    for key in ("vov1", "vov2", "vov3", "vov5"):
        name, _, aliases = STATIONS[key]
        if any(a in q for a in aliases):
            return key
    if "vov" in q:
        return "vov1"
    for key, (_, _, aliases) in STATIONS.items():
        if any(a in q for a in aliases):
            return key
    return None


def _log(conn, level, msg):
    try:
        getattr(conn.logger.bind(tag=TAG), level)(msg)
    except Exception:
        pass


def _kill_proc(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _stop_session(conn):
    state = getattr(conn, "_radio_state", None)
    if not state:
        return
    state["stop"] = True
    _kill_proc(state.get("proc"))
    conn._radio_state = None


def _send_file_sentence(conn, path):
    sid = uuid.uuid4().hex
    if True:  # [GF FIX] FIRST/LAST phai luon di kem cau cua plugin (intent he thong la function_call, khong phai intent_llm).
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sid,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sid,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.FILE,
            content_file=path,
        )
    )
    if True:  # [GF FIX] nhu tren.
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sid,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )


async def _feeder(conn, state):
    """Day cac doan MP3 da ghi xong vao hang doi phat, theo thu tu."""
    seg_dir = state["dir"]
    abort_at_start = bool(getattr(conn, "client_abort", False))
    next_idx = 0
    started = time.time()
    try:
        while not state.get("stop"):
            if time.time() - started > MAX_SESSION_SECONDS:
                _log(conn, "info", "Radio: het 2 gio, tu dung")
                break
            if getattr(conn, "stop_event", None) is not None and conn.stop_event.is_set():
                break
            if not abort_at_start and getattr(conn, "client_abort", False):
                _log(conn, "info", "Radio: nguoi dung ngat loi, dung phat")
                break
            proc = state.get("proc")
            # Tim doan ke tiep da ghi xong: doan N xong khi co doan N+1,
            # hoac kich thuoc doan N on dinh >= 1.5s.
            seg_path = os.path.join(seg_dir, f"seg-{next_idx:05d}.mp3")
            nxt_path = os.path.join(seg_dir, f"seg-{next_idx + 1:05d}.mp3")
            ready = False
            if os.path.exists(nxt_path):
                ready = True
            elif os.path.exists(seg_path):
                s1 = os.path.getsize(seg_path)
                if s1 > 0:
                    await asyncio.sleep(1.5)
                    if os.path.exists(seg_path) and os.path.getsize(seg_path) == s1:
                        ready = True
            if ready:
                _send_file_sentence(conn, seg_path)
                # Don dep: giu lai toi da 6 doan cu nhat chua phat xong
                old = os.path.join(seg_dir, f"seg-{next_idx - 6:05d}.mp3")
                if next_idx >= 6 and os.path.exists(old):
                    try:
                        os.remove(old)
                    except OSError:
                        pass
                next_idx += 1
                continue
            if proc is not None and proc.poll() is not None:
                _log(conn, "error", "Radio: ffmpeg da dung, het doan de phat")
                break
            await asyncio.sleep(0.7)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        _log(conn, "error", f"Radio feeder loi: {e}")
    finally:
        if getattr(conn, "_radio_state", None) is state:
            conn._radio_state = None
        _kill_proc(state.get("proc"))


play_radio_function_desc = {
    "type": "function",
    "function": {
        "name": "play_radio",
        "description": (
            "Mở một đài radio/FM Việt Nam phát trực tiếp. Dùng khi người dùng "
            "muốn nghe đài, nghe radio, nghe FM. Các đài hiện có: "
            + STATION_LIST_TEXT
            + ". Nếu người dùng chỉ nói 'nghe đài' hoặc 'mở radio' mà không nêu tên đài, mặc định mở VOV1."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "station": {
                    "type": "string",
                    "description": "Tên đài người dùng muốn nghe, ví dụ: VOV1, VOV3, VOV Giao thông TP.HCM, VOV Giao thông Hà Nội.",
                }
            },
            "required": ["station"],
        },
    },
}


@register_function("play_radio", play_radio_function_desc, ToolType.SYSTEM_CTL)
async def play_radio(conn: "ConnectionHandler", station: str = "VOV1", **kwargs):
    key = _resolve_station(station)
    if key is None:
        return ActionResponse(
            action=Action.REQLLM,
            result="Không có đài này trong danh mục",
            response=(
                f"Dạ, em chưa có đài {station} anh ơi. Hiện em mở được các đài: "
                + STATION_LIST_TEXT
                + ". Anh chọn một đài nhé."
            ),
        )

    name, url, _ = STATIONS[key]
    _stop_session(conn)

    seg_dir = os.path.join(RADIO_DIR, key)
    shutil.rmtree(seg_dir, ignore_errors=True)
    os.makedirs(seg_dir, exist_ok=True)

    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
        "-i", url,
        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k",
        "-f", "segment", "-segment_time", str(SEGMENT_SECONDS),
        "-reset_timestamps", "1",
        os.path.join(seg_dir, "seg-%05d.mp3"),
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as e:
        _log(conn, "error", f"Radio: khoi dong ffmpeg that bai: {e}")
        return ActionResponse(
            action=Action.RESPONSE,
            result="Không khởi động được bộ phát đài",
            response="Dạ, em mở đài bị lỗi rồi anh ơi, anh thử lại sau ít phút nhé.",
        )

    state = {"stop": False, "proc": proc, "dir": seg_dir, "station": key}
    conn._radio_state = state
    task = asyncio.create_task(_feeder(conn, state))
    state["task"] = task

    # Loi chao theo dung mau play_music_online
    text = f"Dạ, em mở đài {name} cho anh nghe. Đài trực tiếp nên chậm hơn sóng thật khoảng mười mấy giây anh nhé."
    conn.tts.store_tts_text(conn.sentence_id, text)
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=conn.sentence_id,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=conn.sentence_id,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.TEXT,
            content_detail=text,
        )
    )
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=conn.sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )
    _log(conn, "info", f"Dang phat dai: {name} -> {url}")
    return ActionResponse(
        action=Action.RECORD,
        result=f"Đã mở đài {name}",
        response=text,
    )


stop_radio_function_desc = {
    "type": "function",
    "function": {
        "name": "stop_radio",
        "description": "Tắt đài radio đang phát. Dùng khi người dùng nói tắt đài, dừng đài, không nghe đài nữa.",
        "parameters": {"type": "object", "properties": {}},
    },
}


@register_function("stop_radio", stop_radio_function_desc, ToolType.SYSTEM_CTL)
async def stop_radio(conn: "ConnectionHandler", **kwargs):
    had = getattr(conn, "_radio_state", None) is not None
    _stop_session(conn)
    text = "Dạ, em tắt đài rồi ạ." if had else "Dạ, hiện không có đài nào đang phát anh ơi."
    return ActionResponse(action=Action.RESPONSE, result="Đã tắt đài", response=text)
