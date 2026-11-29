#ifndef FREENOVE_LCD_DISPLAY_H
#define FREENOVE_LCD_DISPLAY_H

#include "device_state.h"
#include "display/lcd_display.h"

#include <driver/temperature_sensor.h>

#include <atomic>
#include <functional>
#include <string>

class FreenoveLcdDisplay : public SpiLcdDisplay {
public:
    using ActionCallback = std::function<void()>;

    static constexpr int kColorPresetCount = 6;
    static constexpr int kWallpaperCount = 6;
    static constexpr int kVizBarCount = 11;
    static constexpr int kStarCount = 10;
    static constexpr int kBgStarCount = 8;

    FreenoveLcdDisplay(esp_lcd_panel_io_handle_t panel_io, esp_lcd_panel_handle_t panel, int width,
                       int height, int offset_x, int offset_y, bool mirror_x, bool mirror_y,
                       bool swap_xy);
    ~FreenoveLcdDisplay() override;

    void SetWifiConfigCallback(ActionCallback callback);

    void SetupUI() override;
    bool SetEmotion(const char* emotion) override;
    void SetStatus(const char* status) override;
    void SetChatMessage(const char* role, const char* content) override;
    void RemoveChatMessage(const char* role, const char* content) override;
    void ClearChatMessages() override;
    void SetPreviewImage(std::unique_ptr<LvglImage> image) override;
    void SetTheme(Theme* theme) override;
    void UpdateStatusBar(bool update_all = false) override;
    void SetHideSubtitle(bool hide) override;

    // Wallpaper, Screen Effects (burn-in protection), and Audio-Only Night Mode
    bool SetWallpaper(const std::string& wallpaper) override;
    std::string GetWallpaper() const override;
    bool SetBackgroundImageUrl(const std::string& url) override;
    std::string GetBackgroundImageUrl() const override;
    bool SetScreenEffect(const std::string& effect) override;
    std::string GetScreenEffect() const override;
    bool SetAudioOnlyMode(bool enabled, const std::string& effect = "") override;
    bool IsAudioOnlyMode() const override;
    bool SetAutoStoryScreensaver(bool enabled) override;
    bool IsAutoStoryScreensaver() const override;

private:
    enum class WallpaperStyle : int {
        kDefault = 0,
        kBlack = 1,
        kMidnight = 2,
        kForest = 3,
        kSunset = 4,
        kOcean = 5,
    };

    enum class ScreenEffect : int {
        kOff = 0,
        kVisualizer = 1,
        kStars = 2,
        kClock = 3,
        kBlack = 4,
    };

    struct StarParticle {
        int16_t x = 0;
        int16_t y = 0;
        int8_t vx = 1;
        int8_t vy = 0;
        uint8_t size = 3;
        uint8_t phase = 0;
        uint8_t speed = 1;
    };
    struct Palette {
        lv_color_t screen_bg;
        lv_color_t top_bar_bg;
        lv_color_t card_bg;
        lv_color_t card_border;
        lv_color_t chip_bg;
        lv_color_t button_bg;
        lv_color_t button_pressed_bg;
        lv_color_t text_primary;
        lv_color_t text_secondary;
        lv_color_t primary_accent;
        lv_color_t user_tint;
        lv_color_t user_accent;
        lv_color_t assistant_tint;
        lv_color_t assistant_accent;
        lv_color_t system_tint;
        lv_color_t system_accent;
    };

    Palette GetPalette(bool is_dark) const;
    lv_color_t GetPresetAccentColor(int preset_index, bool is_dark) const;
    lv_color_t GetStateAccentColor(DeviceState state, bool is_dark) const;
    bool IsDarkTheme() const;
    bool ShouldShowStandbyClock() const;

    void ApplyPalette();
    void ApplyFonts(const lv_font_t* text_font, const lv_font_t* icon_font);
    void UpdateVisualState(DeviceState state, bool force = false);
    void UpdateStandbyClock(bool force = false);
    void UpdateStageLayout();
    void UpdateXpBar(int battery_level, DeviceState state);
    void UpdateWeatherWidgets();
    void UpdateChipTemperature();
    void MaybeStartWeatherSync(DeviceState state);
    static void WeatherSyncTask(void* arg);
    void OpenCalendarOverlay();
    void CloseCalendarOverlay();
    void PopulateCalendarGrid();
    void SelectColorPreset(int preset_index, bool save_to_nvs = true);
    void OpenSettingsOverlay();
    void CloseSettingsOverlay();
    void RefreshSettingsValues();
    void ToggleMute();

    // Screensaver / Wallpaper internal helpers (must be called under DisplayLockGuard)
    void SetupScreensaverUI(lv_obj_t* screen, const lv_font_t* text_font);
    void ApplyWallpaperBackgroundLocked();
    void ClearBackgroundImageLocked();
    bool ApplyBackgroundImageDataLocked(uint8_t* data, size_t size);
    void MaybeStartSavedBgLoad();
    static void BgImageLoadTask(void* arg);
    void ActivateScreensaverLocked(ScreenEffect effect, bool manual, bool audio_only);
    void DeactivateScreensaverLocked(bool restore_auto_dim);
    void UpdateAutoStoryScreensaverLocked(DeviceState state);
    void OnScreensaverTick();
    static void ScreensaverTimerCb(lv_timer_t* timer);
    static void OnScreensaverClickCb(lv_event_t* e);

    static void OnTalkClickCb(lv_event_t* e);
    static void OnTalkLongPressCb(lv_event_t* e);
    static void OnCalendarClickCb(lv_event_t* e);
    static void OnCalendarCloseCb(lv_event_t* e);
    static void OnSettingsClickCb(lv_event_t* e);
    static void OnSettingsCloseCb(lv_event_t* e);
    static void OnVolumeSliderCb(lv_event_t* e);
    static void OnBrightnessSliderCb(lv_event_t* e);
    static void OnColorSwatchClickCb(lv_event_t* e);
    static void OnDarkSwitchCb(lv_event_t* e);
    static void OnSubtitleSwitchCb(lv_event_t* e);
    static void OnWifiConfigBtnCb(lv_event_t* e);
    static void OnRebootBtnCb(lv_event_t* e);

    // Top HUD bar elements
    lv_obj_t* state_dot_ = nullptr;
    lv_obj_t* battery_pct_label_ = nullptr;
    lv_obj_t* btn_calendar_ = nullptr;
    lv_obj_t* btn_calendar_label_ = nullptr;
    lv_obj_t* btn_settings_ = nullptr;
    lv_obj_t* btn_settings_label_ = nullptr;
    lv_obj_t* grass_stripe_ = nullptr;

    // Minimalist full-screen stage elements
    lv_obj_t* avatar_frame_ = nullptr;
    lv_obj_t* avatar_hint_label_ = nullptr;
    lv_obj_t* clock_panel_ = nullptr;
    lv_obj_t* clock_hm_label_ = nullptr;
    lv_obj_t* clock_sec_label_ = nullptr;
    lv_obj_t* weather_card_ = nullptr;
    lv_obj_t* weather_main_label_ = nullptr;
    lv_obj_t* weather_sub_label_ = nullptr;
    lv_obj_t* calendar_card_ = nullptr;
    lv_obj_t* clock_date_label_ = nullptr;
    lv_obj_t* calendar_event_label_ = nullptr;
    lv_obj_t* clock_meta_label_ = nullptr;
    lv_obj_t* progress_zone_ = nullptr;
    lv_obj_t* progress_label_ = nullptr;
    lv_obj_t* progress_pct_label_ = nullptr;
    lv_obj_t* xp_bar_bg_ = nullptr;
    lv_obj_t* xp_bar_fill_ = nullptr;
    std::string current_chat_role_;

    // Mini Monthly Calendar & Schedule modal overlay
    lv_obj_t* calendar_overlay_ = nullptr;
    lv_obj_t* calendar_modal_ = nullptr;
    lv_obj_t* calendar_modal_title_ = nullptr;
    lv_obj_t* calendar_close_btn_ = nullptr;
    lv_obj_t* calendar_close_label_ = nullptr;
    lv_obj_t* calendar_dow_labels_[7] = {nullptr};
    lv_obj_t* calendar_day_labels_[42] = {nullptr};
    lv_obj_t* calendar_event_labels_[3] = {nullptr};

    // Minecraft Pause/Options modal overlay
    lv_obj_t* settings_overlay_ = nullptr;
    lv_obj_t* settings_card_ = nullptr;
    lv_obj_t* settings_title_label_ = nullptr;
    lv_obj_t* settings_close_btn_ = nullptr;
    lv_obj_t* settings_close_label_ = nullptr;
    lv_obj_t* vol_icon_label_ = nullptr;
    lv_obj_t* vol_slider_ = nullptr;
    lv_obj_t* vol_value_label_ = nullptr;
    lv_obj_t* bright_icon_label_ = nullptr;
    lv_obj_t* bright_slider_ = nullptr;
    lv_obj_t* bright_value_label_ = nullptr;
    lv_obj_t* color_row_label_ = nullptr;
    lv_obj_t* color_swatches_[kColorPresetCount] = {nullptr};
    lv_obj_t* dark_switch_label_ = nullptr;
    lv_obj_t* dark_switch_ = nullptr;
    lv_obj_t* subtitle_switch_label_ = nullptr;
    lv_obj_t* subtitle_switch_ = nullptr;
    lv_obj_t* wifi_cfg_btn_ = nullptr;
    lv_obj_t* wifi_cfg_label_ = nullptr;
    lv_obj_t* reboot_btn_ = nullptr;
    lv_obj_t* reboot_label_ = nullptr;
    lv_obj_t* device_info_label_ = nullptr;

    DeviceState last_rendered_state_ = kDeviceStateUnknown;
    int color_preset_ = 0;
    bool preview_visible_ = false;
    bool clock_colon_on_ = true;
    int last_nonzero_volume_ = 70;
    int last_battery_level_ = 88;
    int last_clock_sec_ = -1;
    int progress_override_pct_ = -1;
    uint32_t progress_anim_tick_ = 0;

    // Weather & chip temperature state
    temperature_sensor_handle_t temp_sensor_ = nullptr;
    float chip_temp_c_ = 0.0f;
    bool chip_temp_valid_ = false;
    int64_t last_chip_temp_us_ = 0;
    bool weather_valid_ = false;
    float weather_temp_c_ = 0.0f;
    int weather_humidity_ = 0;
    int weather_code_ = 0;
    std::string weather_desc_;
    int64_t last_weather_fetch_us_ = 0;
    std::atomic<bool> weather_fetching_{false};
    ActionCallback wifi_config_cb_;

    // Wallpaper & Screensaver / Night Mode overlay elements
    lv_obj_t* bg_image_ = nullptr;
    std::unique_ptr<LvglImage> bg_image_owned_;
    std::unique_ptr<LvglGif> bg_gif_controller_;
    uint8_t* bg_gif_raw_data_ = nullptr;
    lv_img_dsc_t bg_gif_src_dsc_ = {};
    std::string bg_image_url_;
    std::atomic<bool> bg_image_loading_{false};
    bool bg_image_boot_loaded_ = false;
    bool bg_image_active_ = false;

    lv_obj_t* bg_stars_[kBgStarCount] = {nullptr};
    lv_obj_t* screensaver_overlay_ = nullptr;
    lv_obj_t* ss_viz_container_ = nullptr;
    lv_obj_t* ss_viz_bars_[kVizBarCount] = {nullptr};
    lv_obj_t* ss_stars_[kStarCount] = {nullptr};
    lv_obj_t* ss_meteor_ = nullptr;
    lv_obj_t* ss_clock_box_ = nullptr;
    lv_obj_t* ss_clock_label_ = nullptr;
    lv_obj_t* ss_status_label_ = nullptr;
    lv_obj_t* ss_black_hint_label_ = nullptr;
    lv_timer_t* screensaver_timer_ = nullptr;

    std::atomic<int> wallpaper_{static_cast<int>(WallpaperStyle::kDefault)};
    std::atomic<int> active_effect_{static_cast<int>(ScreenEffect::kOff)};
    std::atomic<int> preferred_effect_{static_cast<int>(ScreenEffect::kStars)};
    std::atomic<bool> screensaver_active_{false};
    std::atomic<bool> audio_only_mode_{false};
    std::atomic<bool> auto_story_screensaver_{true};
    bool screensaver_auto_activated_ = false;
    bool auto_dimmed_backlight_ = false;
    uint8_t pre_auto_dim_brightness_ = 80;
    int64_t speaking_start_us_ = 0;
    uint32_t ss_tick_ = 0;
    uint8_t ss_viz_levels_[kVizBarCount] = {0};
    StarParticle ss_star_state_[kStarCount];
    int16_t ss_meteor_x_ = -30;
    int16_t ss_meteor_y_ = 30;
    uint8_t ss_meteor_cooldown_ = 20;
    int16_t ss_clock_x_ = 70;
    int16_t ss_clock_y_ = 88;
    int8_t ss_clock_dx_ = 6;
    int8_t ss_clock_dy_ = 4;
};

#endif  // FREENOVE_LCD_DISPLAY_H
