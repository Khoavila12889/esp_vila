# Freenove ESP32-S3 Display 2.8-inch IPS Touch LCD (320×240)

- Sản phẩm: [Freenove FNK0104](https://store.freenove.com/products/fnk0104)
- Repo hãng: [Freenove_ESP32_S3_Display](https://github.com/Freenove/Freenove_ESP32_S3_Display)
- Phần cứng tương đương: [LCDWiki ES3C28P / ES3N28P](https://www.lcdwiki.com/2.8inch_ESP32-S3_Display)

---

## 1. Thông số phần cứng chính

| Thành phần | Chi tiết |
|---|---|
| **MCU** | ESP32-S3 (Dual-Core 240 MHz, 8 MB Octal PSRAM, 16 MB Flash) |
| **Màn hình** | 2.8" IPS LCD **ILI9341**, độ phân giải ngang **320 × 240** (SPI3, đèn nền PWM GPIO 45) |
| **Cảm ứng** | Điện dung I2C0 (`SDA=GPIO16`, `SCL=GPIO15`), hỗ trợ **FT6336/FT5x06 (`0x38`)** và **CST816 (`0x15`)**, đăng ký trực tiếp làm con trỏ LVGL (`lv_indev`) |
| **Âm thanh** | Codec **ES8311** full-duplex I2S0 (24 kHz), khuếch đại PA trên `GPIO 1` |
| **Khác** | Đo pin ADC1_CH8, LED RGB `GPIO 42`, nút vật lý `BOOT` (`GPIO 0`) |

---

## 2. Hướng dẫn sử dụng giao diện mới

Giao diện tùy chỉnh `FreenoveLcdDisplay` được thiết kế riêng cho màn hình ngang **320 × 240** với **tiếng Việt có dấu** và hỗ trợ chạm trực tiếp trên màn hình:

### Thanh trạng thái trên cùng (`320 × 30 px`)
- **Trái**: Biểu tượng sóng Wi-Fi + chấm tròn đổi màu theo trạng thái hoạt động.
- **Giữa**: Hiển thị giờ hiện tại (`HH:MM`), trạng thái (`Đang lắng nghe...`, `Đang nói...`) hoặc thông báo tạm thời.
- **Phải**: Biểu tượng tắt tiếng (khi âm lượng = 0), biểu tượng pin và **phần trăm pin (%)**.

### Vùng hiển thị chính (`308 × 154 px`) — Tự động chuyển 2 chế độ
1. **Màn hình đồng hồ chờ** *(tự hiện khi thiết bị rảnh và không có phụ đề)*:
   - **Bên trái**: Đồng hồ số lớn sắc nét (`HH:MM` dùng font 30px + giây `:SS`), thứ/ngày/tháng tiếng Việt (`Thứ 7, 28/11/2026`) và 2 thẻ thông tin trực tiếp (**Wi-Fi + RSSI dBm**, **Âm lượng + Nhiệt độ chip / RAM trống**).
   - **Bên phải**: Vòng tròn **Avatar / Emoji** (`Chạm để nói`) — chạm trực tiếp để bắt đầu hoặc dừng trò chuyện, nhấn giữ để nghe ngay.
2. **Màn hình trò chuyện** *(tự bật khi đang nghe/nói, có phụ đề hoặc ảnh xem trước)*:
   - Vòng tròn **Avatar / Emoji** ở giữa phía trên có **hiệu ứng nhịp thở** và đổi màu theo trạng thái (Xanh lá: *Đang nghe*, Tím: *Đang nói*, Vàng: *Đang kết nối*, Cam: *Cấu hình Wi-Fi*, Đỏ: *Lỗi*).
   - **Thẻ phụ đề** ở dưới phân biệt màu viền trái theo vai trò (`Bạn`, `Trợ lý`, `Hệ thống`), tự động cuộn dọc nếu nội dung dài.

### Thanh nút chạm phía dưới (`308 × 44 px`)
| Nút | Chức năng |
|---|---|
| **Loa (`🔊 / 🔇`)** | Bật / tắt tiếng nhanh (tự nhớ mức âm lượng trước khi tắt) |
| **`Nói` / `Đang nghe` / `Dừng`** | Chạm 1 lần: bật/tắt hội thoại • Nhấn giữ: bắt đầu nghe ngay |
| **`Tối` / `Sáng`** | Chuyển nhanh giữa giao diện nền Tối và nền Sáng (tự lưu NVS) |
| **Cài đặt (`⚙`)** | Mở bảng **Cài đặt nhanh** |

### Popup Cài đặt nhanh (`⚙`)
- **Thanh trượt Âm lượng (`0–100%`)**: chỉnh trực tiếp loa ES8311.
- **Thanh trượt Độ sáng (`10–100%`)**: chỉnh đèn nền PWM và lưu vĩnh viễn vào NVS.
- **Màu (6 chấm tròn)**: chọn 1 trong 6 bảng màu chủ đạo (*Xanh Cyan, Ngọc lục bảo, Tím Neon, Cam Hoàng hôn, Hồng Đào, Vàng Hổ phách*), tự lưu NVS.
- **Công tắc `Nền tối` / `Phụ đề`**: bật/tắt Dark Mode và ẩn/hiện thẻ phụ đề.
- **Nút `Cài Wi-Fi`**: đưa thiết bị vào chế độ cấu hình Wi-Fi (Hotspot/BluFi).
- **Nút `Khởi động`**: khởi động lại ESP32-S3.
- **Dòng thông tin đáy**: hiển thị `SSID | IP | Nhiệt độ chip | RAM trống`.

### Nút vật lý `BOOT` (`GPIO 0`)
- Bấm khi đang khởi động: vào chế độ cấu hình Wi-Fi.
- Bấm khi đang hoạt động: bật/tắt trò chuyện.

---

## 3. Chỉnh sửa giao diện trực quan bằng WebApp trên PC (Freenove UI Studio)

Bạn không cần sửa tay code C++ khi muốn đổi màu sắc, icon, chữ tiếng Việt, cỡ vòng Avatar hay hướng cảm ứng — hãy mở **Freenove UI Studio** ngay trên PC:

1. Nhấp đúp file **`start_ui_studio.bat`** ở thư mục gốc `E:\esp_vila\` (hoặc chạy `python tools/ui-studio/server.py --open`).
2. Trình duyệt sẽ mở **`http://127.0.0.1:8787`** với màn hình mô phỏng **320×240** theo thời gian thực.
3. Chỉnh **6 bộ màu**, **Icon (Material Symbols)**, **chữ tiếng Việt**, **cỡ Avatar / Đồng hồ chờ / Chiều cảm ứng**, sau đó bấm **`⚡ Lưu + Build + Nạp`** (hoặc từng bước `💾 Lưu vào Code`, `🔨 Build nhanh`, `📡 Nạp COM`, `📺 Log COM`).
4. WebApp sẽ tự động sinh file cấu hình sạch **`freenove_ui_config.h`** và chạy trực tiếp ESP-IDF `v6.1` với log trực tiếp trên trình duyệt.

---

## 4. Sau này muốn sửa giao diện trong code thì vào đâu?

Toàn bộ giao diện và cấu hình của board nằm gọn trong thư mục `main/boards/freenove-esp32s3-display-2.8-lcd/` (không cần sửa code core ở `main/display/`):

| Cần chỉnh sửa | File | Vị trí / Hàm cần sửa |
|---|---|---|
| **Bảng màu chủ đạo (6 bộ màu)** | `freenove_lcd_display.cc` | Mảng `kColorPresets[]` (đầu file) và `GetPalette()` / `GetStateAccentColor()` |
| **Kích thước các vùng (Top / Stage / Dock / Avatar)** | `freenove_lcd_display.cc` | Các hằng số `kTopBarHeight`, `kStageTop`, `kStageHeight`, `kDockTop`, `kDockHeight`, `kAvatarActiveSize`, `kAvatarStandbySize` |
| **Chữ tiếng Việt trên các nút & Popup** | `freenove_lcd_display.cc` | `SetupUI()` (nhãn mặc định), `UpdateVisualState()` (chữ nút `Nói` / `Đang nghe` / `Dừng`), `ApplyPalette()` (`Tối` / `Sáng`), `UpdateStageLayout()` (dòng gợi ý) |
| **Đồng hồ chờ, thứ/ngày & thẻ thông tin** | `freenove_lcd_display.cc` | `kWeekdayVi[]`, `SetupUI()` (`clock_panel_`, `clock_hm_label_`, `info_chip_*`), `UpdateStandbyClock()`, `ShouldShowStandbyClock()` |
| **Font chữ tiếng Việt & cỡ chữ đồng hồ** | `freenove_lcd_display.cc` & `main/CMakeLists.txt` | Đồng hồ dùng `font_noto_sans_basic_30_4`; các chữ tiếng Việt có dấu **bắt buộc** dùng `text_font` (tự động nâng cấp sang `font_noto_sans_common_20_4.bin` trong `ApplyFonts()`). Không dùng `&lv_font_montserrat_14` cho chữ tiếng Việt có dấu! |
| **Hiệu ứng nhịp thở vòng Avatar** | `freenove_lcd_display.cc` | `PulseRingExecCb()` và `SetPulseAnimation()` |
| **Hành vi khi bấm nút / kéo slider** | `freenove_lcd_display.cc` | Các hàm callback `OnTalkClickCb`, `OnMuteClickCb`, `OnVolumeSliderCb`, `OnBrightnessSliderCb`, `OnColorSwatchClickCb`, `OnWifiConfigBtnCb`, `OnRebootBtnCb` |
| **Cảm ứng (địa chỉ I2C, đảo trục X/Y nếu chạm ngược)** | `freenove-esp32s3-display-2.8-lcd.cc` | `TouchReadCb()` và `InitializeTouch()` (nếu chạm bị lật trục, chỉnh `DISPLAY_MIRROR_X` / `DISPLAY_MIRROR_Y` hoặc logic biến đổi `raw_x`, `raw_y` trong `TouchReadCb`) |
| **Chân GPIO màn hình / âm thanh / xoay màn hình** | `config.h` | Các `#define DISPLAY_*`, `AUDIO_*`, `BOOT_BUTTON_GPIO` |
| **Chuỗi ngôn ngữ hệ thống (trạng thái, cảnh báo)** | `main/assets/locales/vi-VN/language.json` | Sau khi sửa chỉ cần build lại, CMake tự sinh `main/assets/lang_config.h` |

> **Lưu ý quan trọng khi sửa C++ (`freenove_lcd_display.cc`):**
> - Dự án bật `-std=gnu++23` và coi warning là error (`-Werror`): khi gộp part + state của LVGL, hãy dùng hàm trợ giúp `StyleSel(LV_PART_..., LV_STATE_...)` thay vì viết trực tiếp `LV_PART_... | LV_STATE_...`.
> - Tránh dùng các widget LVGL đã bị tắt trong `sdkconfig.defaults` (`lv_tabview`, `lv_tileview`, `lv_spinner`, `lv_chart`, `lv_list`, `lv_msgbox`, `lv_win`, `lv_menu`, `lv_span`).
> - Các hành động nặng hoặc đổi state hệ thống trong callback LVGL (như `EnterWifiConfigMode()`, `Reboot()`) phải bọc trong `Application::GetInstance().Schedule(...)`.

---

## 4. Quy trình Build & Nạp Firmware (Windows + ESP-IDF v6.1)

Môi trường **ESP-IDF `release/v6.1`** đã được cài tại `E:\esp-idf` (toolchain nằm ở `%USERPROFILE%\.espressif`).

### Bước 1: Mở PowerShell và kích hoạt ESP-IDF
*(Nếu mở terminal từ IDE có sẵn biến `MSYS`/`MINGW`, cần xóa các biến đó trước khi chạy `export.ps1`)*:

```powershell
Get-ChildItem Env: | Where-Object { $_.Name -match 'MSYS|MINGW|CYGWIN' } | ForEach-Object { Remove-Item "Env:$($_.Name)" }
. E:\esp-idf\export.ps1
cd E:\esp_vila
```

### Bước 2: Build firmware lần đầu (hoặc khi đổi board / đổi ngôn ngữ)
Dùng script chuẩn của dự án để tự cấu hình `sdkconfig`, gói font tiếng Việt (`vi-VN`), emoji và model wake word (`wn9_hiesp`):

```powershell
python scripts/build.py freenove-esp32s3-display-2.8-lcd --language vi-VN
```

### Bước 3: Build nhanh sau khi chỉnh sửa code giao diện
Khi đã cấu hình xong từ Bước 2 và chỉ sửa `freenove_lcd_display.*` hoặc `freenove-esp32s3-display-2.8-lcd.cc`, chỉ cần chạy build tăng dần (~10–20 giây):

```powershell
idf.py build
```

### Bước 4: Nạp firmware và xem log nối tiếp qua cổng `COM4`
*(Thay `COM4` nếu Windows cấp cổng COM khác trong Device Manager)*:

```powershell
# Nạp firmware (chỉ ghi phần thay đổi nhờ --skip-flashed)
idf.py -p COM4 flash

# Hoặc vừa build, vừa nạp, vừa mở serial monitor (bấm Ctrl+] để thoát monitor)
idf.py -p COM4 flash monitor
```

### Xử lý sự cố thường gặp
- **Báo lỗi `MSys/Mingw is not supported`**: Chạy dòng xóa biến `MSYS|MINGW|CYGWIN` ở Bước 1 trước khi gọi `. E:\esp-idf\export.ps1`.
- **Không mở được cổng `COM4` (`Access is denied`)**: Đóng các cửa sổ serial monitor khác đang giữ cổng COM rồi nạp lại.
- **Muốn build sạch lại từ đầu**: Chạy `idf.py fullclean`, sau đó chạy lại lệnh ở Bước 2.
- **Muốn đóng gói file `.bin` gộp để chia sẻ / nạp bằng ESP Flash Download Tool**:
  ```powershell
  python scripts/build.py freenove-esp32s3-display-2.8-lcd --language vi-VN --zip
  ```
  File kết quả nằm trong thư mục `releases/`.
