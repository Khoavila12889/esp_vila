#include "backlight.h"
#include "settings.h"

#include <esp_log.h>
#include <driver/ledc.h>

#define TAG "Backlight"


Backlight::Backlight() {
    // Load previously saved non-zero brightness as fallback for TurnOn()
    {
        Settings settings("display", false);
        int saved_brightness = settings.GetInt("brightness", 75);
        if (saved_brightness > 0 && saved_brightness <= 100) {
            last_nonzero_brightness_ = static_cast<uint8_t>(saved_brightness);
        }
    }

    // 创建背光渐变定时器
    const esp_timer_create_args_t timer_args = {
        .callback = [](void* arg) {
            auto self = static_cast<Backlight*>(arg);
            self->OnTransitionTimer();
        },
        .arg = this,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "backlight_timer",
        .skip_unhandled_events = true,
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &transition_timer_));
}

Backlight::~Backlight() {
    if (transition_timer_ != nullptr) {
        esp_timer_stop(transition_timer_);
        esp_timer_delete(transition_timer_);
    }
}

void Backlight::RestoreBrightness() {
    // Load brightness from settings
    Settings settings("display");
    int saved_brightness = settings.GetInt("brightness", 75);

    // 检查亮度值是否为0或过小，设置默认值
    if (saved_brightness <= 0) {
        ESP_LOGW(TAG, "Brightness value (%d) is too small, setting to default (10)", saved_brightness);
        saved_brightness = 10;  // 设置一个较低的默认值
    }
    if (saved_brightness > 100) {
        saved_brightness = 100;
    }

    SetBrightness(static_cast<uint8_t>(saved_brightness), false);
}

void Backlight::TurnOff() {
    SetBrightness(0, false);
}

void Backlight::TurnOn() {
    uint8_t restore = 75;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        restore = (last_nonzero_brightness_ >= 10) ? last_nonzero_brightness_ : 75;
    }
    SetBrightness(restore, false);
}

void Backlight::SetBrightness(uint8_t brightness, bool permanent) {
    if (brightness > 100) {
        brightness = 100;
    }

    if (brightness > 0 && permanent) {
        Settings settings("display", true);
        settings.SetInt("brightness", brightness);
    }

    std::lock_guard<std::mutex> lock(mutex_);
    if (brightness > 0 && (permanent || !initialized_)) {
        last_nonzero_brightness_ = brightness;
    }

    if (initialized_ && brightness_ == brightness && target_brightness_ == brightness) {
        return;
    }

    target_brightness_ = brightness;

    if (brightness_ == target_brightness_) {
        // Already at target (e.g. initial SetBrightness(0) or cancelling an active fade back to current)
        if (transition_timer_ != nullptr) {
            esp_timer_stop(transition_timer_);
        }
        SetBrightnessImpl(brightness_);
        initialized_ = true;
        ESP_LOGI(TAG, "Set brightness to %d", brightness);
        return;
    }

    initialized_ = true;
    step_ = (target_brightness_ > brightness_) ? 1 : -1;

    if (transition_timer_ != nullptr) {
        if (!esp_timer_is_active(transition_timer_)) {
            // 启动定时器，每 5ms 更新一次
            esp_timer_start_periodic(transition_timer_, 5 * 1000);
        }
    } else {
        brightness_ = target_brightness_;
        SetBrightnessImpl(brightness_);
    }
    ESP_LOGI(TAG, "Set brightness to %d", brightness);
}

void Backlight::OnTransitionTimer() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (brightness_ == target_brightness_) {
        esp_timer_stop(transition_timer_);
        return;
    }

    int next = static_cast<int>(brightness_) + static_cast<int>(step_);
    if (next < 0) {
        next = 0;
    } else if (next > 100) {
        next = 100;
    }
    brightness_ = static_cast<uint8_t>(next);
    SetBrightnessImpl(brightness_);

    if (brightness_ == target_brightness_) {
        esp_timer_stop(transition_timer_);
    }
}

PwmBacklight::PwmBacklight(gpio_num_t pin, bool output_invert, uint32_t freq_hz)
    : Backlight(), output_invert_(output_invert) {
    const ledc_timer_config_t backlight_timer = {
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .duty_resolution = LEDC_TIMER_10_BIT,
        .timer_num = LEDC_TIMER_0,
        .freq_hz = freq_hz, //背光pwm频率需要高一点，防止电感啸叫
        .clk_cfg = LEDC_AUTO_CLK,
        .deconfigure = false
    };
    ESP_ERROR_CHECK(ledc_timer_config(&backlight_timer));

    // Setup LEDC peripheral for PWM backlight control
    const ledc_channel_config_t backlight_channel = {
        .gpio_num = pin,
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .channel = LEDC_CHANNEL_0,
        .intr_type = LEDC_INTR_DISABLE,
        .timer_sel = LEDC_TIMER_0,
        .duty = 0,
        .hpoint = 0,
        .flags = {
            .output_invert = output_invert,
        }
    };
    ESP_ERROR_CHECK(ledc_channel_config(&backlight_channel));
}

PwmBacklight::~PwmBacklight() {
    ledc_stop(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, output_invert_ ? 1 : 0);
}

void PwmBacklight::SetBrightnessImpl(uint8_t brightness) {
    // LEDC resolution set to 10bits, thus: 100% = 1023, 0% = 0 (backlight completely off)
    uint32_t duty_cycle = (brightness == 0) ? 0 : (1023 * brightness) / 100;
    ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, duty_cycle);
    ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
}

