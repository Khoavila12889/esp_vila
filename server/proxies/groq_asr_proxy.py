#!/usr/bin/env python3
"""Proxy ép language=vi cho Groq Whisper.

Nhận POST multipart (file + model) từ xiaozhi-server, dựng lại form thêm
language=vi, forward tới Groq kèm nguyên Authorization header của request gốc,
trả nguyên status + body. KHÔNG log Authorization/key.
"""
import sys
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "https://api.groq.com/openai/v1/audio/transcriptions"
LISTEN_HOST = "172.24.0.1"
LISTEN_PORT = 8020

import json as _json
import unicodedata as _ud

_HALLU_MARKERS = (
    "subscribe",
    "ghien mi go",
    "ghi\u1ec1n m\u00ec g\u00f5",
    "bo lo nhung video",
    "b\u1ecf l\u1ee1 nh\u1eefng video",
    "dang ky kenh de",
    "\u0111\u0103ng k\u00fd k\u00eanh \u0111\u1ec3",
    "cam on cac ban da xem",
    "c\u1ea3m \u01a1n c\u00e1c b\u1ea1n \u0111\u00e3 xem",
)


def _norm_text(t):
    t = t.lower().replace("\u0111", "d")
    t = _ud.normalize("NFD", t)
    return "".join(c for c in t if _ud.category(c) != "Mn")


def filter_hallucination(resp_body, resp_ctype):
    """Ch\u1eb7n \u1ea3o gi\u00e1c Whisper: g\u1eb7p nh\u1ea1c/im l\u1eb7ng, Whisper hay b\u1ecba
    c\u00e2u subscribe k\u00eanh YouTube. Tr\u1ea3 text r\u1ed7ng \u0111\u1ec3 server b\u1ecf qua l\u01b0\u1ee3t \u0111\u00f3."""
    try:
        data = _json.loads(resp_body.decode("utf-8"))
        text = data.get("text") or ""
    except Exception:
        return resp_body, resp_ctype
    if not text:
        return resp_body, resp_ctype
    norm = _norm_text(text)
    raw = text.lower()
    for m in _HALLU_MARKERS:
        if m in raw or _norm_text(m) in norm:
            sys.stderr.write("groq-asr-proxy: dropped hallucination: %r\n" % text[:80])
            sys.stderr.flush()
            return b"{\"text\": \"\"}", "application/json"
    return resp_body, resp_ctype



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


def build_multipart(fields, file_part):
    """fields: list[(name, value_str)]; file_part: (name, filename, ctype, bytes)."""
    boundary = "----groqproxy%d" % int(time.time() * 1000)
    out = []
    for name, value in fields:
        out.append(("--" + boundary + "\r\n").encode())
        out.append(('Content-Disposition: form-data; name="%s"\r\n\r\n' % name).encode())
        out.append(value.encode("utf-8") + b"\r\n")
    if file_part is not None:
        name, filename, ctype, data = file_part
        out.append(("--" + boundary + "\r\n").encode())
        out.append(
            (
                'Content-Disposition: form-data; name="%s"; filename="%s"\r\n' % (name, filename)
            ).encode()
        )
        out.append(("Content-Type: %s\r\n\r\n" % (ctype or "application/octet-stream")).encode())
        out.append(data + b"\r\n")
    out.append(("--" + boundary + "--\r\n").encode())
    return b"".join(out), "multipart/form-data; boundary=" + boundary


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # chặn log mặc định (tránh lộ header)
        pass

    def do_POST(self):
        t0 = time.time()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type") or ""
            parts = parse_multipart(body, ctype)
            fields = []
            file_part = None
            for headers, content in parts:
                params = disposition_params(headers.get("content-disposition", ""))
                name = params.get("name", "")
                if "filename" in params:
                    file_part = (
                        name or "file",
                        params.get("filename") or "audio.wav",
                        headers.get("content-type", "application/octet-stream"),
                        content,
                    )
                elif name:
                    fields.append((name, content.decode("utf-8", "ignore")))
            # ép cứng language=vi (bỏ language cũ nếu có)
            fields = [(k, v) for (k, v) in fields if k.lower() != "language"]
            fields.append(("language", "vi"))
            new_body, new_ctype = build_multipart(fields, file_part)
            req = urllib.request.Request(UPSTREAM, data=new_body, method="POST")
            req.add_header("Content-Type", new_ctype)
            # Cloudflare của Groq chặn User-Agent mặc định của urllib (error 1010)
            req.add_header("User-Agent", "python-requests/2.32.3")
            auth = self.headers.get("Authorization")
            if auth:
                req.add_header("Authorization", auth)
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    status = resp.status
                    resp_body = resp.read()
                    resp_ctype = resp.headers.get("Content-Type") or "application/json"
            except urllib.error.HTTPError as e:
                status = e.code
                resp_body = e.read()
                resp_ctype = (e.headers.get("Content-Type") if e.headers else None) or "application/json"
            if status == 200:
                resp_body, resp_ctype = filter_hallucination(resp_body, resp_ctype)
            self.send_response(status)
            self.send_header("Content-Type", resp_ctype)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)
            sys.stderr.write(
                "groq-asr-proxy: POST %s -> %d (%.2fs, in=%dB out=%dB)\n"
                % (self.path, status, time.time() - t0, len(body), len(resp_body))
            )
            sys.stderr.flush()
        except Exception as e:
            sys.stderr.write("groq-asr-proxy: ERROR %r\n" % (e,))
            sys.stderr.flush()
            try:
                msg = b'{"error":"proxy_error"}'
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
            except Exception:
                pass

    def do_GET(self):
        msg = b'{"ok":true,"service":"groq-asr-proxy"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(msg)))
        self.end_headers()
        self.wfile.write(msg)


if __name__ == "__main__":
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    sys.stderr.write("groq-asr-proxy listening on %s:%d\n" % (LISTEN_HOST, LISTEN_PORT))
    sys.stderr.flush()
    server.serve_forever()
