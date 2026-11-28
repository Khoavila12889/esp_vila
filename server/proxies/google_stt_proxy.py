#!/usr/bin/env python3
"""Google Cloud Speech-to-Text (Chirp 2) proxy for Xiaozhi — OpenAI-transcriptions surface.

Receives POST multipart (file = WAV, field "model" ignored) exactly like Xiaozhi's
`type: openai` ASR provider sends, translates it to Speech-to-Text v2
`recognizers/_:recognize` with model chirp_2 + language vi-VN, and returns
200 JSON {"text": transcript}.

AUTH REALITY (verified 2026-11-28): Speech-to-Text **v2 does NOT accept API keys**
("API keys are not supported by this API. Expected OAuth2 access token...").
This proxy therefore authenticates with a **service-account JSON** placed at
/opt/google-stt-proxy/sa.json (mode 600). It exchanges the SA key for an OAuth2
access token (JWT bearer flow, signature via the openssl CLI — stdlib only).
Until sa.json exists the proxy answers 503 {"error": "credential_missing"} so the
failure is loud in logs instead of silently swallowing speech.

Binds only to the docker bridge IP. No credential material is ever logged.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SA_PATH = os.path.join(BASE_DIR, "sa.json")
PROJECT = "esp32-tts-516110"
LOCATIONS = ("asia-southeast1", "us-central1")
MODEL = "chirp_2"
LANGUAGE = "vi-VN"
BIND_HOST = "172.24.0.1"
BIND_PORT = 8022
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"

_token_cache = {"token": None, "exp": 0}


# ---------------------------------------------------------------- multipart
def parse_multipart(body: bytes, content_type: str):
    """Trả về list các part: (headers_dict_lower, content_bytes)."""
    boundary = None
    for seg in content_type.split(";"):
        seg = seg.strip()
        if seg.startswith("boundary="):
            boundary = seg[len("boundary="):].strip().strip('"')
            break
    if not boundary:
        raise ValueError("no boundary")
    delim = b"--" + boundary.encode()
    parts = []
    for chunk in body.split(delim):
        if not chunk or chunk in (b"--", b"--\r\n", b"\r\n"):
            continue
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        if chunk.endswith(b"--"):
            chunk = chunk[:-2]
            if chunk.endswith(b"\r\n"):
                chunk = chunk[:-2]
        head, sep, content = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        headers = {}
        for line in head.decode("utf-8", "ignore").split("\r\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        parts.append((headers, content))
    return parts


def disposition_params(value: str):
    params = {}
    for seg in value.split(";"):
        seg = seg.strip()
        if "=" in seg:
            k, v = seg.split("=", 1)
            params[k.strip().lower()] = v.strip().strip('"')
    return params


# ---------------------------------------------------------------- OAuth2 (SA)
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def load_service_account():
    try:
        with open(SA_PATH, "r", encoding="utf-8") as f:
            sa = json.load(f)
        if sa.get("client_email") and sa.get("private_key"):
            return sa
    except Exception:
        pass
    return None


def get_access_token(sa):
    now = int(time.time())
    if _token_cache["token"] and _token_cache["exp"] > now + 60:
        return _token_cache["token"]
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": sa["client_email"],
        "scope": SCOPE,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    )
    fd, key_path = tempfile.mkstemp(prefix="sa-key-")
    try:
        os.write(fd, sa["private_key"].encode("utf-8"))
        os.close(fd)
        fd = None
        os.chmod(key_path, 0o600)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input.encode("ascii"),
            capture_output=True,
            timeout=20,
        )
        if proc.returncode != 0:
            raise RuntimeError("openssl sign failed: %s" % proc.stderr.decode("utf-8", "replace")[:200])
        signature = proc.stdout
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(key_path)
        except OSError:
            pass
    assertion = signing_input + "." + _b64url(signature)
    body = urllib.parse.urlencode(
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
    ).encode("utf-8")
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = data["access_token"]
    _token_cache["token"] = token
    _token_cache["exp"] = now + int(data.get("expires_in", 3600))
    return token


# ---------------------------------------------------------------- STT v2
def recognize(audio_bytes, token):
    """Thử lần lượt các location; trả về (transcript, location_dùng, status)."""
    payload = {
        "config": {
            "autoDecodingConfig": {},
            "languageCodes": [LANGUAGE],
            "model": MODEL,
            "features": {"enableAutomaticPunctuation": True},
        },
        "content": base64.b64encode(audio_bytes).decode("ascii"),
    }
    last_err = None
    for loc in LOCATIONS:
        url = (
            "https://%s-speech.googleapis.com/v2/projects/%s/locations/%s/recognizers/_:recognize"
            % (loc, PROJECT, loc)
        )
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST"
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            last_err = "loc=%s HTTP %s %s" % (loc, e.code, detail)
            print("[google-stt] %s" % last_err, flush=True)
            continue
        texts = []
        for res in data.get("results", []) or []:
            alts = res.get("alternatives") or []
            if alts and alts[0].get("transcript"):
                texts.append(alts[0]["transcript"])
        return " ".join(texts).strip(), loc, 200
    raise RuntimeError(last_err or "recognize failed")


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # log thủ công, tránh lộ header
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        sa = load_service_account()
        self._send_json(200, {"ok": True, "service": "google-stt-proxy",
                              "credential": "installed" if sa else "missing"})

    def do_POST(self):
        t0 = time.time()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type") or ""
            parts = parse_multipart(body, ctype)
            audio = None
            for headers, content in parts:
                params = disposition_params(headers.get("content-disposition", ""))
                if "filename" in params:
                    audio = content
                    break
            if audio is None:
                self._send_json(400, {"error": "no file part"})
                return
        except Exception as e:
            print("[google-stt] bad request: %s" % e, flush=True)
            self._send_json(400, {"error": "bad multipart"})
            return

        sa = load_service_account()
        if sa is None:
            print(
                "[google-stt] credential_missing in=%dB — cần đặt service account JSON tại %s"
                % (len(audio), SA_PATH),
                flush=True,
            )
            self._send_json(503, {"error": "credential_missing",
                                  "detail": "Speech v2 requires OAuth2; place service account JSON at sa.json"})
            return
        try:
            token = get_access_token(sa)
            text, loc, _ = recognize(audio, token)
        except Exception as e:
            print("[google-stt] error in=%dB err=%s" % (len(audio), str(e)[:300]), flush=True)
            self._send_json(502, {"error": "stt failed"})
            return
        dt = time.time() - t0
        print(
            "[google-stt] ok loc=%s in=%dB chars=%d time=%.2fs" % (loc, len(audio), len(text), dt),
            flush=True,
        )
        self._send_json(200, {"text": text})


if __name__ == "__main__":
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), Handler)
    print(
        "[google-stt] listening on %s:%d project=%s model=%s credential=%s"
        % (BIND_HOST, BIND_PORT, PROJECT, MODEL,
           "installed" if load_service_account() else "MISSING (sa.json)"),
        flush=True,
    )
    server.serve_forever()
