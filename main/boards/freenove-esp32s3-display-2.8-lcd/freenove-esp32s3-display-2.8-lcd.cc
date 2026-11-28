#include <esp_lcd_panel_vendor.h>
#include <esp_lcd_panel_io.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lvgl_port.h>
#include <lvgl.h>

#include <wifi_station.h>
#include "wifi_board.h"
#include "codecs/es8311_audio_codec.h"
#include "freenove_lcd_display.h"
#include "freenove_ui_config.h"
#include "application.h"
#include "button.h"
#include "config.h"
#include "mcp_server.h"
#include "adc_battery_monitor.h"

#include <esp_log.h>
#include <driver/i2c_master.h>
#include <driver/spi_common.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <esp_timer.h>

#include "led/single_led.h"
#include "system_reset.h"
#include "esp_lcd_ili9341.h"

#define TAG "FreenoveESP32S3Display"

class FreenoveESP32S3Display : public WifiBoard {
private:
    Button boot_button_;
    FreenoveLcdDisplay* display_;
    i2c_master_bus_handle_t codec_i2c_bus_;
    i2c_master_dev_handle_t touch_dev_ = nullptr;
    AdcBatteryMonitor* adc_battery_monitor_;

    void InitializeBatteryMonitor() {
        adc_battery_monitor_ = new AdcBatteryMonitor(ADC_UNIT_1, ADC_CHANNEL_8, 200000, 200000, GPIO_NUM_NC);
    }

    static void TouchReadCb(lv_indev_t* indev, lv_indev_data_t* data) {
        static int16_t last_x = 0;
        static int16_t last_y = 0;
        static bool last_pressed = false;
        static int64_t last_poll_us = 0;
        static int consecutive_errors = 0;

        data->point.x = last_x;
        data->point.y = last_y;
        data->state = last_pressed ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;

        auto* self = static_cast<FreenoveESP32S3Display*>(lv_indev_get_user_data(indev));
        if (self == nullptr || self->touch_dev_ == nullptr) {
            data->state = LV_INDEV_STATE_RELEASED;
            return;
        }

        // Throttle I2C0 polling (shared with ES8311 audio codec) so touch never
        // starves audio or stalls LVGL. Back off to 300ms when touch IC is sleeping/NACKing.
        const int64_t now_us = esp_timer_get_time();
        const int64_t min_interval_us = (consecutive_errors >= 5) ? 300000 : 60000;
        if (now_us - last_poll_us < min_interval_us) {
            return;
        }
        last_poll_us = now_us;

        uint8_t reg = 0x02;
        uint8_t buf[5] = {};
        if (i2c_master_transmit_receive(self->touch_dev_, &reg, 1, buf, sizeof(buf), 5) != ESP_OK) {
            if (consecutive_errors < 10) {
                ++consecutive_errors;
            }
            last_pressed = false;
            data->state = LV_INDEV_STATE_RELEASED;
            return;
        }
        consecutive_errors = 0;

        uint8_t points = buf[0] & 0x0F;
        if (points == 0 || points > 2) {
            last_pressed = false;
            data->state = LV_INDEV_STATE_RELEASED;
            return;
        }

        int16_t raw_x = static_cast<int16_t>(((buf[1] & 0x0F) << 8) | buf[2]);
        int16_t raw_y = static_cast<int16_t>(((buf[3] & 0x0F) << 8) | buf[4]);

        int16_t x = FREENOVE_TOUCH_SWAP_XY ? raw_y : raw_x;
        int16_t y = FREENOVE_TOUCH_SWAP_XY ? raw_x : raw_y;
        if (FREENOVE_TOUCH_MIRROR_X) {
            x = (DISPLAY_WIDTH - 1) - x;
        }
        if (FREENOVE_TOUCH_MIRROR_Y) {
            y = (DISPLAY_HEIGHT - 1) - y;
        }

        if (x < 0) x = 0;
        if (x >= DISPLAY_WIDTH) x = DISPLAY_WIDTH - 1;
        if (y < 0) y = 0;
        if (y >= DISPLAY_HEIGHT) y = DISPLAY_HEIGHT - 1;

        last_x = x;
        last_y = y;
        last_pressed = true;
        data->point.x = x;
        data->point.y = y;
        data->state = LV_INDEV_STATE_PRESSED;
    }

    void InitializeTouch() {
        // Hardware-reset FT6336G capacitive touch controller on FNK0104 / ES3C28P
        // (TP_INT = GPIO17, TP_RST = GPIO18 active-low) so it ACKs I2C at boot.
        constexpr gpio_num_t kTouchIntPin = GPIO_NUM_17;
        constexpr gpio_num_t kTouchRstPin = GPIO_NUM_18;
        gpio_config_t int_cfg = {};
        int_cfg.pin_bit_mask = (1ULL << kTouchIntPin);
        int_cfg.mode = GPIO_MODE_INPUT;
        int_cfg.pull_up_en = GPIO_PULLUP_ENABLE;
        gpio_config(&int_cfg);

        gpio_config_t rst_cfg = {};
        rst_cfg.pin_bit_mask = (1ULL << kTouchRstPin);
        rst_cfg.mode = GPIO_MODE_OUTPUT;
        gpio_config(&rst_cfg);
        gpio_set_level(kTouchRstPin, 0);
        vTaskDelay(pdMS_TO_TICKS(15));
        gpio_set_level(kTouchRstPin, 1);
        vTaskDelay(pdMS_TO_TICKS(200));

        // Scan I2C0 for known capacitive touch controllers (FT6336/FT5x06 at 0x38, CST816 at 0x15)
        uint8_t touch_addr = 0x38;
        bool found = false;
        const uint8_t candidates[] = {0x38, 0x15};
        for (uint8_t addr : candidates) {
            if (i2c_master_probe(codec_i2c_bus_, addr, 50) == ESP_OK) {
                touch_addr = addr;
                found = true;
                ESP_LOGI(TAG, "Detected capacitive touch controller at I2C 0x%02X", addr);
                break;
            }
        }
        if (!found) {
            // Some CST816/FT6336 controllers sleep until first touch; still attach at 0x38.
            ESP_LOGW(TAG, "Touch IC did not ACK probe (may be sleeping); attaching LVGL pointer at 0x38");
        }

        i2c_device_config_t dev_cfg = {
            .dev_addr_length = I2C_ADDR_BIT_LEN_7,
            .device_address = touch_addr,
            .scl_speed_hz = 400000,
            .scl_wait_us = 0,
            .flags = {},
        };
        if (i2c_master_bus_add_device(codec_i2c_bus_, &dev_cfg, &touch_dev_) != ESP_OK) {
            ESP_LOGE(TAG, "Failed to add touch I2C device at 0x%02X", touch_addr);
            return;
        }

        if (lvgl_port_lock(5000)) {
            lv_indev_t* indev = lv_indev_create();
            lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
            lv_indev_set_read_cb(indev, TouchReadCb);
            lv_indev_set_user_data(indev, this);
            lv_indev_set_disp(indev, lv_display_get_default());
            lvgl_port_unlock();
            ESP_LOGI(TAG, "Registered LVGL touch input device (I2C 0x%02X)", touch_addr);
        } else {
            ESP_LOGE(TAG, "Failed to lock LVGL port for touch registration");
        }
    }

    void InitializeI2c() {
        i2c_master_bus_config_t i2c_bus_cfg = {
            .i2c_port = AUDIO_CODEC_I2C_NUM,
            .sda_io_num = AUDIO_CODEC_I2C_SDA_PIN,
            .scl_io_num = AUDIO_CODEC_I2C_SCL_PIN,
            .clk_source = I2C_CLK_SRC_DEFAULT,
            .glitch_ignore_cnt = 7,
            .intr_priority = 0,
            .trans_queue_depth = 0,
            .flags = {
                .enable_internal_pullup = 1,
            },
        };
        ESP_ERROR_CHECK(i2c_new_master_bus(&i2c_bus_cfg, &codec_i2c_bus_));
    }

    void InitializeSpi() {
        spi_bus_config_t buscfg = {};
        buscfg.mosi_io_num = DISPLAY_MOSI_PIN;
        buscfg.miso_io_num = DISPLAY_MIS0_PIN;
        buscfg.sclk_io_num = DISPLAY_SCK_PIN;
        buscfg.quadwp_io_num = GPIO_NUM_NC;
        buscfg.quadhd_io_num = GPIO_NUM_NC;
        buscfg.max_transfer_sz = DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t);
        ESP_ERROR_CHECK(spi_bus_initialize(LCD_SPI_HOST, &buscfg, SPI_DMA_CH_AUTO));
    }

    void InitializeButtons() {
        boot_button_.OnClick([this]() {
            auto &app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateStarting) {
                EnterWifiConfigMode();
                return;
            }
            app.ToggleChatState();
        });
        boot_button_.OnLongPress([this]() {
            EnterWifiConfigMode();
        });
    }

    void InitializeLcdDisplay() {
        esp_lcd_panel_io_handle_t panel_io = nullptr;
        esp_lcd_panel_handle_t panel = nullptr;
        // 液晶屏控制IO初始化
        ESP_LOGD(TAG, "Install panel IO");
        esp_lcd_panel_io_spi_config_t io_config = {};
        io_config.cs_gpio_num = DISPLAY_CS_PIN;
        io_config.dc_gpio_num = DISPLAY_DC_PIN;
        io_config.spi_mode = DISPLAY_SPI_MODE;
        io_config.pclk_hz = DISPLAY_SPI_SCLK_HZ;
        io_config.trans_queue_depth = 10;
        io_config.lcd_cmd_bits = 8;
        io_config.lcd_param_bits = 8;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi(LCD_SPI_HOST, &io_config, &panel_io));

        // 初始化液晶屏驱动芯片
        ESP_LOGD(TAG, "Install LCD driver");
        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = DISPLAY_RST_PIN;
        panel_config.rgb_ele_order = DISPLAY_RGB_ORDER;
        panel_config.bits_per_pixel = 16;
        ESP_ERROR_CHECK(esp_lcd_new_panel_ili9341(panel_io, &panel_config, &panel));
        ESP_LOGI(TAG, "Install LCD driver ILI9341");
        esp_lcd_panel_reset(panel);

        esp_lcd_panel_init(panel);
        esp_lcd_panel_invert_color(panel, DISPLAY_INVERT_COLOR);
        esp_lcd_panel_swap_xy(panel, DISPLAY_SWAP_XY);
        esp_lcd_panel_mirror(panel, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y);
        display_ = new FreenoveLcdDisplay(panel_io, panel,
            DISPLAY_WIDTH, DISPLAY_HEIGHT,
            DISPLAY_OFFSET_X, DISPLAY_OFFSET_Y,
            DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y, DISPLAY_SWAP_XY);
        display_->SetWifiConfigCallback([this]() { EnterWifiConfigMode(); });
    }

    void InitializeTools() {
    }

public:
    FreenoveESP32S3Display(): boot_button_(BOOT_BUTTON_GPIO)
    {
        InitializeI2c();
        InitializeBatteryMonitor();
        InitializeSpi();
        InitializeLcdDisplay();
        InitializeTouch();
        InitializeButtons();
        InitializeTools();
        GetBacklight()->SetBrightness(100);
    }

    virtual Led *GetLed() override {
        static SingleLed led(BUILTIN_LED_GPIO);
        return &led;
    }

    virtual AudioCodec* GetAudioCodec() override {
        static Es8311AudioCodec audio_codec(codec_i2c_bus_, AUDIO_CODEC_I2C_NUM,
            AUDIO_INPUT_SAMPLE_RATE, AUDIO_OUTPUT_SAMPLE_RATE, AUDIO_I2S_GPIO_MCLK, AUDIO_I2S_GPIO_BCLK,
            AUDIO_I2S_GPIO_WS, AUDIO_I2S_GPIO_DOUT, AUDIO_I2S_GPIO_DIN, AUDIO_CODEC_PA_PIN,
            AUDIO_CODEC_ES8311_ADDR, true, true);
        static bool mic_gain_applied = false;
        if (!mic_gain_applied) {
            mic_gain_applied = true;
            audio_codec.SetInputGain(static_cast<float>(FREENOVE_AUDIO_MIC_GAIN_DB));
        }
        return &audio_codec;
    }

    virtual Display *GetDisplay() override { return display_; }

    virtual Backlight *GetBacklight() override {
        static PwmBacklight backlight(DISPLAY_BACKLIGHT_PIN, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        return &backlight;
    }

    virtual bool GetBatteryLevel(int &level, bool& charging, bool& discharging) override {
        charging = adc_battery_monitor_->IsCharging();
        discharging = adc_battery_monitor_->IsDischarging();
        level = adc_battery_monitor_->GetBatteryLevel();
        return true;
    }
};

DECLARE_BOARD(FreenoveESP32S3Display);
