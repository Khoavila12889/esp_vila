#pragma once

#include <cstdint>
#include <functional>
#include <mutex>

#include <driver/gpio.h>
#include <esp_timer.h>


class Backlight {
public:
    Backlight();
    ~Backlight();

    void RestoreBrightness();
    void SetBrightness(uint8_t brightness, bool permanent = false);
    void TurnOff();
    void TurnOn();

    inline uint8_t brightness() const { return brightness_; }
    inline uint8_t target_brightness() const { return target_brightness_; }
    inline uint8_t last_nonzero_brightness() const { return last_nonzero_brightness_; }
    inline bool is_off() const { return target_brightness_ == 0; }

protected:
    void OnTransitionTimer();
    virtual void SetBrightnessImpl(uint8_t brightness) = 0;

    mutable std::mutex mutex_;
    esp_timer_handle_t transition_timer_ = nullptr;
    uint8_t brightness_ = 0;
    uint8_t target_brightness_ = 0;
    uint8_t last_nonzero_brightness_ = 75;
    int8_t step_ = 1;
    bool initialized_ = false;
};


class PwmBacklight : public Backlight {
public:
    PwmBacklight(gpio_num_t pin, bool output_invert = false, uint32_t freq_hz = 25000);
    ~PwmBacklight();

    void SetBrightnessImpl(uint8_t brightness) override;

private:
    bool output_invert_ = false;
};
