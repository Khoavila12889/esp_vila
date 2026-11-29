# -*- coding: utf-8 -*-
"""
Plugin: library — thu vien mau truyen / tho / van doc nguyen van.

Nguoi dung import noi dung vao Panel (dan text hoac dan URL), luu tai
data/library.json. Plugin nay cho LLM hai cong cu:
  - list_library: liet ke cac muc dang co trong thu vien.
  - read_library_item: doc NGUYEN VAN mot muc — noi dung duoc day thang
    vao conn.tts.tts_text_queue thanh tung doan TEXT (theo dung mau
    play_radio), KHONG qua LLM bien tap, nen bot doc dung tung chu.
File library.json duoc doc lai moi lan goi -> Panel them/xoa xong la
bot thay ngay, khong can khoi dong lai server.
Dung doc khi: phien ket thuc (stop_event), nguoi dung ngat loi
(client_abort), hoac doc muc khac (generation thay doi).
"""
import asyncio
import hashlib
import json
import os
import re
import time
import unicodedata
import uuid
from typing import TYPE_CHECKING

from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType, ContentType
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

LIBRARY_FILE = "/opt/xiaozhi-esp32-server/data/library.json"
CONFIG_FILE = "/opt/xiaozhi-esp32-server/data/.config.yaml"
CHUNK_CHARS = 400

# [GF] Tien tong hop song song: render MP3 tung doan bang nhieu luong,
# cache tren dia de lan doc sau phat ngay. Phat bang FILE DTO.
AUDIO_CACHE_DIR = "/opt/xiaozhi-esp32-server/data/library_audio"
RENDER_WORKERS = 4
CACHE_MAX_BYTES = 100 * 1024 * 1024
TYPE_LABELS = {
    "truyen": "Truyện",
    "tho": "Thơ",
    "van": "Bài viết",
    "khac": "Văn bản",
}


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D").lower()
    return re.sub(r"\s+", " ", s).strip()


def _log(conn, level, msg):
    try:
        getattr(conn.logger.bind(tag=TAG), level)(msg)
    except Exception:
        pass


def _load_items():
    try:
        with open(LIBRARY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("items", []) if isinstance(data, dict) else data
        return [it for it in items if it.get("title") and it.get("content")]
    except Exception:
        return []


def _catalog_text(items):
    if not items:
        return "Thư viện đang trống, chưa có mẫu nào. Anh nhập thêm trong Panel nhé."
    lines = []
    for i, it in enumerate(items, 1):
        label = TYPE_LABELS.get(it.get("type", "khac"), "Văn bản")
        lines.append(f"{i}. [{label}] {it['title']} ({len(it['content'])} ký tự)")
    return "Thư viện hiện có:\n" + "\n".join(lines)


def _resolve_item(items, query):
    q = _norm(query)
    if not q:
        return None
    best, best_score = None, 0.0
    for it in items:
        t = _norm(it["title"])
        if t == q:
            return it
        score = 0.0
        if q in t:
            score = 0.9
        elif t in q:
            score = 0.85
        else:
            qt = set(q.split())
            tt = set(t.split())
            if qt and tt:
                score = len(qt & tt) / max(len(qt), 1) * 0.7
        if score > best_score:
            best, best_score = it, score
    return best if best_score >= 0.5 else None


def _last_user_text(conn):
    """Cau noi gan nhat cua nguoi dung (tu dialogue cua phien)."""
    try:
        dlg = getattr(conn, "dialogue", None)
        msgs = getattr(dlg, "dialogue", []) if dlg is not None else []
        for m in reversed(msgs):
            if getattr(m, "role", "") == "user" and getattr(m, "content", ""):
                return str(m.content)
    except Exception:
        pass
    return ""


def _chunks(content: str):
    """Cat noi dung thanh cac doan <= CHUNK_CHARS ky tu, uu tien cat theo doan van / cau."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if len(p) > CHUNK_CHARS:
            if cur:
                out.append(cur)
                cur = ""
            # Doan qua dai: cat theo cau
            sents = re.split(r"(?<=[.!?…])\s+", p)
            for s in sents:
                if len(cur) + len(s) + 1 <= CHUNK_CHARS:
                    cur = (cur + " " + s).strip()
                else:
                    if cur:
                        out.append(cur)
                    cur = s
            continue
        if len(cur) + len(p) + 2 <= CHUNK_CHARS:
            cur = (cur + "\n" + p).strip() if cur else p
        else:
            if cur:
                out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return out


def _send_text_sentence(conn, text):
    sid = uuid.uuid4().hex
    if True:  # [GF FIX] FIRST/LAST phai luon di kem cau cua plugin: intent cua he thong la function_call, khong phai intent_llm - gate cu lam cau khong bao gio duoc tong hop.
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
            content_type=ContentType.TEXT,
            content_detail=text,
        )
    )
    if True:  # [GF FIX] FIRST/LAST phai luon di kem cau cua plugin: intent cua he thong la function_call, khong phai intent_llm - gate cu lam cau khong bao gio duoc tong hop.
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=sid,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )


def _announce(conn, text):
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


def _send_file_sentence(conn, path):
    sid = uuid.uuid4().hex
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
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=sid,
            sentence_type=SentenceType.LAST,
            content_type=ContentType.ACTION,
        )
    )


def _item_tts(item):
    """Block TTS rieng cua muc (Panel gan giong rieng) -> dict, hoac None."""
    prov = (item or {}).get("tts_provider", "")
    if not prov:
        return None
    try:
        import yaml

        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        blk = (cfg.get("TTS", {}) or {}).get(prov)
        if not isinstance(blk, dict) or blk.get("type") != "openai":
            return None
        out = dict(blk)
        if item.get("tts_voice"):
            out["voice"] = item["tts_voice"]
        return out
    except Exception:
        return None


def _http_tts(blk, text, path):
    """Goi thang endpoint OpenAI-compat cua block TTS, ghi file audio."""
    import urllib.request

    payload = {"model": blk.get("model"), "input": text,
               "voice": blk.get("voice"),
               "response_format": blk.get("format") or "mp3"}
    try:
        payload["speed"] = float(blk.get("speed", 1))
    except Exception:
        pass
    req = urllib.request.Request(
        blk.get("api_url"), data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer %s" % blk.get("api_key", "")})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = r.read()
    with open(path, "wb") as f:
        f.write(data)


def _cache_key(conn, item):
    ov = _item_tts(item)
    if ov:
        raw = ov.get("speed", ov.get("speech_rate", ""))
        try:
            speed = str(float(raw))
        except Exception:
            speed = str(raw)
        h = hashlib.sha256()
        h.update(("%s|%s|%s|" % (ov.get("model", "?"), ov.get("voice", "?"), speed)).encode("utf-8"))
        h.update(item.get("content", "").encode("utf-8"))
        return h.hexdigest()[:16]
    tts = getattr(conn, "tts", None)
    voice = getattr(tts, "voice", "?")
    model = getattr(tts, "model", type(tts).__name__ if tts else "?")
    speed = getattr(tts, "speed", getattr(tts, "speech_rate", ""))
    h = hashlib.sha256()
    h.update(f"{model}|{voice}|{speed}|".encode("utf-8"))
    h.update(item.get("content", "").encode("utf-8"))
    return h.hexdigest()[:16]


def _prune_cache():
    try:
        total = 0
        dirs = []
        for root, _sub, files in os.walk(AUDIO_CACHE_DIR):
            for f in files:
                fp = os.path.join(root, f)
                total += os.path.getsize(fp)
                dirs.append((os.path.getmtime(fp), root))
        if total <= CACHE_MAX_BYTES:
            return
        for _mt, d in sorted(set(dirs)):
            if total <= CACHE_MAX_BYTES:
                break
            for f in os.listdir(d):
                total -= os.path.getsize(os.path.join(d, f))
                os.remove(os.path.join(d, f))
    except Exception:
        pass


def _render_tasks(conn, item, chunks, key):
    d = os.path.join(AUDIO_CACHE_DIR, item["id"], key)
    os.makedirs(d, exist_ok=True)
    sem = asyncio.Semaphore(RENDER_WORKERS)

    def _duration_s(fp):
        try:
            from pydub import AudioSegment

            return len(AudioSegment.from_file(fp)) / 1000.0
        except Exception:
            return 20.0

    async def one(i, text):
        path = os.path.join(d, f"chunk-{i:03d}.ogg")
        if os.path.exists(path) and os.path.getsize(path) > 1024:
            return path, await asyncio.to_thread(_duration_s, path)
        ov = _item_tts(item)
        ext = (ov.get("format") or "mp3") if ov else "mp3"
        tmp = os.path.join(d, f"chunk-{i:03d}.tmp.{ext}")

        def _run():
            if ov:
                _http_tts(ov, text, tmp)
            else:
                asyncio.run(conn.tts.text_to_speak(text, tmp))

        def _transcode():
            # Nen Opus 24kbps / 16kHz / mono - dung dinh dang mach phat,
            # nho hon MP3 ~3-4 lan, server giai ma nhe hon khi phat lai.
            import subprocess

            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-i", tmp, "-vn", "-c:a", "libopus",
                 "-b:a", "24k", "-ar", "16000", "-ac", "1", path],
                capture_output=True, timeout=60,
            )
            return r.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 1024

        async with sem:
            await asyncio.to_thread(_run)
            if not (os.path.exists(tmp) and os.path.getsize(tmp) > 1024):
                raise RuntimeError("render failed")
            try:
                if await asyncio.to_thread(_transcode):
                    os.remove(tmp)
                    return path, await asyncio.to_thread(_duration_s, path)
            except Exception:
                pass
        # Fallback: giu file goc neu nen loi
        mp3 = os.path.join(d, f"chunk-{i:03d}.{ext}")
        os.replace(tmp, mp3)
        return mp3, await asyncio.to_thread(_duration_s, mp3)

    return [asyncio.create_task(one(i, t)) for i, t in enumerate(chunks)]


async def _play_files_feeder(conn, state, tasks):
    """Cho render tung doan theo thu tu va day FILE vao hang doi phat.
    Render chay song song 4 luong nen hang doi am thanh luon di truoc.
    Loi render o doan nao thi doan do fallback sang TEXT."""
    chunks = state["chunks"]
    abort_at_start = bool(getattr(conn, "client_abort", False))
    try:
        for i, t in enumerate(tasks):
            if state.get("stop"):
                break
            if getattr(conn, "stop_event", None) is not None and conn.stop_event.is_set():
                break
            if not abort_at_start and getattr(conn, "client_abort", False):
                _log(conn, "info", "Thu vien: nguoi dung ngat loi, dung doc")
                break
            if getattr(conn, "_library_state", None) is not state:
                break
            dur = 0.0
            try:
                path, dur = await t
                _send_file_sentence(conn, path)
            except Exception as e:
                _log(conn, "error", f"Thu vien: render doan {i} loi ({e}), fallback TEXT")
                _send_text_sentence(conn, chunks[i])
            state["sent"] = i + 1
            # [GF PACING] Chi day doan ke khi doan nay sap phat xong.
            # Neu day het cung luc, thread TTS chay truoc qua xa, conn.sentence_id
            # nhay toi doan cuoi va thread phat vut bo gan het cac doan truoc.
            if i < len(tasks) - 1 and not state.get("stop"):
                await asyncio.sleep(max(1.5, dur - 5.0))
    except asyncio.CancelledError:
        pass
    except Exception as e:
        _log(conn, "error", f"Thu vien file-feeder loi: {e}")
    finally:
        if getattr(conn, "_library_state", None) is state:
            conn._library_state = None


async def _read_feeder(conn, state):
    """Day tung doan van vao hang doi phat; dung khi ngat loi / het phien."""
    chunks = state["chunks"]
    abort_at_start = bool(getattr(conn, "client_abort", False))
    try:
        for i, ch in enumerate(chunks):
            if state.get("stop"):
                break
            if getattr(conn, "stop_event", None) is not None and conn.stop_event.is_set():
                break
            if not abort_at_start and getattr(conn, "client_abort", False):
                _log(conn, "info", "Thu vien: nguoi dung ngat loi, dung doc")
                break
            if getattr(conn, "_library_state", None) is not state:
                break
            _send_text_sentence(conn, ch)
            state["sent"] = i + 1
            # Nhip day vua phai de hang doi TTS khong tran qua dai
            await asyncio.sleep(0.3)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        _log(conn, "error", f"Thu vien feeder loi: {e}")
    finally:
        if getattr(conn, "_library_state", None) is state:
            conn._library_state = None


list_library_function_desc = {
    "type": "function",
    "function": {
        "name": "list_library",
        "description": (
            "Liệt kê các mẫu truyện, thơ, bài viết đang có trong THƯ VIỆN của người dùng "
            "(nội dung do người dùng nhập sẵn trong Panel). Dùng khi người dùng hỏi thư viện "
            "có gì, có truyện/thơ nào, hoặc muốn chọn một bài để nghe."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


@register_function("list_library", list_library_function_desc, ToolType.SYSTEM_CTL)
async def list_library(conn: "ConnectionHandler", **kwargs):
    items = _load_items()
    return ActionResponse(
        action=Action.REQLLM,
        result=_catalog_text(items),
        response=None,
    )


read_library_function_desc = {
    "type": "function",
    "function": {
        "name": "read_library_item",
        "description": (
            "Đọc NGUYÊN VĂN một mẫu trong THƯ VIỆN (truyện, thơ, bài viết đã nhập sẵn). "
            "Dùng khi người dùng bảo đọc/kể một bài CÓ TÊN cụ thể và bài đó thuộc thư viện, "
            "ví dụ 'đọc truyện Tấm Cám', 'đọc bài thơ Qua Đèo Ngang trong thư viện'. "
            "Khác với kể chuyện tự do: công cụ này phát đúng từng chữ của bản đã lưu."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Tên truyện / bài thơ / bài viết người dùng muốn nghe. BẮT BUỘC truyền đúng tên này, không được để trống.",
                }
            },
            "required": ["title"],
        },
    },
}


@register_function("read_library_item", read_library_function_desc, ToolType.SYSTEM_CTL)
async def read_library_item(conn: "ConnectionHandler", title: str = "", **kwargs):
    items = _load_items()
    if not items:
        return ActionResponse(
            action=Action.RESPONSE,
            result="Thư viện trống",
            response="Dạ, thư viện đang trống anh ơi. Anh nhập truyện hoặc thơ trong Panel trước nhé.",
        )
    item = None
    # LLM doi khi quen truyen title (chi gui 'reason'): cuu bang cach khop
    # lan luot title -> reason -> nguyen van cau noi cua nguoi dung.
    for cand in (title, str(kwargs.get("reason") or ""), _last_user_text(conn)):
        if cand:
            item = _resolve_item(items, cand)
            if item is not None:
                break
    if item is None:
        return ActionResponse(
            action=Action.REQLLM,
            result="Không tìm thấy mục khớp trong thư viện.\n" + _catalog_text(items),
            response=None,
        )

    # Dung buoi doc truoc (neu co)
    old = getattr(conn, "_library_state", None)
    if old:
        old["stop"] = True

    label = TYPE_LABELS.get(item.get("type", "khac"), "Văn bản")
    chunks = _chunks(item["content"])
    announce = f"Dạ, em đọc {label.lower()} {item['title']} trong thư viện cho anh nghe nhé."
    _announce(conn, announce)

    state = {"stop": False, "chunks": chunks, "sent": 0, "title": item["title"]}
    conn._library_state = state
    _prune_cache()
    tasks = _render_tasks(conn, item, chunks, _cache_key(conn, item))
    task = asyncio.create_task(_play_files_feeder(conn, state, tasks))
    state["task"] = task
    _log(conn, "info", f"Thu vien: doc '{item['title']}' ({len(chunks)} doan, {len(item['content'])} ky tu)")
    return ActionResponse(
        action=Action.RECORD,
        result=f"Đang đọc nguyên văn '{item['title']}' ({len(chunks)} đoạn)",
        response=announce,
    )
