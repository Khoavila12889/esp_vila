# -*- coding: utf-8 -*-
"""Sinh mat khau panel (digits-and-hyphens) + luu hash. Chay 1 lan tren VPS.
Mat khau goc chi ghi vao /home/ubuntu/xiaozhi-panel-password.txt (600), khong in ra man hinh."""
import hashlib
import json
import os
import secrets

APP_DIR = "/home/ubuntu/xiaozhi-panel"
PW_FILE = "/home/ubuntu/xiaozhi-panel-password.txt"
AUTH_FILE = os.path.join(APP_DIR, "auth.json")

password = "-".join(
    "".join(secrets.choice("0123456789") for _ in range(4)) for _ in range(4)
)
salt = secrets.token_bytes(16)
iterations = 200000
digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)

with open(AUTH_FILE, "w", encoding="utf-8") as f:
    json.dump({"salt": salt.hex(), "hash": digest.hex(), "iterations": iterations}, f)
os.chmod(AUTH_FILE, 0o600)

with open(PW_FILE, "w", encoding="utf-8") as f:
    f.write(password + "\n")
os.chmod(PW_FILE, 0o600)

print("auth setup done (password written to %s, hash to %s)" % (PW_FILE, AUTH_FILE))
