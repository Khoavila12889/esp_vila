# README — Hệ thống trợ lý giọng nói Xiaozhi "Nghé" (tài liệu bảo trì)

Cập nhật: 2026-11-29. Hệ thống tự host thay cho xiaozhi.me, chạy trên AWS VPS + máy mail.
Người dùng chính: anh Khoa (Golden Farm). Ngôn ngữ vận hành: tiếng Việt.

---

## 1. Kiến trúc tổng thể

```
Board ESP32-S3 (Freenove 2.8" LCD, ở nhà anh Khoa)
  │  WebSocket ws://13.238.115.254:18000/xiaozhi/v1/   OTA http://13.238.115.254:18003/xiaozhi/ota/
  ▼
VPS AWS Sydney (Tailscale 100.93.33.84, public 13.238.115.254)
  ├─ container xiaozhi-esp32-server   (bộ não: ASR → LLM → tool → TTS)
  ├─ container xiaozhi-music-mcp      (tool resolve_music, mạng nội bộ compose)
  ├─ groq-asr-proxy      :8020 (chỉ Docker bridge) — chèn language=vi + lọc ảo giác cho Groq Whisper
  ├─ google-tts-proxy    :8021 (chỉ Docker bridge) — OpenAI-speech → Google Cloud TTS
  ├─ google-stt-proxy    :8022 (chỉ Docker bridge) — OpenAI-transcription → Google Chirp 2
  ├─ vieneu-tts          :8010 (chỉ Docker bridge) — TTS tiếng Việt local (dự phòng)
  └─ xiaozhi-panel       :18090 (chỉ Tailscale)    — web quản trị cấu hình
  │  Tailscale
  ▼
Mail server (100.112.124.91, IP Việt Nam)
  ├─ kara-resolver :8770 — tải nhạc YouTube hộ VPS (IP AWS bị YouTube chặn bot)
  └─ searxng       :8771 — máy tìm kiếm tự host cho web_search
```

- LLM qua gateway 9Router `https://api.goldenfarm.com.vn/v1` (model `ag/gemini-3-flash`).
- ASR/TTS đổi được trong Panel (preset Groq/Chirp; Google TTS/EdgeTTS/VieNeu).

## 2. Thư mục & file quan trọng (VPS)

| Vị trí | Nội dung |
|---|---|
| `/home/ubuntu/projects/xiaozhi-deploy/` | Gốc deploy (docker-compose.yml, data/, patches/, music_mcp/) |
| `data/.config.yaml` (600) | Cấu hình chính — MỌI key nằm ở đây, không in ra chat/log |
| `data/agent-base-prompt-vi.txt` | Prompt tính cách "Nghé" (có các block accuracy / search_reading / radio_routing) |
| `data/music/` | 4 bài nhạc local cho play_music |
| `data/music_cache/` | Cache nhạc online (LRU 150 MB) |
| `data/radio/<đài>/` | Segment radio tạm (tự dọn) |
| `/home/ubuntu/xiaozhi-panel/` | panel.py + `asr_keys.json` (600, kho key ASR) |
| `/home/ubuntu/xiaozhi-panel-password.txt` (600) | Mật khẩu Panel (chỉ xem trên server) |
| `/opt/groq-asr-proxy/`, `/opt/google-tts-proxy/`, `/opt/google-stt-proxy/` | Mã nguồn + key của 3 proxy (key 600) |

Panel: http://100.93.33.84:18090 — Save & Apply có mtime guard, backup tự động
`.bak-*`, tự rollback nếu OTA không lên sau ~60s.

## 3. Các bản vá bind-mount (patches/) — KHÔNG sửa trực tiếp trong container

Mọi file gốc được giữ kèm `.orig` trong cùng thư mục.

| File vá | Vá gì |
|---|---|
| `connection.py` | Bắt `thought_signature` của Gemini 3 trong tool-call và gắn lại vào history (bản trực tiếp Gemini); câu lỗi tool đã Việt hoá; dùng kèm `tool_call_timeout: 120` |
| `llm_openai.py` | Gửi `extra_body={"messages": dialogue}` khi history có thought_signature (SDK OpenAI 2.8.1 tự lược `extra_content`) |
| `current_time.py` | WEEKDAY_MAP tiếng Trung → tiếng Việt |
| `tts_base.py` | **[GF PATCH] Một câu trả lời = MỘT đoạn TTS duy nhất** — `_get_segment_text` không cắt theo dấu câu nữa, chờ LLM xong mới tổng hợp một lần (xem sự cố 6.6) |
| `play_music.py` | Thông báo tiếng Việt, khớp tên bài không dấu |
| `play_music_online.py` | Cầu nối MCP: nhận đường dẫn file từ resolve_music rồi phát (MCP executor của server chỉ trả text nên bắt buộc có plugin này) |
| `web_search.py` | Thêm provider searxng/tavily/bing (gốc chỉ có metaso tiếng Trung) |
| `get_news_from_newsnow.py` | Thay toàn bộ: nguồn RSS Việt Nam (VnExpress mặc định, Dân Trí, Tuổi Trẻ), trả 5 tin + tóm tắt |
| `library.py` | Thư viện mẫu: list_library (liệt kê) + read_library_item (đọc NGUYÊN VĂN từ data/library.json, đẩy từng đoạn TEXT vào hàng đợi phát, không qua LLM biên tập). Panel có mục Thư viện để dán text / import URL / xoá — sửa xong bot thấy ngay, không cần restart |
| `play_radio.py` | Tool play_radio/stop_radio: ffmpeg cắt stream VOV thành segment MP3 10s rồi đẩy lần lượt (6 đài: VOV1/2/3/5, VOV GT Hà Nội, VOV GT TP.HCM) |

⚠️ **Luật bắt buộc khi thêm tool mới:** hàm phải được khai thêm vào danh sách
`Intent.function_call.functions` trong `.config.yaml`, nếu không LLM không nhìn thấy tool
(sự cố radio 2026-11-29: plugin đã đăng ký nhưng LLM không gọi được).

## 4. Quy tắc cấu hình sống còn

1. **Mọi block TTS phải có `language: Tiếng Việt`.** PromptManager lấy ngôn ngữ trả lời
   từ field này của TTS đang chọn; thiếu → bot trả lời tiếng Trung. Panel đã chặn cứng.
2. **Đổi route LLM phải dán key khớp route** (gateway ≠ direct Gemini). Key trống trong
   Panel = giữ key hiện tại. Đã từng có sự cố Panel lưu key gateway với endpoint direct → 400 toàn bộ.
3. **AI Studio free tier chỉ 20 request/ngày** — route Gemini trực tiếp chỉ dùng được
   khi project bật billing. Mặc định chạy gateway 9Router.
4. Model `ag/*` trên gateway có thể bị gỡ không báo trước và câu "…is no longer available"
   bị trả về NHƯ NỘI DUNG rồi đọc thành tiếng — thấy bot đọc câu lạ tiếng Anh thì kiểm tra model ngay.
5. File `.config.yaml` luôn giữ mode 600; backup `.bak-*` trước mỗi lần sửa tay.

## 5. Nhạc & radio

- Thứ tự resolve_music: cache AWS → YouTube qua kara-resolver (mail) → SoundCloud.
  YouTube tải thẳng từ IP AWS bị chặn bot ở tầng IP — đừng thử sửa phía VPS.
- Bài "album full" >100 MB bị từ chối; bài lạnh (chưa cache) mất ~40–100s
  (đường Tailscale DERP mail→AWS chậm; endpoint public qua NPM sẽ nhanh hơn — chờ anh Khoa duyệt).
- VOH: stream bị khoá geo (403 từ IP Úc, 200 từ IP Việt) — chưa làm relay, nghe VOV là đủ (quyết định 2026-11-29).

## 6. Sổ sự cố đã xử lý (triệu chứng → nguyên nhân → cách sửa)

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 6.1 | Bot trả lời tiếng Trung ("Quảng Đông") | Block TTS thiếu `language: Tiếng Việt` | Thêm field vào mọi block TTS + Panel chặn cứng |
| 6.2 | Tool call chết HTTP 400 "missing thought_signature" | Route OpenAI-compat của Gemini 3 làm rơi thought_signature khi gửi lại history | Vá sâu core: patches/connection.py + llm_openai.py |
| 6.3 | LLM chết 429 sau ~20 câu | Free tier AI Studio = 20 request/ngày | Về gateway 9Router |
| 6.4 | Bot đọc to câu "Claude Sonnet 4.6 is no longer available…" | Gateway gỡ model, trả câu báo lỗi như nội dung | Đổi model (ag/gemini-3-flash); xem quy tắc 4 |
| 6.5 | Trả lời cụt ngủn, kể chuyện nửa chừng | max_tokens=300 (tàn dư chỉnh tốc độ) + prompt bắt "ngắn gọn" + quy tắc "chia nhỏ nội dung" | max_tokens 1000; prompt sửa thành "trả lời đầy đủ ý"; quy tắc viết lại thành "[Trình bày trọn vẹn]" |
| 6.6 | **Đọc đúng một đoạn rồi dừng** (dù văn bản đã dài) | Server cắt câu trả lời thành nhiều "câu TTS" theo dấu câu; các đoạn sau đoạn đầu bị rớt trên đường phát (mỗi đoạn là một sentence riêng, có stop chen giữa) — tin tức một đoạn thì bình thường | patches/tts_base.py: một trả lời = một đoạn TTS duy nhất |
| 6.7 | Đang đọc thì im bặt sau 6–13 giây, log `abort wake_word_detected` | Firmware: board 1 mic không có AEC reference, mic gain 42 dB, ngưỡng wake 20% → mạch nghe nhầm tiếng loa thành "Hi Nghé" | Phía firmware (build 2026-11-29 01:10): MultiNet tạm dừng khi bot đang nói (chỉ giữ khi có AEC reference), `multinet_->clean()` khi Stop(), mic gain 30 dB. Ngắt giữa chừng: chạm màn hình / nút BOOT |
| 6.8 | ASR ra câu "…Đăng ký kênh Ghiền Mì Gõ…" khi đang phát nhạc | Whisper ảo giác câu subscribe YouTube khi nghe tiếng loa | Bộ lọc trong groq-asr-proxy (chỉ áp cho đường Groq) |
| 6.9 | Tin tức toàn tin Trung Quốc | Plugin newsnow gốc chỉ có nguồn TQ (澎湃/百度…) | Thay plugin bằng RSS Việt Nam |
| 6.10 | web_search trả "未找到相关搜索结果" | Provider mặc định metaso (Trung Quốc) | SearXNG tự host (mail) / Tavily |
| 6.11 | LLM không gọi được play_radio | Tool chưa có trong whitelist `Intent.function_call.functions` | Thêm vào whitelist (xem luật ở mục 3) |
| 6.12 | Thời tiết luôn lỗi | QWeather key trả 401 | Chưa sửa — cần key QWeather hợp lệ |

## 7. Vận hành thường dùng

```bash
# Trạng thái + log
docker ps --format "{{.Names}} {{.Status}}" | grep xiaozhi
docker logs --since 10m xiaozhi-esp32-server 2>&1 | tail -50
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:18003/xiaozhi/ota/   # phải 200

# Khởi động lại server (sau khi sửa config/prompt)
docker restart xiaozhi-esp32-server

# Sau khi sửa docker-compose.yml (thêm mount) — phải recreate, restart không đủ
cd /home/ubuntu/projects/xiaozhi-deploy && docker compose up -d xiaozhi-esp32-server

# Dịch vụ phụ
systemctl status groq-asr-proxy google-tts-proxy google-stt-proxy vieneu-tts xiaozhi-panel
```

Đọc log: `大模型收到用户消息` = ASR nghe được gì; `发送第一段语音` = đoạn TTS đầu tiên;
`语音生成成功` = một đoạn TTS tổng hợp xong; `执行工具` = LLM gọi tool; `abort` = mạch ra lệnh dừng.

## 8. Phía firmware (board)

- Repo: github.com/Khoavila12889/esp_vila (máy anh Khoa: `E:\esp_vila`), build bằng
  Antigravity CLI (`agy`) trên PC, nạp qua COM4 / UI Studio (127.0.0.1:8787, không có auth — không bind ra ngoài).
- Đã vá: MultiNet pause khi nói + clean() khi Stop (mục 6.7); mic gain 30 dB trong
  `freenove_ui_config.h` + `ui_config.json`; cả hai sample rate audio = 16000.
- Lưu ý UI Studio: mở lại `start_ui_studio.bat` sau khi cập nhật để bản cũ không ghi đè
  `freenove_ui_config.h`; Ctrl+F5 trên trình duyệt.

## 9. Việc còn tồn

- QWeather key 401 → bot không báo được thời tiết (mục 6.12).
- Đĩa VPS đầy ~98% (còn ~0,5 GB): cân nhắc xoá model SenseVoice `model.pt` ~936 MB
  (ASR local dự phòng là Vosk — KHÔNG xoá Vosk) và/hoặc tăng EBS.
- kara-resolver + searxng trên máy mail chưa có tự khởi động lại sau reboot mất Tailscale
  (boot race): chạy tay `docker compose up -d` trong thư mục tương ứng nếu mất kết nối.
- Nhạc YouTube bài lạnh còn chậm 40–100s (mục 5).
