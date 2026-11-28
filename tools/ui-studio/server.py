#!/usr/bin/env python3
"""
Freenove ESP32-S3 2.8" LCD — PC UI Studio Server
Zero external dependencies (Python 3 stdlib only).
Serves visual editor, writes freenove_ui_config.h, scans COM ports,
and runs ESP-IDF build / flash / serial monitor with live SSE logs.
"""

from __future__ import annotations

import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

STUDIO_DIR = Path(__file__).resolve().parent
REPO_ROOT = STUDIO_DIR.parent.parent
BOARD_DIR = REPO_ROOT / "main" / "boards" / "freenove-esp32s3-display-2.8-lcd"
CONFIG_HEADER_PATH = BOARD_DIR / "freenove_ui_config.h"
CONFIG_JSON_PATH = STUDIO_DIR / "ui_config.json"
INDEX_HTML_PATH = STUDIO_DIR / "index.html"
IDF_DIR = Path(os.environ.get("ESP_IDF_DIR", r"E:\esp-idf"))
PORT = int(os.environ.get("UI_STUDIO_PORT", "8787"))

ICON_CATALOG = [
    {"macro": "MATERIAL_SYMBOLS_ROBOT_2", "label": "Robot AI", "glyph": "🤖"},
    {"macro": "MATERIAL_SYMBOLS_MIC", "label": "Micro", "glyph": "🎙"},
    {"macro": "MATERIAL_SYMBOLS_MIC_OFF", "label": "Tắt Micro", "glyph": "🔇"},
    {"macro": "MATERIAL_SYMBOLS_VOLUME_UP", "label": "Loa bật", "glyph": "🔊"},
    {"macro": "MATERIAL_SYMBOLS_VOLUME_DOWN", "label": "Loa nhỏ", "glyph": "🔉"},
    {"macro": "MATERIAL_SYMBOLS_VOLUME_MUTE", "label": "Loa êm", "glyph": "🔈"},
    {"macro": "MATERIAL_SYMBOLS_VOLUME_OFF", "label": "Tắt loa", "glyph": "🔇"},
    {"macro": "MATERIAL_SYMBOLS_SETTINGS", "label": "Cài đặt", "glyph": "⚙"},
    {"macro": "MATERIAL_SYMBOLS_BRIGHTNESS_6", "label": "Độ sáng", "glyph": "☀"},
    {"macro": "MATERIAL_SYMBOLS_CLOSE", "label": "Đóng (X)", "glyph": "✕"},
    {"macro": "MATERIAL_SYMBOLS_POWER_SETTINGS_NEW", "label": "Nguồn", "glyph": "⏻"},
    {"macro": "MATERIAL_SYMBOLS_WIFI", "label": "Wi-Fi", "glyph": "📶"},
    {"macro": "MATERIAL_SYMBOLS_HOME", "label": "Trang chủ", "glyph": "🏠"},
    {"macro": "MATERIAL_SYMBOLS_CHAT_BUBBLE", "label": "Tin nhắn", "glyph": "💬"},
    {"macro": "MATERIAL_SYMBOLS_HEADPHONES", "label": "Tai nghe", "glyph": "🎧"},
    {"macro": "MATERIAL_SYMBOLS_MUSIC_NOTE", "label": "Âm nhạc", "glyph": "🎵"},
    {"macro": "MATERIAL_SYMBOLS_FAVORITE", "label": "Trái tim", "glyph": "❤"},
    {"macro": "MATERIAL_SYMBOLS_STAR", "label": "Ngôi sao", "glyph": "★"},
    {"macro": "MATERIAL_SYMBOLS_SPORTS_ESPORTS", "label": "Game", "glyph": "🎮"},
    {"macro": "MATERIAL_SYMBOLS_WATCH", "label": "Đồng hồ", "glyph": "⌚"},
    {"macro": "MATERIAL_SYMBOLS_ALARM", "label": "Báo thức", "glyph": "⏰"},
    {"macro": "MATERIAL_SYMBOLS_NOTIFICATIONS", "label": "Chuông", "glyph": "🔔"},
    {"macro": "MATERIAL_SYMBOLS_PERSON", "label": "Người dùng", "glyph": "👤"},
    {"macro": "MATERIAL_SYMBOLS_PHOTO_CAMERA", "label": "Camera", "glyph": "📷"},
    {"macro": "MATERIAL_SYMBOLS_EXPLORE", "label": "La bàn", "glyph": "🧭"},
    {"macro": "MATERIAL_SYMBOLS_MEMORY", "label": "Chip", "glyph": "🧠"},
]
ALLOWED_ICON_MACROS = {item["macro"] for item in ICON_CATALOG}

DEFAULT_CONFIG: dict[str, Any] = {
    "behavior": {
        "default_dark": True,
        "default_color_preset": 0,
        "enable_standby_clock": True,
        "show_clock_seconds": True,
        "avatar_active_size": 94,
        "avatar_standby_size": 78,
        "card_radius": 0,
    },
    "touch": {
        "swap_xy": True,
        "mirror_x": False,
        "mirror_y": False,
    },
    "audio": {
        "mic_gain_db": 36,
    },
    "icons": {
        "boot_avatar": "MATERIAL_SYMBOLS_ROBOT_2",
        "mute_off": "MATERIAL_SYMBOLS_VOLUME_UP",
        "mute_on": "MATERIAL_SYMBOLS_VOLUME_OFF",
        "settings": "MATERIAL_SYMBOLS_SETTINGS",
        "brightness": "MATERIAL_SYMBOLS_BRIGHTNESS_6",
        "close": "MATERIAL_SYMBOLS_CLOSE",
    },
    "labels": {
        "talk_idle": "Nói",
        "talk_listening": "Đang nghe",
        "talk_speaking": "Dừng",
        "talk_connecting": "Kết nối...",
        "talk_wifi": "Wi-Fi",
        "theme_dark": "Tối",
        "theme_light": "Sáng",
        "hint_standby": "Chạm để nói",
        "hint_idle": "Chạm màn hình để nói",
        "hint_listening": "Đang lắng nghe...",
        "hint_speaking": "Chạm để dừng",
        "hint_wifi": "Cấu hình Wi-Fi",
        "settings_title": "Menu Cài đặt",
        "color_row": "Khối màu",
        "dark_switch": "Nền tối",
        "subtitle_switch": "Khung chat",
        "wifi_btn": "Cài Wi-Fi",
        "reboot_btn": "Khởi động",
    },
    "state_colors": {
        "listening_dark": "#7AE02D",
        "listening_light": "#4C9A1A",
        "speaking_dark": "#3CE0D8",
        "speaking_light": "#0E9AA7",
        "connecting_dark": "#F5C438",
        "connecting_light": "#C79100",
        "wifi_dark": "#FB923C",
        "wifi_light": "#D96B1A",
        "error_dark": "#EF3B3B",
        "error_light": "#C62828",
    },
    "surfaces": {
        "light_screen_bg": "#E8EEF2",
        "light_top_bg": "#D9E3EA",
        "light_card_bg": "#F6F8FA",
        "light_card_border": "#8A98A8",
        "light_chip_bg": "#DCE5EC",
        "light_text_primary": "#181C22",
        "light_text_secondary": "#536070",
        "dark_text_primary": "#F4F6F8",
        "dark_text_secondary": "#9AA5B4",
    },
    "presets": [
        {
            "name": "Overworld Grass",
            "dark_accent": "#5D9B3A",
            "light_accent": "#4A852C",
            "dark_screen_bg": "#11151B",
            "dark_top_bg": "#181D24",
            "dark_card_bg": "#1D232C",
            "dark_border": "#3C4552",
            "dark_btn_bg": "#2A313C",
            "dark_btn_pressed": "#3D4756",
            "dark_chip_bg": "#1B2618",
        },
        {
            "name": "Diamond Ore",
            "dark_accent": "#3CE0D8",
            "light_accent": "#0E9AA7",
            "dark_screen_bg": "#0D151B",
            "dark_top_bg": "#131E26",
            "dark_card_bg": "#182630",
            "dark_border": "#2D4759",
            "dark_btn_bg": "#213542",
            "dark_btn_pressed": "#2F4B5E",
            "dark_chip_bg": "#102933",
        },
        {
            "name": "Emerald",
            "dark_accent": "#17DD62",
            "light_accent": "#109E46",
            "dark_screen_bg": "#0C1611",
            "dark_top_bg": "#122119",
            "dark_card_bg": "#172B20",
            "dark_border": "#2A4D39",
            "dark_btn_bg": "#1E3A2B",
            "dark_btn_pressed": "#2C543E",
            "dark_chip_bg": "#112E1E",
        },
        {
            "name": "Redstone",
            "dark_accent": "#EF3B3B",
            "light_accent": "#C62828",
            "dark_screen_bg": "#170E0E",
            "dark_top_bg": "#211414",
            "dark_card_bg": "#2B1A1A",
            "dark_border": "#523131",
            "dark_btn_bg": "#3D2323",
            "dark_btn_pressed": "#593232",
            "dark_chip_bg": "#2E1515",
        },
        {
            "name": "Amethyst",
            "dark_accent": "#B468F0",
            "light_accent": "#8A3FD1",
            "dark_screen_bg": "#140E1D",
            "dark_top_bg": "#1D142B",
            "dark_card_bg": "#251A36",
            "dark_border": "#463266",
            "dark_btn_bg": "#34254D",
            "dark_btn_pressed": "#4A356E",
            "dark_chip_bg": "#26183D",
        },
        {
            "name": "Gold",
            "dark_accent": "#F5C438",
            "light_accent": "#C79100",
            "dark_screen_bg": "#16130B",
            "dark_top_bg": "#211C10",
            "dark_card_bg": "#2B2415",
            "dark_border": "#524528",
            "dark_btn_bg": "#3D331D",
            "dark_btn_pressed": "#574929",
            "dark_chip_bg": "#2E2612",
        },
    ],
}

HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
COM_RE = re.compile(r"^COM\d+$", re.IGNORECASE)
LANG_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}$")


def hex_to_c(value: str, fallback: str) -> str:
    val = (value or "").strip()
    if not HEX_RE.match(val):
        val = fallback
    return "0x" + val[1:].upper()


def c_escape(text: str, max_len: int = 48) -> str:
    s = str(text or "").replace("\r", " ").replace("\n", " ").strip()[:max_len]
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(val)
        return max(lo, min(hi, n))
    except (TypeError, ValueError):
        return default


def merge_config(raw: dict[str, Any]) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    for section in ("behavior", "touch", "audio", "icons", "labels", "state_colors", "surfaces"):
        src = raw.get(section)
        if isinstance(src, dict):
            for k, default_v in cfg[section].items():
                if k in src:
                    if isinstance(default_v, bool):
                        cfg[section][k] = bool(src[k])
                    elif isinstance(default_v, int):
                        cfg[section][k] = int(src[k])
                    else:
                        cfg[section][k] = str(src[k])

    cfg["behavior"]["default_color_preset"] = clamp_int(
        cfg["behavior"]["default_color_preset"], 0, 5, 0
    )
    cfg["behavior"]["avatar_active_size"] = clamp_int(
        cfg["behavior"]["avatar_active_size"], 64, 108, 94
    )
    cfg["behavior"]["avatar_standby_size"] = clamp_int(
        cfg["behavior"]["avatar_standby_size"], 56, 92, 78
    )
    cfg["behavior"]["card_radius"] = clamp_int(cfg["behavior"]["card_radius"], 0, 16, 0)
    if cfg["audio"]["mic_gain_db"] not in (24, 30, 36, 42):
        cfg["audio"]["mic_gain_db"] = 36

    for k, default_icon in DEFAULT_CONFIG["icons"].items():
        if cfg["icons"][k] not in ALLOWED_ICON_MACROS:
            cfg["icons"][k] = default_icon

    for k, default_hex in DEFAULT_CONFIG["state_colors"].items():
        if not HEX_RE.match(cfg["state_colors"][k]):
            cfg["state_colors"][k] = default_hex

    for k, default_hex in DEFAULT_CONFIG["surfaces"].items():
        if not HEX_RE.match(cfg["surfaces"][k]):
            cfg["surfaces"][k] = default_hex

    raw_presets = raw.get("presets")
    if isinstance(raw_presets, list) and len(raw_presets) == 6:
        for i in range(6):
            rp = raw_presets[i]
            if not isinstance(rp, dict):
                continue
            if "name" in rp:
                cfg["presets"][i]["name"] = str(rp["name"])[:24]
            for ck, def_hex in DEFAULT_CONFIG["presets"][i].items():
                if ck == "name":
                    continue
                v = str(rp.get(ck, def_hex)).strip()
                cfg["presets"][i][ck] = v if HEX_RE.match(v) else def_hex

    return cfg


def load_config() -> dict[str, Any]:
    if CONFIG_JSON_PATH.is_file():
        try:
            with CONFIG_JSON_PATH.open("r", encoding="utf-8") as f:
                return merge_config(json.load(f))
        except Exception:
            pass
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    save_config(cfg)
    return cfg


def generate_header(cfg: dict[str, Any]) -> str:
    b = cfg["behavior"]
    t = cfg["touch"]
    au = cfg["audio"]
    ic = cfg["icons"]
    lb = cfg["labels"]
    sc = cfg["state_colors"]
    sf = cfg["surfaces"]
    presets = cfg["presets"]

    preset_lines = []
    for i, p in enumerate(presets):
        dp = DEFAULT_CONFIG["presets"][i]
        vals = ", ".join(
            hex_to_c(p[k], dp[k])
            for k in (
                "dark_accent",
                "light_accent",
                "dark_screen_bg",
                "dark_top_bg",
                "dark_card_bg",
                "dark_border",
                "dark_btn_bg",
                "dark_btn_pressed",
                "dark_chip_bg",
            )
        )
        comma = "," if i < len(presets) - 1 else ""
        preset_lines.append(f"    {{{vals}}}{comma} \\")
    presets_block = "\n".join(preset_lines).rstrip(" \\")

    return f"""#ifndef FREENOVE_UI_CONFIG_H
#define FREENOVE_UI_CONFIG_H

// ============================================================================
// Auto-generated by Freenove UI Studio (tools/ui-studio)
// You can edit this file directly or via http://127.0.0.1:{PORT}
// ============================================================================

#include <material_symbols.h>

// Default theme & behavior
#define FREENOVE_UI_DEFAULT_DARK          {"true" if b["default_dark"] else "false"}
#define FREENOVE_UI_DEFAULT_COLOR_PRESET  {b["default_color_preset"]}
#define FREENOVE_UI_ENABLE_STANDBY_CLOCK  {"true" if b["enable_standby_clock"] else "false"}
#define FREENOVE_UI_SHOW_CLOCK_SECONDS    {"true" if b["show_clock_seconds"] else "false"}
#define FREENOVE_UI_AVATAR_ACTIVE_SIZE    {b["avatar_active_size"]}
#define FREENOVE_UI_AVATAR_STANDBY_SIZE   {b["avatar_standby_size"]}
#define FREENOVE_UI_CARD_RADIUS           {b["card_radius"]}

// Touch coordinate transform (override here if touch axes are inverted)
#define FREENOVE_TOUCH_SWAP_XY            {"true" if t["swap_xy"] else "false"}
#define FREENOVE_TOUCH_MIRROR_X           {"true" if t["mirror_x"] else "false"}
#define FREENOVE_TOUCH_MIRROR_Y           {"true" if t["mirror_y"] else "false"}

// Audio tuning (ES8311 hardware mic PGA gain: 24, 30, 36, or 42 dB)
#define FREENOVE_AUDIO_MIC_GAIN_DB        {au["mic_gain_db"]}

// Icons (Material Symbols from xiaozhi-fonts)
#define FREENOVE_ICON_BOOT_AVATAR         {ic["boot_avatar"]}
#define FREENOVE_ICON_MUTE_OFF            {ic["mute_off"]}
#define FREENOVE_ICON_MUTE_ON             {ic["mute_on"]}
#define FREENOVE_ICON_SETTINGS            {ic["settings"]}
#define FREENOVE_ICON_BRIGHTNESS          {ic["brightness"]}
#define FREENOVE_ICON_CLOSE               {ic["close"]}

// Vietnamese UI labels
#define FREENOVE_LABEL_TALK_IDLE          {c_escape(lb["talk_idle"])}
#define FREENOVE_LABEL_TALK_LISTENING     {c_escape(lb["talk_listening"])}
#define FREENOVE_LABEL_TALK_SPEAKING      {c_escape(lb["talk_speaking"])}
#define FREENOVE_LABEL_TALK_CONNECTING    {c_escape(lb["talk_connecting"])}
#define FREENOVE_LABEL_TALK_WIFI          {c_escape(lb["talk_wifi"])}
#define FREENOVE_LABEL_THEME_DARK         {c_escape(lb["theme_dark"])}
#define FREENOVE_LABEL_THEME_LIGHT        {c_escape(lb["theme_light"])}
#define FREENOVE_LABEL_HINT_STANDBY       {c_escape(lb["hint_standby"])}
#define FREENOVE_LABEL_HINT_IDLE          {c_escape(lb["hint_idle"])}
#define FREENOVE_LABEL_HINT_LISTENING     {c_escape(lb["hint_listening"])}
#define FREENOVE_LABEL_HINT_SPEAKING      {c_escape(lb["hint_speaking"])}
#define FREENOVE_LABEL_HINT_WIFI          {c_escape(lb["hint_wifi"])}
#define FREENOVE_LABEL_SETTINGS_TITLE     {c_escape(lb["settings_title"])}
#define FREENOVE_LABEL_COLOR_ROW          {c_escape(lb["color_row"])}
#define FREENOVE_LABEL_DARK_SWITCH        {c_escape(lb["dark_switch"])}
#define FREENOVE_LABEL_SUBTITLE_SWITCH    {c_escape(lb["subtitle_switch"])}
#define FREENOVE_LABEL_WIFI_BTN           {c_escape(lb["wifi_btn"])}
#define FREENOVE_LABEL_REBOOT_BTN         {c_escape(lb["reboot_btn"])}

// State accent colors (Minecraft Ore / Redstone / XP palette)
#define FREENOVE_STATE_LISTENING_DARK     {hex_to_c(sc["listening_dark"], "#7AE02D")}
#define FREENOVE_STATE_LISTENING_LIGHT    {hex_to_c(sc["listening_light"], "#4C9A1A")}
#define FREENOVE_STATE_SPEAKING_DARK      {hex_to_c(sc["speaking_dark"], "#3CE0D8")}
#define FREENOVE_STATE_SPEAKING_LIGHT     {hex_to_c(sc["speaking_light"], "#0E9AA7")}
#define FREENOVE_STATE_CONNECTING_DARK    {hex_to_c(sc["connecting_dark"], "#F5C438")}
#define FREENOVE_STATE_CONNECTING_LIGHT   {hex_to_c(sc["connecting_light"], "#C79100")}
#define FREENOVE_STATE_WIFI_DARK          {hex_to_c(sc["wifi_dark"], "#FB923C")}
#define FREENOVE_STATE_WIFI_LIGHT         {hex_to_c(sc["wifi_light"], "#D96B1A")}
#define FREENOVE_STATE_ERROR_DARK         {hex_to_c(sc["error_dark"], "#EF3B3B")}
#define FREENOVE_STATE_ERROR_LIGHT        {hex_to_c(sc["error_light"], "#C62828")}

// Light theme base surfaces (Minecraft Daylight Sky / Stone)
#define FREENOVE_LIGHT_SCREEN_BG          {hex_to_c(sf["light_screen_bg"], "#E8EEF2")}
#define FREENOVE_LIGHT_TOP_BG             {hex_to_c(sf["light_top_bg"], "#D9E3EA")}
#define FREENOVE_LIGHT_CARD_BG            {hex_to_c(sf["light_card_bg"], "#F6F8FA")}
#define FREENOVE_LIGHT_CARD_BORDER        {hex_to_c(sf["light_card_border"], "#8A98A8")}
#define FREENOVE_LIGHT_CHIP_BG            {hex_to_c(sf["light_chip_bg"], "#DCE5EC")}
#define FREENOVE_LIGHT_TEXT_PRIMARY       {hex_to_c(sf["light_text_primary"], "#181C22")}
#define FREENOVE_LIGHT_TEXT_SECONDARY     {hex_to_c(sf["light_text_secondary"], "#536070")}

// Dark theme text colors (Minecraft Deep Obsidian / Stone)
#define FREENOVE_DARK_TEXT_PRIMARY        {hex_to_c(sf["dark_text_primary"], "#F4F6F8")}
#define FREENOVE_DARK_TEXT_SECONDARY      {hex_to_c(sf["dark_text_secondary"], "#9AA5B4")}

// 6 Color Presets:
// {{ dark_accent, light_accent, dark_screen_bg, dark_top_bg, dark_card_bg,
//   dark_border, dark_btn_bg, dark_btn_pressed, dark_chip_bg }}
#define FREENOVE_COLOR_PRESETS_INIT \\
{presets_block}

#endif  // FREENOVE_UI_CONFIG_H
"""


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_JSON_PATH.write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    CONFIG_HEADER_PATH.write_text(generate_header(cfg), encoding="utf-8")


def list_com_ports() -> list[dict[str, Any]]:
    ps_cmd = (
        "Get-CimInstance Win32_PnPEntity | "
        "Where-Object { $_.Name -match '\\(COM\\d+\\)' } | "
        "Select-Object Name, DeviceID | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        ).strip()
        if not out:
            return []
        parsed = json.loads(out)
        if isinstance(parsed, dict):
            parsed = [parsed]
        ports = []
        for item in parsed:
            name = str(item.get("Name", ""))
            dev_id = str(item.get("DeviceID", ""))
            m = re.search(r"\((COM\d+)\)", name, re.IGNORECASE)
            if not m:
                continue
            port = m.group(1).upper()
            is_esp = bool(
                re.search(r"VID_303A|CP210|CH340|CH9102|FTDI|USB Serial", name + " " + dev_id, re.I)
            )
            ports.append(
                {
                    "port": port,
                    "name": name,
                    "device_id": dev_id,
                    "recommended": is_esp,
                }
            )
        ports.sort(key=lambda p: (not p["recommended"], int(p["port"][3:])))
        return ports
    except Exception:
        return []


class JobRunner:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._status = "idle"
        self._action = ""
        self._listeners: list[queue.Queue[dict[str, Any]]] = []
        self._history: list[str] = []

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=400)
        with self._lock:
            self._listeners.append(q)
            q.put(
                {
                    "type": "init",
                    "status": self._status,
                    "action": self._action,
                    "lines": list(self._history[-200:]),
                }
            )
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._listeners:
                self._listeners.remove(q)

    def _emit(self, payload: dict[str, Any]) -> None:
        with self._lock:
            if payload.get("type") == "log":
                self._history.append(payload["line"])
                if len(self._history) > 600:
                    self._history = self._history[-400:]
            dead = []
            for q in self._listeners:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._listeners.remove(q)

    def stop(self) -> bool:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except Exception:
            proc.terminate()
        self._emit({"type": "log", "line": "\n[UI Studio] Đã dừng tiến trình theo yêu cầu.\n"})
        return True

    def start(self, action: str, port: str, language: str) -> tuple[bool, str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return False, "Đang có tiến trình khác chạy. Hãy bấm Dừng trước."
            self._status = "running"
            self._action = action
            self._history.clear()

        if port and not COM_RE.match(port):
            self._set_done("error")
            return False, f"Cổng COM không hợp lệ: {port}"
        if language and not LANG_RE.match(language):
            self._set_done("error")
            return False, f"Mã ngôn ngữ không hợp lệ: {language}"

        idf_export = IDF_DIR / "export.ps1"
        if action != "monitor" and not idf_export.is_file():
            self._set_done("error")
            return False, f"Không tìm thấy ESP-IDF tại {idf_export}"

        ps_prefix = (
            "$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-ChildItem Env: | Where-Object { $_.Name -match 'MSYS|MINGW|CYGWIN' } "
            "| ForEach-Object { Remove-Item \"Env:$($_.Name)\" }; "
            f". '{idf_export}'; "
            f"Set-Location '{REPO_ROOT}'; "
        )

        if action == "build_fast":
            ps_body = "idf.py build"
        elif action == "build_full":
            ps_body = f"python scripts/build.py freenove-esp32s3-display-2.8-lcd --language {language}"
        elif action == "flash":
            ps_body = f"idf.py -p {port} flash"
        elif action == "build_and_flash":
            ps_body = f"idf.py build; if ($LASTEXITCODE -eq 0) {{ idf.py -p {port} flash }}"
        elif action == "clean":
            ps_body = "idf.py fullclean"
        elif action == "monitor":
            ps_prefix = "$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            ps_body = (
                f"$port = New-Object System.IO.Ports.SerialPort '{port}', 115200, None, 8, One; "
                "$port.Encoding = [System.Text.Encoding]::UTF8; "
                "$port.ReadTimeout = 500; "
                "$port.DtrEnable = $false; $port.RtsEnable = $false; "
                "$port.Open(); "
                f"Write-Host '=== Đang lắng nghe {port} @ 115200 baud (Bấm Dừng để đóng cổng) ==='; "
                "try { while ($true) { try { Write-Host ($port.ReadLine()) } catch [TimeoutException] {} } } "
                "finally { if ($port.IsOpen) { $port.Close() } }"
            )
        else:
            self._set_done("error")
            return False, f"Hành động không hỗ trợ: {action}"

        full_cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_prefix + ps_body]
        self._emit({"type": "status", "status": "running", "action": action})
        self._emit({"type": "log", "line": f"[UI Studio] Bắt đầu: {action} ({port or 'no-port'}, {language})\n"})

        thread = threading.Thread(target=self._run_worker, args=(full_cmd,), daemon=True)
        thread.start()
        return True, "started"

    def _set_done(self, status: str) -> None:
        with self._lock:
            self._status = status
            self._proc = None
        self._emit({"type": "status", "status": status, "action": self._action})

    def _run_worker(self, cmd: list[str]) -> None:
        try:
            env = os.environ.copy()
            for k in list(env.keys()):
                if any(tok in k.upper() for tok in ("MSYS", "MINGW", "CYGWIN")):
                    env.pop(k, None)
            env["PYTHONUTF8"] = "1"
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
            with self._lock:
                self._proc = proc
            assert proc.stdout is not None
            for line in proc.stdout:
                self._emit({"type": "log", "line": line})
            rc = proc.wait()
            if rc == 0:
                self._emit({"type": "log", "line": "\n[UI Studio] ✓ Hoàn tất thành công (exit code 0).\n"})
                self._set_done("success")
            else:
                self._emit({"type": "log", "line": f"\n[UI Studio] ✕ Kết thúc với mã lỗi {rc}.\n"})
                self._set_done("error")
        except Exception as exc:
            self._emit({"type": "log", "line": f"\n[UI Studio] Lỗi thực thi: {exc}\n"})
            self._set_done("error")


RUNNER = JobRunner()


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # keep console clean

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 512_000:
            return {}
        body = self.rfile.read(length)
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            html = INDEX_HTML_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if self.path == "/api/config":
            self._send_json(
                {
                    "config": load_config(),
                    "icons": ICON_CATALOG,
                    "paths": {
                        "repo": str(REPO_ROOT),
                        "header": str(CONFIG_HEADER_PATH),
                        "idf": str(IDF_DIR),
                        "idf_ok": (IDF_DIR / "export.ps1").is_file(),
                    },
                }
            )
            return

        if self.path == "/api/ports":
            self._send_json({"ports": list_com_ports()})
            return

        if self.path == "/api/stream":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = RUNNER.subscribe()
            try:
                while True:
                    try:
                        event = q.get(timeout=15)
                        msg = f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                RUNNER.unsubscribe(q)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if self.path == "/api/config":
            try:
                data = self._read_json()
                cfg = merge_config(data.get("config", data))
                save_config(cfg)
                self._send_json({"ok": True, "config": cfg, "header": str(CONFIG_HEADER_PATH)})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/reset":
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            self._send_json({"ok": True, "config": cfg})
            return

        if self.path == "/api/run":
            try:
                data = self._read_json()
                action = str(data.get("action", "")).strip()
                port = str(data.get("port", "COM4")).strip().upper()
                language = str(data.get("language", "vi-VN")).strip()
                if data.get("save_first") and isinstance(data.get("config"), dict):
                    save_config(merge_config(data["config"]))
                ok, msg = RUNNER.start(action, port, language)
                self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.CONFLICT)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/stop":
            stopped = RUNNER.stop()
            self._send_json({"ok": True, "stopped": stopped})
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    load_config()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StudioHandler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"[Freenove UI Studio] Running at {url}", flush=True)
    if "--open" in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Freenove UI Studio] Stopped.")
    finally:
        RUNNER.stop()
        server.server_close()


if __name__ == "__main__":
    main()
