#!/usr/bin/env python3
"""Google Cloud TTS proxy for Xiaozhi (OpenAI-speech compatible surface).

Receives POST /v1/audio/speech {model, input, voice, response_format, speed}
(the payload shape of Xiaozhi's `type: openai` TTS provider) and translates it
to Google Cloud Text-to-Speech text:synthesize, returning MP3 bytes.

Binds only to the docker bridge IP. The Google API key is read from key.txt
next to this file and is never logged.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KEY_PATH = os.path.join(BASE_DIR, "key.txt")
GOOGLE_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
DEFAULT_VOICE = "vi-VN-Neural2-A"
LANGUAGE = "vi-VN"
BIND_HOST = "172.24.0.1"
BIND_PORT = 8021

with open(KEY_PATH, "r", encoding="utf-8") as f:
    API_KEY = f.read().strip()


def clamp_rate(v):
    try:
        r = float(v)
    except (TypeError, ValueError):
        return None
    return max(0.25, min(2.0, r))


def synthesize(text, voice, speed):
    audio_config = {"audioEncoding": "MP3"}
    rate = clamp_rate(speed)
    if rate is not None and rate != 1.0:
        audio_config["speakingRate"] = rate
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": LANGUAGE, "name": voice or DEFAULT_VOICE},
        "audioConfig": audio_config,
    }
    req = urllib.request.Request(
        GOOGLE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": API_KEY,
            "User-Agent": "google-tts-proxy/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return base64.b64decode(data["audioContent"])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # journal logging is done manually
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"ok": True})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.rstrip("/") != "/v1/audio/speech":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            req = json.loads(raw.decode("utf-8"))
        except Exception as e:
            self._send_json(400, {"error": "bad request: %s" % e})
            return
        text = (req.get("input") or "").strip()
        voice = req.get("voice") or DEFAULT_VOICE
        speed = req.get("speed")
        if not text:
            self._send_json(400, {"error": "empty input"})
            return
        t0 = time.time()
        try:
            audio = synthesize(text, voice, speed)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            print(
                "[google-tts] google HTTP %s voice=%s chars=%d detail=%s"
                % (e.code, voice, len(text), detail),
                flush=True,
            )
            code = e.code if 400 <= e.code < 600 else 502
            self._send_json(code, {"error": "google tts error", "status": e.code})
            return
        except Exception as e:
            print(
                "[google-tts] error voice=%s chars=%d err=%s" % (voice, len(text), e),
                flush=True,
            )
            self._send_json(502, {"error": "proxy error: %s" % e})
            return
        dt = time.time() - t0
        print(
            "[google-tts] ok voice=%s chars=%d bytes=%d time=%.2fs"
            % (voice, len(text), len(audio), dt),
            flush=True,
        )
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(audio)))
        self.end_headers()
        self.wfile.write(audio)


if __name__ == "__main__":
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), Handler)
    print(
        "[google-tts] listening on %s:%d default_voice=%s"
        % (BIND_HOST, BIND_PORT, DEFAULT_VOICE),
        flush=True,
    )
    server.serve_forever()
