# PLAN — APK "Nghé Panel": giao diện Panel trên di động, tab Thư viện + Audio

Viết 2026-11-29. Trạng thái: ĐÃ LÀM XONG 2026-11-29 (Panel responsive + API audio live; APK NghePanel.apk 1.0 đã build — build tay bằng aapt2/kotlinc/d8 qua app/build-manual.sh vì Gradle daemon bị sandbox chặn).

## 1. Mục tiêu

- App Android mở giao diện Panel của server Xiaozhi, tối ưu cho điện thoại.
- Trọng tâm là **tab Thư viện**: thêm truyện/thơ bằng cách dán văn bản, thêm bằng URL,
  xem danh sách, xóa mục.
- Mỗi mục thư viện có **phần Audio ở dưới**: danh sách từng đoạn đã render
  (số đoạn, dung lượng, thời lượng), nghe thử ngay trong app, **tải file từng đoạn**
  (.ogg/.mp3) về máy, và nút **Tạo audio trước** để render toàn bộ truyện khi chưa có cache.
- Có **nghe mẫu**: một đoạn mẫu ngắn theo giọng TTS đang chọn, để nghe thử giọng
  trước khi render cả truyện dài.
- Kết nối giữ nguyên như Panel hiện tại: qua Tailscale `100.93.33.84:18090`,
  đăng nhập bằng mật khẩu Panel, app ghi nhớ phiên đăng nhập.

## 2. Kiến trúc: APK vỏ WebView (nhẹ, bám sát Panel)

- APK Kotlin, 1 Activity + WebView, dung lượng ~3 MB, minSdk 26 / targetSdk 35.
- Lý do chọn WebView thay vì viết native:
  - Panel là nguồn giao diện duy nhất — sửa Panel là app tự cập nhật, không phải build lại APK.
  - Viết native phải làm lại toàn bộ form + đăng nhập + API, chậm và dễ lệch với bản web.
- Cấu hình WebView: JavaScript bật, DOM storage bật, cache bật, tăng tốc phần cứng.
- Bảo mật mạng: chỉ cho phép HTTP thường (cleartext) tới đúng IP Tailscale của VPS
  bằng `network_security_config.xml`; link ngoài bị chặn mở trong app.
- Tải file: WebView bắt sự kiện download → Android `DownloadManager`
  lưu vào `Downloads/NghePanel` trên điện thoại.

## 3. Việc phía server (panel.py) — phần chính của đợt này

### 3.1 CSS responsive cho di động

- Thêm `<meta name="viewport" ...>`, breakpoint ≤ 768px:
  - Thẻ (card) xếp dọc một cột, nút bấm cao tối thiểu 44px, cỡ chữ ≥ 16px
    (chống trình duyệt tự zoom khi chạm vào ô nhập).
  - Thanh tab cố định ở đáy màn hình (bottom navigation) để dùng một tay.
- Trang Thư viện trên di động chia 3 tab con: **Danh sách | Thêm truyện/thơ | Thêm URL**.
- Bảng dữ liệu chuyển thành dạng thẻ trên màn hình nhỏ; form chiếm toàn chiều ngang.

### 3.2 API audio mới cho thư viện

- `GET /library/audio?item=<id>` → JSON danh sách đoạn của một mục:
  `[{chunk, file, size_kb, duration_s}]`, đọc từ cache `data/library_audio/<id>/...`.
- `GET /library/audio/file?item=<id>&chunk=<n>` → tải file đoạn,
  header `Content-Disposition: attachment`, hỗ trợ `Range` để nghe thử và kéo tua.
- `POST /library/render {item}` → render trước toàn bộ đoạn của mục đó,
  dùng đúng pipeline của bot (giọng TTS đang chọn, đoạn ~400 ký tự,
  nén Ogg/Opus ~24 kbps, tối đa 4 đoạn song song), chạy nền và trả tiến độ %.
  Cache tạo ra dùng chung với bot: sau khi render xong, ra lệnh đọc truyện đó
  là bot vào thẳng đoạn 1, không phải chờ tổng hợp.
- Khu vực **Nghe mẫu**: render 1 đoạn mẫu ngắn (~200 ký tự) theo giọng hiện tại.

### 3.3 Tối ưu tốc độ

- Danh sách thư viện trả JSON nhẹ, không nhúng nội dung truyện; phần audio của
  từng mục chỉ tải khi bấm mở mục đó (lazy-load).
- CSS/JS giữ inline trong 1 file HTML như hiện tại (chỉ 1 request), thêm
  `Cache-Control` cho phần tĩnh; server bật keep-alive.
- File audio nén Opus nhỏ hơn MP3 ~3 lần → tải nhanh qua Tailscale.
- APK: bật cache của WebView, mở sẵn kết nối tới server ngay khi app khởi động.

## 4. Các bước build APK (làm trên máy Muse)

1. Cài JDK 17 + Android command-line tools (SDK 35, build-tools) vào `~/android-sdk`
   — không cần Android Studio.
2. Tạo project Gradle tối giản:
   `app/src/main/java/vn/goldenfarm/nghepanel/MainActivity.kt`,
   `AndroidManifest.xml` (quyền INTERNET, cleartext có phạm vi),
   `network_security_config.xml`, icon và tên app **"Nghé Panel"**.
3. Build `./gradlew assembleRelease`, ký bằng keystore riêng giữ trên máy
   (keystore và mật khẩu KHÔNG đưa lên git).
4. File APK thành phẩm (~3 MB) → gửi link tải để cài trực tiếp trên điện thoại.
5. Commit source của app vào repo `esp_vila`, thư mục `app/` cạnh `server/`
   (không commit keystore và thư mục build).

## 5. Kiểm thử

- Trên điện thoại qua app: thêm truyện bằng dán text, thêm bằng URL, xóa mục.
- Mở phần Audio: nghe thử 1 đoạn, tải 1 đoạn về máy, kiểm tra file trong Downloads.
- Bấm Tạo audio trước cho 1 truyện mới → xem tiến độ → ra lệnh cho bot đọc truyện
  đó, phải vào đoạn 1 gần như tức thì (cache đã có).
- Tắt Tailscale → app hiện thông báo lỗi kết nối rõ ràng, không treo màn hình trắng.
- Mở Panel bằng Chrome điện thoại để đối chiếu giao diện responsive.

## 6. Ngoài phạm vi đợt này

- Không viết giao diện native.
- Không mở Panel ra internet công cộng (giữ Tailscale-only như hiện tại).
- Không thay đổi pipeline đọc truyện của bot.

## 7. Thứ tự thực hiện

1. Panel: responsive CSS + trang Thư viện 3 tab con.
2. Panel: API audio (danh sách đoạn, tải file, render trước, nghe mẫu).
3. APK: project WebView + build + ký.
4. Kiểm thử trên máy thật cùng anh, commit toàn bộ vào `esp_vila`.
