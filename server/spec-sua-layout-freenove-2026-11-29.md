# SPEC: Sửa chồng chữ ở màn hình chờ (Standby Dashboard)

Board: `freenove-esp32s3-display-2.8-lcd` — repo esp_vila.
Người giao: Khoa (qua Muse). Thực hiện: agy, build + nạp cáp COM4 như thường lệ.

## Hiện tượng (ảnh chụp board thật, 10:04 ngày 29/11/2026)

Ba chỗ chữ chồng lên nhau ở màn hình chờ:

1. Thẻ thời tiết: dòng mô tả ("Nhiều mây") đè lên dòng "RH 74% | Chip 47C".
2. Thẻ lịch: dòng ngày ("29/11/2026") đè lên dòng sự kiện ("08:30 Kiểm tra công...").
3. Nhãn gợi ý "Chạm màn hình để nói" dính vào cạnh dưới khung avatar.

## Nguyên nhân gốc (đã xác minh trong code)

`weather_main_label_`, `clock_date_label_`, `calendar_event_label_` đều đặt
`LV_LABEL_LONG_DOT` nhưng **không khóa chiều cao** (height = LV_SIZE_CONTENT).
Trong LVGL, LONG_DOT chỉ cắt chữ bằng dấu "..." khi label có chiều cao cố định;
với chiều cao tự do, chuỗi dài sẽ **tự xuống dòng**, label phình xuống và đè lên
label đặt ở y cố định phía dưới (`weather_sub_label_` ở y=24,
`calendar_event_label_` ở y=22).

Các chuỗi gây lỗi:

- `main_buf = "%s %.0f°C • %s"` → ví dụ "TP.HCM 29°C • Nhiều mây" (UpdateWeatherWidgets).
- `date_buf = "Chủ nhật, 29/11/2026"` (đồng hồ cập nhật mỗi giây).

Cả hai đều dài hơn bề rộng label 190px ở text_font hiện tại.

## Phạm vi sửa

- CHỈ sửa: `main/boards/freenove-esp32s3-display-2.8-lcd/freenove_lcd_display.cc`,
  khu vực tạo widget standby (~dòng 490–600).
- KHÔNG sửa `freenove_ui_config.h` (file này do UI Studio đồng bộ/ghi đè).
- KHÔNG đổi: kích thước/vị trí các card (weather 204×46 @ y=38,
  calendar 204×48 @ y=88), nội dung các chuỗi, font, màu, hành vi chạm,
  và không đụng board/pin khác (theo AGENTS.md của repo).

## Thay đổi yêu cầu

1. `weather_main_label_`: ngay sau `lv_obj_set_width(weather_main_label_, 190);`
   thêm khóa chiều cao 1 dòng:
   `lv_obj_set_height(weather_main_label_, 20);`
   (20 = line height của text_font; nếu font đang dùng cao hơn, lấy đúng
   line height của nó.)
2. `weather_sub_label_`: thêm `lv_obj_set_height(weather_sub_label_, 16);`
   (font montserrat_14), giữ nguyên pos y=24.
3. `clock_date_label_`: thêm `lv_obj_set_height(clock_date_label_, 20);`
4. `calendar_event_label_`: thêm `lv_obj_set_height(calendar_event_label_, 20);`,
   giữ nguyên pos y=22.
5. `avatar_hint_label_`: cho nhãn nằm gọn DƯỚI khung avatar thay vì sát cạnh dưới màn hình:
   - thay `lv_obj_align(avatar_hint_label_, LV_ALIGN_BOTTOM_MID, 0, -14);`
     bằng `lv_obj_align_to(avatar_hint_label_, avatar_frame_, LV_ALIGN_OUT_BOTTOM_MID, 0, 6);`
     (avatar_frame_ được tạo trước label này trong cùng hàm nên align_to hợp lệ);
   - thêm `lv_obj_set_height(avatar_hint_label_, 20);` để khóa 1 dòng.
   - Nếu ở trạng thái nói/nghe mà vị trí mới tràn ra ngoài vùng hiển thị, thì giữ
     căn BOTTOM_MID nhưng đổi offset thành -26 và vẫn khóa height 20.

Sau khi sửa, chuỗi quá dài phải bị cắt bằng "..." ở cuối dòng, tuyệt đối không
xuống dòng thứ hai.

## Build & kiểm chứng

- Build đúng biến thể của board qua `scripts/build.py` (ESP-IDF release/v6.1),
  chạy clang-format trên file đã sửa, nạp qua COM4 như quy trình hiện tại.
- Kiểm chứng trên board thật ở màn hình chờ, chụp ảnh lại:
  a) Thẻ thời tiết đúng 2 dòng, không chồng nhau kể cả khi mô tả thời tiết dài.
  b) Thẻ lịch: ngày 1 dòng, sự kiện 1 dòng, không đè nhau.
  c) Nhãn gợi ý nằm dưới khung avatar, không chạm khung.
- Báo lại rõ: đã build/nạp chưa, ảnh kiểm chứng, và phần nào chưa kiểm chứng được.
  Build thành công không thay thế kiểm chứng trên phần cứng.
