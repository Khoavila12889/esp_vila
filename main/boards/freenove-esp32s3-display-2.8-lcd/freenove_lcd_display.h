#ifndef FREENOVE_LCD_DISPLAY_H
#define FREENOVE_LCD_DISPLAY_H

#include "device_state.h"
#include "display/lcd_display.h"

#include <functional>
#include <string>

class FreenoveLcdDisplay : public SpiLcdDisplay {
public:
    using ActionCallback = std::function<void()>;

    static constexpr int kColorPresetCount = 6;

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

private:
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
    void SelectColorPreset(int preset_index, bool save_to_nvs = true);
    void OpenSettingsOverlay();
    void CloseSettingsOverlay();
    void RefreshSettingsValues();
    void ToggleMute();

    static void OnTalkClickCb(lv_event_t* e);
    static void OnTalkLongPressCb(lv_event_t* e);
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
    lv_obj_t* btn_settings_ = nullptr;
    lv_obj_t* btn_settings_label_ = nullptr;
    lv_obj_t* grass_stripe_ = nullptr;

    // Minimalist full-screen stage elements
    lv_obj_t* avatar_frame_ = nullptr;
    lv_obj_t* avatar_hint_label_ = nullptr;
    lv_obj_t* clock_panel_ = nullptr;
    lv_obj_t* clock_hm_label_ = nullptr;
    lv_obj_t* clock_sec_label_ = nullptr;
    lv_obj_t* clock_date_label_ = nullptr;
    lv_obj_t* clock_meta_label_ = nullptr;
    lv_obj_t* xp_bar_bg_ = nullptr;
    lv_obj_t* xp_bar_fill_ = nullptr;
    std::string current_chat_role_;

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
    ActionCallback wifi_config_cb_;
};

#endif  // FREENOVE_LCD_DISPLAY_H
