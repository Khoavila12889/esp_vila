#!/bin/bash
# Validate a panel.py after a UI/CSS edit.
# Usage: check_panel.sh /home/ubuntu/xiaozhi-panel/panel.py
set -u
F=${1:-/home/ubuntu/xiaozhi-panel/panel.py}
fail=0
echo "[1] python syntax: $F"
python3 -m py_compile "$F" && echo "    OK" || { echo "    FAIL"; fail=1; }

echo "[2] CSS constant brace balance / forbidden remote assets"
python3 - "$F" <<'PY' || fail=1
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'^CSS = """(.*?)"""', src, re.S | re.M)
if not m:
    print("    FAIL: CSS constant not found"); sys.exit(1)
css = m.group(1)
o, c = css.count("{"), css.count("}")
print(f"    braces {{={o} }}={c}", "OK" if o == c else "MISMATCH")
bad = re.findall(r'(?:@import|url\()\s*["\']?https?://[^)"\']+', css)
if bad:
    print("    FAIL remote assets:", bad)
need = ["prefers-reduced-motion"]
for k in need:
    print(f"    {k}:", "present" if k in css else "MISSING (add a reduced-motion block)")
for cls in [".card", ".btn", ".abtn", ".dlbtn", ".libtabs", ".libcard", ".chip", ".savebar"]:
    if cls not in css:
        print("    WARN existing class not styled:", cls)
sys.exit(1 if (o != c or bad) else 0)
PY

echo "[3] live login page (if panel running)"
if out=$(curl -s -m 5 http://127.0.0.1:18090/login); then
  echo "$out" | grep -q -- "--ng-" && echo "    new theme served" || echo "    theme tokens not in served page (restart panel?)"
else
  echo "    panel not reachable on 127.0.0.1:18090 (skip)"
fi
exit $fail
