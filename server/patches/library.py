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
[GF LIVE-TTS] Doc truyen di thang qua pipeline TTS live cua phien
(tung doan TEXT vao tts_text_queue, provider dang chon tong hop +
stream Opus nhu cau tra loi chat) - KHONG render MP3, khong dung
endpoint render cua gateway nua. Tao MP3 tai ve van la viec cua
Panel, khong nam tren duong doc nay.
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
RENDER_WORKERS = 2
# [GF LIVE-TTS] Nhịp noi do duoc tu cac doan da render cua chinh thu
# vien (Thuy Hu: 18.594 ky tu = 1.131 giay audio -> ~16,4 ky tu/giay).
# Feeder doc truyen uoc luong thoi luong noi cua doan bang hang so nay
# (chia cho toc do doc hien tai cua phien) de day doan ke dung luc.
SPEAK_CHARS_PER_SEC = 16.0
# [GF READ-SPEED] Doc truyen (thu vien local + chuong online) doc CHAM
# hon noi chuyen binh thuong: feeder dat toc do TTS cua phien xuong
# READ_SPEED khi bat dau doc va tra lai toc do truoc do khi buoi doc
# ket thuc (xem _apply_read_speed / _restore_read_speed). Noi chuyen
# ngoai buoi doc giu nguyen toc do mac dinh cua phien. Muon chinh toc
# do doc thi doi hang so READ_SPEED nay.
READ_SPEED = 0.9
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
    if hasattr(conn, "_sync_live_config"):
        conn._sync_live_config(initial=False)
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
    if hasattr(conn, "_sync_live_config"):
        conn._sync_live_config(initial=False)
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
            if hasattr(conn, "_sync_live_config"):
                conn._sync_live_config(initial=False)
            if ov:
                _http_tts(ov, text, tmp)
            else:
                asyncio.run(conn.tts.text_to_speak(text, tmp))

        def _transcode():
            # [GF VOICE-FMT] Chuan am thanh GIONG NOI cua user: Opus 20kbps /
            # 16kHz / mono / application voip trong .ogg (chi NHAC moi dung
            # MP3). Dung cong thuc: ffmpeg -i input -c:a libopus -b:a 20k
            # -ac 1 -ar 16000 -application voip output.ogg
            import subprocess

            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-i", tmp, "-vn", "-c:a", "libopus",
                 "-b:a", "20k", "-ac", "1", "-ar", "16000",
                 "-application", "voip", path],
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
        # [GF ANTI-OVERLAP] Feeder dung (het bai / ngat loi / bi thay the)
        # thi huy luon cac render task con treo, tranh chay ngam phi TTS.
        for t in tasks:
            try:
                t.cancel()
            except Exception:
                pass
        if getattr(conn, "_library_state", None) is state:
            conn._library_state = None


def _estimate_speak_seconds(conn, text):
    """Uoc luong thoi gian noi cua mot doan TEXT qua TTS live, theo
    SPEAK_CHARS_PER_SEC va toc do doc hien tai cua phien (conn.tts.speed
    neu co). Dung de giu nhip feeder nhu file-feeder truoc day."""
    speed = 1.0
    tts = getattr(conn, "tts", None)
    for attr in ("speed", "speech_rate"):
        v = getattr(tts, attr, None)
        if v:
            try:
                speed = float(v)
                break
            except Exception:
                pass
    if speed <= 0:
        speed = 1.0
    return len(text) / (SPEAK_CHARS_PER_SEC * speed)


def _read_speed_attr(tts):
    for a in ("speed", "speech_rate"):
        if hasattr(tts, a):
            return a
    return None


def _apply_read_speed(conn):
    """[GF READ-SPEED] Dat toc do TTS cua phien xuong READ_SPEED cho
    buoi doc. Toc do truoc buoi doc luu o tts._read_prev_speed (attr
    RIENG cua duong doc - khong dung chung _vi_prev_speed cua
    vietnamese_practice hay attr cua english_practice). Chi luu lan
    dau: neu buoi doc moi thay buoi doc cu khi toc do dang la
    READ_SPEED thi giu nguyen gia tri goc da luu."""
    tts = getattr(conn, "tts", None)
    if tts is None:
        return
    try:
        attr = _read_speed_attr(tts)
        if attr is None:
            return
        if not hasattr(tts, "_read_prev_speed"):
            cur = getattr(tts, attr, None)
            tts._read_prev_speed = float(cur) if cur else 1.0
        setattr(tts, attr, READ_SPEED)
        _log(conn, "info",
             f"Thu vien: bat dau doc - toc do TTS {READ_SPEED} "
             f"(truoc buoi doc: {tts._read_prev_speed})")
    except Exception:
        pass


def _restore_read_speed(conn):
    """[GF READ-SPEED] Tra lai toc do noi chuyen truoc buoi doc."""
    tts = getattr(conn, "tts", None)
    if tts is None:
        return
    try:
        if hasattr(tts, "_read_prev_speed"):
            prev = tts._read_prev_speed
            delattr(tts, "_read_prev_speed")
            attr = _read_speed_attr(tts)
            if attr is not None:
                setattr(tts, attr, prev)
            _log(conn, "info",
                 f"Thu vien: buoi doc ket thuc - tra toc do TTS {prev}")
    except Exception:
        pass


async def _read_feeder(conn, state):
    """[GF LIVE-TTS] Day tung doan TEXT vao pipeline TTS live cua phien;
    dung khi ngat loi / het phien. Nhip day theo thoi luong noi uoc
    luong (chi day doan ke khi doan nay sap phat xong) - neu day het
    cung luc, thread TTS chay truoc qua xa, conn.sentence_id nhay toi
    doan cuoi va thread phat vut bo gan het cac doan truoc (bai hoc tu
    [GF PACING] cua file-feeder)."""
    abort_at_start = bool(getattr(conn, "client_abort", False))
    _apply_read_speed(conn)
    def _halted():
        if state.get("stop"):
            return True
        if getattr(conn, "stop_event", None) is not None and conn.stop_event.is_set():
            return True
        if not abort_at_start and getattr(conn, "client_abort", False):
            _log(conn, "info", "Thu vien: nguoi dung ngat loi, dung doc")
            return True
        return getattr(conn, "_library_state", None) is not state
    try:
        # [GF CONTINUOUS 2027-01-01] Doc LIEN TUC: het chuong tu nap
        # chuong ke, het truyen moi dung. Truoc day feeder chi doc dung
        # mot chuong roi ket thuc, nguoi dung phai noi 'doc tiep' tung
        # chuong - doc mot hoi la dung.
        while True:
            chunks = state["chunks"]
            for i, ch in enumerate(chunks):
                if _halted():
                    return
                _send_text_sentence(conn, ch)
                state["sent"] = i + 1
                if i < len(chunks) - 1 and not state.get("stop"):
                    await asyncio.sleep(max(1.5, _estimate_speak_seconds(conn, ch) - 5.0))
            _save_position(state)
            on = state.get("online") or {}
            chs = on.get("chapters") or []
            idx = on.get("chapter_index", -1)
            if _halted() or not chs or idx + 1 >= len(chs):
                if chs and idx + 1 >= len(chs) and not _halted():
                    _announce(conn, f"Dạ, hết truyện {state.get('story_title') or ''} rồi anh.")
                    _log(conn, "info", "Thu vien: doc het truyen, dung")
                return
            nxt = chs[idx + 1]
            # Cho doan cuoi phat gan xong roi moi sang chuong ke
            await asyncio.sleep(max(1.5, _estimate_speak_seconds(conn, chunks[-1]) - 5.0))
            if _halted():
                return
            try:
                text = await asyncio.to_thread(_lf.get_chapter_text, nxt["url"])
            except Exception as e:
                _log(conn, "error", f"Thu vien: nap chuong ke {nxt.get('title')} loi: {e}")
                _announce(conn, "Dạ, em không tải được chương tiếp theo, anh nói đọc tiếp để em thử lại nhé.")
                return
            if len(text) < 100:
                _log(conn, "error", f"Thu vien: chuong ke {nxt.get('title')} qua it noi dung ({len(text)})")
                return
            on["chapter_index"] = idx + 1
            on["chapter_title"] = nxt.get("title")
            state["chunks"] = _chunks(text)
            state["sent"] = 0
            ost = getattr(conn, "_online_state", None)
            if isinstance(ost, dict):
                ost["chapter_index"] = idx + 1
            _save_position(state)
            _announce(conn, f"{nxt.get('title')}.")
            _log(conn, "info",
                 f"Thu vien online: doc tiep tu dong '{state.get('story_title')}' - "
                 f"{nxt.get('title')} ({idx + 2}/{len(chs)}, {len(state['chunks'])} doan, {len(text)} ky tu)")
    except asyncio.CancelledError:
        pass
    except Exception as e:
        _log(conn, "error", f"Thu vien feeder loi: {e}")
    finally:
        cur = getattr(conn, "_library_state", None)
        if cur is state:
            conn._library_state = None
            _restore_read_speed(conn)
        elif cur is None:
            # Buoi doc bi dung han (ngat loi / het phien / stop) va chua
            # co buoi doc moi thay the -> tra toc do ngay.
            _restore_read_speed(conn)
        # else: buoi doc MOI da thay the buoi nay - buoi moi dang giu
        # tts._read_prev_speed va se tra toc do khi no ket thuc, tranh
        # viec feeder cu tra toc do lam buoi moi doc nhanh tro lai.


def _stop_library_read(conn):
    """[GF ANTI-OVERLAP] Dung HAN buoi doc dang chay: co stop + huy feeder
    task + huy toan bo render task cua buoi doc cu."""
    old = getattr(conn, "_library_state", None)
    if not old:
        return
    old["stop"] = True
    for t in old.get("render_tasks") or []:
        try:
            t.cancel()
        except Exception:
            pass
    ft = old.get("task")
    if ft is not None:
        try:
            ft.cancel()
        except Exception:
            pass
    conn._library_state = None


POSITION_FILE = "/opt/xiaozhi-esp32-server/data/library_position.json"

def _save_position(state):
    """[GF CONTINUOUS] Nho vi tri doc: truyen nao, chuong nao, de lan
    sau noi 'doc tiep' la vao dung cho. Ghi file nho trong data/."""
    try:
        on = state.get("online") or {}
        if not on.get("story_url"):
            return
        data = {}
        try:
            with open(POSITION_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            pass
        data[on["story_url"]] = {
            "story_title": state.get("story_title"),
            "chapter_index": on.get("chapter_index"),
            "chapter_title": on.get("chapter_title"),
            "total": on.get("total"),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        tmp = POSITION_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, POSITION_FILE)
    except Exception:
        pass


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


SOURCES_FILE = "/opt/xiaozhi-esp32-server/data/library_sources.json"
SOURCE_KIND_LABELS = {
    "co-tich": "Cổ tích",
    "van-hoc-viet-nam": "Văn học Việt Nam",
    "van-hoc-nuoc-ngoai": "Văn học nước ngoài",
    "lich-su": "Lịch sử",
    "tho-ca": "Thơ ca",
    "truyen": "Truyện",
    "van-hoc": "Văn học",
    "sach-noi": "Sách nói",
    "ebook": "Ebook",
    "khac": "Khác",
}

try:
    from plugins_func.functions import library_fetch as _lf
except Exception:  # Fallback: nap thang tu file canh library.py
    import importlib.util as _ilu

    _spec = _ilu.spec_from_file_location(
        "library_fetch",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "library_fetch.py"),
    )
    _lf = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_lf)


def _load_sources():
    try:
        with open(SOURCES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        srcs = data.get("sources", []) if isinstance(data, dict) else data
        return [s for s in srcs if s.get("name") and s.get("url")]
    except Exception:
        return []


def _resolve_named(items, query, key="name"):
    """Khop mo theo ten (dung chung kieu _resolve_item)."""
    q = _norm(query)
    if not q:
        return None
    if q.isdigit():
        i = int(q) - 1
        if 0 <= i < len(items):
            return items[i]
    best, best_score = None, 0.0
    for it in items:
        t = _norm(it.get(key, ""))
        if t == q:
            return it
        score = 0.0
        if q in t:
            score = 0.9
        elif t in q:
            score = 0.85
        else:
            qt, tt = set(q.split()), set(t.split())
            if qt and tt:
                score = len(qt & tt) / max(len(qt), 1) * 0.7
        if score > best_score:
            best, best_score = it, score
    return best if best_score >= 0.45 else None


def _token_match(a, b):
    if a == b:
        return True
    # ASR hay nghe lech am cuoi (han/hang) — khop tien to chi khi hai
    # token lech nhau toi da 1 ky tu, tranh khop nham (hoa/hoang,
    # ngu/nguoi)
    return (len(a) >= 3 and len(b) >= 3 and abs(len(a) - len(b)) <= 1
            and (a.startswith(b) or b.startswith(a)))


def _story_search_score(query, title):
    """Cham diem khop ten truyen chiu loi nghe ASR (mat dau, lech am):
    ti le token cua query khop duoc voi title (dung hoac tien to).
    Query co so (vd '365') thi title bat buoc chua dung so do."""
    q = _norm(query)
    t = _norm(title)
    if not q or not t:
        return 0.0
    if q in t or t in q:
        return 0.95
    qt = [w for w in q.split() if w]
    tt = [w for w in t.split() if w]
    if not qt or not tt:
        return 0.0
    q_digits = {w for w in qt if w.isdigit()}
    if q_digits and not (q_digits & set(tt)):
        return 0.0
    matched = sum(1 for w in qt if any(_token_match(w, x) for x in tt))
    return matched / len(qt)


def _search_story_in_categories(query):
    """Quet danh sach truyen cua MOI nguon danh muc de tim mot truyen
    theo ten — dung khi nguoi dung goi thang ten truyen ma chua mo
    nguon nao (ten truyen khong nam o cap nguon)."""
    best, best_score = None, 0.0
    for src in _load_sources():
        if str(src.get("id", "")).startswith("src-story-"):
            continue
        try:
            stories = _lf.get_story_list(src["url"])
        except Exception:
            continue
        for st in stories or []:
            title = st.get("title", "")
            if len(title) > 120:
                continue  # tieu de SEO dai = mo ta, khong phai ten truyen
            score = _story_search_score(query, title)
            if score > best_score:
                best, best_score = dict(st), score
                best["source_name"] = src.get("name")
                best["_score"] = score
    return best if best_score >= 0.6 else None


_READ_INTENT_TOKENS = {"doc", "nghe", "phat"}
_READ_INTENT_PHRASES = ("ke chuyen", "ke truyen", "ke cho", "doc cho")


def _wants_read(text):
    """Nguoi dung co y muon NGHE NGAY khong (doc/ke/nghe...) — xet tren
    cau noi tho cua nguoi dung, khong xet ten truyen (ten sach co the
    chua chu 'ke' nhu 'Chuyen Ke Hang Dem')."""
    t = _norm(text)
    if not t:
        return False
    if any(p in t for p in _READ_INTENT_PHRASES):
        return True
    return bool(_READ_INTENT_TOKENS & set(t.split()))


def _search_child_in_tocs(query):
    """Tim TRUYEN CON theo ten trong muc luc cac sach tuyen tap da mo
    (doc tu cache TOC) — vd 'Hoa Ngu Sac Than Ki' nam trong sach '365
    Chuyen Ke Hang Dem'."""
    best, best_score = None, 0.0
    for toc in _lf.cached_tocs():
        for ch in toc.get("chapters") or []:
            score = _story_search_score(query, ch.get("title", ""))
            if score > best_score:
                best, best_score = {
                    "book_url": toc.get("source_url"),
                    "book_title": toc.get("title"),
                    "chapter_title": ch.get("title"),
                    "_score": score,
                }, score
    return best if best_score >= 0.6 else None


def _sources_text(sources):
    """[GF SRC-SKILL] Dinh dang ket qua list_online_sources de LLM truyen
    lai NGUYEN VAN, khong tom tat sai: dong tong so o dau, tach 2 nhom
    ro rang (nguon DANH MUC theo the loai / truyen co san duong dan
    truc tiep), giu nguyen ten nguon + ten web, danh dau cac the loai
    co 2 nguon rieng biet de LLM khong gop lam mot."""
    if not sources:
        return ("Chưa có nguồn truyện online nào. Anh thêm nguồn trong "
                "Panel (tab Thư viện → Nguồn online) nhé.")

    def _host(s):
        return s["url"].split("/")[2] if "://" in s["url"] else s["url"]

    cats = [s for s in sources
            if not str(s.get("id", "")).startswith("src-story-")]
    stories = [s for s in sources
               if str(s.get("id", "")).startswith("src-story-")]
    lines = [
        f"Thư viện online hiện có TỔNG CỘNG {len(sources)} nguồn: "
        f"{len(cats)} nguồn danh mục (vào nguồn để xem danh sách truyện bên trong) "
        f"và {len(stories)} truyện có sẵn đường dẫn trực tiếp "
        "(mở truyện là xem được mục lục ngay)."
    ]
    if cats:
        lines.append("NHÓM 1 — NGUỒN DANH MỤC THEO THỂ LOẠI:")
        by_kind = {}
        for s in cats:
            by_kind.setdefault(s.get("kind", "khac"), []).append(s)
        for kind, group in by_kind.items():
            label = SOURCE_KIND_LABELS.get(kind, "Khác")
            names = "; ".join(
                f'"{s["name"]}" (web {_host(s)})' for s in group)
            note = (" — gồm hai nguồn RIÊNG BIỆT trong cùng thể loại, "
                    "đừng gộp làm một") if len(group) > 1 else ""
            lines.append(f"- Thể loại {label}: {names}{note}")
    if stories:
        lines.append("NHÓM 2 — TRUYỆN CÓ SẴN ĐƯỜNG DẪN TRỰC TIẾP:")
        for i, s in enumerate(stories, 1):
            label = SOURCE_KIND_LABELS.get(s.get("kind", "khac"), "Khác")
            lines.append(f"{i}. {s['name']} (thể loại {label}, web {_host(s)})")
    lines.append(
        "Khi trả lời người dùng: đọc ĐÚNG tên từng nguồn và từng truyện "
        "như danh sách trên, không gộp, không bỏ sót mục nào, không "
        "thêm tên ngoài danh sách này."
    )
    return "\n".join(lines)


def _online_story_info(state):
    chs = state.get("chapters") or []
    if not chs:
        return f"Truyện '{state.get('story_title')}' chưa trích được mục lục."
    first, last = chs[0], chs[-1]
    if state.get("collection"):
        return (
            f"Đã mở TUYỂN TẬP '{state.get('story_title')}' (nguồn: {state.get('source_name')}). "
            f"Tuyển tập có {len(chs)} truyện con. "
            f"Đầu tiên: {first.get('title')}. Cuối cùng: {last.get('title')}. "
            "Người dùng gọi tên truyện con nào thì gọi read_online_chapter với "
            "đúng tên truyện con đó để đọc ngay, không liệt kê cả mục lục, "
            "không chuyển sang tìm kiếm web."
        )
    return (
        f"Đã mở truyện '{state.get('story_title')}' (nguồn: {state.get('source_name')}). "
        f"Truyện có {len(chs)} chương/hồi/tập. "
        f"Đầu tiên: {first.get('title')}. Cuối cùng: {last.get('title')}. "
        "Người dùng gọi tên truyện thường là muốn NGHE NGAY: hãy gọi "
        "read_online_chapter đọc chương đầu tiên luôn, trừ khi họ chỉ hỏi "
        "thông tin về truyện. Muốn nghe chương nào khác, anh nói số thứ tự "
        "hoặc tên chương."
    )


def _pdf_book_state(source_name, story_title, story_url, toc):
    return {
        "mode": "pdf_book",
        "source_name": source_name or "web",
        "story_title": story_title or "Truyện online",
        "story_url": story_url,
        "chapters": [],
        "chapter_index": -1,
        "pdf_url": toc.get("pdf_url"),
    }


def _pdf_book_info(state, toc):
    desc = (toc.get("description") or "").strip()
    desc_part = f"Phần giới thiệu của sách: {desc[:700]}\n" if desc else ""
    return (
        f"'{state.get('story_title')}' là SÁCH PDF GỘP nhiều truyện trong một file PDF. "
        + desc_part
        + "Hệ thống hiện CHƯA tách được từng truyện lẻ bên trong file PDF này. "
        "Nếu người dùng gọi tên một truyện lẻ trong cuốn này: chỉ nói MỘT câu ngắn gọn, "
        "nhẹ nhàng là cuốn này chưa mở được từng truyện lẻ. TUYỆT ĐỐI không đọc phần "
        "giới thiệu thay cho nội dung truyện, không đọc danh sách nguồn/danh mục, "
        "không tự ý chuyển sang web_search hay nguồn khác."
    )


list_online_sources_function_desc = {
    "type": "function",
    "function": {
        "name": "list_online_sources",
        "description": (
            "Liệt kê các NGUỒN TRUYỆN ONLINE (web thư viện truyện/văn học/sách nói) "
            "đã đăng ký trong thư viện. BẮT BUỘC gọi công cụ này MỖI KHI người dùng "
            "hỏi về nguồn truyện online — có những nguồn nào, nguồn truyện có gì, "
            "có bao nhiêu nguồn, có thể loại gì — TUYỆT ĐỐI không trả lời theo trí "
            "nhớ hay đoán. Sau khi có kết quả: nói rõ TỔNG SỐ nguồn và đọc lại ĐÚNG "
            "tên từng nguồn như kết quả trả về; không gộp hai nguồn cùng thể loại "
            "làm một, không bỏ sót nguồn nào (kể cả nguồn Lịch sử), không thay tên, "
            "không bịa thêm nguồn không có trong kết quả. "
            "Nếu người dùng gọi TÊN MỘT TRUYỆN cụ thể (không phải hỏi có nguồn nào) "
            "thì KHÔNG dùng công cụ này — gọi open_online_story với tên truyện đó."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


@register_function("list_online_sources", list_online_sources_function_desc, ToolType.SYSTEM_CTL)
async def list_online_sources(conn: "ConnectionHandler", **kwargs):
    sources = _load_sources()
    return ActionResponse(action=Action.REQLLM, result=_sources_text(sources), response=None)


open_online_source_function_desc = {
    "type": "function",
    "function": {
        "name": "open_online_source",
        "description": (
            "Mở một NGUỒN TRUYỆN ONLINE theo tên/danh mục (ví dụ 'cổ tích', "
            "'văn học Việt Nam', 'Thủy Hử') để xem danh sách truyện trong nguồn, "
            "hoặc mở thẳng mục lục nếu nguồn đó là một truyện cụ thể. "
            "Dùng sau khi biết người dùng muốn vào nguồn/danh mục nào. "
            "Khi công cụ trả về danh sách truyện: đọc ĐÚNG tên từng truyện như "
            "trong kết quả và đúng tổng số truyện; không bịa thêm tên truyện "
            "ngoài danh sách, không bỏ sót, không thay tên."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Tên nguồn / danh mục / số thứ tự trong danh sách nguồn. BẮT BUỘC.",
                }
            },
            "required": ["source"],
        },
    },
}


@register_function("open_online_source", open_online_source_function_desc, ToolType.SYSTEM_CTL)
async def open_online_source(conn: "ConnectionHandler", source: str = "", **kwargs):
    sources = _load_sources()
    if not sources:
        return ActionResponse(action=Action.REQLLM, result=_sources_text(sources), response=None)
    src = _resolve_named(sources, source or str(kwargs.get("reason") or "")) \
        or _resolve_named(sources, _last_user_text(conn))
    if src is None:
        return ActionResponse(
            action=Action.REQLLM,
            result="Không tìm thấy nguồn khớp.\n" + _sources_text(sources),
            response=None,
        )
    try:
        toc = await asyncio.to_thread(_lf.get_toc, src["url"])
    except Exception as e:
        _log(conn, "error", f"Thu vien online: mo nguon '{src['name']}' loi: {e}")
        return ActionResponse(
            action=Action.REQLLM,
            result=f"Không tải được trang nguồn '{src['name']}' ({e}). Hãy thử lại sau.",
            response=None,
        )
    if toc.get("pdf_url") and len(toc.get("chapters") or []) < 2:
        state = _pdf_book_state(src["name"], toc.get("title") or src["name"],
                                 src["url"], toc)
        conn._online_state = state
        return ActionResponse(action=Action.REQLLM,
                              result=_pdf_book_info(state, toc), response=None)
    if len(toc.get("chapters") or []) >= 2:
        state = {
            "mode": "story",
            "source_name": src["name"],
            "story_title": toc.get("title") or src["name"],
            "story_url": src["url"],
            "chapters": toc["chapters"],
            "chapter_index": -1,
            "collection": bool(toc.get("collection")),
        }
        conn._online_state = state
        return ActionResponse(action=Action.REQLLM, result=_online_story_info(state), response=None)
    try:
        stories = await asyncio.to_thread(_lf.get_story_list, src["url"])
    except Exception as e:
        _log(conn, "error", f"Thu vien online: liet ke truyen '{src['name']}' loi: {e}")
        stories = []
    if not stories:
        return ActionResponse(
            action=Action.REQLLM,
            result=f"Nguồn '{src['name']}' mở được nhưng chưa trích được danh sách truyện. "
                   "Có thể cấu trúc trang khác thường; anh thử nguồn khác nhé.",
            response=None,
        )
    state = {
        "mode": "stories",
        "source_name": src["name"],
        "source_url": src["url"],
        "stories": stories,
        "chapter_index": -1,
    }
    conn._online_state = state
    shown = stories[:40]
    lines = [f"{i}. {s['title']}" for i, s in enumerate(shown, 1)]
    more = f"\n... và {len(stories) - 40} truyện nữa." if len(stories) > 40 else ""
    return ActionResponse(
        action=Action.REQLLM,
        result=(f"Nguồn '{src['name']}' hiện trích được TỔNG CỘNG {len(stories)} truyện:\n"
                + "\n".join(lines) + more
                + "\nKhi trả lời người dùng: đọc ĐÚNG tên từng truyện như danh sách này, "
                "không thêm tên truyện ngoài danh sách, không bỏ sót. "
                "Muốn mở truyện nào, anh nói tên hoặc số thứ tự, em gọi open_online_story."),
        response=None,
    )


open_online_story_function_desc = {
    "type": "function",
    "function": {
        "name": "open_online_story",
        "description": (
            "Mở một TRUYỆN ONLINE cụ thể (theo tên, số thứ tự trong danh sách vừa xem, "
            "hoặc URL) để lấy MỤC LỤC chương/hồi/tập của truyện. Dùng khi người dùng "
            "đã chọn một truyện trong nguồn online và muốn biết truyện có bao nhiêu "
            "chương/hồi hoặc muốn bắt đầu nghe. Cũng dùng NGAY khi người dùng gọi "
            "thẳng TÊN MỘT TRUYỆN/BỘ TRUYỆN mà chưa mở nguồn nào — công cụ tự tìm "
            "truyện đó trong tất cả các danh mục, kể cả khi tên nghe được hơi lệch "
            "(lỗi nhận diện giọng nói). Số chương/hồi/tập và tên chương "
            "đầu/cuối phải lấy ĐÚNG từ kết quả công cụ trả về, không đoán, "
            "không làm tròn, không tự đặt tên chương. "
            "Nếu truyện là TUYỂN TẬP (mục lục gồm nhiều truyện con có tên riêng), "
            "khi người dùng gọi tên một truyện con thì gọi read_online_chapter với "
            "đúng tên truyện con đó để đọc ngay. TUYỆT ĐỐI không chuyển sang "
            "web_search khi truyện con đã có trong mục lục, không đọc danh mục "
            "hay menu của trang web."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "story": {
                    "type": "string",
                    "description": "Tên truyện, số thứ tự trong danh sách truyện vừa liệt kê, hoặc URL trang truyện. BẮT BUỘC.",
                }
            },
            "required": ["story"],
        },
    },
}


@register_function("open_online_story", open_online_story_function_desc, ToolType.SYSTEM_CTL)
async def open_online_story(conn: "ConnectionHandler", story: str = "", **kwargs):
    query = (story or str(kwargs.get("reason") or "")).strip()
    state = getattr(conn, "_online_state", None) or {}
    story_url, story_title_hint = None, ""
    if query.startswith("http://") or query.startswith("https://"):
        story_url = query
    elif state.get("stories"):
        st = _resolve_named(state["stories"], query, key="title") \
            or _resolve_named(state["stories"], _last_user_text(conn), key="title")
        if st is not None:
            story_url, story_title_hint = st["url"], st["title"]
    if story_url is None:
        # Chua co danh sach truyen: thu tim trong cac nguon da dang ky
        src = _resolve_named(_load_sources(), query)
        if src is not None:
            story_url, story_title_hint = src["url"], src["name"]
    child_hit = None
    if story_url is None:
        # Tim sau 2 cap (cham diem chiu loi ASR): ten sach trong danh
        # sach truyen cua cac nguon danh muc, va ten truyen con ben
        # trong cac tuyen tap da mo — chon ket qua khop diem cao hon
        cat_hit = await asyncio.to_thread(
            _search_story_in_categories, query or _last_user_text(conn))
        child_try = await asyncio.to_thread(_search_child_in_tocs, query)
        if child_try is not None and (
                cat_hit is None or child_try["_score"] > cat_hit["_score"]):
            child_hit = child_try
            story_url = child_hit["book_url"]
            story_title_hint = child_hit["book_title"] or ""
        elif cat_hit is not None:
            story_url, story_title_hint = cat_hit["url"], cat_hit["title"]
            state = {**state, "source_name": cat_hit.get("source_name")}
    if story_url is None:
        return ActionResponse(
            action=Action.REQLLM,
            result=(f"Đã tìm trong tất cả các nguồn và danh mục nhưng không thấy "
                    f"truyện '{query}'. Nói ngắn gọn là chưa tìm thấy truyện này; "
                    "TUYỆT ĐỐI không đọc danh sách nguồn, không liệt kê các "
                    "truyện khác thay thế."),
            response=None,
        )
    try:
        toc = await asyncio.to_thread(_lf.get_toc, story_url)
    except Exception as e:
        _log(conn, "error", f"Thu vien online: mo truyen {story_url} loi: {e}")
        return ActionResponse(
            action=Action.REQLLM,
            result=f"Không tải được trang truyện ({e}). Hãy thử lại sau.",
            response=None,
        )
    chapters = toc.get("chapters") or []
    if not chapters and toc.get("pdf_url"):
        # Sach PDF gop: khong gia chuong bang trang gioi thieu
        new_state = _pdf_book_state(
            state.get("source_name") or story_title_hint,
            toc.get("title") or story_title_hint, story_url, toc)
        conn._online_state = new_state
        return ActionResponse(action=Action.REQLLM,
                              result=_pdf_book_info(new_state, toc), response=None)
    if not chapters:
        # Trang truyen la mot bai tron ven (khong chia chuong)
        chapters = [{"n": 1, "title": toc.get("title") or story_title_hint or "Toàn bộ truyện",
                     "url": story_url}]
    new_state = {
        "mode": "story",
        "source_name": state.get("source_name") or story_title_hint or "web",
        "story_title": toc.get("title") or story_title_hint or "Truyện online",
        "story_url": story_url,
        "chapters": chapters,
        "chapter_index": -1,
        "collection": bool(toc.get("collection")),
    }
    conn._online_state = new_state
    # Goi ten truyen kem y muon nghe (doc/ke/nghe) la PHAT LUON, khong
    # vong vo hoi lai: da xac dinh dung truyen con thi doc truyen con
    # do; mo ca cuon thi doc truyen dau tien (bo qua loi noi dau)
    if child_hit is not None:
        return await read_online_chapter(conn, child_hit["chapter_title"])
    if _wants_read(_last_user_text(conn)):
        for c in chapters:
            if not re.search(r"loi noi dau|gioi thieu|muc luc",
                             _norm(c.get("title", ""))):
                return await read_online_chapter(conn, c["title"])
    return ActionResponse(action=Action.REQLLM, result=_online_story_info(new_state), response=None)


list_online_chapters_function_desc = {
    "type": "function",
    "function": {
        "name": "list_online_chapters",
        "description": (
            "Liệt kê các chương/hồi/tập của truyện online đang mở (sau open_online_story). "
            "Dùng khi người dùng hỏi truyện có những chương nào, chương thứ mấy tên gì. "
            "Mỗi lần liệt kê tối đa 30 chương; truyền offset để xem tiếp. "
            "Khi liệt kê: đọc đúng tên từng chương như kết quả trả về, không tự "
            "đặt lại tên chương, không thêm chương ngoài mục lục."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "offset": {
                    "type": "integer",
                    "description": "Vị trí bắt đầu (số thứ tự chương trừ 1). Mặc định 0.",
                }
            },
        },
    },
}


@register_function("list_online_chapters", list_online_chapters_function_desc, ToolType.SYSTEM_CTL)
async def list_online_chapters(conn: "ConnectionHandler", offset: int = 0, **kwargs):
    state = getattr(conn, "_online_state", None) or {}
    chs = state.get("chapters") or []
    if not chs:
        return ActionResponse(
            action=Action.REQLLM,
            result="Chưa mở truyện online nào. Hãy gọi open_online_story trước.",
            response=None,
        )
    try:
        offset = max(0, int(offset))
    except Exception:
        offset = 0
    window = chs[offset:offset + 30]
    lines = [f"{offset + i + 1}. {c.get('title')}" for i, c in enumerate(window)]
    tail = (f"\nCòn {len(chs) - offset - len(window)} chương nữa — "
            "gọi list_online_chapters với offset lớn hơn để xem tiếp.") \
        if offset + len(window) < len(chs) else ""
    return ActionResponse(
        action=Action.REQLLM,
        result=(f"Truyện '{state.get('story_title')}' có {len(chs)} chương/hồi/tập:\n"
                + "\n".join(lines) + tail),
        response=None,
    )


read_online_chapter_function_desc = {
    "type": "function",
    "function": {
        "name": "read_online_chapter",
        "description": (
            "Đọc NGUYÊN VĂN một chương/hồi/tập của truyện online đang mở (sau "
            "open_online_story): hệ thống tự tải nội dung chương từ web và đọc "
            "nguyên văn. Truyền chapter là số thứ tự ('3'), tên chương, 'next' "
            "(chương tiếp theo — dùng khi người dùng nói 'đọc tiếp'), 'prev' "
            "(chương trước). Để trống = đọc chương đầu tiên, hoặc chương tiếp "
            "theo nếu đã đọc dở. Chỉ đọc chương có trong mục lục của truyện "
            "đang mở; không tự bịa nội dung hay tên chương ngoài mục lục. "
            "chapter cũng có thể là TÊN TRUYỆN CON trong một tuyển tập đang mở. "
            "Nếu tên người dùng gọi không có trong mục lục: nói ngắn gọn là cuốn "
            "này không có truyện/chương đó — không tự ý tìm ở nguồn khác hay "
            "trên web."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chapter": {
                    "type": "string",
                    "description": "Số thứ tự / tên chương / 'next' / 'prev'. Có thể để trống.",
                }
            },
        },
    },
}


@register_function("read_online_chapter", read_online_chapter_function_desc, ToolType.SYSTEM_CTL)
async def read_online_chapter(conn: "ConnectionHandler", chapter: str = "", **kwargs):
    state = getattr(conn, "_online_state", None) or {}
    if state.get("mode") == "pdf_book":
        return ActionResponse(
            action=Action.REQLLM,
            result=(f"'{state.get('story_title')}' là sách PDF gộp, hệ thống chưa tách "
                    "được từng truyện lẻ bên trong nên chưa đọc được. Nói MỘT câu "
                    "ngắn gọn, nhẹ nhàng cho người dùng rõ; không đọc phần giới thiệu "
                    "thay nội dung, không tự tìm nguồn khác."),
            response=None,
        )
    chs = state.get("chapters") or []
    if not chs:
        return ActionResponse(
            action=Action.REQLLM,
            result="Chưa mở truyện online nào. Hãy gọi open_online_source / open_online_story trước.",
            response=None,
        )
    total = len(chs)
    cur = state.get("chapter_index", -1)
    q = _norm(chapter or str(kwargs.get("reason") or ""))
    idx = None
    if q in ("next", "tiep", "doc tiep", "ke tiep", "sau"):
        idx = cur + 1
    elif q in ("prev", "truoc", "quay lai"):
        idx = cur - 1
    elif q.isdigit():
        want = int(q)
        for i, c in enumerate(chs):
            if c.get("n") == want:
                idx = i
                break
        if idx is None and 1 <= want <= total:
            idx = want - 1
    elif q:
        hit = _resolve_named(chs, chapter, key="title")
        if hit is not None:
            idx = chs.index(hit)
    if idx is None:
        idx = cur + 1 if cur >= 0 else 0
    if idx < 0 or idx >= total:
        return ActionResponse(
            action=Action.REQLLM,
            result=(f"Đã ở {'đầu' if idx < 0 else 'cuối'} truyện '{state.get('story_title')}' "
                    f"({total} chương). Không còn chương {'trước' if idx < 0 else 'tiếp theo'}."),
            response=None,
        )
    ch = chs[idx]
    try:
        text = await asyncio.to_thread(_lf.get_chapter_text, ch["url"])
    except Exception as e:
        _log(conn, "error", f"Thu vien online: tai chuong {ch['url']} loi: {e}")
        return ActionResponse(
            action=Action.REQLLM,
            result=f"Không tải được nội dung {ch.get('title')} ({e}). Hãy thử lại sau.",
            response=None,
        )
    if len(text) < 100:
        return ActionResponse(
            action=Action.REQLLM,
            result=f"Chương {ch.get('title')} trích được quá ít nội dung ({len(text)} ký tự), "
                   "có thể trang bị chặn hoặc cấu trúc khác thường.",
            response=None,
        )
    _stop_library_read(conn)
    story_title = state.get("story_title") or "Truyện online"
    announce = f"Dạ, em đọc {story_title} — {ch.get('title')} cho anh nghe nhé."
    _announce(conn, announce)
    chunks = _chunks(text)
    rstate = {
        "stop": False, "chunks": chunks, "sent": 0,
        "title": f"{story_title} — {ch.get('title')}",
        "render_tasks": [],
        "story_title": story_title,
        "online": {"story_url": state.get("story_url"), "chapter_index": idx,
                   "chapter_title": ch.get("title"), "total": total,
                   "chapters": chs},
    }
    conn._library_state = rstate
    state["chapter_index"] = idx
    task = asyncio.create_task(_read_feeder(conn, rstate))
    rstate["task"] = task
    _log(conn, "info",
         f"Thu vien online: doc '{story_title}' - {ch.get('title')} "
         f"({idx + 1}/{total}, {len(chunks)} doan, {len(text)} ky tu) - TTS live")
    return ActionResponse(
        action=Action.RECORD,
        result=(f"Đang đọc '{story_title}' — {ch.get('title')} "
                f"(chương {idx + 1}/{total}, {len(text)} ký tự). "
                "Nếu người dùng nói 'đọc tiếp', gọi read_online_chapter với chapter='next'."),
        response=announce,
    )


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

    # [GF ANTI-OVERLAP] Dung HAN buoi doc truoc (huy ca feeder + render),
    # lenh doc moi thay the ngay, khong chay song song hai buoi doc.
    _stop_library_read(conn)

    label = TYPE_LABELS.get(item.get("type", "khac"), "Văn bản")
    chunks = _chunks(item["content"])
    announce = f"Dạ, em đọc {label.lower()} {item['title']} trong thư viện cho anh nghe nhé."
    _announce(conn, announce)

    state = {"stop": False, "chunks": chunks, "sent": 0, "title": item["title"],
             "render_tasks": []}
    conn._library_state = state
    # [GF LIVE-TTS] Doc thang qua pipeline TTS live cua phien: khong
    # render MP3, khong tao render task, khong dung cache audio.
    task = asyncio.create_task(_read_feeder(conn, state))
    state["task"] = task
    _log(conn, "info", f"Thu vien: doc '{item['title']}' ({len(chunks)} doan, {len(item['content'])} ky tu) - TTS live, khong render MP3")
    return ActionResponse(
        action=Action.RECORD,
        result=f"Đang đọc nguyên văn '{item['title']}' ({len(chunks)} đoạn)",
        response=announce,
    )
