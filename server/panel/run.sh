#!/bin/bash
# Cho IP Tailscale xuat hien roi moi khoi dong panel (tranh boot race nhu File Browser)
for i in $(seq 1 60); do
  if ip addr show tailscale0 2>/dev/null | grep -q "100.93.33.84"; then
    break
  fi
  sleep 2
done
exec python3 /home/ubuntu/xiaozhi-panel/panel.py
