#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Panel quan tri Xiaozhi — Python stdlib thuan (http.server).
Quan ly file data/.config.yaml cua xiaozhi-esp32-server:
doc cau hinh, sua phau thuat theo dong (giu nguyen cac khoi khong quan tri),
backup truoc khi ghi, restart container va kiem tra OTA health.
"""
import os
import sys
import json
import time
import html
import hmac
import glob
import shutil
import hashlib
import secrets
import re
import struct
import threading
import subprocess
import unicodedata
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    import yaml
except ImportError:
    yaml = None

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BIND_HOST = os.environ.get("PANEL_BIND", "100.93.33.84")
PORT = int(os.environ.get("PANEL_PORT", "18090"))
CONFIG_PATH = os.environ.get(
    "XIAOZHI_CONFIG", "/home/ubuntu/projects/xiaozhi-deploy/data/.config.yaml"
)
DRY_RUN = os.environ.get("PANEL_DRY_RUN", "") == "1"
AUTH_FILE = os.environ.get("PANEL_AUTH", os.path.join(APP_DIR, "auth.json"))
OPLOG_FILE = os.path.join(APP_DIR, "panel.log")
CONTAINER = "xiaozhi-esp32-server"
OTA_URL = "http://127.0.0.1:18003/xiaozhi/ota/"
DEFAULT_TTS_LANGUAGE = "Tiếng Việt"

SAVE_LOCK = threading.Lock()
SESSIONS = {}  # token -> expiry epoch

SESSION_FILE = os.path.join(APP_DIR, "sessions.json")

# [GF DIAG] Nhan log chan doan tu app dien thoai (Nghe2) — ghi file rieng,
# chi nhan POST kem key, khong can dang nhap panel.
DIAG_KEY = "nghe2diag-a0072d76a957f2ab"
DIAG_LOG = os.path.join(APP_DIR, "diag.log")
DIAG_MAX_BYTES = 512 * 1024


def _save_sessions():
    try:
        now = time.time()
        live = {t: e for t, e in SESSIONS.items() if e > now}
        tmp = SESSION_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(live, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SESSION_FILE)
    except Exception:
        pass


try:
    with open(SESSION_FILE, "r", encoding="utf-8") as f:
        _loaded = json.load(f)
    _now = time.time()
    SESSIONS.update({t: e for t, e in _loaded.items() if float(e) > _now})
except Exception:
    pass

ASR_MODEL_OPTIONS = ["whisper-large-v3", "whisper-large-v3-turbo"]
LLM_MODEL_OPTIONS = [
    # Ten route DAY DU cho gateway 9Router — route ag/ la route con song.
    # Ten tran (khong tien to) bi gateway day sang nhanh gemini/ da chet
    # (403/503); "gemini-3-flash-preview" chet o ca hai nhanh nen bo han.
    # Ca 3 ten duoi da kiem chung HTTP 200 tren gateway ngay 2026-12-03.
    # build_edits co them lop chuan hoa theo route de form/app cu gui
    # ten tran cung khong lam hong cau hinh.
    "ag/gemini-3-flash",
    "ag/gemini-3.5-flash",
    "ag/gemini-3.5-flash-lite",
]
LLM_GATEWAY_BASE = "https://api.goldenfarm.com.vn/v1"
LLM_OPENAI_BASE = "https://api.openai.com/v1"
LLM_OPENAI_MODEL = "gpt-6-luna"
# Gemini direct bang API key ca nhan (AI Studio). Model chon theo do that
# 31/12/2026: gemini-3.1-flash-lite first-token 0.84s + tool-call OK;
# pro-latest/3.1-pro 429 quota, 3.5/3.6/3.8-flash timeout/503.
# llm_openai.py khong gui thinking cho googleapis nen het loi 400 cu.
LLM_GEMINI_DIRECT_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
LLM_GEMINI_DIRECT_MODEL = "gemini-3.1-flash-lite"
LLM_BASE_OPTIONS = [
    (LLM_GEMINI_DIRECT_BASE, "Gemini ca nhan direct (generativelanguage.googleapis.com)"),
    (LLM_GATEWAY_BASE, "Gemini qua Gateway 9Router (api.goldenfarm.com.vn)"),
    (LLM_OPENAI_BASE, "OpenAI GPT-6 Luna (api.openai.com)"),
]
LLM_PRESETS = {
    "gemini-pro": {"label": "Gemini ca nhan direct (gemini-3.1-flash-lite)", "base_url": LLM_GEMINI_DIRECT_BASE, "model_name": LLM_GEMINI_DIRECT_MODEL, "key_field": "llm_gemini_pro_apikey"},
    "gemini": {"label": "Gemini ag/gemini-3-flash qua 9Router", "base_url": LLM_GATEWAY_BASE, "model_name": "ag/gemini-3-flash", "key_field": "llm_apikey"},
    "openai-luna": {"label": "OpenAI GPT-6 Luna", "base_url": LLM_OPENAI_BASE, "model_name": LLM_OPENAI_MODEL, "key_field": "llm_openai_apikey"},
}


def classify_llm_key(key):
    """Nhan dien nha cung cap theo dinh dang key. Tra preset_id hoac None.

    Gemini AI Studio: AQ.... (53 ky tu) hoac AIza... (39).
    OpenAI: sk-proj-... dai (>=80). 9Router: sk-... ngan (35).
    Khong chac chan thi None de panel bao loi ro, khong ghi de im lang.
    """
    k = str(key or "").strip()
    if k.startswith("AQ.") or k.startswith("AIza"):
        return "gemini-pro"
    if k.startswith("sk-proj-") or (k.startswith("sk-") and len(k) >= 80):
        return "openai-luna"
    if k.startswith("sk-") and 20 <= len(k) <= 60:
        return "gemini"
    return None
LLM_VAULT_PATH = os.path.join(APP_DIR, "llm_keys.json")


def load_llm_vault():
    try:
        with open(LLM_VAULT_PATH, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def save_llm_vault(vault):
    tmp = LLM_VAULT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(vault, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, LLM_VAULT_PATH)


def detect_llm_preset(blk):
    base = str((blk or {}).get("base_url", (blk or {}).get("url", ""))).rstrip("/")
    model = str((blk or {}).get("model_name", ""))
    if base == LLM_OPENAI_BASE and model == LLM_OPENAI_MODEL:
        return "openai-luna"
    if base == LLM_GEMINI_DIRECT_BASE:
        return "gemini-pro"
    if base == LLM_GATEWAY_BASE:
        return "gemini"
    return "custom"


def redact_secret_text(text):
    return re.sub(r"(sk-[A-Za-z0-9_-]{6})[A-Za-z0-9_-]*", r"\1***", str(text or ""))
TTS_VOICE_SUGGESTIONS = {
    "GoogleTTS": [
        "vi-VN-Neural2-A", "vi-VN-Neural2-D",
        "vi-VN-Wavenet-A", "vi-VN-Wavenet-B", "vi-VN-Wavenet-C", "vi-VN-Wavenet-D",
        "vi-VN-Standard-A", "vi-VN-Standard-B", "vi-VN-Standard-C", "vi-VN-Standard-D",
        "vi-VN-Chirp3-HD-Achernar", "vi-VN-Chirp3-HD-Achird", "vi-VN-Chirp3-HD-Algenib",
        "vi-VN-Chirp3-HD-Algieba", "vi-VN-Chirp3-HD-Alnilam", "vi-VN-Chirp3-HD-Aoede",
        "vi-VN-Chirp3-HD-Autonoe", "vi-VN-Chirp3-HD-Callirrhoe", "vi-VN-Chirp3-HD-Charon",
        "vi-VN-Chirp3-HD-Despina", "vi-VN-Chirp3-HD-Enceladus", "vi-VN-Chirp3-HD-Erinome",
        "vi-VN-Chirp3-HD-Fenrir", "vi-VN-Chirp3-HD-Gacrux", "vi-VN-Chirp3-HD-Iapetus",
        "vi-VN-Chirp3-HD-Kore", "vi-VN-Chirp3-HD-Laomedeia", "vi-VN-Chirp3-HD-Leda",
        "vi-VN-Chirp3-HD-Orus", "vi-VN-Chirp3-HD-Puck", "vi-VN-Chirp3-HD-Pulcherrima",
        "vi-VN-Chirp3-HD-Rasalgethi", "vi-VN-Chirp3-HD-Sadachbia", "vi-VN-Chirp3-HD-Sadaltager",
        "vi-VN-Chirp3-HD-Schedar", "vi-VN-Chirp3-HD-Sulafat", "vi-VN-Chirp3-HD-Umbriel",
        "vi-VN-Chirp3-HD-Vindemiatrix", "vi-VN-Chirp3-HD-Zephyr", "vi-VN-Chirp3-HD-Zubenelgenubi",
    ],
    "VieNeuTTS": [
        "Mai Anh", "Hải Đăng", "Trúc Ly", "Ngọc Huyền", "Adam bựa", "Thiện Minh",
        "Thùy Dung", "Thiền Tâm Đức", "Quang Sơn", "Ngọc Trân", "Minh Đức", "Phạm Tuyên",
        "Thái Sơn", "Xuân Vĩnh", "Thanh Bình", "Ngọc Linh", "Đoan Trang", "Thục Đoan",
        "Minh Triết", "Mỹ Duyên", "Quỳnh Anh", "Đức Trí", "Kim Thanh", "Adam", "Quốc Tuấn",
    ],
    "VietVoiceTTS": ["Nữ Bắc kể chuyện", "Nữ Bắc tin tức", "Nữ Bắc sách nói",
                     "Nữ Nam kể chuyện", "Nữ Trung kể chuyện", "Nữ Bắc vui",
                     "Nam Bắc tin tức", "Nam Nam kể chuyện"],
    "VieNeuCloud": [
        "Trâm Anh", "Nhật Phong", "Ngọc Lan", "Trung Dũng", "Thành Sen",
        "Bảo Long", "Bích Ngọc", "Kiều Linh", "Adam Nói", "Adam",
    ],
    "EdgeTTS": ["vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"],
}

# ---------------------------------------------------------------- ASR presets
# base_url la URL day du (provider openai cua xiaozhi POST thang toi base_url).
ASR_VAULT_PATH = os.path.join(APP_DIR, "asr_keys.json")
ASR_PRESETS = {
    "groq": {
        "label": "Groq Whisper",
        "base_url": "http://172.24.0.1:8020/openai/v1/audio/transcriptions",
        "model_name": "whisper-large-v3-turbo",
        "traits": "Nhanh nhất, ~0,15 giây/câu",
        "ready": True,
        "reason": "",
    },
    "chirp": {
        "label": "Google Chirp 2",
        "base_url": "http://172.24.0.1:8022/audio/transcriptions",
        "model_name": "chirp-2",
        "traits": "Tiếng Việt chính xác nhất, ~1,5 giây/câu",
        "ready": False,
        "reason": "Chưa sẵn sàng: Google Speech v2 không nhận API key — cần service account (OAuth2) đặt tại /opt/google-stt-proxy/sa.json",
    },
}

# Chirp san sang khi da co service account JSON tai proxy STT
if os.path.exists("/opt/google-stt-proxy/sa.json"):
    ASR_PRESETS["chirp"]["ready"] = True
    ASR_PRESETS["chirp"]["reason"] = ""


SEARCH_PRESETS = {
    "searxng": {
        "label": "SearXNG (máy mail)",
        "provider": "searxng",
        "traits": "Tự host trên máy mail, dữ liệu Việt đầy đủ, không giới hạn",
    },
    "tavily": {
        "label": "Tavily",
        "provider": "tavily",
        "traits": "API chính thức, nhanh, có hạn mức theo key (key đang lưu trong cấu hình)",
    },
    "bing": {
        "label": "Bing (tạm)",
        "provider": "bing",
        "traits": "Không cần key nhưng lúc được lúc không — IP AWS hay bị chặn",
    },
}


def detect_search_preset(ws_blk):
    prov = str(ws_blk.get("provider", ""))
    for pid, p in SEARCH_PRESETS.items():
        if prov == p["provider"]:
            return pid
    return "custom"


def load_asr_vault():
    try:
        with open(ASR_VAULT_PATH, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def detect_asr_preset(asr_blk):
    base = str(asr_blk.get("base_url", asr_blk.get("api_url", "")))
    model = str(asr_blk.get("model_name", asr_blk.get("model", "")))
    for pid, p in ASR_PRESETS.items():
        if base == p["base_url"] and model == p["model_name"]:
            return pid
    return "custom"


# ---------------------------------------------------------------- auth
def load_auth():
    with open(AUTH_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def check_password(password):
    try:
        auth = load_auth()
        salt = bytes.fromhex(auth["salt"])
        expected = auth["hash"]
        iterations = int(auth.get("iterations", 200000))
    except Exception:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest.hex(), expected)


def oplog(message):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), redact_secret_text(message))
    try:
        with open(OPLOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    print(line, end="", flush=True)


# ---------------------------------------------------------------- yaml doc
def parse_config_text(text):
    if yaml is not None:
        return yaml.safe_load(text)
    # Fallback: nho python trong container xiaozhi parse qua stdin
    proc = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "python3", "-c",
         "import sys, yaml, json; print(json.dumps(yaml.safe_load(sys.stdin)))"],
        input=text, capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0:
        raise ValueError("Không parse được YAML: " + proc.stderr[-300:])
    return json.loads(proc.stdout)


def read_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        text = f.read()
    return text, parse_config_text(text)


# ---------------------------------------------------------------- sua dong phau thuat
def line_indent(s):
    return len(s) - len(s.lstrip(" "))


def line_key(s):
    st = s.strip()
    if not st or st.startswith("#") or ":" not in st:
        return None
    k = st.split(":", 1)[0].strip()
    if k and all(c.isalnum() or c in "_-" for c in k):
        return k
    return None


def find_block(lines, path):
    """Tra ve (key_idx, end_idx) cua mapping tai path (indent = depth*2)."""
    start = 0
    end = len(lines)
    key_idx = None
    for depth, key in enumerate(path):
        indent = depth * 2
        found = None
        i = start
        while i < end:
            s = lines[i]
            if s.strip() == "" or s.strip().startswith("#"):
                i += 1
                continue
            ind = line_indent(s)
            if ind < indent:
                break
            if ind == indent and line_key(s) == key:
                found = i
                break
            i += 1
        if found is None:
            return None
        j = found + 1
        while j < len(lines):
            s = lines[j]
            if s.strip() == "" or s.strip().startswith("#"):
                j += 1
                continue
            if line_indent(s) <= indent:
                break
            j += 1
        key_idx, start, end = found, found + 1, j
    return (key_idx, end)


def find_scalar(lines, path):
    blk = find_block(lines, path[:-1])
    if blk is None:
        return None
    indent = (len(path) - 1) * 2
    for i in range(blk[0] + 1, blk[1]):
        if line_indent(lines[i]) == indent and line_key(lines[i]) == path[-1]:
            return i
    return None


def needs_quote(v):
    if v == "" or v != v.strip():
        return True
    if ": " in v or v.endswith(":") or " #" in v or "\n" in v or "\t" in v:
        return True
    if v[0] in "-?:,[]{}#&*!|>'\"%@`":
        return True
    return False


def format_scalar(v):
    if needs_quote(v):
        return "'" + v.replace("'", "''") + "'"
    return v


def set_scalar(lines, path, value):
    idx = find_scalar(lines, path)
    if idx is None:
        return False
    lines[idx] = " " * line_indent(lines[idx]) + path[-1] + ": " + format_scalar(value)
    return True


def insert_scalar(lines, path, value):
    blk = find_block(lines, path[:-1])
    if blk is None:
        return False
    indent = (len(path) - 1) * 2
    lines.insert(blk[1], " " * indent + path[-1] + ": " + format_scalar(value))
    return True


def ensure_scalar(lines, path, value):
    if set_scalar(lines, path, value):
        return True
    return insert_scalar(lines, path, value)


def replace_prompt(lines, new_text):
    start = None
    for i, s in enumerate(lines):
        if line_indent(s) == 0 and line_key(s) == "prompt":
            start = i
            break
    if start is None:
        return False
    first = lines[start].split(":", 1)[1].strip() if ":" in lines[start] else ""
    if first.startswith("'"):
        end = start + 1
        while end < len(lines) and lines[end].strip() != "'":
            end += 1
        end = min(end + 1, len(lines))
    elif first.startswith("|") or first.startswith(">"):
        end = start + 1
        while end < len(lines) and (lines[end].strip() == "" or line_indent(lines[end]) > 0):
            end += 1
    else:
        end = start + 1
    new_block = ["prompt: |"]
    for ln in new_text.rstrip("\n").split("\n"):
        new_block.append("  " + ln if ln.strip() else "")
    lines[start:end] = new_block
    return True


def diff_paths(old, new, prefix=()):
    if type(old) is not type(new):
        # int/float coi nhu mot loai so
        if isinstance(old, (int, float)) and isinstance(new, (int, float)):
            return [] if old == new else [prefix]
        return [prefix]
    if isinstance(old, dict):
        diffs = []
        for k in set(old) | set(new):
            if k not in old or k not in new:
                diffs.append(prefix + (str(k),))
            else:
                diffs += diff_paths(old[k], new[k], prefix + (str(k),))
        return diffs
    if isinstance(old, list):
        return [] if old == new else [prefix]
    return [] if old == new else [prefix]


# ---------------------------------------------------------------- docker / trang thai
def run_cmd(args, timeout=60):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def container_status():
    rc, out, _ = run_cmd(
        ["docker", "inspect", "-f", "{{.State.Status}}|{{.State.StartedAt}}", CONTAINER],
        timeout=15,
    )
    if rc != 0:
        return {"running": False, "status": "không thấy container", "uptime": "—"}
    status, started = out.strip().split("|", 1)
    uptime = "—"
    try:
        from datetime import datetime, timezone

        st = datetime.fromisoformat(started.replace("Z", "+00:00"))
        secs = int((datetime.now(timezone.utc) - st).total_seconds())
        if secs >= 3600:
            uptime = "%dh %dm" % (secs // 3600, (secs % 3600) // 60)
        elif secs >= 60:
            uptime = "%dm %ds" % (secs // 60, secs % 60)
        else:
            uptime = "%ds" % secs
    except Exception:
        pass
    return {"running": status == "running", "status": status, "uptime": uptime}


def ota_health():
    try:
        req = urllib.request.Request(OTA_URL, method="GET")
        with urllib.request.urlopen(req, timeout=4) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def wait_ota_ok(seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if ota_health() == 200:
            return True
        time.sleep(2)
    return False


def disk_free_text():
    u = shutil.disk_usage("/")
    if u.free >= 1024 ** 3:
        return "%.2f GB" % (u.free / 1024 ** 3)
    return "%.0f MB" % (u.free / 1024 ** 2)


def list_backups():
    pattern = CONFIG_PATH + ".bak-*"
    items = []
    for p in glob.glob(pattern):
        try:
            st = os.stat(p)
            items.append(
                {
                    "path": p,
                    "name": os.path.basename(p),
                    "mtime": st.st_mtime,
                    "mtime_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                    "size": st.st_size,
                }
            )
        except OSError:
            pass
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def make_backup(tag):
    ts = time.strftime("%Y%m%d%H%M%S")
    dest = "%s.bak-panel-%s-%s" % (CONFIG_PATH, tag, ts)
    shutil.copyfile(CONFIG_PATH, dest)
    os.chmod(dest, 0o600)
    return dest


def container_logs(tail=100):
    rc, out, err = run_cmd(["docker", "logs", "--tail", str(tail), CONTAINER], timeout=30)
    return (out or "") + (err or "")


# ---------------------------------------------------------------- luu cau hinh
class SaveError(Exception):
    pass


def resolve(form, name):
    custom = form.get(name + "_custom", "").strip()
    if custom:
        return custom
    return form.get(name, "").strip()


def build_edits(form, data):
    """Tra ve (edits, allowed_paths, notes).
    edits: list (path_tuple, new_value_str, is_secret)."""
    edits = []
    allowed = set()
    notes = []
    selected = data.get("selected_module", {})

    def cur_str(*path):
        node = data
        for p in path:
            if not isinstance(node, dict) or p not in node:
                return None
            node = node[p]
        return None if node is None else str(node)

    def add(path, value, secret=False):
        if cur_str(*path) == value:
            return
        edits.append((path, value, secret))
        allowed.add(tuple(str(p) for p in path))

    # --- ASR (dau vao)
    asr_name = selected.get("ASR")
    if asr_name and isinstance(data.get("ASR", {}).get(asr_name), dict):
        blk = data["ASR"][asr_name]
        model_key = "model_name" if "model_name" in blk else ("model" if "model" in blk else None)
        base_key = "base_url" if "base_url" in blk else ("api_url" if "api_url" in blk else None)
        preset_id = form.get("asr_preset", "").strip()
        if preset_id in ASR_PRESETS:
            # Preset co dinh: ghi ca base_url + model + api_key (tu vault) cung luc
            p = ASR_PRESETS[preset_id]
            if base_key:
                add(("ASR", asr_name, base_key), p["base_url"])
            if model_key:
                add(("ASR", asr_name, model_key), p["model_name"])
            vault = load_asr_vault()
            vkey = vault.get(preset_id)
            if not vkey:
                raise SaveError(
                    "Preset ASR '%s' chưa có API key trong vault (%s) — không lưu được."
                    % (preset_id, ASR_VAULT_PATH)
                )
            add(("ASR", asr_name, "api_key"), vkey, secret=True)
            notes.append("Đã áp preset ASR: %s." % p["label"])
        else:
            # Tuy chinh: giu nguyen hanh vi cu (o nhap tu do + key chi-ghi)
            asr_model = resolve(form, "asr_model")
            if model_key and asr_model:
                add(("ASR", asr_name, model_key), asr_model)
            asr_base = form.get("asr_base_url", "").strip()
            if base_key and asr_base:
                add(("ASR", asr_name, base_key), asr_base)
            new_key = form.get("asr_apikey", "").strip()
            if new_key:
                add(("ASR", asr_name, "api_key"), new_key, secret=True)

    # --- LLM (nao)
    llm_name = selected.get("LLM")
    if llm_name and isinstance(data.get("LLM", {}).get(llm_name), dict):
        blk = data["LLM"][llm_name]
        if blk.get("type") == "openai":
            preset_id = form.get("llm_preset", "").strip()
            # Tu nhan dien loai key anh nhap tay (chot 31/12/2026): key
            # Gemini ca nhan (AQ./AIza), OpenAI (sk-proj-/sk- dai), 9Router
            # (sk- ngan) tu keo dung preset/model/base + ngan vault rieng,
            # bat ke app/panel dang chon route nao. Key mo ho thi bao loi
            # ro tieng Viet, khong ghi de im lang vao cau hinh sai.
            _entered = {}
            for _field in ("llm_gemini_pro_apikey", "llm_openai_apikey", "llm_apikey"):
                _v = form.get(_field, "").strip()
                if _v:
                    _entered[_field] = _v
            _classified = {}
            for _field, _v in _entered.items():
                _pid = classify_llm_key(_v)
                if _pid is None:
                    raise SaveError(
                        "Không nhận diện được loại API key vừa nhập (định dạng lạ). "
                        "Hãy chọn đúng Preset LLM và nhập key vào ô riêng của nhà cung cấp đó; "
                        "chưa lưu gì để tránh ghi đè sai cấu hình."
                    )
                _classified.setdefault(_pid, _v)
            if len(_classified) > 1:
                raise SaveError(
                    "Đang nhập key của nhiều nhà cung cấp cùng lúc (%s). "
                    "Chỉ nhập một key mỗi lần lưu; chưa lưu gì."
                    % ", ".join(LLM_PRESETS[p]["label"] for p in _classified)
                )
            vault = load_llm_vault()
            current_preset = detect_llm_preset(blk)
            # Bao toan key dang active vao dung ngan theo dinh dang key
            # (ke ca khi cau hinh dang lech duong nhu su co 31/12/2026).
            _cur_key = str(blk.get("api_key", "")).strip()
            if _cur_key:
                _cur_pid = classify_llm_key(_cur_key) or (
                    current_preset if current_preset in LLM_PRESETS else None)
                if _cur_pid:
                    vault[_cur_pid] = _cur_key
            # Don ngan vault bi ghi lech truoc day (vd key AQ nam o ngan
            # gemini/9Router): key da co ngan dung theo dinh dang roi.
            for _pid in list(vault):
                _cls = classify_llm_key(vault.get(_pid, ""))
                if _cls and _cls != _pid:
                    vault.setdefault(_cls, vault[_pid])
                    del vault[_pid]
            if _classified:
                preset_id = next(iter(_classified))
            elif _cur_key and classify_llm_key(_cur_key) and classify_llm_key(_cur_key) != current_preset:
                # Cau hinh dang lech duong + luu trong: tu chua ve dung nha.
                preset_id = classify_llm_key(_cur_key)
            elif preset_id not in LLM_PRESETS:
                # Khong nhap key + preset khong ro: giu nguyen dang dung.
                preset_id = current_preset if current_preset in LLM_PRESETS else "gemini"
            preset = LLM_PRESETS[preset_id]
            llm_model = preset["model_name"]
            llm_base = preset["base_url"]
            key = _classified.get(preset_id) or vault.get(preset_id, "")
            if not key:
                raise SaveError(
                    "Chưa có API key cho preset %s. Hãy nhập key vào ô riêng của nhà cung cấp đó rồi lưu lại; "
                    "key không được ghi vào source." % preset["label"]
                )
            vault[preset_id] = key
            save_llm_vault(vault)
            notes.append("Đã áp preset LLM: %s." % preset["label"])
            if "model_name" in blk and llm_model:
                add(("LLM", llm_name, "model_name"), llm_model)
            if llm_base:
                if "base_url" in blk:
                    add(("LLM", llm_name, "base_url"), llm_base)
                if "url" in blk:
                    add(("LLM", llm_name, "url"), llm_base)
            if key:
                add(("LLM", llm_name, "api_key"), key, secret=True)
        else:
            notes.append(
                "LLM đang dùng provider type=%s (không phải openai) — panel chỉ hiển thị, không ghi đè."
                % blk.get("type")
            )

    # --- TTS (dau ra) + selected_module
    tts_blocks = data.get("TTS", {})
    chosen = form.get("tts_provider", "").strip()
    if chosen and chosen in tts_blocks:
        add(("selected_module", "TTS"), chosen)
    for name, blk in tts_blocks.items():
        if not isinstance(blk, dict):
            continue
        voice = form.get("voice_" + name, "").strip()
        if not voice:
            voice = form.get("voice_sel_" + name, "").strip()
        if voice:
            add(("TTS", name, "voice"), voice)
        raw_speed = form.get("speed_" + name, "").strip()
        if raw_speed:
            try:
                speed_val = float(raw_speed)
            except ValueError:
                raise SaveError("Tốc độ đọc phải là số.")
            if speed_val < 0.5 or speed_val > 1.5:
                raise SaveError("Tốc độ đọc phải trong khoảng 0.5–1.5×.")
            speed_s = ("%g" % speed_val)
            if name == "EdgeTTS":
                add(("TTS", name, "rate"), str(int(round((speed_val - 1) * 100))))
            else:
                add(("TTS", name, "speed"), speed_s)
        language = form.get("language_" + name, "").strip()
        if not language:
            raise SaveError(
                "Block TTS %s: trường language đang rỗng. Đây là trường bắt buộc "
                "(thiếu language là bot bị ép trả lời tiếng Trung)." % name
            )
        add(("TTS", name, "language"), language)
        new_key = form.get("apikey_" + name, "").strip()
        if new_key:
            add(("TTS", name, "api_key"), new_key, secret=True)

    # --- Web search (plugins.web_search.provider)
    ws_blk2 = data.get("plugins", {}).get("web_search", {})
    if isinstance(ws_blk2, dict) and ws_blk2:
        sp = form.get("search_preset", "").strip()
        if sp in SEARCH_PRESETS:
            add(("plugins", "web_search", "provider"), SEARCH_PRESETS[sp]["provider"])
            notes.append("Đã áp nguồn tìm kiếm: %s." % SEARCH_PRESETS[sp]["label"])

    # --- VAD
    vad_name = selected.get("VAD")
    if vad_name and isinstance(data.get("VAD", {}).get(vad_name), dict):
        raw = form.get("vad_min_silence", "").strip()
        if raw:
            try:
                val = int(raw)
            except ValueError:
                raise SaveError("min_silence_duration_ms phải là số nguyên.")
            if val < 300 or val > 1000:
                raise SaveError("min_silence_duration_ms phải trong khoảng 300–1000.")
            add(("VAD", vad_name, "min_silence_duration_ms"), str(val))

    return edits, allowed, notes


def _needs_server_restart(diffs, form):
    """Chi restart container khi bam force_restart=1 hoac doi tham so khong hot-reload."""
    if str(form.get("force_restart", "")).strip() == "1":
        return True
    for d in diffs or ():
        if not d:
            continue
        if d == ("prompt",):
            continue
        if d[0] in ("TTS", "LLM", "ASR", "VAD"):
            continue
        if len(d) >= 2 and d[0] == "selected_module" and d[1] in ("TTS", "LLM", "ASR", "VAD"):
            continue
        if len(d) >= 2 and d[0] == "plugins" and d[1] == "web_search":
            continue
        return True
    return False


def apply_save(form):
    """Thuc hien toan bo luong Luu & Ap dung. Tra ve (ok, message_html_lines, changed_desc)."""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        old_text = f.read()
    old_data = parse_config_text(old_text)

    edits, allowed, notes = build_edits(form, old_data)
    prompt_changed = False
    new_prompt = form.get("prompt_text", "")
    old_prompt = old_data.get("prompt", "") or ""
    if new_prompt.strip() != str(old_prompt).strip():
        prompt_changed = True
        allowed.add(("prompt",))

    lines = old_text.split("\n")
    changed_desc = []
    for path, value, secret in edits:
        if not ensure_scalar(lines, list(path), value):
            raise SaveError("Không tìm thấy vị trí ghi cho trường: %s" % ".".join(path))
        changed_desc.append(".".join(path) + (" (đã thay key, giá trị ẩn)" if secret else " = " + value))
    if prompt_changed:
        if not replace_prompt(lines, new_prompt):
            raise SaveError("Không tìm thấy mục prompt trong file cấu hình.")
        changed_desc.append("prompt (persona)")

    new_text = "\n".join(lines)
    # Validate sau sua: parse duoc + diff chi nam trong cac duong da khai bao
    try:
        new_data = parse_config_text(new_text)
    except Exception as e:
        raise SaveError("File sau sửa không parse được YAML: %s" % e)
    diffs = diff_paths(old_data, new_data)
    unexpected = [d for d in diffs if d not in allowed]
    if unexpected:
        raise SaveError(
            "Phát hiện thay đổi ngoài ý muốn tại: %s — hủy lưu để an toàn."
            % ", ".join(".".join(d) for d in unexpected)
        )
    # Bat buoc: moi block TTS phai co language khong rong
    for name, blk in (new_data.get("TTS", {}) or {}).items():
        if isinstance(blk, dict):
            lang = blk.get("language")
            if lang is None or str(lang).strip() == "":
                raise SaveError("Block TTS %s vẫn thiếu language sau khi sửa — hủy lưu." % name)

    backup_path = make_backup("save")
    tmp_path = CONFIG_PATH + ".tmp-panel"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, CONFIG_PATH)
        # Validate lai file da ghi
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            parse_config_text(f.read())
    except Exception as e:
        shutil.copyfile(backup_path, CONFIG_PATH)
        os.chmod(CONFIG_PATH, 0o600)
        raise SaveError("Lỗi khi ghi file, đã khôi phục backup: %s" % e)

    if DRY_RUN:
        oplog("[DRY-RUN] SAVE ok backup=%s fields=[%s]" % (backup_path, "; ".join(changed_desc)))
        return True, ["DRY-RUN: đã ghi vào bản copy, không restart container."], changed_desc, backup_path

    need_restart = _needs_server_restart(diffs, form)
    if need_restart:
        rc, _, err = run_cmd(["docker", "restart", CONTAINER], timeout=120)
        if rc != 0 or not wait_ota_ok(60):
            # Rollback
            shutil.copyfile(backup_path, CONFIG_PATH)
            os.chmod(CONFIG_PATH, 0o600)
            run_cmd(["docker", "restart", CONTAINER], timeout=120)
            wait_ota_ok(60)
            oplog("SAVE FAIL rollback=%s err=%s" % (backup_path, (err or "")[-200:]))
            raise SaveError(
                "Restart/health-check thất bại (%s). Đã khôi phục backup và restart lại bản cũ."
                % ((err or "OTA không trả 200")[-200:])
            )
        oplog("SAVE ok (restarted) backup=%s fields=[%s]" % (backup_path, "; ".join(changed_desc)))
        out_notes = ["🔄 Đã khởi động lại container và kiểm tra OTA khỏe."]
    else:
        oplog("SAVE HOT ok backup=%s fields=[%s]" % (backup_path, "; ".join(changed_desc)))
        out_notes = ["⚡ Đã áp dụng nóng ngay lập tức — KHÔNG restart server, giữ nguyên kết nối đang mở."]

    # [GF TTS-SVC] Dong bo service engine theo giong TTS vua chon
    tts_services_reconcile((new_data.get("selected_module", {}) or {}).get("TTS", ""))
    return True, out_notes, changed_desc, backup_path


def apply_restore(backup_name):
    backups = {b["name"]: b for b in list_backups()}
    if backup_name not in backups:
        raise SaveError("Không tìm thấy bản backup đã chọn.")
    src = backups[backup_name]["path"]
    with open(src, "r", encoding="utf-8") as f:
        parse_config_text(f.read())  # backup phai parse duoc
    safety = make_backup("pre-restore")
    tmp_path = CONFIG_PATH + ".tmp-panel"
    shutil.copyfile(src, tmp_path)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, CONFIG_PATH)
    if DRY_RUN:
        oplog("[DRY-RUN] RESTORE %s ok (safety=%s)" % (backup_name, safety))
        return safety
    rc, _, err = run_cmd(["docker", "restart", CONTAINER], timeout=120)
    if rc != 0 or not wait_ota_ok(60):
        shutil.copyfile(safety, CONFIG_PATH)
        os.chmod(CONFIG_PATH, 0o600)
        run_cmd(["docker", "restart", CONTAINER], timeout=120)
        wait_ota_ok(60)
        raise SaveError("Khôi phục xong nhưng server không khỏe — đã quay về bản trước khôi phục.")
    oplog("RESTORE %s ok (safety=%s)" % (backup_name, safety))
    # [GF TTS-SVC] Dong bo service engine theo giong TTS cua ban khoi phuc
    try:
        _, _cfg = read_config()
        tts_services_reconcile((_cfg.get("selected_module", {}) or {}).get("TTS", ""))
    except Exception:
        pass
    return safety


# ---------------------------------------------------------------- HTML
CSS = """
/* ============================================================
   Nghe Panel — stylesheet chuan (hop nhat cac lop UI2..UI7)
   Nguyen tac: box-sizing toan cuc; flex duoc co (min-width:0);
   tu dai tu be dong (overflow-wrap:anywhere); khong tran ngang.
   ============================================================ */

/* ---------- Nen tang ---------- */
*,*::before,*::after{box-sizing:border-box}
html{color-scheme:dark;scroll-behavior:smooth}
body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;margin:0;
  background:#0f1420;color:#e8ecf3;overflow-x:clip;
  -webkit-tap-highlight-color:transparent}
.wrap{max-width:920px;margin:0 auto;padding:16px}
img,video,iframe,audio{max-width:100%}
a{color:#7cc0ff}
h1{font-size:22px;margin:8px 0}
h1 .small{display:block;font-size:11px;margin-top:2px;word-break:break-all}
h2{font-size:19px;margin:4px 0 10px;color:#9fd0ff}
.small{font-size:12px;color:#8fa1bd}
.badge{background:#23406b;border-radius:6px;padding:1px 7px;font-size:12px}

/* ---------- The (card) ---------- */
.card{background:#151c2c;border:1px solid #2a3852;border-radius:14px;
  padding:18px;margin-bottom:16px;box-shadow:0 2px 10px rgba(0,0,0,.25)}
.card h2{font-size:18px;color:#dbeafe;display:flex;align-items:center;gap:9px;margin:2px 0 12px}
.card h2::before{content:'';width:4px;height:19px;background:#22c55e;border-radius:2px;flex:none}
.card td,.card .small,.card p{overflow-wrap:anywhere}

/* ---------- Thong bao ket qua ---------- */
.ok,.err,.warn{border:1px solid;border-radius:8px;padding:10px;margin-bottom:12px}
.ok{background:#14532d;border-color:#22c55e}
.err{background:#5b1a1a;border-color:#ef4444}
.warn{background:#5b4a1a;border-color:#eab308}

/* ---------- Dai trang thai (chips) ---------- */
.strip{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px;min-width:0}
.chip{background:#171e2e;border:1px solid #26314a;border-radius:999px;
  padding:9px 15px;font-size:14px;display:inline-flex;align-items:center;gap:8px;
  max-width:100%;min-width:0}
.chip .ctext{min-width:0;overflow-wrap:anywhere}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
.dot.g{background:#22c55e}.dot.b{background:#3b82f6}
.dot.p{background:#a855f7}.dot.o{background:#f97316}

/* ---------- Bang trang thai ---------- */
.card table{border-collapse:collapse;width:100%;table-layout:fixed}
.card td,.card th{padding:7px 10px 7px 0;vertical-align:top;text-align:left;
  border-bottom:1px dashed #26314a}
.card tr:last-child td{border-bottom:0}
.card td:first-child{color:#8fa1bd;width:34%}

/* ---------- Form ---------- */
label{font-size:13px;font-weight:600;color:#9fb0cc;display:block;margin:14px 0 5px}
input:not([type=radio]):not([type=checkbox]),select,textarea{
  background:#0b1120;color:#e8ecf3;border:1px solid #33456b;border-radius:10px;
  padding:11px 12px;width:100%;max-width:100%;font-size:15px}
textarea{font-family:inherit;font-size:15px;line-height:1.55}
input:not([type=radio]):not([type=checkbox]):focus,select:focus,textarea:focus{
  border-color:#22c55e;outline:none;box-shadow:0 0 0 3px rgba(34,197,94,.18)}
fieldset{border:1px solid #2a3852;border-radius:12px;background:#0d1322;padding:14px;margin:14px 0}
legend{color:#dbeafe;font-weight:700;padding:0 6px}
.subbox{border:1px dashed #33456b;border-radius:10px;padding:6px 12px 12px;margin-top:12px}
textarea.bigtext{height:62vh;min-height:240px;overflow-y:auto;
  overscroll-behavior:contain;-webkit-overflow-scrolling:touch}
textarea.promptbox{height:300px;overflow-y:auto;overscroll-behavior:contain;
  -webkit-overflow-scrolling:touch;line-height:1.6}

/* ---------- Nut bam ---------- */
.btn{background:linear-gradient(180deg,#2563eb,#1d4ed8);color:#fff;border:0;
  border-radius:10px;padding:14px 22px;font-size:16px;font-weight:700;cursor:pointer;
  transition:filter .15s ease,background-color .15s ease}
.btn:hover{filter:brightness(1.1)}
.btn.danger{background:linear-gradient(180deg,#b91c1c,#991b1b)}
.btn.gray{background:#3a4560}
.abtn{background:#23406b;color:#e8ecf3;border:1px solid #33456b;border-radius:8px;
  padding:10px 14px;font-size:15px;cursor:pointer;transition:background-color .15s ease}
.abtn:active{background:#2b5285}
.dlbtn{display:inline-flex;align-items:center;justify-content:center;gap:6px;
  background:#14532d;color:#d1fae5;border:1px solid #1d4d2e;border-radius:8px;
  padding:10px 14px;min-height:44px;font-size:14px;text-decoration:none;cursor:pointer;
  transition:background-color .15s ease}
.dlbtn.blue{background:#2b6cb0;border-color:#2b5285;color:#eaf4ff}
.dlbtn.del{background:#262f45;border-color:#33456b;color:#fda4af}
.savebar{position:sticky;bottom:10px;z-index:6;margin:16px 0 4px;padding:9px;
  background:rgba(13,19,34,.88);border:1px solid #2a3852;border-radius:12px;
  backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}
.savebar .btn{width:100%}

/* ---------- Preset (ASR / Tim kiem) ---------- */
.preset-grid{margin:6px 0 4px}
.preset-card{display:block;border:2px solid #33456b;border-radius:12px;
  padding:15px 16px;margin:10px 0;cursor:pointer;background:#0b1120}
.preset-card input[type=radio]{width:22px;height:22px;vertical-align:-5px;margin-right:9px;accent-color:#22c55e}
.preset-card:has(input:checked){border-color:#22c55e;background:#12271a}
.preset-name{font-size:17px;font-weight:700;color:#e8ecf3}
.preset-traits{display:block;margin-top:6px;color:#aebbd2;font-size:14px}
.preset-reason{display:block;margin-top:6px;color:#fbbf24;font-size:13px}
.pbadge{border-radius:6px;padding:2px 8px;font-size:12px;margin-left:8px;vertical-align:2px}
.pbadge.on{background:#14532d;color:#86efac}
.pbadge.off{background:#5b4a1a;color:#fde68a}
form:has(.preset-radio[value="groq"]:checked) .custom-asr-fields,
form:has(.preset-radio[value="chirp"]:checked) .custom-asr-fields{display:none}

/* ---------- Thu vien ---------- */
.libtabs{position:sticky;top:0;z-index:5;display:flex;gap:6px;flex-wrap:wrap;
  background:#0f1420;padding:8px 0}
.libtabs button{flex:1;background:#171e2e;color:#aebbd2;border:1px solid #26314a;
  border-radius:8px;padding:12px 4px;font-size:15px;cursor:pointer;
  transition:background-color .15s ease,color .15s ease}
.libtabs button.on{background:#2b6cb0;color:#fff;border-color:#2b6cb0}
.libcard{background:#171e2e;border:1px solid #26314a;border-radius:10px;padding:12px;margin:8px 0}
.libcard h3{margin:4px 0 6px}
.libcard .meta{color:#8fa1bd;font-size:13px}
.libactions{margin-top:8px;display:flex;gap:8px;flex-wrap:wrap}
.audiorow{display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  border-top:1px dashed #33456b;padding:10px 0}
.audiorow .ainfo{font-size:14px}
.audiorow .fname{flex:1 1 170px;min-width:0;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;font-size:14px}
.audiorow .acts{display:flex;gap:8px;flex:none;flex-wrap:wrap}
.audiorow audio{width:100%;height:40px}
.mp3done{display:block;background:#12271a;border:1px solid #22c55e;border-radius:10px;
  padding:12px;margin-top:10px}
.mp3done .fname{display:block;margin-top:2px;font-weight:600;word-break:break-all}
.mp3done .acts{display:flex;gap:8px;margin-top:10px}
.mp3done .acts .dlbtn{flex:1}
#mp3player{border-radius:10px;background:#171e2e;padding:6px;width:100%}
.mp3tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}
.mp3tools input[type=search]{flex:1 1 160px;min-width:0}
.mp3tools .mp3all{display:inline-flex;align-items:center;gap:6px;color:#aebbd2;font-size:14px;white-space:nowrap}
.mp3tools .mp3count{color:#8fa1bd;font-size:13px;white-space:nowrap;margin-left:auto}
.mp3tools .dlbtn:disabled{opacity:.45}
.mp3row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  border-top:1px dashed #33456b;padding:10px 0}
.mp3row .chk{flex:none;width:22px;height:22px;margin:0;accent-color:#22c55e}
.mp3row .fname{flex:1 1 150px;min-width:0;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;font-size:14px}
.mp3row .meta{color:#8fa1bd;font-size:12px}
.mp3row .acts{display:flex;gap:8px;flex:none;flex-wrap:wrap}
.mp3row.playing{background:#10241a;border-radius:8px;box-shadow:inset 0 0 0 1px #22c55e}

/* ---------- Log ---------- */
pre{background:#0a0f1c;border:1px solid #26314a;border-radius:8px;padding:10px;
  overflow:auto;font-size:12px;max-height:480px}

/* ---------- Di dong ---------- */
@media (max-width:768px){
  .wrap{padding:10px}
  h1{font-size:20px} h2{font-size:17px}
  .card{padding:14px}
  input:not([type=radio]):not([type=checkbox]),select,textarea{font-size:16px;padding:13px 12px}
  .btn{width:100%;padding:15px}
  button,.abtn,.dlbtn{min-height:44px}
  .preset-card{padding:12px}
  pre{font-size:11px}
  .card table{table-layout:auto}
  .card table,.card tbody,.card tr,.card td,.card th{display:block;width:100%}
  .card td,.card th{padding:3px 0;border-bottom:1px dashed #26314a}
  .card td:first-child{width:auto}
  .libtabs{display:grid;grid-template-columns:1fr 1fr;gap:8px}
  .libtabs button{width:100%}
  audio{width:100%}
}

/* ---------- Nghé UI Design System (Aurora Dark + Glass + Micro-Motion) ---------- */
:root{
  --ng-bg:#0a0f1e;--ng-surface:#0f1730;--ng-surface-2:#162040;
  --ng-border:rgba(148,163,196,.18);--ng-border-hi:rgba(56,189,248,.38);
  --ng-text:#eef2ff;--ng-muted:#94a3c4;--ng-accent:#38bdf8;
  --ng-ok:#22c55e;--ng-emerald:#10b981;--ng-cyan:#06b6d4;
  --ng-blue:#3b82f6;--ng-violet:#8b5cf6;--ng-pink:#ec4899;
  --ng-warn:#f59e0b;--ng-bad:#ef4444;
  --ng-r-card:16px;--ng-r-ctrl:12px;--ng-r-pill:999px;
}
body{
  background:
    radial-gradient(920px 520px at 8% -6%,rgba(59,130,246,.22),transparent 62%),
    radial-gradient(760px 460px at 95% 4%,rgba(139,92,246,.20),transparent 60%),
    radial-gradient(640px 420px at 50% 108%,rgba(16,185,129,.12),transparent 60%),
    var(--ng-bg);
  color:var(--ng-text);min-height:100vh;background-attachment:fixed;
}
.wrap{max-width:960px}
.ng-hero{
  display:flex;align-items:center;gap:14px;padding:18px 20px;margin:0 0 14px;
  border-radius:var(--ng-r-card);
  background:linear-gradient(135deg,rgba(15,23,48,.92),rgba(22,32,64,.82));
  border:1px solid var(--ng-border);
  box-shadow:0 12px 32px rgba(2,6,23,.48),inset 0 1px 0 rgba(255,255,255,.07);
}
.ng-hero-meta{flex:1;min-width:0}
.ng-hero h1{margin:0;font-size:21px;line-height:1.25;letter-spacing:-.01em}
.ng-hero-sub{color:var(--ng-muted);font-size:12px;margin-top:4px;overflow-wrap:anywhere}
.ng-live-pill{
  display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:var(--ng-r-pill);
  font-size:11.5px;font-weight:700;color:#a7f3d0;
  background:linear-gradient(135deg,rgba(16,185,129,.22),rgba(6,182,212,.16));
  border:1px solid rgba(16,185,129,.42);white-space:nowrap;
}
.ng-orb{
  width:42px;height:42px;flex:0 0 42px;border-radius:50%;position:relative;
  background:radial-gradient(circle at 32% 30%,#7dd3fc 0%,#3b82f6 42%,#8b5cf6 78%,#1e1b4b 100%);
  box-shadow:0 0 24px rgba(56,189,248,.42),inset 0 -4px 10px rgba(10,15,30,.55);
  animation:ng-breathe 3.6s ease-in-out infinite;
}
.ng-orb::after{
  content:"";position:absolute;inset:-4px;border-radius:50%;
  border:1px solid rgba(56,189,248,.34);animation:ng-halo 3.6s ease-out infinite;
}
@keyframes ng-breathe{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
@keyframes ng-halo{0%{transform:scale(.95);opacity:.65}75%,100%{transform:scale(1.24);opacity:0}}
.ng-eq{display:inline-flex;align-items:flex-end;gap:2.5px;height:14px;margin-right:4px}
.ng-eq span{
  width:3px;border-radius:2px;background:linear-gradient(180deg,var(--ng-cyan),var(--ng-violet));
  animation:ng-bars .95s ease-in-out infinite alternate;
}
.ng-eq span:nth-child(2){animation-delay:.18s}
.ng-eq span:nth-child(3){animation-delay:.36s}
.ng-eq span:nth-child(4){animation-delay:.12s}
@keyframes ng-bars{0%{height:4px;opacity:.55}100%{height:14px;opacity:1}}
.ng-nav{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px}
.ng-nav a{
  display:inline-flex;align-items:center;gap:6px;padding:8px 13px;border-radius:var(--ng-r-pill);
  background:rgba(15,23,48,.78);border:1px solid var(--ng-border);color:var(--ng-text);
  text-decoration:none;font-size:13px;font-weight:600;transition:all .16s ease;
}
.ng-nav a:hover{border-color:var(--ng-border-hi);background:var(--ng-surface-2);transform:translateY(-1px)}
.ng-nav a.act{
  background:linear-gradient(135deg,rgba(59,130,246,.32),rgba(139,92,246,.28));
  border-color:var(--ng-border-hi);color:#fff;
}
.ng-ico{width:16px;height:16px;vertical-align:-3px;flex:0 0 auto;opacity:.92}
.card{
  background:linear-gradient(180deg,rgba(15,23,48,.92),rgba(12,19,39,.92));
  border:1px solid var(--ng-border);border-radius:var(--ng-r-card);
  box-shadow:0 10px 26px rgba(2,6,23,.4),inset 0 1px 0 rgba(255,255,255,.05);
}
.card h2{display:flex;align-items:center;gap:8px;font-size:16.5px;margin-bottom:12px}
.strip{gap:8px;margin-bottom:14px}
.chip{
  background:rgba(15,23,48,.86);border:1px solid var(--ng-border);
  border-radius:var(--ng-r-pill);padding:6px 12px;transition:border-color .16s ease;
}
.chip:hover{border-color:var(--ng-border-hi)}
input,select,textarea{
  background:rgba(10,15,30,.82);border:1px solid var(--ng-border);
  border-radius:var(--ng-r-ctrl);color:var(--ng-text);transition:border-color .15s ease,box-shadow .15s ease;
}
input:focus,select:focus,textarea:focus{
  outline:none;border-color:var(--ng-cyan);box-shadow:0 0 0 3px rgba(6,182,212,.16);
}
.btn,button[type=submit]{
  border-radius:var(--ng-r-ctrl);
  background:linear-gradient(135deg,var(--ng-emerald),var(--ng-cyan));color:#041218;font-weight:700;
  border:1px solid rgba(255,255,255,.14);box-shadow:0 6px 18px rgba(16,185,129,.25);
  transition:transform .12s ease,filter .16s ease;
}
.btn:hover{filter:brightness(1.07)}
.btn:active{transform:scale(.98)}
.btn.danger{background:linear-gradient(135deg,#ef4444,#b91c1c);color:#fff;box-shadow:0 6px 18px rgba(239,68,68,.24)}
.btn.sec{background:rgba(22,32,64,.9);color:var(--ng-text);border:1px solid var(--ng-border);box-shadow:none}
.preset-card{
  background:rgba(10,15,30,.64);border:1px solid var(--ng-border);border-radius:var(--ng-r-ctrl);
  transition:border-color .16s ease,background .16s ease,transform .12s ease;
}
.preset-card:has(input:checked){
  border-color:var(--ng-cyan);background:linear-gradient(135deg,rgba(6,182,212,.16),rgba(59,130,246,.14));
  box-shadow:0 0 0 1px rgba(6,182,212,.25);
}
.ng-tts-pills{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px}
.ng-tts-pill{
  display:inline-flex;align-items:center;gap:7px;padding:9px 13px;border-radius:var(--ng-r-pill);
  background:rgba(10,15,30,.72);border:1px solid var(--ng-border);cursor:pointer;font-size:13.5px;font-weight:600;
  transition:all .15s ease;user-select:none;
}
.ng-tts-pill input{width:auto;margin:0;accent-color:var(--ng-cyan)}
.ng-tts-pill.is-active,.ng-tts-pill:has(input:checked){
  background:linear-gradient(135deg,rgba(16,185,129,.22),rgba(6,182,212,.2));
  border-color:var(--ng-cyan);color:#ecfeff;box-shadow:0 4px 14px rgba(6,182,212,.18);
}
.tts-box{margin-top:8px;border:1px solid var(--ng-border);border-radius:var(--ng-r-ctrl);padding:12px 14px;background:rgba(10,15,30,.5)}
.tts-box.is-hidden{display:none}
.tts-box.is-active{border-color:rgba(6,182,212,.45);background:linear-gradient(180deg,rgba(15,28,58,.82),rgba(10,15,30,.68))}
details.ng-details{
  margin-top:10px;border:1px dashed var(--ng-border);border-radius:var(--ng-r-ctrl);
  padding:8px 12px;background:rgba(10,15,30,.4);
}
details.ng-details>summary{
  cursor:pointer;font-size:13px;font-weight:600;color:var(--ng-muted);list-style:none;
  display:flex;align-items:center;justify-content:space-between;padding:4px 0;
}
details.ng-details>summary::-webkit-details-marker{display:none}
details.ng-details>summary::after{content:"▸";font-size:12px;transition:transform .16s ease}
details.ng-details[open]>summary::after{transform:rotate(90deg);color:var(--ng-cyan)}
details.ng-details[open]>summary{color:var(--ng-text);margin-bottom:8px}
.savebar{
  position:sticky;bottom:10px;z-index:20;margin:14px 0 0;padding:10px;border-radius:var(--ng-r-card);
  background:rgba(10,15,30,.92);border:1px solid var(--ng-border-hi);
  backdrop-filter:blur(10px);display:flex;flex-wrap:wrap;gap:10px;align-items:center;
}
.savebar .btn{flex:1 1 260px}
.ok{background:rgba(16,185,129,.14);border:1px solid rgba(34,197,94,.42);border-radius:var(--ng-r-ctrl)}
.err{background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.44);border-radius:var(--ng-r-ctrl)}
.warn{background:rgba(245,158,11,.13);border:1px solid rgba(245,158,11,.4);border-radius:var(--ng-r-ctrl)}
.ng-login-card{max-width:440px;margin:32px auto}
@media (prefers-reduced-motion:reduce){
  .ng-orb,.ng-orb::after,.ng-eq span{animation:none!important}
  *{transition:none!important}
}
/* ===== Voice Studio Pro Max (2026-12-26) ===== */
.vs-shell{max-width:760px;margin:0 auto;padding:8px 2px 96px}
.vs-hero{position:relative;overflow:hidden;border:1px solid rgba(126,217,87,.35);border-radius:24px;padding:24px 22px;margin:10px 0 16px;background:radial-gradient(520px 260px at 85% -40%,rgba(126,217,87,.35),transparent 60%),linear-gradient(145deg,#0a5b35,#07351f 62%,#0b1120);box-shadow:0 18px 44px rgba(0,0,0,.35)}
.vs-hero h1{font-size:30px;line-height:1.12;margin:0 0 8px;letter-spacing:-.02em}
.vs-hero p{margin:0;color:#d7f5cf;font-size:15px;line-height:1.55}
.vs-live{display:inline-flex;align-items:center;gap:8px;margin-top:16px;padding:8px 12px;border-radius:999px;background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.22);font-weight:700;font-size:14px}
.vs-live i{width:10px;height:10px;border-radius:50%;background:#7ed957;box-shadow:0 0 0 5px rgba(126,217,87,.18)}
.vs-card{background:linear-gradient(180deg,#172237,#121a2b);border:1px solid #2a3852;border-radius:20px;padding:20px;margin-bottom:14px;box-shadow:0 10px 28px rgba(0,0,0,.24)}
.vs-card h2{font-size:18px;margin:0 0 6px;color:#fff}
.vs-card h2:before{display:none}
.vs-sub{color:#9fb0cc;font-size:14px;line-height:1.5;margin:0 0 14px}
.vs-providers{display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:10px}
.vs-provider{margin:0;cursor:pointer}
.vs-provider input{position:absolute;opacity:0;pointer-events:none}
.vs-provider span{display:flex;flex-direction:column;gap:4px;min-height:76px;padding:14px;border-radius:16px;border:1px solid #33456b;background:#0b1120;color:#dbeafe;transition:.16s}
.vs-provider small{color:#8fa1bd;font-weight:500;line-height:1.35}
.vs-provider input:checked+span{border-color:#7ed957;background:linear-gradient(160deg,rgba(10,91,53,.85),rgba(11,17,32,.95));box-shadow:0 0 0 3px rgba(126,217,87,.16)}
.vs-provider input:focus-visible+span{outline:3px solid #7ed957;outline-offset:2px}
.vs-speed-head{display:flex;justify-content:space-between;align-items:center;gap:12px}
.vs-speed-val{font-size:30px;font-weight:850;color:#7ed957;letter-spacing:-.03em}
.vs-range{width:100%;height:48px;accent-color:#22c55e;cursor:pointer}
.vs-presets{display:flex;flex-wrap:wrap;gap:8px}
.vs-presets button{min-height:44px;padding:9px 14px;border-radius:999px;border:1px solid #33456b;background:#0b1120;color:#dbeafe;font-weight:700;cursor:pointer}
.vs-presets button.on{background:#0a5b35;border-color:#7ed957;color:#fff}
.vs-actions{position:sticky;bottom:10px;z-index:8;display:grid;grid-template-columns:1fr 1.35fr;gap:10px;padding:10px;border-radius:20px;background:rgba(11,17,32,.92);border:1px solid #2a3852;backdrop-filter:blur(14px)}
.vs-actions button{min-height:58px;border-radius:15px;border:0;font-size:17px;font-weight:850;cursor:pointer}
.vs-preview{background:#23406b;color:#fff}
.vs-save{background:linear-gradient(180deg,#12a150,#0a5b35);color:#fff;box-shadow:0 10px 24px rgba(10,91,53,.4)}
.vs-actions button:disabled{opacity:.55;cursor:wait}
.vs-toast{display:none;margin:0 0 14px;padding:14px 16px;border-radius:15px;font-weight:700;line-height:1.45}
.vs-toast.ok{display:block;background:#14532d;border:1px solid #22c55e}
.vs-toast.err{display:block;background:#5b1a1a;border:1px solid #ef4444}
.vs-admin{display:flex;justify-content:space-between;gap:12px;align-items:center;color:#8fa1bd;font-size:14px;padding:4px 4px 18px}
.vs-admin a{font-weight:750}
@media(max-width:560px){.vs-hero h1{font-size:27px}.vs-actions{grid-template-columns:1fr 1.2fr}.vs-card{padding:17px}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;scroll-behavior:auto!important}}
"""

def esc(v):
    return html.escape("" if v is None else str(v), quote=True)



# ===================== Thu vien mau (library) =====================
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

LIBRARY_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "library.json")
LIB_TYPES = {"truyen": "Truyện", "tho": "Thơ", "van": "Bài viết", "khac": "Văn bản"}
LIB_MAX_CHARS = 200000


def lib_load():
    try:
        with open(LIBRARY_PATH, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("items", []) if isinstance(data, dict) else data
        return [it for it in items if isinstance(it, dict)]
    except Exception:
        return []


def lib_save(items):
    tmp = LIBRARY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"items": items}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LIBRARY_PATH)


def lib_add(title, typ, content, source):
    items = lib_load()
    item = {
        "id": "lib-" + secrets.token_hex(4),
        "title": title.strip(),
        "type": typ if typ in LIB_TYPES else "khac",
        "content": content.strip(),
        "source": source,
        "created_at": datetime.now(timezone(timedelta(hours=7))).isoformat(),
    }
    items.append(item)
    lib_save(items)
    return item


# ===================== [GF ONLINE-SRC] Nguon truyen online =====================
SRC_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "library_sources.json")
SRC_KINDS = {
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


def src_load():
    try:
        with open(SRC_PATH, encoding="utf-8") as f:
            data = json.load(f)
        srcs = data.get("sources", []) if isinstance(data, dict) else data
        return [s for s in srcs if isinstance(s, dict)]
    except Exception:
        return []


def src_save(srcs):
    tmp = SRC_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"sources": srcs}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SRC_PATH)


def src_add(name, url, kind, note):
    srcs = src_load()
    entry = {
        "id": "src-" + secrets.token_hex(4),
        "name": name.strip(),
        "url": url.strip(),
        "kind": kind if kind in SRC_KINDS else "khac",
        "note": note.strip(),
        "created_at": datetime.now(timezone(timedelta(hours=7))).isoformat(),
    }
    srcs.append(entry)
    src_save(srcs)
    return entry


class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.paras = []
        self.article_paras = []
        self._article = 0
        self._in_title = False
        self._cur = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "nav", "footer", "header"):
            self._skip += 1
        elif tag == "article":
            self._article += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "h1", "h2", "li", "blockquote") and not self._skip:
            self._cur = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "nav", "footer", "header") and self._skip:
            self._skip -= 1
        elif tag == "article" and self._article:
            self._article -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in ("p", "h1", "h2", "li", "blockquote") and self._cur is not None:
            txt = " ".join("".join(self._cur).split())
            if len(txt) >= 2:
                self.paras.append(txt)
                if self._article > 0:
                    self.article_paras.append(txt)
            self._cur = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
        if self._cur is not None:
            self._cur.append(data)


def lib_fetch_url(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    })
    with urllib.request.urlopen(req, timeout=25) as r:
        raw = r.read(3000000)
        charset = r.headers.get_content_charset() or "utf-8"
        ctype = r.headers.get("Content-Type") or ""
    text = raw.decode(charset, errors="replace")
    if "text/plain" in ctype or "<" not in text[:2000]:
        return "", text.strip()
    ex = _Extractor()
    ex.feed(text)
    src = ex.article_paras if len("\n\n".join(ex.article_paras)) >= 200 else ex.paras
    body = "\n\n".join(p for p in src if len(p) >= 40)
    if len(body) < 200:
        body = "\n\n".join(src)
    return ex.title.strip(), body.strip()


# ===================== [GF-APK] Audio thu vien =====================
LIB_AUDIO_DIR = os.path.join(os.path.dirname(CONFIG_PATH), "library_audio")
CONTAINER_DATA = "/opt/xiaozhi-esp32-server/data"
RENDER_JOBS = {}
RENDER_LOCK = threading.Lock()


def lib_chunks(content):
    """Cat noi dung thanh doan <=400 ky tu - KHOP thuat toan cua bot (library.py)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if len(p) > 400:
            if cur:
                out.append(cur)
                cur = ""
            sents = re.split(r"(?<=[.!?…])\s+", p)
            for sn in sents:
                if len(cur) + len(sn) + 1 <= 400:
                    cur = (cur + " " + sn).strip()
                else:
                    if cur:
                        out.append(cur)
                    cur = sn
            continue
        if len(cur) + len(p) + 2 <= 400:
            cur = (cur + "\n" + p).strip() if cur else p
        else:
            if cur:
                out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return out



# ------------------------------------------------------------------
# [GF TTS-SVC] Quan ly service engine TTS local theo giong dang chon.
# Chon giong nao tren Panel thi chi engine cua giong do duoc bat; cac
# engine local khac tat de tiet kiem RAM (VieNeu ~1 GB, VietVoice ~4.7 GB).
# Engine cloud (GoogleTTS, EdgeTTS, VieNeuCloud) khong co service local.
TTS_LOCAL_SERVICES = {
    "VieNeuTTS": ("vieneu-tts", "http://172.24.0.1:8010/v1/models", 180),
    "VietVoiceTTS": ("vietvoice-tts", "http://172.24.0.1:8023/health", 600),
}


def _svc_active(unit):
    try:
        rc, out, _ = run_cmd(["systemctl", "is-active", unit], timeout=15)
        return rc == 0 and out.strip() == "active"
    except Exception:
        return False


def _svc_wait_health(block_name, url, timeout_s):
    need_ready = (block_name == "VietVoiceTTS")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(urllib.request.Request(url), timeout=5) as r:
                body = r.read().decode("utf-8", "ignore")
            if not need_ready:
                return True
            if '"ready":true' in body.replace(" ", ""):
                return True
        except urllib.error.HTTPError:
            if not need_ready:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def _svc_ensure_running(block_name):
    """Bat service engine local cua block va cho san sang. Khong nem loi."""
    ent = TTS_LOCAL_SERVICES.get(block_name)
    if not ent:
        return
    unit, url, wait_s = ent
    try:
        if not _svc_active(unit):
            rc, _, err = run_cmd(["sudo", "-n", "systemctl", "start", unit], timeout=90)
            if rc != 0:
                oplog("TTS-SVC start %s FAIL: %s" % (unit, (err or "")[-200:]))
                return
            oplog("TTS-SVC started %s (block %s)" % (unit, block_name))
        if _svc_wait_health(block_name, url, wait_s):
            oplog("TTS-SVC ready %s" % unit)
        else:
            oplog("TTS-SVC %s chua san sang sau %ds" % (unit, wait_s))
    except Exception as e:
        oplog("TTS-SVC ensure %s error: %s" % (unit, e))


def _svc_stop(block_name):
    ent = TTS_LOCAL_SERVICES.get(block_name)
    if not ent:
        return
    unit = ent[0]
    try:
        if not _svc_active(unit):
            return
        rc, _, err = run_cmd(["sudo", "-n", "systemctl", "stop", unit], timeout=90)
        if rc == 0:
            oplog("TTS-SVC stopped %s (block %s)" % (unit, block_name))
        else:
            oplog("TTS-SVC stop %s FAIL: %s" % (unit, (err or "")[-200:]))
    except Exception as e:
        oplog("TTS-SVC stop %s error: %s" % (unit, e))


def tts_services_reconcile(selected_name):
    """Dong bo service theo giong dang chon cho board (chay nen):
    engine duoc chon thi bat, moi engine local khac thi tat."""
    def _run():
        for bname in TTS_LOCAL_SERVICES:
            if bname != selected_name:
                _svc_stop(bname)
        if selected_name in TTS_LOCAL_SERVICES:
            _svc_ensure_running(selected_name)
    threading.Thread(target=_run, daemon=True).start()


# [GF TTS-SVC] Dem tham chieu job dang muon engine + gioi han 2 job song
# song moi engine local. Truoc day moi job tu tat engine khi xong: job xong
# som tat engine duoi chan job dang chay -> loi 111 Connection refused;
# nhieu job song song cung khien engine tra 429. Nay chi job cuoi cung
# moi tat engine, job thua 2 phai xep hang cho.
_BORROW_LOCK = threading.Lock()
_BORROW_COUNT = {}
_BORROW_SEM = {}
_BORROW_OWNED = set()


def _tts_borrow_engine(block_name):
    """Job render (MP3/thu vien) can engine local: bat neu dang tat va
    gioi han so job song song dung engine (khop max_streams cua engine).
    Luon tra ve ten block de release doi xung, ke ca khi la giong dang chon."""
    if block_name not in TTS_LOCAL_SERVICES:
        return ""
    selected, _ = lib_tts_block()
    sem = _BORROW_SEM.setdefault(block_name, threading.Semaphore(2))
    sem.acquire()
    with _BORROW_LOCK:
        _BORROW_COUNT[block_name] = _BORROW_COUNT.get(block_name, 0) + 1
        if block_name != selected:
            _BORROW_OWNED.add(block_name)
    _svc_ensure_running(block_name)
    return block_name


def _tts_release_engine(block_name):
    if not block_name:
        return
    last = False
    owned = False
    with _BORROW_LOCK:
        n = _BORROW_COUNT.get(block_name, 0) - 1
        if n > 0:
            _BORROW_COUNT[block_name] = n
        else:
            _BORROW_COUNT.pop(block_name, None)
            last = True
            owned = block_name in _BORROW_OWNED
            _BORROW_OWNED.discard(block_name)
    sem = _BORROW_SEM.get(block_name)
    if sem:
        try:
            sem.release()
        except ValueError:
            pass
    if last and owned:
        _svc_stop(block_name)



def _fix_wav_header(audio):
    """VieNeu/VietVoice tra WAV streaming: RIFF/data size = 0xFFFFFFFF.
    Android MediaPlayer (app Nghe2 nghe thu) khong phat duoc file nhu vay
    (im lang, khong bao loi). Ghi lai dung kich thuoc that."""
    try:
        if len(audio) < 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            return audio
        b = bytearray(audio)
        b[4:8] = (len(b) - 8).to_bytes(4, "little")
        i = 12
        while i + 8 <= len(b):
            cid = bytes(b[i:i+4]); csz = int.from_bytes(b[i+4:i+8], "little")
            if cid == b"data":
                b[i+4:i+8] = (len(b) - (i + 8)).to_bytes(4, "little")
                break
            if csz == 0xFFFFFFFF:
                break
            i += 8 + csz + (csz & 1)
        return bytes(b)
    except Exception:
        return audio

def _tts_speech(name, blk, text, timeout=900, attempts=4):
    """Goi API TTS cho 1 doan, retry khi engine dang khoi dong / 429 / loi mang."""
    payload = {"model": blk.get("model"), "input": text,
               "voice": blk.get("voice"),
               "response_format": (blk.get("format") or "mp3")}
    try:
        payload["speed"] = float(blk.get("speed", 1))
    except Exception:
        pass
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer %s" % blk.get("api_key", "")}
    last = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(blk.get("api_url"), data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _fix_wav_header(r.read())
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or 500 <= e.code < 600:
                time.sleep(2 + attempt * 2)
                continue
            raise
        except Exception as e:
            last = e
            try:
                if name in TTS_LOCAL_SERVICES:
                    _svc_ensure_running(name)
            except Exception:
                pass
            time.sleep(2 + attempt * 2)
    if isinstance(last, urllib.error.HTTPError) and last.code == 429:
        raise RuntimeError("Nha cung cap giong dang ban/gioi han (429) sau %d lan thu; thu lai sau it phut." % attempts)
    raise last if last else RuntimeError("TTS loi khong ro")


def lib_tts_block():
    _, data = read_config()
    name = (data.get("selected_module", {}) or {}).get("TTS", "")
    blk = (data.get("TTS", {}) or {}).get(name, {}) or {}
    return name, blk


def lib_item_block(item):
    """Block TTS hieu luc cho mot muc thu vien: giong rieng cua muc neu co."""
    prov = (item or {}).get("tts_provider", "")
    if prov:
        _, data = read_config()
        blk = (data.get("TTS", {}) or {}).get(prov)
        if isinstance(blk, dict) and blk.get("type") == "openai":
            blk = dict(blk)
            if item.get("tts_voice"):
                blk["voice"] = item["tts_voice"]
            return prov, blk
    return lib_tts_block()


def lib_cache_key(item):
    _, blk = lib_item_block(item)
    raw = blk.get("speed", blk.get("speech_rate", ""))
    try:
        speed_s = str(float(raw))
    except Exception:
        speed_s = str(raw)
    h = hashlib.sha256()
    h.update(("%s|%s|%s|" % (blk.get("model", "?"), blk.get("voice", "?"), speed_s)).encode("utf-8"))
    h.update(item.get("content", "").encode("utf-8"))
    return h.hexdigest()[:16]


def lib_audio_files(item):
    base = os.path.join(LIB_AUDIO_DIR, item.get("id", ""))
    if not os.path.isdir(base):
        return []
    cand = os.path.join(base, lib_cache_key(item))
    if not os.path.isdir(cand):
        subs = [os.path.join(base, d) for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))]
        if not subs:
            return []
        cand = max(subs, key=lambda d: len(os.listdir(d)))
    by_idx = {}
    for f in sorted(os.listdir(cand)):
        m = re.match(r"chunk-(\d+)\.(ogg|mp3)$", f)
        if m:
            idx = int(m.group(1))
            if idx not in by_idx or m.group(2) == "ogg":
                by_idx[idx] = (idx, os.path.join(cand, f), m.group(2))
    return [by_idx[k] for k in sorted(by_idx)]


def ogg_duration_s(path):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200000))
            data = f.read()
        idx = data.rfind(b"OggS")
        if idx < 0 or idx + 14 > len(data):
            return None
        return round(struct.unpack("<Q", data[idx + 6:idx + 14])[0] / 48000.0, 1)
    except Exception:
        return None


MP3_DIR = os.path.join(APP_DIR, "mp3")
MP3_JOBS = {}
MP3_LOCK = threading.Lock()
AUDIO_EXPORT_EXTS = (".ogg", ".mp3")
VOICE_OGG_FFMPEG_ARGS = [
    "-vn", "-c:a", "libopus", "-b:a", "20k",
    "-ac", "1", "-ar", "16000", "-application", "voip",
]


def _audio_ext(blk):
    fmt = str((blk or {}).get("format") or "mp3").strip().lower().lstrip(".")
    return fmt if re.match(r"^[a-z0-9]{2,5}$", fmt) else "mp3"

# [GF MP3 AUTOCLEAN] File da nghe thu (inline=1) nhung khong tai se tu xoa
# sau ~5 phut ke tu lan nghe thu cuoi. File da tai (khong inline) duoc mien.
MP3_STATE_FILE = os.path.join(APP_DIR, "mp3_state.json")
MP3_STATE = {}
MP3_STATE_LOCK = threading.Lock()
MP3_PREVIEW_TTL = 300  # giay


def _mp3_state_load():
    global MP3_STATE
    try:
        with open(MP3_STATE_FILE, "r", encoding="utf-8") as f:
            MP3_STATE = json.load(f) or {}
    except Exception:
        MP3_STATE = {}


def _mp3_state_save():
    try:
        tmp = MP3_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(MP3_STATE, f)
        os.replace(tmp, MP3_STATE_FILE)
    except Exception:
        pass


def mp3_mark(name, preview=False, download=False):
    now = time.time()
    with MP3_STATE_LOCK:
        st = MP3_STATE.get(name) or {}
        changed = False
        if preview and now - float(st.get("preview_at") or 0) > 10:
            st["preview_at"] = now
            changed = True
        if download and not st.get("downloaded"):
            st["downloaded"] = True
            changed = True
        if changed:
            MP3_STATE[name] = st
            _mp3_state_save()


MP3_CACHE_DIR = os.path.join(MP3_DIR, ".mp3cache")


def _mp3_ensure_mp3(name):
    """Ban .mp3 cua mot file .ogg trong MP3_DIR. Quy uoc rieng cua
    module Tao MP3: file TAI VE la .mp3, ban NGHE TRUC TIEP (inline)
    van la .ogg. Transcode 1 lan bang ffmpeg trong container roi
    cache vao .mp3cache; tra duong dan mp3 hoac None neu loi (caller
    fallback ve file goc, khong lam hong luot tai)."""
    if not name.endswith(".ogg"):
        return None
    src = os.path.join(MP3_DIR, name)
    if not os.path.exists(src):
        return None
    dst = os.path.join(MP3_CACHE_DIR, name[:-4] + ".mp3")
    try:
        if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            return dst
        os.makedirs(MP3_CACHE_DIR, exist_ok=True)
        stem = "/tmp/dlconv-" + hashlib.md5(name.encode("utf-8")).hexdigest()[:10]
        rc, _, err = run_cmd(["docker", "cp", src,
                              "%s:%s.ogg" % (CONTAINER, stem)], timeout=60)
        if rc != 0:
            raise RuntimeError(err or "docker cp vao loi")
        rc, _, err = run_cmd(["docker", "exec", CONTAINER, "ffmpeg", "-y",
                              "-v", "error", "-i", stem + ".ogg",
                              "-codec:a", "libmp3lame", "-q:a", "4",
                              "-ar", "32000", stem + ".mp3"], timeout=120)
        if rc != 0:
            raise RuntimeError(err or "ffmpeg loi")
        rc, _, err = run_cmd(["docker", "cp", "%s:%s.mp3" % (CONTAINER, stem),
                              dst], timeout=60)
        if rc != 0:
            raise RuntimeError(err or "docker cp ra loi")
        run_cmd(["docker", "exec", CONTAINER, "rm", "-f",
                 stem + ".ogg", stem + ".mp3"], timeout=30)
        oplog("LIBRARY mp3 download-convert: %s -> mp3" % name)
        return dst
    except Exception as e:
        oplog("LIBRARY mp3 download-convert loi %s: %s" % (name, e))
        return None


def _mp3_sweeper():
    while True:
        try:
            time.sleep(30)
            now = time.time()
            with MP3_STATE_LOCK:
                changed = False
                for name in list(MP3_STATE.keys()):
                    st = MP3_STATE.get(name) or {}
                    fp = os.path.join(MP3_DIR, name)
                    if not os.path.exists(fp):
                        MP3_STATE.pop(name, None)
                        changed = True
                        continue
                    pv = st.get("preview_at")
                    if pv and not st.get("downloaded") \
                            and now - float(pv) > MP3_PREVIEW_TTL:
                        try:
                            os.unlink(fp)
                            tx = os.path.join(MP3_DIR, name[:-4] + ".txt")
                            if os.path.exists(tx):
                                os.unlink(tx)
                            cmp3 = os.path.join(MP3_CACHE_DIR,
                                                name[:-4] + ".mp3")
                            if os.path.exists(cmp3):
                                os.unlink(cmp3)
                            oplog("LIBRARY mp3 autoclean: %s "
                                  "(nghe thu, khong tai)" % name)
                        except OSError:
                            pass
                        MP3_STATE.pop(name, None)
                        changed = True
                if changed:
                    _mp3_state_save()
            try:
                with MP3_LOCK:
                    _jobs = list(MP3_JOBS.items())
                for _jid, _job in _jobs:
                    if _job.get("state") == "done" and _job.get("finished_at") \
                            and now - float(_job["finished_at"]) > 1800:
                        _wd = os.path.join(MP3_DIR, ".work-" + _jid)
                        if os.path.isdir(_wd):
                            shutil.rmtree(_wd, ignore_errors=True)
                        with MP3_LOCK:
                            MP3_JOBS.pop(_jid, None)
            except Exception:
                pass
        except Exception:
            pass



def _mp3_run(job_id, title, content, provider="", voice="", speed=""):
    def upd(**kw):
        with MP3_LOCK:
            MP3_JOBS.setdefault(job_id, {}).update(kw)
    borrowed = ""
    work = ""
    try:
        name, blk = lib_tts_block()
        if provider:
            _, cfg = read_config()
            pb = (cfg.get("TTS", {}) or {}).get(provider)
            if isinstance(pb, dict) and pb.get("type") == "openai":
                name, blk = provider, dict(pb)
                if voice:
                    blk["voice"] = voice
        sv = None
        if speed:
            try:
                sv = float(speed)
                if not (0.5 <= sv <= 2.0) or sv == 1.0:
                    sv = None
            except Exception:
                sv = None
        if blk.get("type") != "openai":
            upd(state="error", error="Provider %s (type %s) chua ho tro tao MP3 tu Panel" % (name, blk.get("type")))
            return
        borrowed = _tts_borrow_engine(name)
        chunks = lib_chunks(content)
        upd(state="running", done=0, total=len(chunks), error="")
        os.makedirs(MP3_DIR, exist_ok=True)
        work = os.path.join(MP3_DIR, ".work-" + job_id)
        os.makedirs(work, exist_ok=True)
        with open(os.path.join(work, "article.txt"), "w", encoding="utf-8") as f:
            f.write(content)
        in_ext = _audio_ext(blk)
        names = []
        for i, text in enumerate(chunks):
            audio = _tts_speech(name, blk, text)
            fn = "part-%03d.%s" % (i, in_ext)
            with open(os.path.join(work, fn), "wb") as f:
                f.write(audio)
            names.append(fn)
            upd(done=i + 1)
        slug = re.sub(r"[^a-zA-Z0-9]+", "-",
                      unicodedata.normalize("NFKD", title or "audio")
                      .encode("ascii", "ignore").decode("ascii")).strip("-").lower() or "audio"
        out_name = "%s-%s.ogg" % (slug, time.strftime("%Y%m%d-%H%M%S"))
        with open(os.path.join(work, "list.txt"), "w", encoding="utf-8") as f:
            f.write("".join("file '%s'\n" % n for n in names))
        rc, _, err = run_cmd(["docker", "exec", CONTAINER, "mkdir", "-p", "/tmp/mp3work"], timeout=60)
        if rc != 0:
            raise RuntimeError("mkdir: %s" % (err or "")[:200])
        rc, _, err = run_cmd(["docker", "cp", work + "/.", "%s:/tmp/mp3work/" % CONTAINER], timeout=120)
        if rc != 0:
            raise RuntimeError("docker cp: %s" % (err or "")[:200])
        ff = ["docker", "exec", CONTAINER, "ffmpeg", "-nostdin", "-y", "-v", "error",
              "-f", "concat", "-safe", "0", "-i", "/tmp/mp3work/list.txt"]
        if sv:
            ff += ["-af", "atempo=%.3f" % sv]
        ff += VOICE_OGG_FFMPEG_ARGS + ["/tmp/mp3work/out.ogg"]
        rc, _, err = run_cmd(ff, timeout=600)
        if rc != 0:
            raise RuntimeError("ffmpeg: %s" % (err or "")[:200])
        rc, _, err = run_cmd(["docker", "cp", "%s:/tmp/mp3work/out.ogg" % CONTAINER,
                              os.path.join(MP3_DIR, out_name)], timeout=120)
        if rc != 0:
            raise RuntimeError("docker cp out: %s" % (err or "")[:200])
        try:
            with open(os.path.join(MP3_DIR, out_name[:-4] + ".txt"), "w",
                      encoding="utf-8") as f:
                f.write(content)
        except OSError:
            pass
        run_cmd(["docker", "exec", CONTAINER, "rm", "-rf", "/tmp/mp3work"], timeout=60)
        # [GF MP3 URL] Giu .work-<job> them 30 phut de app nghe song
        # song cac part sau khi job xong; sweeper se don sau.
        upd(state="done", file=out_name, finished_at=time.time())
        oplog("LIBRARY ogg done: %s (%d doan)" % (out_name, len(chunks)))
        _tts_release_engine(borrowed)
    except Exception as e:
        _tts_release_engine(borrowed)
        if work:
            shutil.rmtree(work, ignore_errors=True)
        upd(state="error", error=str(e))
        oplog("LIBRARY mp3 error %s: %s" % (job_id, e))


def lib_audio_info(item):
    files = lib_audio_files(item)
    chunks = [{"chunk": idx, "ext": ext,
               "size_kb": round(os.path.getsize(pth) / 1024.0, 1),
               "duration_s": ogg_duration_s(pth) if ext == "ogg" else None}
              for idx, pth, ext in files]
    _, blk = lib_item_block(item)
    return {"id": item.get("id"), "title": item.get("title"),
            "tts_provider": item.get("tts_provider", ""),
            "tts_voice": item.get("tts_voice", ""),
            "total_chunks": len(lib_chunks(item.get("content", ""))),
            "have": len(chunks), "chunks": chunks,
            "voice": blk.get("voice", ""), "model": blk.get("model", "")}


def _render_run(item_id):
    def upd(**kw):
        with RENDER_LOCK:
            RENDER_JOBS.setdefault(item_id, {}).update(kw)
    borrowed = ""
    try:
        item = next((it for it in lib_load() if it.get("id") == item_id), None)
        if not item:
            upd(state="error", error="Khong tim thay muc")
            return
        name, blk = lib_item_block(item)
        if blk.get("type") != "openai":
            upd(state="error", error="Provider %s (type %s) chua ho tro tao audio tu Panel" % (name, blk.get("type")))
            return
        borrowed = _tts_borrow_engine(name)
        chunks = lib_chunks(item.get("content", ""))
        rel = "library_audio/%s/%s" % (item_id, lib_cache_key(item))
        d = os.path.join(os.path.dirname(CONFIG_PATH), rel)
        crel_dir = "%s/%s" % (CONTAINER_DATA, rel)
        rc, _, err = run_cmd(["docker", "exec", CONTAINER, "mkdir", "-p", crel_dir], timeout=60)
        if rc != 0:
            raise RuntimeError("mkdir cache: %s" % (err or "")[:200])
        in_ext = _audio_ext(blk)
        upd(state="running", done=0, total=len(chunks), error="")
        for i, text in enumerate(chunks):
            ogg = os.path.join(d, "chunk-%03d.ogg" % i)
            if os.path.exists(ogg) and os.path.getsize(ogg) > 1024:
                upd(done=i + 1)
                continue
            audio = _tts_speech(name, blk, text)
            tmpn = "chunk-%03d.tmp.%s" % (i, in_ext)
            tmp_local = "/tmp/panel-render-%s-%03d.%s" % (item_id, i, in_ext)
            with open(tmp_local, "wb") as f:
                f.write(audio)
            rc, _, err = run_cmd(["docker", "cp", tmp_local, "%s:%s/%s" % (CONTAINER, crel_dir, tmpn)], timeout=60)
            if rc != 0:
                raise RuntimeError("docker cp: %s" % (err or "")[:200])
            crel = "%s/%s" % (CONTAINER_DATA, rel)
            run_cmd(["docker", "exec", CONTAINER, "ffmpeg", "-nostdin", "-y", "-i",
                     "%s/%s" % (crel, tmpn)] + VOICE_OGG_FFMPEG_ARGS +
                    ["%s/chunk-%03d.ogg" % (crel, i)], timeout=120)
            if not (os.path.exists(ogg) and os.path.getsize(ogg) > 1024):
                raise RuntimeError("nen opus loi o doan %d" % (i + 1))
            os.remove(tmp_local)
            run_cmd(["docker", "exec", CONTAINER, "rm", "-f", "%s/%s" % (crel_dir, tmpn)], timeout=60)
            upd(done=i + 1)
        upd(state="done")
        oplog("LIBRARY render done: %s (%d doan)" % (item.get("title"), len(chunks)))
        _tts_release_engine(borrowed)
    except Exception as e:
        _tts_release_engine(borrowed)
        upd(state="error", error=str(e))
        oplog("LIBRARY render error %s: %s" % (item_id, e))


def start_render(item_id):
    with RENDER_LOCK:
        if RENDER_JOBS.get(item_id, {}).get("state") == "running":
            return False
        RENDER_JOBS[item_id] = {"state": "running", "done": 0, "total": 0, "error": ""}
    threading.Thread(target=_render_run, args=(item_id,), daemon=True).start()
    return True


LIB_JS = """
<script>
function showLibTab(n){
  for(var i=0;i<5;i++){
    document.getElementById('libtab'+i).style.display = (i===n)?'block':'none';
    document.getElementById('libbtn'+i).className = (i===n)?'on':'';
  }
  if(n===3 && typeof loadMp3List === 'function') loadMp3List();
  if(n===3 && typeof mp3InitVoices === 'function') mp3InitVoices();
}
function fmtDur(s){ if(s===null||s===undefined) return ''; var m=Math.floor(s/60), r=Math.round(s%60); return ' \u00b7 '+(m>0?(m+' ph\u00fat '):'')+r+' gi\u00e2y'; }
function toggleAudio(btn, id){
  var box = document.getElementById('audio-'+id);
  if(box.style.display!=='none'){ box.style.display='none'; return; }
  box.style.display='block';
  if(box.dataset.loaded) return;
  box.innerHTML = '<p class="small">\u0110ang t\u1ea3i danh s\u00e1ch \u0111o\u1ea1n\u2026</p>';
  fetch('/library/audio?item='+id).then(function(r){return r.json()}).then(function(j){
    box.dataset.loaded = '1';
    if(j.error){ box.innerHTML = '<p class="small">L\u1ed7i: '+j.error+'</p>'; return; }
    var h = '<p class="small">Gi\u1ecdng: '+j.voice+' \u00b7 \u0110\u00e3 c\u00f3 '+j.have+'/'+j.total_chunks+' \u0111o\u1ea1n</p>';
    if(j.have < j.total_chunks){
      h += '<p><button class="abtn" data-item="'+id+'" onclick="startRender(this)">🎙 Tạo audio trước ('+j.have+'/'+j.total_chunks+' đoạn)</button></p>';
    }
    box.innerHTML = h;
  }).catch(function(e){ box.innerHTML = '<p class="small">L\u1ed7i t\u1ea3i: '+e+'</p>'; });
}
var mp3VoicesReady = false;
function mp3InitVoices(){
  if(mp3VoicesReady || typeof MP3_PROVIDERS === 'undefined') return;
  var ps = document.getElementById('mp3provider');
  if(!ps) return;
  MP3_PROVIDERS.forEach(function(p){
    var o = document.createElement('option'); o.value = p.name; o.textContent = p.name;
    if(p.name === MP3_SELECTED) o.selected = true;
    ps.appendChild(o);
  });
  mp3VoicesReady = true;
  mp3FillVoices();
}
function mp3FillVoices(){
  var ps = document.getElementById('mp3provider');
  var vs = document.getElementById('mp3voice');
  if(!ps || !vs || typeof MP3_PROVIDERS === 'undefined') return;
  var p = null;
  MP3_PROVIDERS.forEach(function(x){ if(x.name === ps.value) p = x; });
  vs.innerHTML = '';
  if(!p) return;
  var list = p.voices.slice();
  if(p.cur && list.indexOf(p.cur) < 0) list.unshift(p.cur);
  list.forEach(function(v){
    var o = document.createElement('option'); o.value = v; o.textContent = v;
    if(v === p.cur) o.selected = true;
    vs.appendChild(o);
  });
}
function startMp3(btn){
  var title = document.getElementById('mp3title').value.trim();
  var text = document.getElementById('mp3text').value.trim();
  var st = document.getElementById('mp3status');
  if(text.length < 20){ st.textContent = 'Nội dung quá ngắn.'; return; }
  btn.disabled = true; st.textContent = 'Đang tạo...';
  fetch('/library/mp3', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:'title='+encodeURIComponent(title)+'&content='+encodeURIComponent(text)+'&provider='+encodeURIComponent(document.getElementById('mp3provider').value)+'&voice='+encodeURIComponent(document.getElementById('mp3voice').value)+'&speed='+encodeURIComponent(document.getElementById('mp3speed').value)})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ st.textContent = 'Lỗi: '+(j.error||'?'); btn.disabled = false; return; }
      pollMp3(btn, j.job, false);
    })
    .catch(function(e){ st.textContent = 'Lỗi: '+e; btn.disabled = false; });
}
function pollMp3(btn, job, isUrl){
  var st = document.getElementById('mp3status');
  mp3LiveStart(job);
  fetch('/library/mp3/status?job='+encodeURIComponent(job)).then(function(r){ return r.json(); }).then(function(j){
    if(j.state === 'running'){ st.textContent = 'Đang tạo... '+j.done+'/'+j.total+' đoạn (có thể nghe ngay)'; setTimeout(function(){ pollMp3(btn, job, isUrl); }, 1500); }
    else if(j.state === 'done'){ st.innerHTML = '<span class="mp3done">Xong!<span class="fname">'+mp3Esc(j.file)+'</span><span class="acts"><button type="button" class="dlbtn blue" data-file="'+mp3Esc(j.file)+'" onclick="playMp3(this)">\u25b6 Nghe thử</button><a class="dlbtn" href="/library/mp3/file?name='+encodeURIComponent(j.file)+'">\u2b07 Tải về</a></span></span>'; btn.disabled = false; mp3LiveFinish(job); loadMp3List(true); }
    else { st.textContent = 'Lỗi: '+(j.error||j.state); btn.disabled = false; mp3LiveStop(); }
  }).catch(function(e){ st.textContent = 'Lỗi: '+e; btn.disabled = false; });
}
function mp3Form(fields){
  fields = fields || {};
  fields.title = document.getElementById('mp3title').value.trim();
  fields.provider = document.getElementById('mp3provider').value;
  fields.voice = document.getElementById('mp3voice').value;
  fields.speed = document.getElementById('mp3speed').value;
  return fields;
}
function mp3Enc(obj){
  var out = [];
  for(var k in obj){ out.push(encodeURIComponent(k)+'='+encodeURIComponent(obj[k]==null?'':obj[k])); }
  return out.join('&');
}
function startMp3Url(btn){
  var url = document.getElementById('mp3url').value.trim();
  var st = document.getElementById('mp3status');
  if(url.indexOf('http://') !== 0 && url.indexOf('https://') !== 0){ st.textContent = 'URL phải bắt đầu bằng http:// hoặc https://'; return; }
  btn.disabled = true; st.textContent = 'Đang tải bài báo từ URL...';
  var body = mp3Form({url:url});
  fetch('/library/mp3/url', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:mp3Enc(body)})
    .then(function(r){ return r.json(); })
    .then(function(j){
      if(!j.ok){ st.textContent = 'Lỗi: '+(j.error||'?'); btn.disabled = false; return; }
      st.textContent = 'Đã tải: '+(j.title||'bài viết')+' ('+(j.chars||0)+' ký tự) — đang tạo...';
      var t = document.getElementById('mp3title');
      if(t && !t.value.trim() && j.title) t.value = j.title;
      pollMp3(btn, j.job, true);
    })
    .catch(function(e){ st.textContent = 'Lỗi: '+e; btn.disabled = false; });
}
var MP3_LIVE = {job:'', idx:0, done:0, total:0, playing:false, timer:0, stopped:true, audio:null};
function mp3LiveStart(job){
  mp3LiveStop();
  var a = document.getElementById('mp3player');
  if(!a) return;
  MP3_LIVE = {job:job, idx:0, done:0, total:0, playing:false, timer:0, stopped:false, audio:a};
  a.style.display = 'block';
  a.onended = function(){ MP3_LIVE.idx++; mp3LiveNext(); };
  mp3LivePoll();
}
function mp3LiveStop(){
  var L = MP3_LIVE;
  L.stopped = true;
  if(L.timer){ clearTimeout(L.timer); L.timer = 0; }
  if(L.audio){ try{ L.audio.pause(); }catch(e){} }
}
function mp3LiveFinish(job){
  if(MP3_LIVE.job === job) MP3_LIVE.finished = true;
}
function mp3LivePoll(){
  var L = MP3_LIVE;
  if(L.stopped || !L.job) return;
  fetch('/library/mp3/parts?job='+encodeURIComponent(L.job)).then(function(r){ return r.json(); }).then(function(j){
    if(L.stopped) return;
    L.done = j.parts || 0; L.total = j.total || 0;
    if(!L.playing) mp3LiveNext();
    if(j.state === 'error'){ L.stopped = true; return; }
    L.timer = setTimeout(mp3LivePoll, 1200);
  }).catch(function(){ if(!L.stopped) L.timer = setTimeout(mp3LivePoll, 2000); });
}
function mp3LiveNext(){
  var L = MP3_LIVE;
  if(L.stopped) return;
  if(L.idx < L.done){
    L.playing = true;
    var a = L.audio;
    var src = '/library/mp3/part?job='+encodeURIComponent(L.job)+'&i='+L.idx;
    if(a.getAttribute('src') !== src){ a.pause(); }
    a.src = src; MP3_PLAYING = '';
    var pr = a.play(); if(pr && pr.catch) pr.catch(function(){ L.playing = false; });
    return;
  }
  L.playing = false;
  if(L.total && L.done >= L.total && L.idx >= L.total){ L.stopped = true; }
}
var MP3_FILES = null, MP3_SEL = {}, MP3_FILTER = '', MP3_PLAYING = '', MP3_FTIMER = 0;
function mp3Esc(s){
  return String(s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
function mp3NoAccent(s){
  s = String(s).toLowerCase();
  try { s = s.normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/đ/g,'d'); } catch(e){}
  return s;
}
function mp3Visible(){
  var q = mp3NoAccent(MP3_FILTER), out = [];
  (MP3_FILES || []).forEach(function(f){
    if(!q || mp3NoAccent(f.name).indexOf(q) >= 0) out.push(f);
  });
  return out;
}
function mp3MarkPlaying(name){
  var rows = document.querySelectorAll('#mp3list .mp3row');
  for(var i=0;i<rows.length;i++){ rows[i].classList.toggle('playing', rows[i].dataset.name === name); }
}
function playMp3(el){
  var name = el.dataset.name || el.dataset.file;
  var p = document.getElementById('mp3player');
  if(!name || !p) return;
  mp3LiveStop();
  if(MP3_PLAYING === name && !p.paused){ p.pause(); MP3_PLAYING = ''; mp3MarkPlaying(''); return; }
  MP3_PLAYING = name;
  if(p.getAttribute('src') !== '/library/mp3/file?inline=1&name='+encodeURIComponent(name)){ p.pause(); }
  p.src = '/library/mp3/file?inline=1&name='+encodeURIComponent(name);
  p.style.display = 'block';
  mp3MarkPlaying(name);
  var pr = p.play(); if(pr && pr.catch) pr.catch(function(){});
}
function mp3Toggle(cb){
  if(cb.checked) MP3_SEL[cb.dataset.name] = true; else delete MP3_SEL[cb.dataset.name];
  mp3UpdateTools();
}
function mp3SelectAll(cb){
  mp3Visible().forEach(function(f){
    if(cb.checked) MP3_SEL[f.name] = true; else delete MP3_SEL[f.name];
  });
  mp3Render();
}
function mp3UpdateTools(){
  var files = mp3Visible();
  var sel = files.filter(function(f){ return MP3_SEL[f.name]; }).length;
  var c = document.getElementById('mp3count');
  if(c) c.textContent = sel ? (sel+' đã chọn') : (files.length+' file');
  var d = document.getElementById('mp3delbtn');
  if(d){ d.disabled = !sel; d.textContent = sel ? ('Xoá đã chọn ('+sel+')') : 'Xoá đã chọn'; }
  var a = document.getElementById('mp3selall');
  if(a){ a.checked = files.length > 0 && sel === files.length; a.indeterminate = sel > 0 && sel < files.length; }
}
function mp3Filter(v){
  MP3_FILTER = v || '';
  clearTimeout(MP3_FTIMER);
  MP3_FTIMER = setTimeout(mp3Render, 120);
}
function mp3Render(){
  var box = document.getElementById('mp3list');
  if(!box) return;
  var all = MP3_FILES || [], files = mp3Visible();
  if(!all.length){ box.innerHTML = '<p class="small">Chưa có file audio nào.</p>'; mp3UpdateTools(); return; }
  var h = '<h3>Đã tạo ('+all.length+')</h3>';
  if(!files.length) h += '<p class="small">Không có file khớp bộ lọc.</p>';
  files.forEach(function(f){
    var ck = MP3_SEL[f.name] ? ' checked' : '';
    var pl = (MP3_PLAYING === f.name) ? ' playing' : '';
    var n = mp3Esc(f.name);
    h += '<div class="mp3row'+pl+'" data-name="'+n+'">'
       + '<input type="checkbox" class="chk" data-name="'+n+'"'+ck+' onchange="mp3Toggle(this)">'
       + '<span class="fname">'+n+' <span class="meta">('+f.size_kb+' KB'+(f.created ? ' • '+mp3Esc(f.created) : '')+')</span></span>'
       + '<span class="acts"><button type="button" class="dlbtn blue" data-name="'+n+'" onclick="playMp3(this)">\u25b6 Nghe</button>'
       + '<a class="dlbtn" href="/library/mp3/file?name='+encodeURIComponent(f.name)+'">\u2b07 Tải</a>'
       + '<button type="button" class="dlbtn del" data-name="'+n+'" onclick="delMp3(this)">Xoá</button></span></div>';
  });
  box.innerHTML = h;
  var rows = box.querySelectorAll('.mp3row');
  for(var i=0;i<rows.length;i++){
    var nm = rows[i].dataset.name, ff = null;
    for(var k=0;k<files.length;k++){ if(files[k].name === nm){ ff = files[k]; break; } }
    if(ff && ff.has_article){
      var acts = rows[i].querySelector('.acts');
      if(acts && !acts.querySelector('.artlink')){
        var al = document.createElement('a');
        al.className = 'dlbtn artlink';
        al.href = '/library/mp3/article?name='+encodeURIComponent(ff.name);
        al.textContent = 'Bài viết';
        var delBtn = acts.querySelector('.del');
        acts.insertBefore(al, delBtn || null);
      }
    }
  }
  mp3UpdateTools();
}
function loadMp3List(force){
  if(MP3_FILES && !force){ mp3Render(); return; }
  fetch('/library/mp3/list', {cache:'no-store'}).then(function(r){ return r.json(); }).then(function(j){
    MP3_FILES = (j.files || []);
    var keep = {};
    MP3_FILES.forEach(function(f){ if(MP3_SEL[f.name]) keep[f.name] = true; });
    MP3_SEL = keep;
    mp3Render();
  }).catch(function(e){});
}
function delMp3(btn){
  var name = btn.dataset.name;
  if(name && confirm('Xoá file này?\\n'+name)) mp3Delete([name]);
}
function mp3DeleteSelected(){
  var names = mp3Visible().filter(function(f){ return MP3_SEL[f.name]; }).map(function(f){ return f.name; });
  if(names.length && confirm('Xoá '+names.length+' file đã chọn?')) mp3Delete(names);
}
function mp3Delete(names){
  fetch('/library/mp3/delete', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'},
      body:'names='+encodeURIComponent(names.join('\\n'))})
    .then(function(r){ return r.json(); }).then(function(j){
      var gone = (j && j.removed) ? j.removed : names, del = {};
      gone.forEach(function(n){ del[n] = true; delete MP3_SEL[n]; });
      if(MP3_PLAYING && del[MP3_PLAYING]){
        var p = document.getElementById('mp3player');
        if(p){ p.pause(); p.removeAttribute('src'); p.style.display = 'none'; }
        MP3_PLAYING = '';
      }
      MP3_FILES = (MP3_FILES || []).filter(function(f){ return !del[f.name]; });
      mp3Render();
    }).catch(function(e){ alert('Lỗi xoá: '+e); });
}
function armBtn(btn){
  if(btn.dataset.armed) return true;
  btn.dataset.armed = '1';
  btn.dataset.oldtext = btn.textContent;
  btn.textContent = 'Xoá thật?';
  btn.style.background = '#9b2c2c'; btn.style.color = '#fff'; btn.style.borderColor = '#9b2c2c';
  setTimeout(function(){ delete btn.dataset.armed; btn.textContent = btn.dataset.oldtext || 'Xoá'; btn.style.background = ''; btn.style.color = ''; btn.style.borderColor = ''; }, 3500);
  return false;
}
function delMp3(btn){
  if(!armBtn(btn)) return;
  var name = btn.dataset.name;
  fetch('/library/mp3/delete', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:'name='+encodeURIComponent(name)}).then(function(){ loadMp3List(); });
}
function armForm(f){
  var b = f.querySelector('button[type=submit]');
  if(b && !armBtn(b)) return false;
  return true;
}
function startRender(btn){ var id = btn.dataset.item;
  btn.disabled = true; btn.textContent = '\u0110ang t\u1ea1o audio\u2026';
  fetch('/library/render', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:'item='+encodeURIComponent(id)})
    .then(function(r){return r.json()}).then(function(){
      var iv = setInterval(function(){
        fetch('/library/render/status?item='+id).then(function(r){return r.json()}).then(function(j){
          if(j.state==='running'){ btn.textContent = '\u0110ang t\u1ea1o\u2026 '+j.done+'/'+j.total+' \u0111o\u1ea1n'; }
          else { clearInterval(iv);
            if(j.state==='done'){ btn.textContent='\u0110\u00e3 t\u1ea1o xong \u2714'; var box=document.getElementById('audio-'+id); delete box.dataset.loaded; box.style.display='none'; }
            else { btn.textContent = 'L\u1ed7i: '+(j.error||j.state); btn.disabled=false; }
          }
        });
      }, 2000);
    });
}
</script>
"""


def render_library():
    items = lib_load()
    parts = ["<h1>Thư viện mẫu — truyện / thơ / văn</h1>",
             "<p><a href='/'>← Trang chính</a></p>",
             "<p>Bot đọc NGUYÊN VĂN các mẫu này khi được gọi tên, ví dụ: &#8220;đọc truyện Tấm Cám&#8221;. "
             "Thêm/xoá ở đây là bot thấy ngay, không cần khởi động lại server.</p>"]
    parts.append("<div class='libtabs'>"
                 "<button id='libbtn0' class='on' onclick='showLibTab(0)'>Danh sách</button>"
                 "<button id='libbtn1' onclick='showLibTab(1)'>Thêm truyện/thơ</button>"
                 "<button id='libbtn2' onclick='showLibTab(2)'>Thêm URL</button><button id='libbtn3' onclick='showLibTab(3)'>Tạo Audio (.ogg)</button><button id='libbtn4' onclick='showLibTab(4)'>Nguồn online</button></div>")
    parts.append("<div id='libtab0'>")
    if items:
        parts.append("<h2>Đang có %d mẫu</h2>" % len(items))
        for it in items:
            iid = esc(it.get("id", ""))
            parts.append(
                "<div class='libcard'><b>%s</b> <span class='meta'>[%s · %d ký tự · thêm %s]</span>"
                "<div class='libactions'>"
                "<button class='abtn' onclick='toggleAudio(this,\"%s\")'>🔊 Audio</button>"
                "<form method='post' action='/library/delete' style='display:inline' "
                "onsubmit=\"return armForm(this)\">"
                "<input type='hidden' name='id' value='%s'>"
                "<button class='abtn' type='submit'>Xoá</button></form></div>"
                "<div class='audiobox' id='audio-%s' style='display:none'></div>"
                "</div>"
                % (esc(it.get("title", "")), esc(LIB_TYPES.get(it.get("type", "khac"), "Văn bản")),
                   len(it.get("content", "")), esc(str(it.get("created_at", ""))[:10]),
                   iid, iid, iid))
    else:
        parts.append("<p>Thư viện đang trống.</p>")
    parts.append("</div>")
    options = "".join("<option value='%s'>%s</option>" % (k, v) for k, v in LIB_TYPES.items())
    parts.append(
        "<div id='libtab1' style='display:none'>"
        "<h2>Thêm bằng cách dán văn bản</h2>"
        "<form method='post' action='/library/add'>"
        "<p>Tiêu đề: <input type='text' name='title' size='40' required> Loại: "
        "<select name='type'>%s</select></p>"
        "<p><textarea name='content' class='bigtext' rows='12' style='width:98%%' required "
        "placeholder='Dán nguyên văn truyện / thơ / bài viết vào đây...'></textarea></p>"
        "<p><button type='submit'>Thêm vào thư viện</button></p></form></div>" % options)
    parts.append(
        "<div id='libtab2' style='display:none'>"
        "<h2>Thêm bằng URL</h2>"
        "<form method='post' action='/library/import'>"
        "<p>URL: <input type='text' name='url' size='60' required placeholder='https://...'></p>"
        "<p>Tiêu đề (để trống = lấy tiêu đề trang): <input type='text' name='title' size='40'> Loại: "
        "<select name='type'>%s</select></p>"
        "<p><button type='submit'>Tải về và thêm</button></p></form></div>" % options)
    parts.append("<div id='libtab3' style='display:none'>"
                 "<h2>Tạo file Audio (.ogg Opus 20k) từ văn bản</h2>"
                 "<p>Dán văn bản bất kỳ — hệ thống chuyển thành <b>một file .ogg (libopus 20k, 16kHz mono, voip)</b> "
                 "bằng giọng đang chọn, chạy ngầm, xong sẽ hiện link tải.</p>"
                 "<p>Tiêu đề (tên file): <input type='text' id='mp3title' size='40' "
                 "placeholder='vd: Thong bao hop phu huynh'></p>"
                 "<p>Hoặc tạo từ URL bài báo: <input type='url' id='mp3url' size='46' "
                 "placeholder='https://...'> <button type='button' class='abtn' "
                 "onclick='startMp3Url(this)'>🌐 Tạo Audio (.ogg) từ URL</button></p>"
                 "<p class='small'>Bấm ▶ trên player để nghe ngay trong lúc đang tạo; "
                 "bài viết tải riêng bằng nút ⬇ Bài viết khi xong.</p>"
                 "<p><textarea id='mp3text' class='bigtext' rows='10' style='width:98%' "
                 "placeholder='Dán văn bản cần đọc...'></textarea></p>"
                 "<p>Nhà cung cấp giọng: <select id='mp3provider' onchange='mp3FillVoices()'></select></p>"
                 "<p>Giọng đọc: <select id='mp3voice'></select></p>"
                 "<p>Tốc độ đọc: <select id='mp3speed'><option value=''>Mặc định theo Cài đặt</option><option value='0.75'>0.75× — chậm rãi</option><option value='0.85'>0.85×</option><option value='1'>1× — bình thường</option><option value='1.15'>1.15×</option><option value='1.3'>1.3×</option><option value='1.5'>1.5× — nhanh</option></select></p>"
                 "<p><button type='button' class='abtn' onclick='startMp3(this)'>\U0001f399 Chuyển thành .ogg (Opus 20k)</button> "
                 "<span id='mp3status'></span></p>"
                 "<audio id='mp3player' controls preload='none' style='display:none;width:100%;margin:6px 0'></audio>"
                 "<div class='mp3tools'>"
                 "<input type='search' id='mp3filter' placeholder='Lọc theo tên file...' oninput='mp3Filter(this.value)'>"
                 "<label class='mp3all'><input type='checkbox' id='mp3selall' onchange='mp3SelectAll(this)'> Chọn tất cả</label>"
                 "<button type='button' class='dlbtn del' id='mp3delbtn' disabled onclick='mp3DeleteSelected()'>Xoá đã chọn</button>"
                 "<span class='mp3count' id='mp3count'></span></div>"
                 "<div id='mp3list'></div></div>")
    srcs = src_load()
    parts.append("<div id='libtab4' style='display:none'>"
                 "<h2>Nguồn truyện online</h2>"
                 "<p>Bot tự vào các nguồn này, lấy danh sách truyện theo danh mục, "
                 "mở mục lục chương/hồi/tập và tải nội dung về đọc nguyên văn — "
                 "không cần nhập tay từng bài. Thêm/xoá ở đây là bot thấy ngay.</p>")
    if srcs:
        parts.append("<h3>Đang có %d nguồn</h3>" % len(srcs))
        for s in srcs:
            sid = esc(s.get("id", ""))
            parts.append(
                "<div class='libcard'><b>%s</b> <span class='meta'>[%s]</span><br>"
                "<a href='%s' target='_blank' rel='noopener'>%s</a>"
                "%s"
                "<div class='libactions'>"
                "<form method='post' action='/library/source/delete' style='display:inline' "
                "onsubmit=\"return armForm(this)\">"
                "<input type='hidden' name='id' value='%s'>"
                "<button class='abtn' type='submit'>Xoá</button></form></div></div>"
                % (esc(s.get("name", "")), esc(SRC_KINDS.get(s.get("kind", "khac"), "Khác")),
                   esc(s.get("url", "")), esc(s.get("url", "")),
                   ("<br><span class='meta'>%s</span>" % esc(s.get("note", ""))) if s.get("note") else "",
                   sid))
    else:
        parts.append("<p>Chưa có nguồn nào.</p>")
    src_kind_options = "".join("<option value='%s'>%s</option>" % (k, v) for k, v in SRC_KINDS.items())
    parts.append(
        "<h3>Thêm nguồn mới</h3>"
        "<form method='post' action='/library/source/add'>"
        "<p>Tên nguồn / danh mục: <input type='text' name='name' size='40' required "
        "placeholder='vd: Cổ tích – Thần thoại'></p>"
        "<p>URL: <input type='text' name='url' size='60' required placeholder='https://...'> "
        "Loại: <select name='kind'>%s</select></p>"
        "<p>Ghi chú: <input type='text' name='note' size='60'></p>"
        "<p><button type='submit'>Thêm nguồn</button></p></form></div>" % src_kind_options)
    _, cfg = read_config()
    provs = []
    for nm, b in (cfg.get("TTS", {}) or {}).items():
        if isinstance(b, dict) and b.get("type") == "openai":
            provs.append({"name": nm, "cur": b.get("voice", ""),
                          "voices": TTS_VOICE_SUGGESTIONS.get(nm, [])})
    sel_tts = (cfg.get("selected_module", {}) or {}).get("TTS", "")
    parts.append("<script>var MP3_PROVIDERS=%s;var MP3_SELECTED=%s;</script>"
                 % (json.dumps(provs, ensure_ascii=False), json.dumps(sel_tts)))
    parts.append(LIB_JS)
    parts.append("<script>try{var t=new URLSearchParams(location.search).get('tab');if(t!==null)showLibTab(parseInt(t));}catch(e){}</script>")
    return page("Thư viện — Xiaozhi Panel", "".join(parts))

def page(title, body):
    return (
        "<!DOCTYPE html><html lang='vi'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no'>"
        "<title>%s</title><style>%s</style></head><body><div class='wrap'>%s</div></body></html>"
        % (esc(title), CSS, body)
    )


def login_page(error=""):
    err = "<div class='err'>%s</div>" % esc(error) if error else ""
    body = (
        "<div class='ng-login-card'>"
        "<div class='ng-hero'>"
        "<div class='ng-orb' aria-hidden='true'></div>"
        "<div class='ng-hero-meta'><h1>Nghé Audio Panel</h1>"
        "<div class='ng-hero-sub'>Quản trị Xiaozhi · Đổi giọng tức thì không reset server</div></div>"
        "</div>%s"
        "<div class='card'><form method='post' action='/login'>"
        "<label>Mật khẩu quản trị</label><input type='password' name='password' autofocus>"
        "<p style='margin-top:14px'><button class='btn' type='submit' style='width:100%%'>Đăng nhập</button></p>"
        "</form></div></div>" % err
    )
    return page("Đăng nhập — Xiaozhi Panel", body)


def select_html(name, options, current):
    """options: list[str] hoac list[(value,label)]."""
    norm = []
    for o in options:
        if isinstance(o, tuple):
            norm.append(o)
        else:
            norm.append((o, o))
    values = [v for v, _ in norm]
    if current and current not in values:
        norm = [(current, current + " (hiện tại)")] + norm
    out = ["<select name='%s'>" % esc(name)]
    for v, label in norm:
        sel = " selected" if v == current else ""
        out.append("<option value='%s'%s>%s</option>" % (esc(v), sel, esc(label)))
    out.append("</select>")
    return "".join(out)


def datalist_html(list_id, values):
    out = ["<datalist id='%s'>" % esc(list_id)]
    for v in values:
        out.append("<option value='%s'>" % esc(v))
    out.append("</datalist>")
    return "".join(out)


VOICE_RATE = {}
def _voice_rate_ok(ip, bucket, limit=20):
    now = time.time(); key = (ip, bucket)
    hits = [t for t in VOICE_RATE.get(key, []) if now - t < 60]
    if len(hits) >= limit:
        VOICE_RATE[key] = hits; return False
    hits.append(now); VOICE_RATE[key] = hits; return True

def _tts_speed(blk):
    try:
        if "speed" in blk: return float(blk.get("speed") or 1)
        if "rate" in blk: return 1 + float(blk.get("rate") or 0) / 100.0
    except Exception: pass
    return 1.0

def render_voice(data):
    selected = data.get("selected_module", {}) or {}
    cur_provider = selected.get("TTS", "")
    providers = []
    labels = {"VieNeuTTS": ("VieNeu", "Giọng Việt tự nhiên"), "GoogleTTS": ("Google Chirp3", "Giọng HD ổn định"), "VieNeuCloud": ("VieNeu Cloud", "Giọng cloud"), "VietVoiceTTS": ("VietVoice", "Giọng vùng miền"), "EdgeTTS": ("Edge", "Giọng Microsoft")}
    for name, blk in (data.get("TTS", {}) or {}).items():
        if not isinstance(blk, dict): continue
        voices = list(TTS_VOICE_SUGGESTIONS.get(name, []))
        cur_voice = str(blk.get("voice", ""))
        if cur_voice and cur_voice not in voices: voices.insert(0, cur_voice)
        providers.append({"name": name, "label": labels.get(name, (name, ""))[0], "desc": labels.get(name, (name, ""))[1], "voice": cur_voice, "voices": voices, "speed": _tts_speed(blk)})
    cur = next((x for x in providers if x["name"] == cur_provider), providers[0] if providers else {"label":"", "voice":"", "speed":1})
    cards = "".join(
        "<label class='vs-provider'><input type='radio' name='provider' value='%s'%s><span><b>%s</b><small>%s</small></span></label>"
        % (esc(x["name"]), " checked" if x["name"] == cur_provider else "", esc(x["label"]), esc(x["desc"])) for x in providers)
    body = """
<div class='vs-shell'>
 <section class='vs-hero'><h1>Giọng nói Nghé</h1><p>Đổi giọng và tốc độ đọc ngay, không cần mật khẩu. Lưu xong áp dụng cho câu tiếp theo.</p>
 <div class='vs-live'><i></i><span id='vsCurrent'>Đang dùng: %s · %s · %.2f×</span></div></section>
 <div id='vsToast' class='vs-toast' role='status' aria-live='polite'></div>
 <form id='vsForm'>
  <section class='vs-card'><h2>1. Chọn máy giọng</h2><p class='vs-sub'>Chạm một thẻ để đổi nguồn giọng.</p><div class='vs-providers'>%s</div></section>
  <section class='vs-card'><h2>2. Chọn giọng đọc</h2><p class='vs-sub'>Danh sách tự đổi theo máy giọng đã chọn.</p><label for='vsVoice'>Giọng</label><select id='vsVoice' name='voice'></select></section>
  <section class='vs-card'><div class='vs-speed-head'><div><h2>3. Tốc độ đọc</h2><p class='vs-sub' style='margin:0'>Kéo thanh hoặc chạm mức có sẵn.</p></div><div class='vs-speed-val' id='vsSpeedVal'>1.00×</div></div>
   <input class='vs-range' id='vsSpeed' name='speed' type='range' min='0.5' max='1.5' step='0.05' value='1' aria-label='Tốc độ đọc'>
   <div class='vs-presets' id='vsPresets'></div></section>
  <div class='vs-actions'><button type='button' class='vs-preview' id='vsPreview'>▶ Nghe thử</button><button type='submit' class='vs-save' id='vsSave'>Lưu &amp; áp dụng</button></div>
 </form>
 <div class='vs-admin'><span>Phần kỹ thuật, thư viện và API key vẫn khóa mật khẩu.</span><a href='/admin'>Quản trị →</a></div>
</div>
<script>
const PROVIDERS=%s; let audioUrl='';
const $=id=>document.getElementById(id);
function provider(){return document.querySelector('input[name=provider]:checked').value}
function info(){return PROVIDERS.find(x=>x.name===provider())}
function toast(msg,ok){const t=$('vsToast');t.textContent=msg;t.className='vs-toast '+(ok?'ok':'err');t.scrollIntoView({behavior:'smooth',block:'nearest'})}
function syncSpeed(){const v=parseFloat($('vsSpeed').value);$('vsSpeedVal').textContent=v.toFixed(2)+'×';document.querySelectorAll('#vsPresets button').forEach(b=>b.classList.toggle('on',Math.abs(parseFloat(b.dataset.v)-v)<.001))}
function syncProvider(){const p=info();$('vsVoice').innerHTML=p.voices.map(v=>`<option ${v===p.voice?'selected':''}>${v}</option>`).join('');$('vsSpeed').value=p.speed;syncSpeed()}
[0.75,0.85,1,1.15,1.3].forEach(v=>{const b=document.createElement('button');b.type='button';b.dataset.v=v;b.textContent=v.toFixed(2)+'×';b.onclick=()=>{$('vsSpeed').value=v;syncSpeed()};$('vsPresets').appendChild(b)});
document.querySelectorAll('input[name=provider]').forEach(r=>r.addEventListener('change',syncProvider));
$('vsSpeed').addEventListener('input',syncSpeed); syncProvider();
function payload(){return new URLSearchParams({provider:provider(),voice:$('vsVoice').value,speed:$('vsSpeed').value})}
$('vsPreview').onclick=async()=>{const b=$('vsPreview');b.disabled=true;b.textContent='Đang tạo giọng…';try{const r=await fetch('/voice/preview',{method:'POST',body:payload()});if(!r.ok)throw new Error((await r.json()).error||'Không nghe thử được');const blob=await r.blob();if(audioUrl)URL.revokeObjectURL(audioUrl);audioUrl=URL.createObjectURL(blob);await new Audio(audioUrl).play();toast('Đang nghe thử giọng '+$('vsVoice').value+' ở tốc độ '+parseFloat($('vsSpeed').value).toFixed(2)+'×. Chưa lưu.',true)}catch(e){toast(e.message,false)}finally{b.disabled=false;b.textContent='▶ Nghe thử'}};
$('vsForm').onsubmit=async e=>{e.preventDefault();const b=$('vsSave');b.disabled=true;b.textContent='Đang lưu…';try{const r=await fetch('/voice/save',{method:'POST',body:payload()});const j=await r.json();if(!r.ok||!j.ok)throw new Error(j.error||'Lưu thất bại');const p=info();p.voice=j.voice;p.speed=j.speed;$('vsCurrent').textContent='Đang dùng: '+p.label+' · '+j.voice+' · '+j.speed.toFixed(2)+'×';toast('Đã áp dụng: '+j.voice+' · '+j.speed.toFixed(2)+'×. Câu tiếp theo Nghé dùng giọng này.',true)}catch(err){toast(err.message,false)}finally{b.disabled=false;b.textContent='Lưu & áp dụng'}};
</script>
""" % (esc(cur["label"]), esc(cur["voice"]), float(cur["speed"]), cards, json.dumps(providers, ensure_ascii=False))
    return page("Giọng nói Nghé", body)

def apply_voice_save(form):
    _, data = read_config()
    provider = form.get("provider", "").strip()
    voice = form.get("voice", "").strip()
    blocks = data.get("TTS", {}) or {}
    if provider not in blocks or not isinstance(blocks.get(provider), dict):
        raise SaveError("Máy giọng không hợp lệ.")
    allowed_voices = set(TTS_VOICE_SUGGESTIONS.get(provider, [])) | {str(blocks[provider].get("voice", ""))}
    if voice not in allowed_voices:
        raise SaveError("Giọng đọc không nằm trong danh sách cho phép.")
    try: speed = float(form.get("speed", "1"))
    except Exception: raise SaveError("Tốc độ đọc không hợp lệ.")
    if speed < 0.5 or speed > 1.5: raise SaveError("Tốc độ đọc phải trong khoảng 0.5–1.5×.")
    save_form = {"tts_provider": provider, "prompt_text": str(data.get("prompt", "") or "")}
    for name, blk in blocks.items():
        if not isinstance(blk, dict): continue
        save_form["voice_sel_" + name] = voice if name == provider else str(blk.get("voice", ""))
        save_form["language_" + name] = str(blk.get("language") or DEFAULT_TTS_LANGUAGE)
        if name == provider: save_form["speed_" + name] = "%g" % speed
    apply_save(save_form)
    return provider, voice, speed


def render_main(data, banner=""):
    selected = data.get("selected_module", {})
    st = container_status()
    ota = ota_health()
    backups = list_backups()
    cfg_mtime_ns = os.stat(CONFIG_PATH).st_mtime_ns

    asr_name = selected.get("ASR", "")
    asr_blk = data.get("ASR", {}).get(asr_name, {}) if asr_name else {}
    asr_model = asr_blk.get("model_name", asr_blk.get("model", ""))
    asr_base = asr_blk.get("base_url", asr_blk.get("api_url", ""))
    llm_name = selected.get("LLM", "")
    llm_blk = data.get("LLM", {}).get(llm_name, {}) if llm_name else {}
    llm_model = llm_blk.get("model_name", "")
    llm_base = llm_blk.get("base_url", llm_blk.get("url", ""))
    tts_name = selected.get("TTS", "")
    tts_blk = data.get("TTS", {}).get(tts_name, {}) if tts_name else {}
    vad_name = selected.get("VAD", "")
    vad_blk = data.get("VAD", {}).get(vad_name, {}) if vad_name else {}
    ws_blk = data.get("plugins", {}).get("web_search", {})
    active_search = detect_search_preset(ws_blk)

    parts = []
    parts.append(
        "<div class='ng-hero'>"
        "<div class='ng-orb' aria-hidden='true'></div>"
        "<div class='ng-hero-meta'>"
        "<h1>Nghé Audio Panel</h1>"
        "<div class='ng-hero-sub'>Cấu hình nhanh · %s</div>"
        "</div>"
        "<span class='ng-live-pill'><span class='ng-eq' aria-hidden='true'><span></span><span></span><span></span><span></span></span>Hot-Reload 0s</span>"
        "</div>" % esc(CONFIG_PATH)
    )
    if DRY_RUN:
        parts.append("<div class='warn'><b>DRY-RUN</b>: panel đang chạy trên bản copy cấu hình — lưu sẽ không restart container thật.</div>")
    if banner:
        parts.append(banner)
    parts.append(
        "<nav class='ng-nav'>"
        "<a href='/' >Giọng nói</a><a href='/admin' class='act'>Cấu hình</a>"
        "<a href='/library'>Thư viện &amp; Tạo Audio</a>"
        "<a href='/logs'>Xem log</a>"
        "<a href='/NghePanel.apk'>Tải NghePanel APK</a>"
        "<a href='/logout'>Đăng xuất</a>"
        "</nav>"
    )

    # ---- Dai trang thai dang dung (ASR / LLM / TTS)
    active_preset = detect_asr_preset(asr_blk)
    asr_disp = ASR_PRESETS[active_preset]["label"] if active_preset in ASR_PRESETS else asr_name
    parts.append("<div class='strip'>")
    parts.append("<span class='chip'><span class='dot g'></span><span class='ctext'>Nghe (ASR): <b>%s</b></span></span>" % esc(asr_disp))
    parts.append("<span class='chip'><span class='dot b'></span><span class='ctext'>Bộ não (LLM): <b>%s</b></span></span>" % esc(llm_model or llm_name))
    parts.append("<span class='chip'><span class='dot p'></span><span class='ctext'>Giọng nói (TTS): <b>%s · %s</b></span></span>" % (esc(tts_name), esc(tts_blk.get("voice", ""))))
    search_disp = SEARCH_PRESETS[active_search]["label"] if active_search in SEARCH_PRESETS else str(ws_blk.get("provider", ""))
    parts.append("<span class='chip'><span class='dot o'></span><span class='ctext'>Tìm kiếm: <b>%s</b></span></span>" % esc(search_disp))
    parts.append("</div>")

    # ---- Trang thai
    parts.append("<div class='card'><h2>📊 Trạng thái</h2><table>")
    parts.append("<tr><td>Container %s</td><td>%s (uptime %s)</td></tr>" % (
        esc(CONTAINER), "Đang chạy" if st["running"] else "Không chạy — " + esc(st["status"]), esc(st["uptime"])))
    parts.append("<tr><td>OTA health (localhost:18003)</td><td>%s</td></tr>" % (
        "HTTP 200 — khỏe" if ota == 200 else "HTTP %s" % ota if ota else "Không gọi được"))
    parts.append("<tr><td>Đĩa trống</td><td>%s</td></tr>" % esc(disk_free_text()))
    parts.append("<tr><td>ASR (đầu vào)</td><td>%s — model <b>%s</b> qua %s</td></tr>" % (esc(asr_name), esc(asr_model), esc(asr_base)))
    parts.append("<tr><td>LLM (não)</td><td>%s — model <b>%s</b> qua %s</td></tr>" % (esc(llm_name), esc(llm_model), esc(llm_base)))
    parts.append("<tr><td>TTS (đầu ra)</td><td>%s — giọng <b>%s</b>, language %s</td></tr>" % (
        esc(tts_name), esc(tts_blk.get("voice", "")), esc(tts_blk.get("language", "(thiếu!)"))))
    parts.append("<tr><td>VAD</td><td>%s — min_silence %s ms</td></tr>" % (esc(vad_name), esc(vad_blk.get("min_silence_duration_ms", ""))))
    parts.append("</table>")
    if backups:
        parts.append("<p class='small'>Backup gần nhất: %s</p>" % "<br>".join(
            "%s (%s, %d bytes)" % (esc(b["name"]), esc(b["mtime_text"]), b["size"]) for b in backups[:5]))
    parts.append("</div>")

    # ---- Form cau hinh
    parts.append("<form method='post' action='/save'>")
    parts.append("<input type='hidden' name='cfg_mtime' value='%d'>" % cfg_mtime_ns)

    parts.append("<div class='card'><h2>🎙 Nghe (ASR)</h2>")
    parts.append("<p class='small'>Chọn engine nhận dạng giọng nói. Khi bấm Lưu &amp; Áp dụng, preset sẽ tự điền base_url, model và API key tương ứng.</p>")
    parts.append("<div class='preset-grid'>")
    for pid in ("groq", "chirp"):
        p = ASR_PRESETS[pid]
        checked = " checked" if active_preset == pid else ""
        parts.append("<label class='preset-card'><input type='radio' class='preset-radio' name='asr_preset' value='%s'%s>" % (pid, checked))
        parts.append("<span class='preset-name'>%s</span>" % esc(p["label"]))
        if active_preset == pid:
            parts.append("<span class='pbadge on'>Đang dùng</span>")
        if not p["ready"]:
            parts.append("<span class='pbadge off'>Chưa sẵn sàng</span>")
        parts.append("<span class='preset-traits'>%s</span>" % esc(p["traits"]))
        if not p["ready"]:
            parts.append("<span class='preset-reason'>%s</span>" % esc(p["reason"]))
        parts.append("</label>")
    checked = " checked" if active_preset == "custom" else ""
    parts.append("<label class='preset-card'><input type='radio' class='preset-radio' name='asr_preset' value='custom'%s>" % checked)
    parts.append("<span class='preset-name'>Tùy chỉnh</span>")
    if active_preset == "custom":
        parts.append("<span class='pbadge on'>Đang dùng</span>")
    parts.append("<span class='preset-traits'>Tự nhập model, base_url và API key ở phần dưới</span>")
    parts.append("</label>")
    parts.append("</div>")
    parts.append("<div class='custom-asr-fields subbox%s' id='asrCustomBox'>" % ("" if active_preset == "custom" else " is-hidden"))
    parts.append("<p class='small'><b>Phần tùy chỉnh</b> — chỉ áp dụng khi chọn preset Tùy chỉnh ở trên.</p>")
    parts.append("<label>Model nhận dạng giọng nói</label>")
    parts.append(select_html("asr_model", ASR_MODEL_OPTIONS, str(asr_model)))
    parts.append("<label>hoặc nhập model khác</label><input type='text' name='asr_model_custom' placeholder='để trống = dùng lựa chọn ở trên'>")
    parts.append("<label>base_url (mặc định đi qua proxy ép language=vi)</label>")
    parts.append("<input type='text' name='asr_base_url' value='%s'>" % esc(asr_base))
    parts.append("<p class='small'>Ngôn ngữ nhận dạng: <b>tiếng Việt (vi)</b> — do proxy ASR ép cứng, không đổi ở đây.</p>")
    parts.append("<label>Thay API key mới cho ASR <span class='badge'>%s</span></label>"
                 % ("đã có key" if asr_blk.get("api_key") else "chưa có key"))
    parts.append("<input type='password' name='asr_apikey' placeholder='để trống = giữ nguyên key cũ' autocomplete='new-password'>")
    parts.append("</div>")
    parts.append("</div>")

    parts.append("<div class='card'><h2>🧠 Bộ não (LLM)</h2>")
    if llm_blk.get("type") != "openai":
        parts.append("<div class='warn'>LLM hiện dùng provider type=<b>%s</b> (không phải openai). "
                     "Panel chỉ hiển thị, không ghi đè các trường của provider này.<br>"
                     "Model hiện tại: <b>%s</b> · base_url: %s</div>"
                     % (esc(llm_blk.get("type", "?")), esc(llm_model), esc(llm_base)))
    else:
        active_llm_preset = detect_llm_preset(llm_blk)
        llm_vault = load_llm_vault()
        parts.append("<label>Preset LLM — đang dùng: <b>%s</b></label>" % esc(LLM_PRESETS[active_llm_preset]["label"] if active_llm_preset in LLM_PRESETS else "tuỳ chỉnh"))
        parts.append(select_html("llm_preset", [(pid, LLM_PRESETS[pid]["label"]) for pid in ("gemini-pro", "gemini", "openai-luna")], active_llm_preset if active_llm_preset in LLM_PRESETS else "gemini"))
        parts.append("<p class='small'>Nhập key vào ô nào cũng được: hệ tự nhận diện loại key (Gemini cá nhân / 9Router / OpenAI) và tự đặt đúng preset/model/route, key từng nhà lưu riêng trong vault. Để trống = giữ nguyên key đã lưu.</p>")
        parts.append("<label>Gemini cá nhân API key riêng <span class='badge'>%s</span></label>" % ("đã có key" if llm_vault.get("gemini-pro") or active_llm_preset == "gemini-pro" else "chưa có key"))
        parts.append("<input type='password' name='llm_gemini_pro_apikey' placeholder='key AI Studio AQ.…/AIza…; để trống = dùng key đã lưu' autocomplete='new-password'>")
        parts.append("<label>OpenAI API key riêng <span class='badge'>%s</span></label>" % ("đã có key" if llm_vault.get("openai-luna") or active_llm_preset == "openai-luna" else "chưa có key"))
        parts.append("<input type='password' name='llm_openai_apikey' placeholder='chỉ nhập khi chọn OpenAI GPT-6 Luna; để trống = dùng key đã lưu' autocomplete='new-password'>")
        parts.append("<label>Model LLM</label>")
        parts.append(select_html("llm_model", [LLM_GEMINI_DIRECT_MODEL] + LLM_MODEL_OPTIONS + [LLM_OPENAI_MODEL], str(llm_model)))
        parts.append("<label>Route / Gateway</label>")
        parts.append(select_html("llm_base_url", LLM_BASE_OPTIONS, str(llm_base)))
        parts.append("<details class='ng-details'><summary>Tuỳ chỉnh nâng cao (model khác / URL khác / đổi API key Gemini)</summary>")
        parts.append("<label>hoặc nhập model khác</label><input type='text' name='llm_model_custom' placeholder='để trống = dùng lựa chọn ở trên'>")
        parts.append("<label>hoặc nhập base_url khác</label><input type='text' name='llm_base_url_custom' placeholder='để trống = dùng lựa chọn ở trên'>")
        parts.append("<label>API key 9Router riêng <span class='badge'>%s</span></label>"
                     % ("đã có key" if llm_vault.get("gemini") or active_llm_preset == "gemini" else "chưa có key"))
        parts.append("<input type='password' name='llm_apikey' placeholder='key 9Router sk-… ngắn; để trống = giữ nguyên key đã lưu' autocomplete='new-password'>")
        parts.append("</details>")
    parts.append("</div>")

    parts.append("<div class='card'><h2>🔊 Giọng nói (TTS)</h2>")
    parts.append("<p class='small'>Chọn provider &amp; giọng đọc rồi bấm Lưu — thay đổi có hiệu lực ngay ở câu tiếp theo <b>không cần restart server</b>.</p>")
    tts_items = [(n, b) for n, b in (data.get("TTS", {}) or {}).items() if isinstance(b, dict)]
    parts.append("<div class='ng-tts-pills' id='ttsPills'>")
    for name, blk in tts_items:
        checked = " checked" if name == tts_name else ""
        act_cls = " is-active" if name == tts_name else ""
        parts.append(
            "<label class='ng-tts-pill%s' data-tts='%s'>"
            "<input type='radio' name='tts_provider' value='%s'%s onchange='ngPickTts(this.value)'>"
            "<span>%s</span>%s</label>"
            % (
                act_cls,
                esc(name),
                esc(name),
                checked,
                esc(name),
                "<span class='pbadge on'>Đang dùng</span>" if name == tts_name else "",
            )
        )
    parts.append("</div>")
    for name, blk in tts_items:
        is_act = (name == tts_name)
        sugg = TTS_VOICE_SUGGESTIONS.get(name, [])
        parts.append("<div class='tts-box%s' data-tts-panel='%s'>" % (" is-active" if is_act else " is-hidden", esc(name)))
        parts.append("<p class='small' style='margin:0 0 8px'>Provider: <b>%s</b> · type: %s · format: %s · model: %s</p>"
                     % (esc(name), esc(blk.get("type", "")), esc(blk.get("format", "—")), esc(blk.get("model", "—"))))
        parts.append("<label>Giọng đọc — chọn từ danh sách</label>")
        parts.append(select_html("voice_sel_" + name, sugg, str(blk.get("voice", ""))))
        parts.append("<label>hoặc nhập tên giọng khác</label><input type='text' name='voice_%s' placeholder='để trống = dùng giọng đã chọn ở trên'>" % esc(name))
        parts.append("<label>Tốc độ đọc (0.5–1.5×)</label><input type='number' name='speed_%s' min='0.5' max='1.5' step='0.05' value='%.2f'>" % (esc(name), _tts_speed(blk)))
        parts.append("<details class='ng-details'><summary>Tuỳ chọn nâng cao (language bắt buộc / đổi API key)</summary>")
        parts.append("<label>language (bắt buộc, mặc định: Tiếng Việt)</label>")
        parts.append("<input type='text' name='language_%s' value='%s'>" % (esc(name), esc(blk.get("language", DEFAULT_TTS_LANGUAGE))))
        parts.append("<label>Thay API key mới <span class='badge'>%s</span></label>"
                     % ("đã có key" if blk.get("api_key") else "không dùng key / chưa có"))
        parts.append("<input type='password' name='apikey_%s' placeholder='để trống = giữ nguyên' autocomplete='new-password'>" % esc(name))
        parts.append("</details></div>")
    parts.append("</div>")

    parts.append("<div class='card'><h2>🔎 Tìm kiếm web</h2>")
    parts.append("<p class='small'>Chọn nguồn tìm kiếm cho công cụ web_search. SearXNG chạy trên máy mail (IP Việt Nam sạch) — dữ liệu Việt đầy đủ nhất. Tavily là API dự phòng, key đang lưu sẵn trong cấu hình.</p>")
    parts.append("<div class='preset-grid'>")
    for pid in ("searxng", "tavily", "bing"):
        p = SEARCH_PRESETS[pid]
        checked = " checked" if active_search == pid else ""
        parts.append("<label class='preset-card'><input type='radio' class='preset-radio' name='search_preset' value='%s'%s>" % (pid, checked))
        parts.append("<span class='preset-name'>%s</span>" % esc(p["label"]))
        if active_search == pid:
            parts.append("<span class='pbadge on'>Đang dùng</span>")
        parts.append("<span class='preset-traits'>%s</span>" % esc(p["traits"]))
        parts.append("</label>")
    parts.append("</div></div>")

    parts.append("<div class='card'><h2>⚙️ Khác &amp; Persona</h2>")
    parts.append("<label>VAD — min_silence_duration_ms (300–1000)</label>")
    parts.append("<input type='number' name='vad_min_silence' min='300' max='1000' value='%s'>" % esc(vad_blk.get("min_silence_duration_ms", 500)))
    parts.append("<details class='ng-details'><summary>Chỉnh sửa Prompt persona (Nghé)</summary>")
    parts.append("<textarea name='prompt_text' class='promptbox' rows='12'>%s</textarea>" % esc(data.get("prompt", "")))
    parts.append("</details>")
    parts.append(
        "<div class='savebar'>"
        "<button class='btn' type='submit'>⚡ Lưu &amp; Áp dụng ngay (không reset server)</button>"
        "<button class='btn sec' type='submit' name='force_restart' value='1' title='Chỉ dùng khi muốn khởi động lại hẳn container'>🔄 Lưu &amp; Restart</button>"
        "</div>"
    )
    parts.append("</div>")
    parts.append("</form>")

    # ---- Khoi phuc backup + Restart thu cong
    parts.append("<div class='card'><h2>💾 Backup &amp; Điều khiển server</h2>")
    if backups:
        parts.append("<form method='post' action='/restore'><label>Chọn bản backup (.bak-*)</label><select name='backup_name'>")
        for b in backups:
            parts.append("<option value='%s'>%s (%s)</option>" % (esc(b["name"]), esc(b["name"]), esc(b["mtime_text"])))
        parts.append("</select><p><button class='btn danger' type='submit'>Khôi phục bản này</button></p></form>")
        parts.append("<p class='small'>Trước khi khôi phục, panel tự backup trạng thái hiện tại (tag pre-restore) để còn đường quay lại.</p>")
    else:
        parts.append("<p class='small'>Chưa có bản backup nào.</p>")
    parts.append("<form method='post' action='/restart' style='margin-top:12px'><button class='btn sec' type='submit'>🔄 Khởi động lại container ngay</button></form>")
    parts.append("</div>")
    parts.append(
        "<script>"
        "function ngPickTts(n){"
        "document.querySelectorAll('[data-tts-panel]').forEach(function(el){"
        "var on=(el.getAttribute('data-tts-panel')===n);"
        "el.classList.toggle('is-hidden',!on);el.classList.toggle('is-active',on);"
        "});"
        "document.querySelectorAll('#ttsPills .ng-tts-pill').forEach(function(el){"
        "el.classList.toggle('is-active',el.getAttribute('data-tts')===n);"
        "});"
        "}"
        "document.querySelectorAll('input[name=asr_preset]').forEach(function(r){"
        "r.addEventListener('change',function(){"
        "var box=document.getElementById('asrCustomBox');"
        "if(box){box.classList.toggle('is-hidden',this.value!=='custom');}"
        "});"
        "});"
        "</script>"
    )

    return page("Panel quản trị Xiaozhi", "".join(parts))


def result_page(title, ok, lines, extra_html=""):
    cls = "ok" if ok else "err"
    body = "<h1>%s</h1><div class='%s' data-panel-result='%s'><ul>%s</ul></div>%s<p><a href='/'>← Về trang chính</a></p>" % (
        esc(title), cls, "ok" if ok else "error", "".join("<li>%s</li>" % esc(redact_secret_text(x)) for x in lines), extra_html)
    return page(title, body)


# ---------------------------------------------------------------- HTTP handler
class Handler(BaseHTTPRequestHandler):
    server_version = "XiaozhiPanel/1.0"

    def log_message(self, fmt, *args):
        pass

    # -- helpers
    def send_html(self, body, status=200, extra_headers=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, loc, extra_headers=None):
        headers = {"Location": loc}
        if extra_headers:
            headers.update(extra_headers)
        self.send_html("", status=303, extra_headers=headers)

    def session_ok(self):
        cookie = self.headers.get("Cookie", "") or ""
        token = None
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("panel_session="):
                token = part.split("=", 1)[1]
        return bool(token) and SESSIONS.get(token, 0) > time.time()


    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_audio_file(self, path, ext, download, idx):
        size = os.path.getsize(path)
        start, end, status = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "") or "")
        if m:
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
            status = 206
        length = end - start + 1
        self.send_response(status)
        ctype = {"ogg": "audio/ogg", "wav": "audio/wav", "mp3": "audio/mpeg"}.get(
            ext, "application/octet-stream"
        )
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if download:
            self.send_header("Content-Disposition", "attachment; filename=\"doan-%03d.%s\"" % (idx + 1, ext))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            remain = length
            while remain > 0:
                data = f.read(min(65536, remain))
                if not data:
                    break
                self.wfile.write(data)
                remain -= len(data)

    def read_form(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        qs = parse_qs(raw, keep_blank_values=True)
        return {k: v[0] for k, v in qs.items()}

    # -- routes
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/login":
            self.send_html(login_page())
            return
        if path in ("/NghePanel.apk", "/download/apk"):
            apk = os.path.join(APP_DIR, "NghePanel.apk")
            if not os.path.isfile(apk):
                self.send_html("APK not found", status=404)
                return
            with open(apk, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             "attachment; filename=NghePanel.apk")
            self.end_headers()
            self.wfile.write(data)
            return
        if path in ("/", "/voice"):
            try:
                _, data = read_config()
                self.send_html(render_voice(data))
            except Exception as e:
                self.send_html(result_page("Lỗi đọc cấu hình", False, [str(e)]), status=500)
            return
        if not self.session_ok():
            self.redirect("/login")
            return
        if path == "/logout":
            cookie = self.headers.get("Cookie", "") or ""
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("panel_session="):
                    SESSIONS.pop(part.split("=", 1)[1], None)
                    _save_sessions()
            self.redirect("/login", {"Set-Cookie": "panel_session=; Path=/; Max-Age=0"})
            return
        if path == "/admin":
            try:
                _, data = read_config()
                self.send_html(render_main(data))
            except Exception as e:
                self.send_html(result_page("Lỗi đọc cấu hình", False, [str(e)]), status=500)
            return
        if path == "/logs":
            try:
                logs = container_logs(100)
            except Exception as e:
                logs = "Lỗi lấy log: %s" % e
            body = ("<h1>Log container %s (100 dòng cuối)</h1>"
                    "<p><a href='/logs'>Làm mới</a> · <a href='/'>← Trang chính</a></p><pre>%s</pre>"
                    % (esc(CONTAINER), esc(logs)))
            self.send_html(page("Log — Xiaozhi Panel", body))
            return
        if path == "/library":
            try:
                self.send_html(render_library())
            except Exception as e:
                self.send_html(result_page("Lỗi thư viện", False, [str(e)]), status=500)
            return

        if path == "/library/audio":
            qs = parse_qs(urlparse(self.path).query)
            item = next((it for it in lib_load() if it.get("id") == (qs.get("item", [""])[0])), None)
            if not item:
                self.send_json({"error": "not found"}, status=404)
            else:
                self.send_json(lib_audio_info(item))
            return
        if path == "/library/audio/file":
            qs = parse_qs(urlparse(self.path).query)
            item = next((it for it in lib_load() if it.get("id") == (qs.get("item", [""])[0])), None)
            try:
                want = int(qs.get("chunk", ["-1"])[0])
            except Exception:
                want = -1
            hit = None
            if item:
                for idx, pth, ext in lib_audio_files(item):
                    if idx == want:
                        hit = (pth, ext)
                        break
            if not hit:
                self.send_json({"error": "not found"}, status=404)
                return
            try:
                self.send_audio_file(hit[0], hit[1], qs.get("dl", [""])[0] == "1", want)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if path == "/library/mp3/status":
            qs = parse_qs(urlparse(self.path).query)
            with MP3_LOCK:
                job = dict(MP3_JOBS.get(qs.get("job", [""])[0], {}))
            self.send_json(job if job else {"state": "unknown"})
            return
        if path == "/library/mp3/parts":
            qs = parse_qs(urlparse(self.path).query)
            with MP3_LOCK:
                job = dict(MP3_JOBS.get(qs.get("job", [""])[0], {}))
            if not job:
                self.send_json({"state": "unknown", "done": 0, "total": 0, "parts": 0})
                return
            job["parts"] = job.get("done", 0)
            self.send_json(job)
            return
        if path == "/library/mp3/part":
            qs = parse_qs(urlparse(self.path).query)
            jid = qs.get("job", [""])[0]
            try:
                idx = int(qs.get("i", ["0"])[0])
            except Exception:
                idx = -1
            with MP3_LOCK:
                job = dict(MP3_JOBS.get(jid, {}))
            if idx < 0 or not job or idx >= int(job.get("done", 0)):
                self.send_json({"error": "part not ready"}, status=404)
                return
            work_dir = os.path.join(MP3_DIR, ".work-" + os.path.basename(jid))
            for ext in ("ogg", "wav", "mp3"):
                fp = os.path.join(work_dir, "part-%03d.%s" % (idx, ext))
                if os.path.exists(fp):
                    self.send_audio_file(fp, ext, False, 0)
                    return
            self.send_json({"error": "part not ready"}, status=404)
            return
        if path == "/library/mp3/article":
            qs = parse_qs(urlparse(self.path).query)
            name = os.path.basename(qs.get("name", [""])[0])
            jid = os.path.basename(qs.get("job", [""])[0])
            fp = ""
            fn = ""
            if name.endswith(AUDIO_EXPORT_EXTS):
                fn = name[:-4] + ".txt"
                fp = os.path.join(MP3_DIR, fn)
            if not fp or not os.path.isfile(fp):
                fp = os.path.join(MP3_DIR, ".work-" + jid, "article.txt")
                fn = (name[:-4] + ".txt") if name.endswith(AUDIO_EXPORT_EXTS) else "article.txt"
            if not os.path.isfile(fp):
                self.send_json({"error": "not found"}, status=404)
                return
            with open(fp, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             "attachment; filename=\"%s\"" % fn)
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/library/mp3/list":
            files = []
            try:
                for fn in sorted(os.listdir(MP3_DIR), reverse=True):
                    if fn.endswith(AUDIO_EXPORT_EXTS):
                        fp = os.path.join(MP3_DIR, fn)
                        files.append({"name": fn,
                                      "size_kb": round(os.path.getsize(fp) / 1024),
                                      "created": time.strftime(
                                          "%H:%M %d/%m/%Y",
                                          time.gmtime(os.path.getmtime(fp)
                                                      + 7 * 3600)),
                                      "has_article": os.path.isfile(
                                          os.path.join(MP3_DIR, fn[:-4] + ".txt"))})
            except Exception:
                pass
            self.send_json({"files": files})
            return
        if path == "/library/mp3/file":
            qs = parse_qs(urlparse(self.path).query)
            name = os.path.basename(qs.get("name", [""])[0])
            fp = os.path.join(MP3_DIR, name)
            if not name.endswith(AUDIO_EXPORT_EXTS) or not os.path.exists(fp):
                self.send_json({"error": "not found"}, status=404)
                return
            ext = "ogg" if name.endswith(".ogg") else "mp3"
            if qs.get("inline", [""])[0] == "1":
                mp3_mark(name, preview=True)
                self.send_audio_file(fp, ext, False, 0)
                return
            mp3_mark(name, download=True)
            serve_fp, serve_name = fp, name
            serve_type = "audio/ogg" if ext == "ogg" else "audio/mpeg"
            if ext == "ogg":
                # Rieng module Tao MP3: file TAI VE la .mp3 (ban nghe
                # truc tiep inline=1 van la .ogg nhu cu)
                mp3_path = _mp3_ensure_mp3(name)
                if mp3_path:
                    serve_fp, serve_name = mp3_path, name[:-4] + ".mp3"
                    serve_type = "audio/mpeg"
            with open(serve_fp, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", serve_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", "attachment; filename=\"%s\"" % serve_name)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if path == "/library/render/status":
            qs = parse_qs(urlparse(self.path).query)
            iid = qs.get("item", [""])[0]
            with RENDER_LOCK:
                job = dict(RENDER_JOBS.get(iid, {}))
            if not job:
                item = next((it for it in lib_load() if it.get("id") == iid), None)
                if item:
                    info = lib_audio_info(item)
                    job = {"state": "done" if info["total_chunks"] and info["have"] >= info["total_chunks"] else "none",
                           "done": info["have"], "total": info["total_chunks"], "error": ""}
                else:
                    job = {"state": "none", "done": 0, "total": 0, "error": ""}
            self.send_json(job)
            return
        self.send_html(result_page("404", False, ["Không tìm thấy trang."]), status=404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/diag":
            qs = parse_qs(urlparse(self.path).query)
            if qs.get("k", [""])[0] != DIAG_KEY:
                self.send_json({"ok": False, "error": "bad key"}, status=403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except Exception:
                length = 0
            raw = ""
            if length > 0:
                raw = self.rfile.read(min(length, 65536)).decode("utf-8", "replace")
            try:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                with open(DIAG_LOG, "a", encoding="utf-8") as f:
                    for line in raw.splitlines()[:50]:
                        f.write("%s %s %s\n" % (stamp, self.client_address[0], line[:500]))
                try:
                    if os.path.getsize(DIAG_LOG) > DIAG_MAX_BYTES:
                        with open(DIAG_LOG, "r", encoding="utf-8") as f:
                            tail = f.read()[-DIAG_MAX_BYTES // 2:]
                        with open(DIAG_LOG, "w", encoding="utf-8") as f:
                            f.write(tail)
                except Exception:
                    pass
            except Exception:
                pass
            self.send_json({"ok": True})
            return
        if path in ("/voice/save", "/voice/preview"):
            if not _voice_rate_ok(self.client_address[0], path, 20 if path.endswith("save") else 10):
                self.send_json({"ok": False, "error": "Thao tác quá nhanh, chờ một phút rồi thử lại."}, status=429)
                return
            form = self.read_form()
            try:
                if path == "/voice/save":
                    with SAVE_LOCK:
                        provider, voice, speed = apply_voice_save(form)
                    oplog("VOICE public save provider=%s voice=%s speed=%.2f ip=%s" % (provider, voice, speed, self.client_address[0]))
                    self.send_json({"ok": True, "provider": provider, "voice": voice, "speed": speed})
                    return
                _, data = read_config()
                provider = form.get("provider", "").strip(); voice = form.get("voice", "").strip()
                blk0 = (data.get("TTS", {}) or {}).get(provider)
                if not isinstance(blk0, dict) or voice not in (set(TTS_VOICE_SUGGESTIONS.get(provider, [])) | {str(blk0.get("voice", ""))}):
                    raise SaveError("Giọng đọc không hợp lệ.")
                if blk0.get("type") != "openai" or not blk0.get("api_url"):
                    raise SaveError("Máy giọng này chưa hỗ trợ nghe thử tại đây; vẫn lưu và áp dụng được.")
                speed = float(form.get("speed", "1"))
                if speed < 0.5 or speed > 1.5: raise SaveError("Tốc độ phải trong khoảng 0.5–1.5×.")
                blk = dict(blk0); blk["voice"] = voice; blk["speed"] = speed
                borrowed = _tts_borrow_engine(provider)
                try:
                    audio = _tts_speech(provider, blk, "Xin chào, em là Nghé. Đây là giọng đọc và tốc độ anh vừa chọn.", timeout=120, attempts=2)
                finally:
                    _tts_release_engine(borrowed)
                oplog("VOICE preview ok provider=%s voice=%s bytes=%d" % (provider, voice, len(audio)))
                ext = str(blk.get("format") or "mp3").lower()
                self.send_response(200)
                self.send_header("Content-Type", {"mp3":"audio/mpeg","wav":"audio/wav","ogg":"audio/ogg"}.get(ext, "application/octet-stream"))
                self.send_header("Content-Length", str(len(audio)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers(); self.wfile.write(audio)
            except SaveError as e:
                self.send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                oplog("VOICE public error path=%s err=%s" % (path, str(e)[:200]))
                self.send_json({"ok": False, "error": "Chưa xử lý được: %s" % str(e)[:180]}, status=500)
            return
        if path == "/login":
            form = self.read_form()
            if check_password(form.get("password", "")):
                token = secrets.token_urlsafe(32)
                SESSIONS[token] = time.time() + 12 * 3600
                _save_sessions()
                oplog("LOGIN ok")
                self.redirect("/admin", {"Set-Cookie": "panel_session=%s; Path=/; HttpOnly; SameSite=Lax" % token})
            else:
                oplog("LOGIN fail")
                time.sleep(0.5)
                self.send_html(login_page("Sai mật khẩu."), status=401)
            return
        if not self.session_ok():
            self.redirect("/login")
            return
        if path == "/save":
            form = self.read_form()
            wants_json = form.get("api", "") == "1" or "application/json" in self.headers.get("Accept", "")
            with SAVE_LOCK:
                try:
                    current_ns = os.stat(CONFIG_PATH).st_mtime_ns
                    if str(current_ns) != str(form.get("cfg_mtime", "")):
                        msg = "Cấu hình đã bị sửa bên ngoài kể từ lúc tải trang. Hãy tải lại trang chính để lấy giá trị mới nhất rồi mới lưu."
                        oplog("SAVE FAIL conflict: " + msg)
                        if wants_json:
                            self.send_json({"ok": False, "error": msg}, status=409)
                        else:
                            self.send_html(result_page("Cấu hình đã bị sửa bên ngoài", False, [msg]), status=409)
                        return
                    ok, notes, changed, backup_path = apply_save(form)
                    lines = ["Đã lưu và áp dụng xong."]
                    if changed:
                        lines.append("Các trường đã đổi: " + "; ".join(changed))
                    else:
                        lines.append("Không có trường nào thay đổi so với cấu hình hiện tại.")
                    lines.append("Backup trước khi lưu: " + os.path.basename(backup_path))
                    lines += notes
                    if wants_json:
                        self.send_json({"ok": True, "lines": lines, "changed": changed, "backup": os.path.basename(backup_path)})
                    else:
                        try:
                            tail = container_logs(40)
                        except Exception:
                            tail = ""
                        extra = "<h2>Log server gần nhất</h2><pre>%s</pre>" % esc(redact_secret_text(tail))
                        self.send_html(result_page("Lưu & Áp dụng", True, lines, extra))
                except SaveError as e:
                    msg = redact_secret_text(str(e))
                    oplog("SAVE FAIL: " + msg)
                    if wants_json:
                        self.send_json({"ok": False, "error": msg}, status=400)
                    else:
                        self.send_html(result_page("Lưu thất bại", False, [msg]), status=400)
                except Exception as e:
                    msg = redact_secret_text(str(e))
                    oplog("SAVE ERROR: " + msg)
                    if wants_json:
                        self.send_json({"ok": False, "error": "Lỗi không mong muốn: " + msg}, status=500)
                    else:
                        self.send_html(result_page("Lỗi không mong muốn", False, [msg]), status=500)
            return
        if path == "/restart":
            with SAVE_LOCK:
                try:
                    if DRY_RUN:
                        self.send_html(result_page("DRY-RUN Restart", True, ["DRY-RUN: bỏ qua docker restart."]))
                        return
                    rc, _, err = run_cmd(["docker", "restart", CONTAINER], timeout=120)
                    if rc != 0 or not wait_ota_ok(60):
                        raise SaveError("Restart thất bại: %s" % ((err or "OTA timeout").strip()[:200]))
                    oplog("MANUAL RESTART ok")
                    self.send_html(result_page("Khởi động lại server", True, ["Đã restart container và kiểm tra OTA khỏe."]))
                except SaveError as e:
                    self.send_html(result_page("Restart thất bại", False, [str(e)]))
                except Exception as e:
                    self.send_html(result_page("Lỗi không mong muốn", False, [str(e)]), status=500)
            return
        if path == "/restore":
            form = self.read_form()
            with SAVE_LOCK:
                try:
                    safety = apply_restore(form.get("backup_name", ""))
                    lines = ["Đã khôi phục từ backup: " + form.get("backup_name", ""),
                             "Bản an toàn trước khôi phục: " + os.path.basename(safety)]
                    self.send_html(result_page("Khôi phục backup", True, lines))
                except SaveError as e:
                    self.send_html(result_page("Khôi phục thất bại", False, [str(e)]))
                except Exception as e:
                    self.send_html(result_page("Lỗi không mong muốn", False, [str(e)]), status=500)
            return
        if path == "/library/add":
            form = self.read_form()
            title = form.get("title", "").strip()
            content = form.get("content", "").strip()
            if not title or len(content) < 20:
                self.send_html(result_page("Thiếu nội dung", False, ["Cần tiêu đề và nội dung ít nhất 20 ký tự."]))
                return
            lib_add(title, form.get("type", "khac"), content[:LIB_MAX_CHARS], "paste")
            oplog("LIBRARY add paste: %s" % title)
            self.redirect("/library")
            return
        if path == "/library/import":
            form = self.read_form()
            url = form.get("url", "").strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                self.send_html(result_page("URL không hợp lệ", False, ["URL phải bắt đầu bằng http:// hoặc https://"]))
                return
            try:
                ftitle, text = lib_fetch_url(url)
            except Exception as e:
                self.send_html(result_page("Không tải được URL", False, [str(e)]))
                return
            title = form.get("title", "").strip() or ftitle or url
            if len(text) < 100:
                self.send_html(result_page("Không trích được nội dung", False, ["Trang đích chỉ trích được %d ký tự. Hãy thử copy văn bản rồi dán trực tiếp." % len(text)]))
                return
            lib_add(title, form.get("type", "khac"), text[:LIB_MAX_CHARS], url)
            oplog("LIBRARY import url: %s" % url)
            self.redirect("/library")
            return
        if path == "/library/delete":
            form = self.read_form()
            lib_save([it for it in lib_load() if it.get("id") != form.get("id", "")])
            oplog("LIBRARY delete: %s" % form.get("id", ""))
            self.redirect("/library")
            return
        if path == "/library/source/add":
            form = self.read_form()
            name = form.get("name", "").strip()
            url = form.get("url", "").strip()
            if not name or not (url.startswith("http://") or url.startswith("https://")):
                self.send_html(result_page("Thiếu thông tin nguồn", False, ["Cần tên nguồn và URL bắt đầu bằng http:// hoặc https://"]))
                return
            src_add(name, url, form.get("kind", "khac"), form.get("note", ""))
            oplog("LIBRARY source add: %s %s" % (name, url))
            self.redirect("/library?tab=4")
            return
        if path == "/library/source/delete":
            form = self.read_form()
            src_save([s for s in src_load() if s.get("id") != form.get("id", "")])
            oplog("LIBRARY source delete: %s" % form.get("id", ""))
            self.redirect("/library?tab=4")
            return

        if path == "/library/mp3/url":
            form = self.read_form()
            url = form.get("url", "").strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                self.send_json({"ok": False, "error": "URL khong hop le."})
                return
            try:
                ftitle, text = lib_fetch_url(url)
            except Exception as e:
                self.send_json({"ok": False, "error": "Khong tai duoc URL: %s" % e})
                return
            text = (text or "").strip()
            if len(text) < 100:
                self.send_json({"ok": False, "error": "Trang trich duoc qua it noi dung (%d ky tu)." % len(text)})
                return
            title = form.get("title", "").strip() or ftitle or url
            job_id = "mp3-" + secrets.token_hex(4)
            with MP3_LOCK:
                MP3_JOBS[job_id] = {"state": "running", "done": 0, "total": 0, "file": "", "error": ""}
            threading.Thread(target=_mp3_run, args=(job_id, title, text[:LIB_MAX_CHARS], form.get("provider", "").strip(), form.get("voice", "").strip(), form.get("speed", "").strip()), daemon=True).start()
            oplog("LIBRARY mp3 url start: %s (%d ky tu) %s" % (title or job_id, len(text), url))
            self.send_json({"ok": True, "job": job_id, "title": title, "chars": len(text)})
            return
        if path == "/library/mp3":
            form = self.read_form()
            content = form.get("content", "").strip()
            title = form.get("title", "").strip()
            provider = form.get("provider", "").strip()
            voice = form.get("voice", "").strip()
            speed = form.get("speed", "").strip()
            if len(content) < 20:
                self.send_json({"ok": False, "error": "Noi dung qua ngan (toi thieu 20 ky tu)."})
                return
            job_id = "mp3-" + secrets.token_hex(4)
            with MP3_LOCK:
                MP3_JOBS[job_id] = {"state": "running", "done": 0, "total": 0, "file": "", "error": ""}
            threading.Thread(target=_mp3_run, args=(job_id, title, content, provider, voice, speed), daemon=True).start()
            oplog("LIBRARY mp3 start: %s (%d ky tu)" % (title or job_id, len(content)))
            self.send_json({"ok": True, "job": job_id})
            return
        if path == "/library/voice":
            form = self.read_form()
            iid = form.get("id", "").strip()
            prov = form.get("provider", "").strip()
            voice = form.get("voice", "").strip()
            items = lib_load()
            it = next((x for x in items if x.get("id") == iid), None)
            if not it:
                self.send_json({"ok": False, "error": "not found"})
                return
            if prov:
                it["tts_provider"] = prov
                it["tts_voice"] = voice
            else:
                it.pop("tts_provider", None)
                it.pop("tts_voice", None)
            lib_save(items)
            oplog("LIBRARY voice: %s -> %s / %s" % (iid, prov or "(mac dinh)", voice))
            self.send_json({"ok": True})
            return
        if path == "/library/mp3/delete":
            form = self.read_form()
            raw = form.get("names", "") or form.get("name", "")
            removed = []
            for part in re.split(r"[\n,]+", raw):
                name = os.path.basename(part.strip())
                if not name.endswith(AUDIO_EXPORT_EXTS):
                    continue
                fp = os.path.join(MP3_DIR, name)
                if os.path.exists(fp):
                    try:
                        os.unlink(fp)
                        tx = os.path.join(MP3_DIR, name[:-4] + ".txt")
                        if os.path.exists(tx):
                            os.unlink(tx)
                        cmp3 = os.path.join(MP3_CACHE_DIR,
                                            name[:-4] + ".mp3")
                        if os.path.exists(cmp3):
                            os.unlink(cmp3)
                        removed.append(name)
                    except OSError:
                        pass
            if removed:
                oplog("LIBRARY mp3 delete: %d file (%s)" % (
                    len(removed), ", ".join(removed[:5])))
            self.send_json({"ok": True, "removed": removed})
            return
        if path == "/library/render":
            form = self.read_form()
            iid = form.get("item", "")
            item = next((it for it in lib_load() if it.get("id") == iid), None)
            if not item:
                self.send_json({"ok": False, "error": "not found"}, status=404)
                return
            start_render(iid)
            oplog("LIBRARY render start: %s" % item.get("title"))
            self.send_json({"ok": True})
            return
        self.send_html(result_page("404", False, ["Không tìm thấy trang."]), status=404)


def main():
    try:
        load_auth()
    except Exception as e:
        print("Không đọc được auth file %s: %s" % (AUTH_FILE, e), flush=True)
        sys.exit(1)
    _mp3_state_load()
    threading.Thread(target=_mp3_sweeper, daemon=True).start()
    server = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    print("Xiaozhi panel listening on %s:%d (config=%s, dry_run=%s)" % (BIND_HOST, PORT, CONFIG_PATH, DRY_RUN), flush=True)
    oplog("PANEL start bind=%s:%d config=%s dry_run=%s" % (BIND_HOST, PORT, CONFIG_PATH, DRY_RUN))
    server.serve_forever()


if __name__ == "__main__":
    main()
