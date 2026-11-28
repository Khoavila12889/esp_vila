@echo off
title Freenove ESP32-S3 UI Studio
cd /d "%~dp0"
python tools\ui-studio\server.py --open
pause
