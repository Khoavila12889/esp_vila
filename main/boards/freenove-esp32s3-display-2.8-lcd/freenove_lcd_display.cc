#include "freenove_lcd_display.h"
#include "freenove_ui_config.h"

#include "application.h"
#include "assets/lang_config.h"
#include "audio_codec.h"
#include "board.h"
#include "lvgl_theme.h"
#include "settings.h"
#include "system_info.h"

#include <cJSON.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <material_symbols.h>
#include <sys/time.h>
#include <wifi_manager.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>

#define TAG "FreenoveLcdDisplay"

LV_FONT_DECLARE(font_noto_sans_basic_30_4);

namespace {

constexpr int kTopBarHeight = 28;
constexpr int kStripeHeight = 3;
constexpr int kStageTop = kTopBarHeight + kStripeHeight;
constexpr int kProgressTop = 209;
constexpr int kProgressZoneHeight = 29;
constexpr int kXpBarHeight = 6;
constexpr int kStageHeight = kProgressTop - kStageTop;
constexpr int kAvatarActiveSize = FREENOVE_UI_AVATAR_ACTIVE_SIZE;
constexpr int kAvatarStandbySize = FREENOVE_UI_AVATAR_STANDBY_SIZE;
constexpr int kVoxelRadius = FREENOVE_UI_CARD_RADIUS;

constexpr const char* kCalEvents[3] = {
    FREENOVE_CALENDAR_EVENT_1,
    FREENOVE_CALENDAR_EVENT_2,
    FREENOVE_CALENDAR_EVENT_3,
};

constexpr const char* kDowShort[7] = {"T2", "T3", "T4", "T5", "T6", "T7", "CN"};

const char* WmoCodeToVi(int code) {
    if (code == 0) return "Trời quang";
    if (code == 1 || code == 2) return "Ít mây";
    if (code == 3) return "Nhiều mây";
    if (code == 45 || code == 48) return "Sương mù";
    if (code >= 51 && code <= 57) return "Mưa phùn";
    if (code == 61 || code == 80) return "Mưa nhẹ";
    if (code == 63 || code == 81) return "Mưa vừa";
    if ((code >= 65 && code <= 67) || code == 82) return "Mưa to";
    if ((code >= 71 && code <= 77) || code == 85 || code == 86) return "Có tuyết";
    if (code == 95 || code == 96 || code == 99) return "Dông sét";
    return "Ổn định";
}

uint32_t WeatherAccentHex(int code, float temp_c, bool valid) {
    if (!valid) return 0x3CE0D8;
    if (code >= 95) return 0xEF3B3B;
    if ((code >= 51 && code <= 67) || (code >= 80 && code <= 82)) return 0x38BDF8;
    if (temp_c >= 35.0f) return 0xFB923C;
    if (code == 0 || code == 1) return 0xF5C438;
    return 0x3CE0D8;
}

int DaysInMonth(int year, int month_1_12) {
    static constexpr int kDays[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (month_1_12 < 1 || month_1_12 > 12) return 30;
    if (month_1_12 == 2) {
        const bool leap = ((year % 4 == 0) && (year % 100 != 0)) || (year % 400 == 0);
        return leap ? 29 : 28;
    }
    return kDays[month_1_12 - 1];
}

int TryParseLeadingPercent(const char* text) {
    if (text == nullptr || text[0] < '0' || text[0] > '9') {
        return -1;
    }
    char* endptr = nullptr;
    long v = std::strtol(text, &endptr, 10);
    if (endptr != nullptr && *endptr == '%' && v >= 0 && v <= 100) {
        return static_cast<int>(v);
    }
    return -1;
}

struct ColorPresetDef {
    uint32_t dark_accent;
    uint32_t light_accent;
    uint32_t dark_screen_bg;
    uint32_t dark_top_bg;
    uint32_t dark_card_bg;
    uint32_t dark_border;
    uint32_t dark_btn_bg;
    uint32_t dark_btn_pressed;
    uint32_t dark_chip_bg;
};

constexpr ColorPresetDef kColorPresets[FreenoveLcdDisplay::kColorPresetCount] = {
    FREENOVE_COLOR_PRESETS_INIT,
};

constexpr const char* kWeekdayVi[7] = {
    "Chủ nhật", "Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7",
};

constexpr lv_style_selector_t StyleSel(lv_part_t part, lv_state_t state) {
    return static_cast<lv_style_selector_t>(part) | static_cast<lv_style_selector_t>(state);
}

void SetLabelTextIfChanged(lv_obj_t* label, const char* text) {
    if (label == nullptr || text == nullptr) {
        return;
    }
    const char* current = lv_label_get_text(label);
    if (current != nullptr && strcmp(current, text) == 0) {
        return;
    }
    lv_label_set_text(label, text);
}

lv_obj_t* CreateVoxelButton(lv_obj_t* parent, lv_coord_t width, lv_coord_t height) {
    lv_obj_t* btn = lv_obj_create(parent);
    lv_obj_set_size(btn, width, height);
    lv_obj_set_style_radius(btn, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_pad_all(btn, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(btn, 2, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(btn, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(btn, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(btn, LV_OBJ_FLAG_CLICKABLE);
    return btn;
}

}  // namespace

FreenoveLcdDisplay::FreenoveLcdDisplay(esp_lcd_panel_io_handle_t panel_io,
                                       esp_lcd_panel_handle_t panel, int width, int height,
                                       int offset_x, int offset_y, bool mirror_x, bool mirror_y,
                                       bool swap_xy)
    : SpiLcdDisplay(panel_io, panel, width, height, offset_x, offset_y, mirror_x, mirror_y,
                    swap_xy) {
    Settings settings("display", false);
    std::string saved_theme = settings.GetString("theme", "");
    if (saved_theme.empty()) {
        const char* default_name = FREENOVE_UI_DEFAULT_DARK ? "dark" : "light";
        if (auto* def = LvglThemeManager::GetInstance().GetTheme(default_name); def != nullptr) {
            current_theme_ = def;
        }
    }
    int saved_preset = settings.GetInt("accent", FREENOVE_UI_DEFAULT_COLOR_PRESET);
    if (saved_preset >= 0 && saved_preset < kColorPresetCount) {
        color_preset_ = saved_preset;
    } else {
        color_preset_ = FREENOVE_UI_DEFAULT_COLOR_PRESET;
    }

#if FREENOVE_WEATHER_SHOW_CHIP_TEMP
    temperature_sensor_config_t tsens_cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(10, 80);
    if (temperature_sensor_install(&tsens_cfg, &temp_sensor_) == ESP_OK) {
        if (temperature_sensor_enable(temp_sensor_) != ESP_OK) {
            temperature_sensor_uninstall(temp_sensor_);
            temp_sensor_ = nullptr;
        }
    }
#endif
}

FreenoveLcdDisplay::~FreenoveLcdDisplay() {
    if (temp_sensor_ != nullptr) {
        temperature_sensor_disable(temp_sensor_);
        temperature_sensor_uninstall(temp_sensor_);
        temp_sensor_ = nullptr;
    }
    if (calendar_overlay_ != nullptr) {
        lv_obj_del(calendar_overlay_);
        calendar_overlay_ = nullptr;
    }
    if (settings_overlay_ != nullptr) {
        lv_obj_del(settings_overlay_);
        settings_overlay_ = nullptr;
    }
    if (progress_zone_ != nullptr) {
        lv_obj_del(progress_zone_);
        progress_zone_ = nullptr;
        xp_bar_bg_ = nullptr;
    }
    if (grass_stripe_ != nullptr) {
        lv_obj_del(grass_stripe_);
        grass_stripe_ = nullptr;
    }
}

void FreenoveLcdDisplay::SetWifiConfigCallback(ActionCallback callback) {
    wifi_config_cb_ = std::move(callback);
}

bool FreenoveLcdDisplay::IsDarkTheme() const {
    return current_theme_ != nullptr && current_theme_->name() == "dark";
}

lv_color_t FreenoveLcdDisplay::GetPresetAccentColor(int preset_index, bool is_dark) const {
    int idx = (preset_index >= 0 && preset_index < kColorPresetCount) ? preset_index : 0;
    return lv_color_hex(is_dark ? kColorPresets[idx].dark_accent : kColorPresets[idx].light_accent);
}

FreenoveLcdDisplay::Palette FreenoveLcdDisplay::GetPalette(bool is_dark) const {
    const auto& preset = kColorPresets[color_preset_];
    if (is_dark) {
        return {
            .screen_bg = lv_color_hex(preset.dark_screen_bg),
            .top_bar_bg = lv_color_hex(preset.dark_top_bg),
            .card_bg = lv_color_hex(preset.dark_card_bg),
            .card_border = lv_color_hex(preset.dark_border),
            .chip_bg = lv_color_hex(preset.dark_chip_bg),
            .button_bg = lv_color_hex(preset.dark_btn_bg),
            .button_pressed_bg = lv_color_hex(preset.dark_btn_pressed),
            .text_primary = lv_color_hex(FREENOVE_DARK_TEXT_PRIMARY),
            .text_secondary = lv_color_hex(FREENOVE_DARK_TEXT_SECONDARY),
            .primary_accent = lv_color_hex(preset.dark_accent),
            .user_tint = lv_color_hex(0x132411),
            .user_accent = lv_color_hex(FREENOVE_STATE_LISTENING_DARK),
            .assistant_tint = lv_color_hex(preset.dark_chip_bg),
            .assistant_accent = lv_color_hex(preset.dark_accent),
            .system_tint = lv_color_hex(0x282112),
            .system_accent = lv_color_hex(FREENOVE_STATE_CONNECTING_DARK),
        };
    }
    return {
        .screen_bg = lv_color_hex(FREENOVE_LIGHT_SCREEN_BG),
        .top_bar_bg = lv_color_hex(FREENOVE_LIGHT_TOP_BG),
        .card_bg = lv_color_hex(FREENOVE_LIGHT_CARD_BG),
        .card_border = lv_color_hex(FREENOVE_LIGHT_CARD_BORDER),
        .chip_bg = lv_color_hex(FREENOVE_LIGHT_CHIP_BG),
        .button_bg = lv_color_hex(FREENOVE_LIGHT_CARD_BG),
        .button_pressed_bg = lv_color_hex(0xCBD6E0),
        .text_primary = lv_color_hex(FREENOVE_LIGHT_TEXT_PRIMARY),
        .text_secondary = lv_color_hex(FREENOVE_LIGHT_TEXT_SECONDARY),
        .primary_accent = lv_color_hex(preset.light_accent),
        .user_tint = lv_color_hex(0xDCF5D3),
        .user_accent = lv_color_hex(FREENOVE_STATE_LISTENING_LIGHT),
        .assistant_tint = lv_color_hex(0xDCEAF5),
        .assistant_accent = lv_color_hex(preset.light_accent),
        .system_tint = lv_color_hex(0xFBF1CE),
        .system_accent = lv_color_hex(FREENOVE_STATE_CONNECTING_LIGHT),
    };
}

lv_color_t FreenoveLcdDisplay::GetStateAccentColor(DeviceState state, bool is_dark) const {
    switch (state) {
        case kDeviceStateListening:
            return lv_color_hex(is_dark ? FREENOVE_STATE_LISTENING_DARK
                                        : FREENOVE_STATE_LISTENING_LIGHT);
        case kDeviceStateSpeaking:
        case kDeviceStateNotifying:
            return lv_color_hex(is_dark ? FREENOVE_STATE_SPEAKING_DARK
                                        : FREENOVE_STATE_SPEAKING_LIGHT);
        case kDeviceStateConnecting:
        case kDeviceStateActivating:
        case kDeviceStateUpgrading:
        case kDeviceStateStarting:
            return lv_color_hex(is_dark ? FREENOVE_STATE_CONNECTING_DARK
                                        : FREENOVE_STATE_CONNECTING_LIGHT);
        case kDeviceStateWifiConfiguring:
            return lv_color_hex(is_dark ? FREENOVE_STATE_WIFI_DARK : FREENOVE_STATE_WIFI_LIGHT);
        case kDeviceStateFatalError:
            return lv_color_hex(is_dark ? FREENOVE_STATE_ERROR_DARK : FREENOVE_STATE_ERROR_LIGHT);
        case kDeviceStateIdle:
        default:
            return GetPresetAccentColor(color_preset_, is_dark);
    }
}

bool FreenoveLcdDisplay::ShouldShowStandbyClock() const {
    if (!FREENOVE_UI_ENABLE_STANDBY_CLOCK || preview_visible_) {
        return false;
    }
    auto state = Application::GetInstance().GetDeviceState();
    if (state != kDeviceStateIdle) {
        return false;
    }
    if (bottom_bar_ != nullptr && !lv_obj_has_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN)) {
        return false;
    }
    return true;
}

void FreenoveLcdDisplay::SetupUI() {
    if (setup_ui_called_) {
        ESP_LOGW(TAG, "SetupUI() called multiple times, skipping duplicate call");
        return;
    }

    Display::SetupUI();
    DisplayLockGuard lock(this);

    auto* lvgl_theme = static_cast<LvglTheme*>(current_theme_);
    auto* text_font = lvgl_theme->text_font()->font();
    auto* icon_font = lvgl_theme->icon_font()->font();
    auto* large_icon_font = lvgl_theme->large_icon_font()->font();

    lv_obj_t* screen = lv_screen_active();
    lv_obj_set_style_text_font(screen, text_font, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(screen, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(screen, LV_OBJ_FLAG_SCROLLABLE);

    container_ = lv_obj_create(screen);
    lv_obj_set_size(container_, width_, height_);
    lv_obj_set_pos(container_, 0, 0);
    lv_obj_set_style_radius(container_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(container_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(container_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(container_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(container_, LV_OBJ_FLAG_SCROLLABLE);

    // -------------------------------------------------------------------------
    // Zone 1: Minimalist Minecraft Pixel HUD Top Bar (320 x 28) + 3px Grass Stripe
    // -------------------------------------------------------------------------
    top_bar_ = lv_obj_create(screen);
    lv_obj_set_size(top_bar_, width_, kTopBarHeight);
    lv_obj_set_pos(top_bar_, 0, 0);
    lv_obj_set_style_radius(top_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(top_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_top(top_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_bottom(top_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_left(top_bar_, 8, LV_PART_MAIN);
    lv_obj_set_style_pad_right(top_bar_, 4, LV_PART_MAIN);
    lv_obj_set_flex_flow(top_bar_, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(top_bar_, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_set_scrollbar_mode(top_bar_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(top_bar_, LV_OBJ_FLAG_SCROLLABLE);

    // Left: Wi-Fi icon + square pixel state block
    lv_obj_t* left_icons = lv_obj_create(top_bar_);
    lv_obj_set_size(left_icons, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
    lv_obj_set_style_bg_opa(left_icons, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(left_icons, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(left_icons, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_column(left_icons, 6, LV_PART_MAIN);
    lv_obj_set_flex_flow(left_icons, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(left_icons, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(left_icons, LV_OBJ_FLAG_SCROLLABLE);

    network_label_ = lv_label_create(left_icons);
    lv_label_set_text(network_label_, "");
    lv_obj_set_style_text_font(network_label_, icon_font, LV_PART_MAIN);

    state_dot_ = lv_obj_create(left_icons);
    lv_obj_set_size(state_dot_, 8, 8);
    lv_obj_set_style_radius(state_dot_, 0, LV_PART_MAIN);  // Square voxel block
    lv_obj_set_style_border_width(state_dot_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(state_dot_, 0, LV_PART_MAIN);
    lv_obj_remove_flag(state_dot_, LV_OBJ_FLAG_SCROLLABLE);

    // Right: Mute + Battery + % + Compact square Settings button
    lv_obj_t* right_icons = lv_obj_create(top_bar_);
    lv_obj_set_size(right_icons, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
    lv_obj_set_style_bg_opa(right_icons, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(right_icons, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(right_icons, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_column(right_icons, 4, LV_PART_MAIN);
    lv_obj_set_flex_flow(right_icons, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(right_icons, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(right_icons, LV_OBJ_FLAG_SCROLLABLE);

    mute_label_ = lv_label_create(right_icons);
    lv_label_set_text(mute_label_, "");
    lv_obj_set_style_text_font(mute_label_, icon_font, LV_PART_MAIN);

    battery_label_ = lv_label_create(right_icons);
    lv_label_set_text(battery_label_, "");
    lv_obj_set_style_text_font(battery_label_, icon_font, LV_PART_MAIN);

    battery_pct_label_ = lv_label_create(right_icons);
    lv_label_set_text(battery_pct_label_, "");
    lv_obj_set_style_text_font(battery_pct_label_, &lv_font_montserrat_14, LV_PART_MAIN);

    btn_calendar_ = CreateVoxelButton(right_icons, 24, 24);
    lv_obj_set_style_border_width(btn_calendar_, 1, LV_PART_MAIN);
    lv_obj_set_ext_click_area(btn_calendar_, 6);
    lv_obj_add_event_cb(btn_calendar_, OnCalendarClickCb, LV_EVENT_CLICKED, this);
    btn_calendar_label_ = lv_label_create(btn_calendar_);
    lv_obj_set_style_text_font(btn_calendar_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(btn_calendar_label_, MATERIAL_SYMBOLS_CALENDAR_MONTH);
    lv_obj_center(btn_calendar_label_);
    if (!FREENOVE_CALENDAR_ENABLED) {
        lv_obj_add_flag(btn_calendar_, LV_OBJ_FLAG_HIDDEN);
    }

    btn_settings_ = CreateVoxelButton(right_icons, 24, 24);
    lv_obj_set_style_border_width(btn_settings_, 1, LV_PART_MAIN);
    lv_obj_set_ext_click_area(btn_settings_, 6);
    lv_obj_add_event_cb(btn_settings_, OnSettingsClickCb, LV_EVENT_CLICKED, this);
    btn_settings_label_ = lv_label_create(btn_settings_);
    lv_obj_set_style_text_font(btn_settings_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(btn_settings_label_, FREENOVE_ICON_SETTINGS);
    lv_obj_center(btn_settings_label_);

    // Center status / notification overlay
    status_bar_ = lv_obj_create(screen);
    lv_obj_set_size(status_bar_, 146, kTopBarHeight);
    lv_obj_align(status_bar_, LV_ALIGN_TOP_MID, -22, 0);
    lv_obj_set_style_bg_opa(status_bar_, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(status_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(status_bar_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(status_bar_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(status_bar_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(status_bar_, LV_OBJ_FLAG_CLICKABLE);

    notification_label_ = lv_label_create(status_bar_);
    lv_obj_set_width(notification_label_, 142);
    lv_label_set_long_mode(notification_label_, LV_LABEL_LONG_SCROLL_CIRCULAR);
    lv_obj_set_style_text_align(notification_label_, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    lv_obj_set_style_text_font(notification_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(notification_label_, "");
    lv_obj_center(notification_label_);
    lv_obj_add_flag(notification_label_, LV_OBJ_FLAG_HIDDEN);

    status_label_ = lv_label_create(status_bar_);
    lv_obj_set_width(status_label_, 142);
    lv_label_set_long_mode(status_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_align(status_label_, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    lv_obj_set_style_text_font(status_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(status_label_, Lang::Strings::INITIALIZING);
    lv_obj_center(status_label_);

    // 3px Minecraft Grass / Biome Accent Stripe right below top HUD
    grass_stripe_ = lv_obj_create(screen);
    lv_obj_set_size(grass_stripe_, width_, kStripeHeight);
    lv_obj_set_pos(grass_stripe_, 0, kTopBarHeight);
    lv_obj_set_style_radius(grass_stripe_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(grass_stripe_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(grass_stripe_, 0, LV_PART_MAIN);
    lv_obj_remove_flag(grass_stripe_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(grass_stripe_, LV_OBJ_FLAG_CLICKABLE);

    // -------------------------------------------------------------------------
    // Zone 2: Minimalist Full-Screen Stage (borderless, tap anywhere to talk!)
    // -------------------------------------------------------------------------
    content_ = lv_obj_create(screen);
    lv_obj_set_size(content_, width_, kStageHeight);
    lv_obj_set_pos(content_, 0, kStageTop);
    lv_obj_set_style_radius(content_, 0, LV_PART_MAIN);
    lv_obj_set_style_bg_opa(content_, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(content_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(content_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(content_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(content_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(content_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(content_, OnTalkClickCb, LV_EVENT_CLICKED, this);
    lv_obj_add_event_cb(content_, OnTalkLongPressCb, LV_EVENT_LONG_PRESSED, this);

    // Standby Dashboard Panel (Clock + Weather/Temp + Calendar/Schedule + Meta)
    clock_panel_ = lv_obj_create(content_);
    lv_obj_set_size(clock_panel_, 206, kStageHeight - 4);
    lv_obj_set_pos(clock_panel_, 10, 2);
    lv_obj_set_style_bg_opa(clock_panel_, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(clock_panel_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(clock_panel_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(clock_panel_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(clock_panel_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(clock_panel_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(clock_panel_, LV_OBJ_FLAG_HIDDEN);

    clock_hm_label_ = lv_label_create(clock_panel_);
    lv_obj_set_style_text_font(clock_hm_label_, &font_noto_sans_basic_30_4, LV_PART_MAIN);
    lv_obj_set_style_text_letter_space(clock_hm_label_, 2, LV_PART_MAIN);
    lv_label_set_text(clock_hm_label_, "--:--");
    lv_obj_set_pos(clock_hm_label_, 0, 0);

    clock_sec_label_ = lv_label_create(clock_panel_);
    lv_obj_set_style_text_font(clock_sec_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_label_set_text(clock_sec_label_, FREENOVE_UI_SHOW_CLOCK_SECONDS ? ":00" : "");
    lv_obj_set_pos(clock_sec_label_, 114, 12);
    if (!FREENOVE_UI_SHOW_CLOCK_SECONDS) {
        lv_obj_add_flag(clock_sec_label_, LV_OBJ_FLAG_HIDDEN);
    }

    // Weather & Temperature Card
    weather_card_ = lv_obj_create(clock_panel_);
    lv_obj_set_size(weather_card_, 204, 46);
    lv_obj_set_pos(weather_card_, 0, 38);
    lv_obj_set_style_radius(weather_card_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(weather_card_, 3, LV_PART_MAIN);
    lv_obj_set_style_border_side(weather_card_, LV_BORDER_SIDE_LEFT, LV_PART_MAIN);
    lv_obj_set_style_pad_top(weather_card_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_bottom(weather_card_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_left(weather_card_, 6, LV_PART_MAIN);
    lv_obj_set_style_pad_right(weather_card_, 4, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(weather_card_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(weather_card_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(weather_card_, LV_OBJ_FLAG_CLICKABLE);
    if (!FREENOVE_WEATHER_ENABLED) {
        lv_obj_add_flag(weather_card_, LV_OBJ_FLAG_HIDDEN);
    }

    weather_main_label_ = lv_label_create(weather_card_);
    lv_obj_set_width(weather_main_label_, 190);
    lv_label_set_long_mode(weather_main_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(weather_main_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(weather_main_label_, FREENOVE_WEATHER_CITY " • Chờ thời tiết...");
    lv_obj_set_pos(weather_main_label_, 0, 0);

    weather_sub_label_ = lv_label_create(weather_card_);
    lv_obj_set_width(weather_sub_label_, 190);
    lv_label_set_long_mode(weather_sub_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(weather_sub_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_label_set_text(weather_sub_label_, "RH --%  |  Chip --C");
    lv_obj_set_pos(weather_sub_label_, 0, 24);

    // Calendar & Daily Schedule Card (tap to open Mini Monthly Calendar)
    calendar_card_ = lv_obj_create(clock_panel_);
    lv_obj_set_size(calendar_card_, 204, 48);
    lv_obj_set_pos(calendar_card_, 0, FREENOVE_WEATHER_ENABLED ? 88 : 42);
    lv_obj_set_style_radius(calendar_card_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(calendar_card_, 3, LV_PART_MAIN);
    lv_obj_set_style_border_side(calendar_card_, LV_BORDER_SIDE_LEFT, LV_PART_MAIN);
    lv_obj_set_style_pad_top(calendar_card_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_bottom(calendar_card_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_left(calendar_card_, 6, LV_PART_MAIN);
    lv_obj_set_style_pad_right(calendar_card_, 4, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(calendar_card_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(calendar_card_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(calendar_card_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(calendar_card_, OnCalendarClickCb, LV_EVENT_CLICKED, this);
    if (!FREENOVE_CALENDAR_ENABLED) {
        lv_obj_add_flag(calendar_card_, LV_OBJ_FLAG_HIDDEN);
    }

    clock_date_label_ = lv_label_create(calendar_card_);
    lv_obj_set_width(clock_date_label_, 190);
    lv_label_set_long_mode(clock_date_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(clock_date_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(clock_date_label_, "Đang đồng bộ lịch...");
    lv_obj_set_pos(clock_date_label_, 0, 0);

    calendar_event_label_ = lv_label_create(calendar_card_);
    lv_obj_set_width(calendar_event_label_, 190);
    lv_label_set_long_mode(calendar_event_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(calendar_event_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(calendar_event_label_,
                      kCalEvents[0][0] != '\0' ? kCalEvents[0] : "Chạm xem lịch tháng");
    lv_obj_set_pos(calendar_event_label_, 0, 22);

    // Compact Wi-Fi + volume footer line
    clock_meta_label_ = lv_label_create(clock_panel_);
    lv_obj_set_width(clock_meta_label_, 204);
    lv_label_set_long_mode(clock_meta_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(clock_meta_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_label_set_text(clock_meta_label_, LV_SYMBOL_WIFI "  Wi-Fi...");
    lv_obj_set_pos(clock_meta_label_, 0, 144);

    // Square Minecraft Voxel Avatar Frame (crisp 0px block corners!)
    avatar_frame_ = lv_obj_create(content_);
    lv_obj_set_size(avatar_frame_, kAvatarActiveSize, kAvatarActiveSize);
    lv_obj_align(avatar_frame_, LV_ALIGN_CENTER, 0, -14);
    lv_obj_set_style_radius(avatar_frame_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(avatar_frame_, 3, LV_PART_MAIN);
    lv_obj_set_style_pad_all(avatar_frame_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(avatar_frame_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(avatar_frame_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(avatar_frame_, LV_OBJ_FLAG_CLICKABLE);

    emoji_box_ = lv_obj_create(avatar_frame_);
    lv_obj_set_size(emoji_box_, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
    lv_obj_set_style_bg_opa(emoji_box_, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_pad_all(emoji_box_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(emoji_box_, 0, LV_PART_MAIN);
    lv_obj_center(emoji_box_);
    lv_obj_remove_flag(emoji_box_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(emoji_box_, LV_OBJ_FLAG_SCROLLABLE);

    emoji_label_ = lv_label_create(emoji_box_);
    lv_obj_set_style_text_font(emoji_label_, large_icon_font, LV_PART_MAIN);
    lv_label_set_text(emoji_label_, FREENOVE_ICON_BOOT_AVATAR);
    lv_obj_center(emoji_label_);

    emoji_image_ = lv_image_create(emoji_box_);
    lv_obj_center(emoji_image_);
    lv_obj_add_flag(emoji_image_, LV_OBJ_FLAG_HIDDEN);

    avatar_hint_label_ = lv_label_create(content_);
    lv_obj_set_width(avatar_hint_label_, 296);
    lv_obj_set_style_text_font(avatar_hint_label_, text_font, LV_PART_MAIN);
    lv_obj_set_style_text_align(avatar_hint_label_, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    lv_label_set_long_mode(avatar_hint_label_, LV_LABEL_LONG_DOT);
    lv_label_set_text(avatar_hint_label_, FREENOVE_LABEL_HINT_IDLE);
    lv_obj_align(avatar_hint_label_, LV_ALIGN_BOTTOM_MID, 0, -14);
    lv_obj_remove_flag(avatar_hint_label_, LV_OBJ_FLAG_CLICKABLE);

    // Camera / image preview (child of screen for clean LcdDisplay destructor order)
    preview_image_ = lv_image_create(screen);
    lv_obj_set_size(preview_image_, 180, 160);
    lv_obj_set_pos(preview_image_, (width_ - 180) / 2, kStageTop + (kStageHeight - 160) / 2);
    lv_obj_add_flag(preview_image_, LV_OBJ_FLAG_HIDDEN);

    // Minecraft In-Game Chat Box overlay (square 0px corners, left pixel accent stripe)
    bottom_bar_ = lv_obj_create(screen);
    lv_obj_set_size(bottom_bar_, width_ - 16, 56);
    lv_obj_set_pos(bottom_bar_, 8, kProgressTop - 56 - 4);
    lv_obj_set_style_radius(bottom_bar_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(bottom_bar_, 4, LV_PART_MAIN);
    lv_obj_set_style_border_side(bottom_bar_, LV_BORDER_SIDE_LEFT, LV_PART_MAIN);
    lv_obj_set_style_pad_top(bottom_bar_, 4, LV_PART_MAIN);
    lv_obj_set_style_pad_bottom(bottom_bar_, 4, LV_PART_MAIN);
    lv_obj_set_style_pad_left(bottom_bar_, 10, LV_PART_MAIN);
    lv_obj_set_style_pad_right(bottom_bar_, 8, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(bottom_bar_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_set_scroll_dir(bottom_bar_, LV_DIR_VER);
    lv_obj_add_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);

    chat_message_label_ = lv_label_create(bottom_bar_);
    lv_label_set_text(chat_message_label_, "");
    lv_obj_set_width(chat_message_label_, width_ - 40);
    lv_label_set_long_mode(chat_message_label_, LV_LABEL_LONG_WRAP);
    lv_obj_set_style_text_font(chat_message_label_, text_font, LV_PART_MAIN);
    lv_obj_set_style_text_align(chat_message_label_, LV_TEXT_ALIGN_LEFT, LV_PART_MAIN);
    lv_obj_align(chat_message_label_, LV_ALIGN_TOP_LEFT, 0, 0);

    // -------------------------------------------------------------------------
    // Zone 3: Activity / Day / OTA Progress Zone (304 x 29 at bottom edge)
    // -------------------------------------------------------------------------
    progress_zone_ = lv_obj_create(screen);
    lv_obj_set_size(progress_zone_, width_ - 16, kProgressZoneHeight);
    lv_obj_set_pos(progress_zone_, 8, kProgressTop);
    lv_obj_set_style_bg_opa(progress_zone_, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(progress_zone_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(progress_zone_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(progress_zone_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(progress_zone_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(progress_zone_, LV_OBJ_FLAG_CLICKABLE);
    if (!FREENOVE_PROGRESS_ENABLED) {
        lv_obj_add_flag(progress_zone_, LV_OBJ_FLAG_HIDDEN);
    }

    progress_label_ = lv_label_create(progress_zone_);
    lv_obj_set_width(progress_label_, 248);
    lv_label_set_long_mode(progress_label_, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_font(progress_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(progress_label_, FREENOVE_PROGRESS_LABEL_IDLE);
    lv_obj_set_pos(progress_label_, 0, 0);

    progress_pct_label_ = lv_label_create(progress_zone_);
    lv_obj_set_width(progress_pct_label_, 52);
    lv_obj_set_style_text_font(progress_pct_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_obj_set_style_text_align(progress_pct_label_, LV_TEXT_ALIGN_RIGHT, LV_PART_MAIN);
    lv_label_set_text(progress_pct_label_, "0%");
    lv_obj_set_pos(progress_pct_label_, 252, 4);

    xp_bar_bg_ = lv_obj_create(progress_zone_);
    lv_obj_set_size(xp_bar_bg_, width_ - 16, kXpBarHeight);
    lv_obj_set_pos(xp_bar_bg_, 0, kProgressZoneHeight - kXpBarHeight - 1);
    lv_obj_set_style_radius(xp_bar_bg_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(xp_bar_bg_, 1, LV_PART_MAIN);
    lv_obj_set_style_pad_all(xp_bar_bg_, 0, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(xp_bar_bg_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(xp_bar_bg_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(xp_bar_bg_, LV_OBJ_FLAG_CLICKABLE);

    xp_bar_fill_ = lv_obj_create(xp_bar_bg_);
    lv_obj_set_size(xp_bar_fill_, width_ - 18, kXpBarHeight - 2);
    lv_obj_set_pos(xp_bar_fill_, 0, 0);
    lv_obj_set_style_radius(xp_bar_fill_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(xp_bar_fill_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(xp_bar_fill_, 0, LV_PART_MAIN);
    lv_obj_remove_flag(xp_bar_fill_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(xp_bar_fill_, LV_OBJ_FLAG_CLICKABLE);

    // -------------------------------------------------------------------------
    // Zone 4: Low Battery Alert Banner
    // -------------------------------------------------------------------------
    low_battery_popup_ = lv_obj_create(screen);
    lv_obj_set_scrollbar_mode(low_battery_popup_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(low_battery_popup_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_size(low_battery_popup_, width_ - 24, 34);
    lv_obj_align(low_battery_popup_, LV_ALIGN_BOTTOM_MID, 0, -12);
    lv_obj_set_style_bg_color(low_battery_popup_, lv_color_hex(FREENOVE_STATE_ERROR_LIGHT),
                              LV_PART_MAIN);
    lv_obj_set_style_border_width(low_battery_popup_, 2, LV_PART_MAIN);
    lv_obj_set_style_border_color(low_battery_popup_, lv_color_white(), LV_PART_MAIN);
    lv_obj_set_style_radius(low_battery_popup_, 0, LV_PART_MAIN);

    low_battery_label_ = lv_label_create(low_battery_popup_);
    lv_label_set_text(low_battery_label_, Lang::Strings::BATTERY_NEED_CHARGE);
    lv_obj_set_style_text_font(low_battery_label_, text_font, LV_PART_MAIN);
    lv_obj_set_style_text_color(low_battery_label_, lv_color_white(), LV_PART_MAIN);
    lv_obj_center(low_battery_label_);
    lv_obj_add_flag(low_battery_popup_, LV_OBJ_FLAG_HIDDEN);

    // -------------------------------------------------------------------------
    // Zone 5: Minecraft Options / Pause Menu Overlay (Square Voxel Style)
    // -------------------------------------------------------------------------
    settings_overlay_ = lv_obj_create(screen);
    lv_obj_set_size(settings_overlay_, width_, height_);
    lv_obj_set_pos(settings_overlay_, 0, 0);
    lv_obj_set_style_radius(settings_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(settings_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(settings_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_bg_color(settings_overlay_, lv_color_hex(0x000000), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(settings_overlay_, LV_OPA_70, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(settings_overlay_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(settings_overlay_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(settings_overlay_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(settings_overlay_, OnSettingsCloseCb, LV_EVENT_CLICKED, this);
    lv_obj_add_flag(settings_overlay_, LV_OBJ_FLAG_HIDDEN);

    settings_card_ = lv_obj_create(settings_overlay_);
    lv_obj_set_size(settings_card_, width_ - 16, height_ - 12);
    lv_obj_center(settings_card_);
    lv_obj_add_flag(settings_card_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(settings_card_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(settings_card_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_top(settings_card_, 6, LV_PART_MAIN);
    lv_obj_set_style_pad_bottom(settings_card_, 6, LV_PART_MAIN);
    lv_obj_set_style_pad_left(settings_card_, 10, LV_PART_MAIN);
    lv_obj_set_style_pad_right(settings_card_, 10, LV_PART_MAIN);
    lv_obj_set_style_pad_row(settings_card_, 4, LV_PART_MAIN);
    lv_obj_set_flex_flow(settings_card_, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(settings_card_, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_set_scrollbar_mode(settings_card_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(settings_card_, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t* header_row = lv_obj_create(settings_card_);
    lv_obj_set_size(header_row, lv_pct(100), 26);
    lv_obj_set_style_bg_opa(header_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(header_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(header_row, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(header_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(header_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(header_row, LV_OBJ_FLAG_SCROLLABLE);

    settings_title_label_ = lv_label_create(header_row);
    lv_obj_set_style_text_font(settings_title_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(settings_title_label_, FREENOVE_LABEL_SETTINGS_TITLE);

    settings_close_btn_ = CreateVoxelButton(header_row, 34, 24);
    lv_obj_add_event_cb(settings_close_btn_, OnSettingsCloseCb, LV_EVENT_CLICKED, this);
    settings_close_label_ = lv_label_create(settings_close_btn_);
    lv_obj_set_style_text_font(settings_close_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(settings_close_label_, FREENOVE_ICON_CLOSE);
    lv_obj_center(settings_close_label_);

    // Row 1: Volume slider
    lv_obj_t* vol_row = lv_obj_create(settings_card_);
    lv_obj_set_size(vol_row, lv_pct(100), 26);
    lv_obj_set_style_bg_opa(vol_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(vol_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(vol_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_column(vol_row, 8, LV_PART_MAIN);
    lv_obj_set_flex_flow(vol_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(vol_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(vol_row, LV_OBJ_FLAG_SCROLLABLE);

    vol_icon_label_ = lv_label_create(vol_row);
    lv_obj_set_width(vol_icon_label_, 24);
    lv_obj_set_style_text_font(vol_icon_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(vol_icon_label_, FREENOVE_ICON_MUTE_OFF);

    vol_slider_ = lv_slider_create(vol_row);
    lv_obj_set_size(vol_slider_, 186, 12);
    lv_obj_set_style_radius(vol_slider_, 0, LV_PART_MAIN);
    lv_obj_set_style_radius(vol_slider_, 0, LV_PART_INDICATOR);
    lv_obj_set_style_radius(vol_slider_, 0, LV_PART_KNOB);
    lv_obj_set_ext_click_area(vol_slider_, 10);
    lv_slider_set_range(vol_slider_, 0, 100);
    lv_obj_add_event_cb(vol_slider_, OnVolumeSliderCb, LV_EVENT_VALUE_CHANGED, this);

    vol_value_label_ = lv_label_create(vol_row);
    lv_obj_set_width(vol_value_label_, 42);
    lv_obj_set_style_text_font(vol_value_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_obj_set_style_text_align(vol_value_label_, LV_TEXT_ALIGN_RIGHT, LV_PART_MAIN);
    lv_label_set_text(vol_value_label_, "70%");

    // Row 2: Brightness slider
    lv_obj_t* bright_row = lv_obj_create(settings_card_);
    lv_obj_set_size(bright_row, lv_pct(100), 26);
    lv_obj_set_style_bg_opa(bright_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(bright_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(bright_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_column(bright_row, 8, LV_PART_MAIN);
    lv_obj_set_flex_flow(bright_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(bright_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(bright_row, LV_OBJ_FLAG_SCROLLABLE);

    bright_icon_label_ = lv_label_create(bright_row);
    lv_obj_set_width(bright_icon_label_, 24);
    lv_obj_set_style_text_font(bright_icon_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(bright_icon_label_, FREENOVE_ICON_BRIGHTNESS);

    bright_slider_ = lv_slider_create(bright_row);
    lv_obj_set_size(bright_slider_, 186, 12);
    lv_obj_set_style_radius(bright_slider_, 0, LV_PART_MAIN);
    lv_obj_set_style_radius(bright_slider_, 0, LV_PART_INDICATOR);
    lv_obj_set_style_radius(bright_slider_, 0, LV_PART_KNOB);
    lv_obj_set_ext_click_area(bright_slider_, 10);
    lv_slider_set_range(bright_slider_, 10, 100);
    lv_obj_add_event_cb(bright_slider_, OnBrightnessSliderCb, LV_EVENT_VALUE_CHANGED, this);

    bright_value_label_ = lv_label_create(bright_row);
    lv_obj_set_width(bright_value_label_, 42);
    lv_obj_set_style_text_font(bright_value_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_obj_set_style_text_align(bright_value_label_, LV_TEXT_ALIGN_RIGHT, LV_PART_MAIN);
    lv_label_set_text(bright_value_label_, "100%");

    // Row 3: 6 Square Minecraft Ore/Biome Color Blocks
    lv_obj_t* color_row = lv_obj_create(settings_card_);
    lv_obj_set_size(color_row, lv_pct(100), 28);
    lv_obj_set_style_bg_opa(color_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(color_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(color_row, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(color_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(color_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(color_row, LV_OBJ_FLAG_SCROLLABLE);

    color_row_label_ = lv_label_create(color_row);
    lv_obj_set_style_text_font(color_row_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(color_row_label_, FREENOVE_LABEL_COLOR_ROW);

    lv_obj_t* swatches_wrap = lv_obj_create(color_row);
    lv_obj_set_size(swatches_wrap, 192, 26);
    lv_obj_set_style_bg_opa(swatches_wrap, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(swatches_wrap, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(swatches_wrap, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(swatches_wrap, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(swatches_wrap, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(swatches_wrap, LV_OBJ_FLAG_SCROLLABLE);

    for (int i = 0; i < kColorPresetCount; ++i) {
        lv_obj_t* sw = lv_obj_create(swatches_wrap);
        lv_obj_set_size(sw, 24, 24);
        lv_obj_set_style_radius(sw, 0, LV_PART_MAIN);  // Square voxel block
        lv_obj_set_style_pad_all(sw, 0, LV_PART_MAIN);
        lv_obj_set_style_bg_color(sw, lv_color_hex(kColorPresets[i].dark_accent), LV_PART_MAIN);
        lv_obj_set_style_bg_opa(sw, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_scrollbar_mode(sw, LV_SCROLLBAR_MODE_OFF);
        lv_obj_remove_flag(sw, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_add_flag(sw, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_ext_click_area(sw, 4);
        lv_obj_set_user_data(sw, reinterpret_cast<void*>(static_cast<intptr_t>(i)));
        lv_obj_add_event_cb(sw, OnColorSwatchClickCb, LV_EVENT_CLICKED, this);
        color_swatches_[i] = sw;
    }

    // Row 4: Dark mode + Subtitles switches
    lv_obj_t* switches_row = lv_obj_create(settings_card_);
    lv_obj_set_size(switches_row, lv_pct(100), 28);
    lv_obj_set_style_bg_opa(switches_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(switches_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(switches_row, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(switches_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(switches_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(switches_row, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t* dark_grp = lv_obj_create(switches_row);
    lv_obj_set_size(dark_grp, 126, 26);
    lv_obj_set_style_bg_opa(dark_grp, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(dark_grp, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(dark_grp, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(dark_grp, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(dark_grp, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(dark_grp, LV_OBJ_FLAG_SCROLLABLE);

    dark_switch_label_ = lv_label_create(dark_grp);
    lv_obj_set_style_text_font(dark_switch_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(dark_switch_label_, FREENOVE_LABEL_DARK_SWITCH);

    dark_switch_ = lv_switch_create(dark_grp);
    lv_obj_set_size(dark_switch_, 42, 22);
    lv_obj_set_style_radius(dark_switch_, 0, LV_PART_MAIN);
    lv_obj_set_style_radius(dark_switch_, 0, LV_PART_INDICATOR);
    lv_obj_set_style_radius(dark_switch_, 0, LV_PART_KNOB);
    lv_obj_set_ext_click_area(dark_switch_, 6);
    lv_obj_add_event_cb(dark_switch_, OnDarkSwitchCb, LV_EVENT_VALUE_CHANGED, this);

    lv_obj_t* sub_grp = lv_obj_create(switches_row);
    lv_obj_set_size(sub_grp, 144, 26);
    lv_obj_set_style_bg_opa(sub_grp, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(sub_grp, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(sub_grp, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(sub_grp, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(sub_grp, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(sub_grp, LV_OBJ_FLAG_SCROLLABLE);

    subtitle_switch_label_ = lv_label_create(sub_grp);
    lv_obj_set_style_text_font(subtitle_switch_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(subtitle_switch_label_, FREENOVE_LABEL_SUBTITLE_SWITCH);

    subtitle_switch_ = lv_switch_create(sub_grp);
    lv_obj_set_size(subtitle_switch_, 42, 22);
    lv_obj_set_style_radius(subtitle_switch_, 0, LV_PART_MAIN);
    lv_obj_set_style_radius(subtitle_switch_, 0, LV_PART_INDICATOR);
    lv_obj_set_style_radius(subtitle_switch_, 0, LV_PART_KNOB);
    lv_obj_set_ext_click_area(subtitle_switch_, 6);
    lv_obj_add_event_cb(subtitle_switch_, OnSubtitleSwitchCb, LV_EVENT_VALUE_CHANGED, this);

    // Row 5: Action buttons
    lv_obj_t* actions_row = lv_obj_create(settings_card_);
    lv_obj_set_size(actions_row, lv_pct(100), 32);
    lv_obj_set_style_bg_opa(actions_row, LV_OPA_TRANSP, LV_PART_MAIN);
    lv_obj_set_style_border_width(actions_row, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(actions_row, 0, LV_PART_MAIN);
    lv_obj_set_flex_flow(actions_row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(actions_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(actions_row, LV_OBJ_FLAG_SCROLLABLE);

    wifi_cfg_btn_ = CreateVoxelButton(actions_row, 138, 30);
    lv_obj_add_event_cb(wifi_cfg_btn_, OnWifiConfigBtnCb, LV_EVENT_CLICKED, this);
    wifi_cfg_label_ = lv_label_create(wifi_cfg_btn_);
    lv_obj_set_style_text_font(wifi_cfg_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(wifi_cfg_label_, FREENOVE_LABEL_WIFI_BTN);
    lv_obj_center(wifi_cfg_label_);

    reboot_btn_ = CreateVoxelButton(actions_row, 134, 30);
    lv_obj_add_event_cb(reboot_btn_, OnRebootBtnCb, LV_EVENT_CLICKED, this);
    reboot_label_ = lv_label_create(reboot_btn_);
    lv_obj_set_style_text_font(reboot_label_, text_font, LV_PART_MAIN);
    lv_label_set_text(reboot_label_, FREENOVE_LABEL_REBOOT_BTN);
    lv_obj_center(reboot_label_);

    device_info_label_ = lv_label_create(settings_card_);
    lv_obj_set_width(device_info_label_, lv_pct(100));
    lv_obj_set_style_text_font(device_info_label_, &lv_font_montserrat_14, LV_PART_MAIN);
    lv_obj_set_style_text_align(device_info_label_, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
    lv_label_set_long_mode(device_info_label_, LV_LABEL_LONG_DOT);
    lv_label_set_text(device_info_label_, "Freenove ESP32-S3 • Minecraft UI");

    // -------------------------------------------------------------------------
    // Zone 6: Mini Monthly Calendar & Schedule Modal Overlay
    // -------------------------------------------------------------------------
    calendar_overlay_ = lv_obj_create(screen);
    lv_obj_set_size(calendar_overlay_, width_, height_);
    lv_obj_set_pos(calendar_overlay_, 0, 0);
    lv_obj_set_style_radius(calendar_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_border_width(calendar_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(calendar_overlay_, 0, LV_PART_MAIN);
    lv_obj_set_style_bg_color(calendar_overlay_, lv_color_hex(0x000000), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(calendar_overlay_, LV_OPA_70, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(calendar_overlay_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(calendar_overlay_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(calendar_overlay_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(calendar_overlay_, OnCalendarCloseCb, LV_EVENT_CLICKED, this);
    lv_obj_add_flag(calendar_overlay_, LV_OBJ_FLAG_HIDDEN);

    calendar_modal_ = lv_obj_create(calendar_overlay_);
    lv_obj_set_size(calendar_modal_, width_ - 16, height_ - 12);
    lv_obj_center(calendar_modal_);
    lv_obj_add_flag(calendar_modal_, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(calendar_modal_, kVoxelRadius, LV_PART_MAIN);
    lv_obj_set_style_border_width(calendar_modal_, 2, LV_PART_MAIN);
    lv_obj_set_style_pad_all(calendar_modal_, 6, LV_PART_MAIN);
    lv_obj_set_scrollbar_mode(calendar_modal_, LV_SCROLLBAR_MODE_OFF);
    lv_obj_remove_flag(calendar_modal_, LV_OBJ_FLAG_SCROLLABLE);

    calendar_modal_title_ = lv_label_create(calendar_modal_);
    lv_obj_set_style_text_font(calendar_modal_title_, text_font, LV_PART_MAIN);
    lv_label_set_text(calendar_modal_title_, "Lịch tháng");
    lv_obj_set_pos(calendar_modal_title_, 2, 0);

    calendar_close_btn_ = CreateVoxelButton(calendar_modal_, 32, 24);
    lv_obj_set_pos(calendar_close_btn_, 256, 0);
    lv_obj_add_event_cb(calendar_close_btn_, OnCalendarCloseCb, LV_EVENT_CLICKED, this);
    calendar_close_label_ = lv_label_create(calendar_close_btn_);
    lv_obj_set_style_text_font(calendar_close_label_, icon_font, LV_PART_MAIN);
    lv_label_set_text(calendar_close_label_, FREENOVE_ICON_CLOSE);
    lv_obj_center(calendar_close_label_);

    for (int col = 0; col < 7; ++col) {
        lv_obj_t* dow = lv_label_create(calendar_modal_);
        lv_obj_set_size(dow, 40, 15);
        lv_obj_set_pos(dow, 4 + col * 40, 26);
        lv_obj_set_style_text_font(dow, &lv_font_montserrat_14, LV_PART_MAIN);
        lv_obj_set_style_text_align(dow, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
        lv_label_set_text(dow, kDowShort[col]);
        calendar_dow_labels_[col] = dow;
    }

    for (int idx = 0; idx < 42; ++idx) {
        int row = idx / 7;
        int col = idx % 7;
        lv_obj_t* day = lv_label_create(calendar_modal_);
        lv_obj_set_size(day, 40, 16);
        lv_obj_set_pos(day, 4 + col * 40, 42 + row * 17);
        lv_obj_set_style_text_font(day, &lv_font_montserrat_14, LV_PART_MAIN);
        lv_obj_set_style_text_align(day, LV_TEXT_ALIGN_CENTER, LV_PART_MAIN);
        lv_obj_set_style_radius(day, 0, LV_PART_MAIN);
        lv_label_set_text(day, "");
        calendar_day_labels_[idx] = day;
    }

    for (int i = 0; i < 3; ++i) {
        lv_obj_t* ev = lv_label_create(calendar_modal_);
        lv_obj_set_width(ev, 284);
        lv_label_set_long_mode(ev, LV_LABEL_LONG_DOT);
        lv_obj_set_style_text_font(ev, text_font, LV_PART_MAIN);
        lv_obj_set_pos(ev, 2, 146 + i * 22);
        if (kCalEvents[i][0] != '\0') {
            char line[60];
            snprintf(line, sizeof(line), "• %s", kCalEvents[i]);
            lv_label_set_text(ev, line);
        } else {
            lv_label_set_text(ev, "");
        }
        calendar_event_labels_[i] = ev;
    }

    ApplyPalette();
    UpdateStageLayout();
    UpdateVisualState(Application::GetInstance().GetDeviceState(), true);
}

void FreenoveLcdDisplay::ApplyFonts(const lv_font_t* text_font, const lv_font_t* icon_font) {
    lv_obj_t* screen = lv_screen_active();
    lv_obj_set_style_text_font(screen, text_font, LV_PART_MAIN);

    for (lv_obj_t* lbl : {network_label_, mute_label_, battery_label_, btn_calendar_label_,
                          btn_settings_label_, settings_close_label_, calendar_close_label_,
                          vol_icon_label_, bright_icon_label_}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_font(lbl, icon_font, LV_PART_MAIN);
        }
    }

    for (lv_obj_t* lbl : {status_label_, notification_label_, chat_message_label_,
                          low_battery_label_, weather_main_label_, clock_date_label_,
                          calendar_event_label_, progress_label_, avatar_hint_label_,
                          settings_title_label_, calendar_modal_title_, color_row_label_,
                          dark_switch_label_, subtitle_switch_label_, wifi_cfg_label_,
                          reboot_label_, calendar_event_labels_[0], calendar_event_labels_[1],
                          calendar_event_labels_[2]}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_font(lbl, text_font, LV_PART_MAIN);
        }
    }
}

void FreenoveLcdDisplay::ApplyPalette() {
    const bool is_dark = IsDarkTheme();
    const Palette p = GetPalette(is_dark);
    auto* lvgl_theme = static_cast<LvglTheme*>(current_theme_);

    lv_obj_t* screen = lv_screen_active();
    lv_obj_set_style_bg_color(screen, p.screen_bg, LV_PART_MAIN);
    lv_obj_set_style_text_color(screen, p.text_primary, LV_PART_MAIN);

    if (container_ != nullptr) {
        if (lvgl_theme != nullptr && lvgl_theme->background_image() != nullptr) {
            lv_obj_set_style_bg_image_src(container_, lvgl_theme->background_image()->image_dsc(),
                                          LV_PART_MAIN);
        } else {
            lv_obj_set_style_bg_image_src(container_, nullptr, LV_PART_MAIN);
            lv_obj_set_style_bg_color(container_, p.screen_bg, LV_PART_MAIN);
        }
    }

    if (top_bar_ != nullptr) {
        lv_obj_set_style_bg_color(top_bar_, p.top_bar_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(top_bar_, LV_OPA_COVER, LV_PART_MAIN);
    }

    if (grass_stripe_ != nullptr) {
        lv_obj_set_style_bg_color(grass_stripe_, p.primary_accent, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(grass_stripe_, LV_OPA_COVER, LV_PART_MAIN);
    }

    for (lv_obj_t* lbl : {network_label_, status_label_, notification_label_, mute_label_,
                          battery_label_, emoji_label_, clock_hm_label_, weather_main_label_,
                          clock_date_label_, calendar_modal_title_}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_color(lbl, p.text_primary, LV_PART_MAIN);
        }
    }
    if (clock_sec_label_ != nullptr) {
        lv_obj_set_style_text_color(clock_sec_label_, p.primary_accent, LV_PART_MAIN);
    }
    if (progress_pct_label_ != nullptr) {
        lv_obj_set_style_text_color(progress_pct_label_, p.primary_accent, LV_PART_MAIN);
    }
    for (lv_obj_t* lbl : {battery_pct_label_, weather_sub_label_, calendar_event_label_,
                          clock_meta_label_, progress_label_, avatar_hint_label_,
                          calendar_event_labels_[0], calendar_event_labels_[1],
                          calendar_event_labels_[2]}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_color(lbl, p.text_secondary, LV_PART_MAIN);
        }
    }

    if (weather_card_ != nullptr) {
        lv_obj_set_style_bg_color(weather_card_, p.card_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(weather_card_, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_border_color(
            weather_card_, lv_color_hex(WeatherAccentHex(weather_code_, weather_temp_c_, weather_valid_)),
            LV_PART_MAIN);
    }
    if (calendar_card_ != nullptr) {
        lv_obj_set_style_bg_color(calendar_card_, p.card_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(calendar_card_, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_border_color(calendar_card_, p.primary_accent, LV_PART_MAIN);
    }

    for (lv_obj_t* btn : {btn_calendar_, btn_settings_, calendar_close_btn_}) {
        if (btn != nullptr) {
            lv_obj_set_style_bg_color(btn, p.button_bg, LV_PART_MAIN);
            lv_obj_set_style_bg_color(btn, p.button_pressed_bg,
                                      StyleSel(LV_PART_MAIN, LV_STATE_PRESSED));
            lv_obj_set_style_border_color(btn, p.card_border, LV_PART_MAIN);
        }
    }
    for (lv_obj_t* lbl : {btn_calendar_label_, btn_settings_label_, calendar_close_label_}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_color(lbl, p.text_primary, LV_PART_MAIN);
        }
    }
    if (calendar_modal_ != nullptr) {
        lv_obj_set_style_bg_color(calendar_modal_, p.card_bg, LV_PART_MAIN);
        lv_obj_set_style_border_color(calendar_modal_, p.card_border, LV_PART_MAIN);
    }
    for (int col = 0; col < 7; ++col) {
        if (calendar_dow_labels_[col] != nullptr) {
            lv_obj_set_style_text_color(calendar_dow_labels_[col], p.text_secondary, LV_PART_MAIN);
        }
    }

    if (xp_bar_bg_ != nullptr) {
        lv_obj_set_style_bg_color(xp_bar_bg_, p.top_bar_bg, LV_PART_MAIN);
        lv_obj_set_style_border_color(xp_bar_bg_, p.card_border, LV_PART_MAIN);
    }

    if (bottom_bar_ != nullptr) {
        lv_color_t tint = p.assistant_tint;
        lv_color_t accent = p.assistant_accent;
        if (current_chat_role_ == "user") {
            tint = p.user_tint;
            accent = p.user_accent;
        } else if (current_chat_role_ == "system") {
            tint = p.system_tint;
            accent = p.system_accent;
        }
        lv_obj_set_style_bg_color(bottom_bar_, tint, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(bottom_bar_, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_border_color(bottom_bar_, accent, LV_PART_MAIN);
    }
    if (chat_message_label_ != nullptr) {
        lv_obj_set_style_text_color(chat_message_label_, p.text_primary, LV_PART_MAIN);
    }

    // Minecraft Options Modal
    if (settings_card_ != nullptr) {
        lv_obj_set_style_bg_color(settings_card_, p.card_bg, LV_PART_MAIN);
        lv_obj_set_style_border_color(settings_card_, p.card_border, LV_PART_MAIN);
    }
    for (lv_obj_t* lbl : {settings_title_label_, vol_icon_label_, vol_value_label_,
                          bright_icon_label_, bright_value_label_, color_row_label_,
                          dark_switch_label_, subtitle_switch_label_}) {
        if (lbl != nullptr) {
            lv_obj_set_style_text_color(lbl, p.text_primary, LV_PART_MAIN);
        }
    }
    if (device_info_label_ != nullptr) {
        lv_obj_set_style_text_color(device_info_label_, p.text_secondary, LV_PART_MAIN);
    }
    if (settings_close_btn_ != nullptr) {
        lv_obj_set_style_bg_color(settings_close_btn_, p.button_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_color(settings_close_btn_, p.button_pressed_bg,
                                  StyleSel(LV_PART_MAIN, LV_STATE_PRESSED));
        lv_obj_set_style_border_color(settings_close_btn_, p.card_border, LV_PART_MAIN);
    }
    if (settings_close_label_ != nullptr) {
        lv_obj_set_style_text_color(settings_close_label_, p.text_primary, LV_PART_MAIN);
    }
    if (wifi_cfg_btn_ != nullptr) {
        lv_obj_set_style_bg_color(wifi_cfg_btn_, p.button_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_color(wifi_cfg_btn_, p.button_pressed_bg,
                                  StyleSel(LV_PART_MAIN, LV_STATE_PRESSED));
        lv_obj_set_style_border_color(wifi_cfg_btn_, p.primary_accent, LV_PART_MAIN);
    }
    if (wifi_cfg_label_ != nullptr) {
        lv_obj_set_style_text_color(wifi_cfg_label_, p.primary_accent, LV_PART_MAIN);
    }
    if (reboot_btn_ != nullptr) {
        lv_obj_set_style_bg_color(reboot_btn_, p.button_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_color(reboot_btn_, p.button_pressed_bg,
                                  StyleSel(LV_PART_MAIN, LV_STATE_PRESSED));
        lv_obj_set_style_border_color(reboot_btn_, lv_color_hex(FREENOVE_STATE_ERROR_DARK),
                                      LV_PART_MAIN);
    }
    if (reboot_label_ != nullptr) {
        lv_obj_set_style_text_color(reboot_label_, lv_color_hex(FREENOVE_STATE_ERROR_DARK),
                                    LV_PART_MAIN);
    }

    for (int i = 0; i < kColorPresetCount; ++i) {
        if (color_swatches_[i] == nullptr) {
            continue;
        }
        const bool selected = (i == color_preset_);
        lv_obj_set_style_border_width(color_swatches_[i], selected ? 3 : 1, LV_PART_MAIN);
        lv_obj_set_style_border_color(color_swatches_[i],
                                      selected ? p.text_primary : p.card_border, LV_PART_MAIN);
    }

    for (lv_obj_t* slider : {vol_slider_, bright_slider_}) {
        if (slider == nullptr) {
            continue;
        }
        lv_obj_set_style_bg_color(slider, p.card_border, LV_PART_MAIN);
        lv_obj_set_style_bg_color(slider, p.primary_accent, LV_PART_INDICATOR);
        lv_obj_set_style_bg_color(slider, p.primary_accent, LV_PART_KNOB);
    }

    for (lv_obj_t* sw : {dark_switch_, subtitle_switch_}) {
        if (sw != nullptr) {
            lv_obj_set_style_bg_color(sw, p.primary_accent,
                                      StyleSel(LV_PART_INDICATOR, LV_STATE_CHECKED));
        }
    }

    UpdateVisualState(Application::GetInstance().GetDeviceState(), true);
}

void FreenoveLcdDisplay::UpdateXpBar(int battery_level, DeviceState state) {
    if (xp_bar_fill_ == nullptr || !FREENOVE_PROGRESS_ENABLED) {
        return;
    }

    int pct = battery_level;
    const char* label = FREENOVE_PROGRESS_LABEL_IDLE;

    if (state == kDeviceStateUpgrading && progress_override_pct_ >= 0) {
        pct = progress_override_pct_;
        label = "Tiến trình cập nhật";
    } else if (state == kDeviceStateListening) {
        progress_anim_tick_ = (progress_anim_tick_ + 1) % 4;
        static constexpr int kPulse[4] = {45, 72, 95, 68};
        pct = kPulse[progress_anim_tick_];
        label = FREENOVE_PROGRESS_LABEL_LISTENING;
    } else if (state == kDeviceStateSpeaking || state == kDeviceStateNotifying) {
        progress_anim_tick_ = (progress_anim_tick_ + 1) % 4;
        static constexpr int kPulse[4] = {60, 88, 100, 76};
        pct = kPulse[progress_anim_tick_];
        label = FREENOVE_PROGRESS_LABEL_SPEAKING;
    } else if (state == kDeviceStateConnecting || state == kDeviceStateActivating ||
               state == kDeviceStateStarting || state == kDeviceStateWifiConfiguring) {
        progress_anim_tick_ = (progress_anim_tick_ + 1) % 4;
        static constexpr int kSteps[4] = {25, 50, 75, 92};
        pct = kSteps[progress_anim_tick_];
        label = FREENOVE_PROGRESS_LABEL_CONNECT;
    } else {
        // Standby / Idle mode: configurable via WebApp (0=day %, 1=battery %, 2=humidity %)
        if (FREENOVE_PROGRESS_IDLE_MODE == 0) {
            time_t now = time(nullptr);
            struct tm tm_now = {};
            localtime_r(&now, &tm_now);
            if (tm_now.tm_year >= 2025 - 1900) {
                pct = ((tm_now.tm_hour * 60 + tm_now.tm_min) * 100) / 1440;
            }
        } else if (FREENOVE_PROGRESS_IDLE_MODE == 2 && weather_valid_) {
            pct = weather_humidity_;
        }
    }

    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;

    const lv_color_t accent = GetStateAccentColor(state, IsDarkTheme());
    const int max_w = width_ - 18;
    const int target_w = (max_w * pct) / 100;
    lv_obj_set_width(xp_bar_fill_, target_w < 2 ? 2 : target_w);
    lv_obj_set_style_bg_color(xp_bar_fill_, accent, LV_PART_MAIN);

    SetLabelTextIfChanged(progress_label_, label);
    if (progress_pct_label_ != nullptr) {
        char pbuf[10];
        snprintf(pbuf, sizeof(pbuf), "%d%%", pct);
        SetLabelTextIfChanged(progress_pct_label_, pbuf);
        lv_obj_set_style_text_color(progress_pct_label_, accent, LV_PART_MAIN);
    }
}

void FreenoveLcdDisplay::UpdateChipTemperature() {
    if (temp_sensor_ == nullptr || !FREENOVE_WEATHER_SHOW_CHIP_TEMP) {
        return;
    }
    const int64_t now_us = esp_timer_get_time();
    if (chip_temp_valid_ && (now_us - last_chip_temp_us_ < 5000000LL)) {
        return;
    }
    last_chip_temp_us_ = now_us;
    float celsius = 0.0f;
    if (temperature_sensor_get_celsius(temp_sensor_, &celsius) == ESP_OK) {
        chip_temp_c_ = celsius;
        chip_temp_valid_ = true;
    }
}

void FreenoveLcdDisplay::UpdateWeatherWidgets() {
    if (weather_card_ == nullptr || !FREENOVE_WEATHER_ENABLED) {
        return;
    }
    char main_buf[64];
    if (weather_valid_) {
        snprintf(main_buf, sizeof(main_buf), "%s %.0f°C • %s", FREENOVE_WEATHER_CITY,
                 static_cast<double>(weather_temp_c_), weather_desc_.c_str());
    } else {
        snprintf(main_buf, sizeof(main_buf), "%s • Đang cập nhật...", FREENOVE_WEATHER_CITY);
    }
    SetLabelTextIfChanged(weather_main_label_, main_buf);

    char sub_buf[64];
    if (weather_valid_ && chip_temp_valid_ && FREENOVE_WEATHER_SHOW_CHIP_TEMP) {
        snprintf(sub_buf, sizeof(sub_buf), "RH %d%%  |  Chip %.0fC", weather_humidity_,
                 static_cast<double>(chip_temp_c_));
    } else if (weather_valid_) {
        snprintf(sub_buf, sizeof(sub_buf), "RH %d%%  |  Open-Meteo", weather_humidity_);
    } else if (chip_temp_valid_ && FREENOVE_WEATHER_SHOW_CHIP_TEMP) {
        snprintf(sub_buf, sizeof(sub_buf), "Chip %.0fC  |  Wi-Fi...",
                 static_cast<double>(chip_temp_c_));
    } else {
        snprintf(sub_buf, sizeof(sub_buf), "Open-Meteo ready");
    }
    SetLabelTextIfChanged(weather_sub_label_, sub_buf);

    lv_obj_set_style_border_color(
        weather_card_,
        lv_color_hex(WeatherAccentHex(weather_code_, weather_temp_c_, weather_valid_)),
        LV_PART_MAIN);
}

void FreenoveLcdDisplay::MaybeStartWeatherSync(DeviceState state) {
    if (!FREENOVE_WEATHER_ENABLED || state != kDeviceStateIdle) {
        return;
    }
    if (!WifiManager::GetInstance().IsConnected()) {
        return;
    }
    const int64_t now_us = esp_timer_get_time();
    const int64_t interval_us =
        weather_valid_ ? (static_cast<int64_t>(FREENOVE_WEATHER_REFRESH_MIN) * 60LL * 1000000LL)
                       : (45LL * 1000000LL);
    if (last_weather_fetch_us_ != 0 && (now_us - last_weather_fetch_us_) < interval_us) {
        return;
    }
    bool expected = false;
    if (!weather_fetching_.compare_exchange_strong(expected, true)) {
        return;
    }
    last_weather_fetch_us_ = now_us;
    if (xTaskCreate(WeatherSyncTask, "weather_sync", 4096, this, 1, nullptr) != pdPASS) {
        weather_fetching_.store(false);
    }
}

void FreenoveLcdDisplay::WeatherSyncTask(void* arg) {
    auto* self = static_cast<FreenoveLcdDisplay*>(arg);
    auto network = Board::GetInstance().GetNetwork();
    if (network != nullptr) {
        auto http = network->CreateHttp(0);
        if (http != nullptr) {
            std::string url = std::string("http://api.open-meteo.com/v1/forecast?latitude=") +
                              FREENOVE_WEATHER_LAT + "&longitude=" + FREENOVE_WEATHER_LON +
                              "&current=temperature_2m,relative_humidity_2m,weather_code&timezone=auto";
            http->SetHeader("User-Agent", "XiaoZhi-Freenove/1.0");
            if (auto opened = http->Open("GET", url); opened) {
                auto code = http->GetStatusCode();
                if (code && *code == 200) {
                    std::string body = http->ReadAll();
                    http->Close();
                    cJSON* root = cJSON_Parse(body.c_str());
                    if (root != nullptr) {
                        cJSON* cur = cJSON_GetObjectItem(root, "current");
                        if (cJSON_IsObject(cur)) {
                            cJSON* t = cJSON_GetObjectItem(cur, "temperature_2m");
                            cJSON* h = cJSON_GetObjectItem(cur, "relative_humidity_2m");
                            cJSON* wc = cJSON_GetObjectItem(cur, "weather_code");
                            cJSON* time_str = cJSON_GetObjectItem(cur, "time");
                            // Fallback clock sync from Open-Meteo local time if OTA server_time was unavailable
                            if (cJSON_IsString(time_str) && time_str->valuestring != nullptr) {
                                time_t now_t = time(nullptr);
                                struct tm cur_tm = {};
                                localtime_r(&now_t, &cur_tm);
                                if (cur_tm.tm_year < 2025 - 1900) {
                                    int yy = 0, mo = 0, dd = 0, hh = 0, mi = 0;
                                    if (sscanf(time_str->valuestring, "%d-%d-%dT%d:%d", &yy, &mo,
                                               &dd, &hh, &mi) == 5 &&
                                        yy >= 2025) {
                                        struct tm parsed_tm = {};
                                        parsed_tm.tm_year = yy - 1900;
                                        parsed_tm.tm_mon = mo - 1;
                                        parsed_tm.tm_mday = dd;
                                        parsed_tm.tm_hour = hh;
                                        parsed_tm.tm_min = mi;
                                        time_t epoch = mktime(&parsed_tm);
                                        if (epoch > 0) {
                                            struct timeval tv = {.tv_sec = epoch, .tv_usec = 0};
                                            settimeofday(&tv, nullptr);
                                            ESP_LOGI(TAG, "Synced fallback clock from Open-Meteo: %s",
                                                     time_str->valuestring);
                                        }
                                    }
                                }
                            }
                            if (cJSON_IsNumber(t)) {
                                float temp_val = static_cast<float>(t->valuedouble);
                                int hum_val = cJSON_IsNumber(h) ? h->valueint : 0;
                                int wcode = cJSON_IsNumber(wc) ? wc->valueint : 0;
                                std::string desc = WmoCodeToVi(wcode);
                                ESP_LOGI(TAG, "Weather synced (%s): %.1fC, RH %d%%, code %d (%s)",
                                         FREENOVE_WEATHER_CITY, static_cast<double>(temp_val),
                                         hum_val, wcode, desc.c_str());
                                Application::GetInstance().Schedule(
                                    [self, temp_val, hum_val, wcode, desc]() {
                                        {
                                            DisplayLockGuard lock(self);
                                            self->weather_temp_c_ = temp_val;
                                            self->weather_humidity_ = hum_val;
                                            self->weather_code_ = wcode;
                                            self->weather_desc_ = desc;
                                            self->weather_valid_ = true;
                                            self->UpdateWeatherWidgets();
                                            self->UpdateXpBar(
                                                self->last_battery_level_,
                                                Application::GetInstance().GetDeviceState());
                                        }
                                        if (FREENOVE_WEATHER_NOTIFY) {
                                            char toast[72];
                                            snprintf(toast, sizeof(toast), "%s %.0f°C • %s",
                                                     FREENOVE_WEATHER_CITY,
                                                     static_cast<double>(temp_val), desc.c_str());
                                            self->ShowNotification(toast, 4000);
                                        }
                                    });
                            }
                        }
                        cJSON_Delete(root);
                    }
                } else {
                    http->Close();
                }
            }
        }
    }
    self->weather_fetching_.store(false);
    vTaskDelete(nullptr);
}

void FreenoveLcdDisplay::PopulateCalendarGrid() {
    time_t now = time(nullptr);
    struct tm tm_now = {};
    localtime_r(&now, &tm_now);

    const Palette p = GetPalette(IsDarkTheme());
    int year = (tm_now.tm_year >= 2025 - 1900) ? (tm_now.tm_year + 1900) : 2026;
    int month = (tm_now.tm_year >= 2025 - 1900) ? (tm_now.tm_mon + 1) : 11;
    int today = (tm_now.tm_year >= 2025 - 1900) ? tm_now.tm_mday : 28;

    if (calendar_modal_title_ != nullptr) {
        char tbuf[32];
        snprintf(tbuf, sizeof(tbuf), "Tháng %02d / %04d", month, year);
        SetLabelTextIfChanged(calendar_modal_title_, tbuf);
    }

    struct tm first = {};
    first.tm_year = year - 1900;
    first.tm_mon = month - 1;
    first.tm_mday = 1;
    mktime(&first);
    int first_col = (first.tm_wday + 6) % 7;  // Monday = 0
    int dim = DaysInMonth(year, month);

    for (int i = 0; i < 42; ++i) {
        lv_obj_t* lbl = calendar_day_labels_[i];
        if (lbl == nullptr) continue;
        int day_num = i - first_col + 1;
        if (day_num < 1 || day_num > dim) {
            SetLabelTextIfChanged(lbl, "");
            lv_obj_set_style_bg_opa(lbl, LV_OPA_TRANSP, LV_PART_MAIN);
            lv_obj_set_style_text_color(lbl, p.text_secondary, LV_PART_MAIN);
        } else {
            char dbuf[6];
            snprintf(dbuf, sizeof(dbuf), "%d", day_num);
            SetLabelTextIfChanged(lbl, dbuf);
            if (day_num == today) {
                lv_obj_set_style_bg_color(lbl, p.primary_accent, LV_PART_MAIN);
                lv_obj_set_style_bg_opa(lbl, LV_OPA_COVER, LV_PART_MAIN);
                lv_obj_set_style_text_color(lbl, lv_color_black(), LV_PART_MAIN);
            } else {
                lv_obj_set_style_bg_opa(lbl, LV_OPA_TRANSP, LV_PART_MAIN);
                lv_obj_set_style_text_color(lbl, p.text_primary, LV_PART_MAIN);
            }
        }
    }
}

void FreenoveLcdDisplay::OpenCalendarOverlay() {
    if (calendar_overlay_ == nullptr) return;
    if (settings_overlay_ != nullptr) {
        lv_obj_add_flag(settings_overlay_, LV_OBJ_FLAG_HIDDEN);
    }
    PopulateCalendarGrid();
    lv_obj_remove_flag(calendar_overlay_, LV_OBJ_FLAG_HIDDEN);
}

void FreenoveLcdDisplay::CloseCalendarOverlay() {
    if (calendar_overlay_ == nullptr) return;
    lv_obj_add_flag(calendar_overlay_, LV_OBJ_FLAG_HIDDEN);
}

void FreenoveLcdDisplay::UpdateStageLayout() {
    if (avatar_frame_ == nullptr) {
        return;
    }

    const bool standby_clock = ShouldShowStandbyClock();
    const bool has_subtitle =
        (bottom_bar_ != nullptr && !lv_obj_has_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN));

    if (standby_clock) {
        if (clock_panel_ != nullptr) {
            lv_obj_remove_flag(clock_panel_, LV_OBJ_FLAG_HIDDEN);
        }
        lv_obj_set_size(avatar_frame_, kAvatarStandbySize, kAvatarStandbySize);
        lv_obj_align(avatar_frame_, LV_ALIGN_RIGHT_MID, -16, -12);
        if (avatar_hint_label_ != nullptr) {
            lv_obj_set_width(avatar_hint_label_, 100);
            SetLabelTextIfChanged(avatar_hint_label_, FREENOVE_LABEL_HINT_STANDBY);
            lv_obj_align(avatar_hint_label_, LV_ALIGN_BOTTOM_RIGHT, -6, -20);
            lv_obj_remove_flag(avatar_hint_label_, LV_OBJ_FLAG_HIDDEN);
        }
        UpdateStandbyClock(true);
    } else {
        if (clock_panel_ != nullptr) {
            lv_obj_add_flag(clock_panel_, LV_OBJ_FLAG_HIDDEN);
        }
        lv_obj_set_size(avatar_frame_, kAvatarActiveSize, kAvatarActiveSize);
        lv_obj_align(avatar_frame_, LV_ALIGN_TOP_MID, 0, has_subtitle ? 12 : 34);
        if (avatar_hint_label_ != nullptr) {
            if (has_subtitle || preview_visible_) {
                lv_obj_add_flag(avatar_hint_label_, LV_OBJ_FLAG_HIDDEN);
            } else {
                lv_obj_set_width(avatar_hint_label_, 296);
                auto state = Application::GetInstance().GetDeviceState();
                if (state == kDeviceStateListening) {
                    SetLabelTextIfChanged(avatar_hint_label_, FREENOVE_LABEL_HINT_LISTENING);
                } else if (state == kDeviceStateSpeaking) {
                    SetLabelTextIfChanged(avatar_hint_label_, FREENOVE_LABEL_HINT_SPEAKING);
                } else if (state == kDeviceStateWifiConfiguring) {
                    SetLabelTextIfChanged(avatar_hint_label_, FREENOVE_LABEL_HINT_WIFI);
                } else {
                    SetLabelTextIfChanged(avatar_hint_label_, FREENOVE_LABEL_HINT_IDLE);
                }
                lv_obj_align(avatar_hint_label_, LV_ALIGN_BOTTOM_MID, 0, -24);
                lv_obj_remove_flag(avatar_hint_label_, LV_OBJ_FLAG_HIDDEN);
            }
        }
    }
}

void FreenoveLcdDisplay::UpdateStandbyClock(bool force) {
    if (clock_panel_ == nullptr || lv_obj_has_flag(clock_panel_, LV_OBJ_FLAG_HIDDEN)) {
        return;
    }

    time_t now = time(nullptr);
    struct tm tm_now = {};
    localtime_r(&now, &tm_now);

    if (force || tm_now.tm_sec != last_clock_sec_) {
        last_clock_sec_ = tm_now.tm_sec;
        clock_colon_on_ = (tm_now.tm_sec % 2 == 0);

        if (tm_now.tm_year >= 2025 - 1900) {
            char hm_buf[12];
            snprintf(hm_buf, sizeof(hm_buf), "%02d%c%02d", tm_now.tm_hour,
                     clock_colon_on_ ? ':' : ' ', tm_now.tm_min);
            SetLabelTextIfChanged(clock_hm_label_, hm_buf);
            if (clock_sec_label_ != nullptr && FREENOVE_UI_SHOW_CLOCK_SECONDS) {
                char sec_buf[8];
                snprintf(sec_buf, sizeof(sec_buf), ":%02d", tm_now.tm_sec);
                SetLabelTextIfChanged(clock_sec_label_, sec_buf);
            }
            if (clock_date_label_ != nullptr) {
                int wday = (tm_now.tm_wday >= 0 && tm_now.tm_wday < 7) ? tm_now.tm_wday : 0;
                char date_buf[40];
                snprintf(date_buf, sizeof(date_buf), "%s, %02d/%02d/%04d", kWeekdayVi[wday],
                         tm_now.tm_mday, tm_now.tm_mon + 1, tm_now.tm_year + 1900);
                SetLabelTextIfChanged(clock_date_label_, date_buf);
            }
            if (calendar_event_label_ != nullptr && FREENOVE_CALENDAR_ENABLED) {
                int active_count = 0;
                const char* active_events[3] = {nullptr, nullptr, nullptr};
                for (int i = 0; i < 3; ++i) {
                    if (kCalEvents[i][0] != '\0') {
                        active_events[active_count++] = kCalEvents[i];
                    }
                }
                if (active_count > 0) {
                    int slot = (tm_now.tm_sec / 15) % active_count;
                    SetLabelTextIfChanged(calendar_event_label_, active_events[slot]);
                } else {
                    SetLabelTextIfChanged(calendar_event_label_, "Chạm xem lịch tháng");
                }
            }
        } else {
            SetLabelTextIfChanged(clock_hm_label_, "--:--");
            SetLabelTextIfChanged(clock_sec_label_, "");
            SetLabelTextIfChanged(clock_date_label_, "Đang đồng bộ lịch...");
        }
    }

    UpdateWeatherWidgets();

    if (clock_meta_label_ != nullptr) {
        auto& wifi = WifiManager::GetInstance();
        auto& board = Board::GetInstance();
        int vol = 0;
        if (auto* codec = board.GetAudioCodec(); codec != nullptr) {
            vol = codec->output_volume();
        }
        char meta_buf[64];
        if (wifi.IsConnected()) {
            snprintf(meta_buf, sizeof(meta_buf), LV_SYMBOL_WIFI " %s  |  %s %d%%",
                     wifi.GetSsid().c_str(), vol == 0 ? LV_SYMBOL_MUTE : LV_SYMBOL_VOLUME_MAX, vol);
        } else {
            snprintf(meta_buf, sizeof(meta_buf), LV_SYMBOL_WIFI " Offline  |  %s %d%%",
                     vol == 0 ? LV_SYMBOL_MUTE : LV_SYMBOL_VOLUME_MAX, vol);
        }
        SetLabelTextIfChanged(clock_meta_label_, meta_buf);
    }
}

void FreenoveLcdDisplay::UpdateVisualState(DeviceState state, bool force) {
    if (!force && state == last_rendered_state_) {
        return;
    }
    last_rendered_state_ = state;

    const bool is_dark = IsDarkTheme();
    const lv_color_t accent = GetStateAccentColor(state, is_dark);
    const bool is_active_audio =
        (state == kDeviceStateListening || state == kDeviceStateSpeaking ||
         state == kDeviceStateNotifying);

    if (state_dot_ != nullptr) {
        lv_obj_set_style_bg_color(state_dot_, accent, LV_PART_MAIN);
    }

    if (grass_stripe_ != nullptr) {
        lv_obj_set_style_bg_color(grass_stripe_, accent, LV_PART_MAIN);
    }

    if (avatar_frame_ != nullptr) {
        const Palette p = GetPalette(is_dark);
        lv_obj_set_style_border_width(avatar_frame_, is_active_audio ? 4 : 3, LV_PART_MAIN);
        lv_obj_set_style_border_color(avatar_frame_, accent, LV_PART_MAIN);
        lv_obj_set_style_bg_color(avatar_frame_, p.card_bg, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(avatar_frame_, LV_OPA_COVER, LV_PART_MAIN);
    }

    UpdateXpBar(last_battery_level_, state);
    UpdateStageLayout();
}

bool FreenoveLcdDisplay::SetEmotion(const char* emotion) {
    bool shown = LcdDisplay::SetEmotion(emotion);
#if CONFIG_USE_WECHAT_MESSAGE_STYLE
    DisplayLockGuard lock(this);
    ShowEmotion();
#endif
    return shown;
}

void FreenoveLcdDisplay::SetStatus(const char* status) {
    LvglDisplay::SetStatus(status);
    DisplayLockGuard lock(this);
    UpdateVisualState(Application::GetInstance().GetDeviceState());
}

void FreenoveLcdDisplay::SetChatMessage(const char* role, const char* content) {
    if (!setup_ui_called_) {
        ESP_LOGW(TAG, "SetChatMessage called before SetupUI()");
        return;
    }
    DisplayLockGuard lock(this);
    if (chat_message_label_ == nullptr || bottom_bar_ == nullptr) {
        return;
    }

    current_chat_role_ = (role != nullptr) ? role : "";
    const bool has_text = (content != nullptr && content[0] != '\0');
    lv_label_set_text(chat_message_label_, has_text ? content : "");
    lv_obj_scroll_to_y(bottom_bar_, 0, LV_ANIM_OFF);

    if (current_chat_role_ == "system" && has_text) {
        int parsed = TryParseLeadingPercent(content);
        if (parsed >= 0) {
            progress_override_pct_ = parsed;
            UpdateXpBar(last_battery_level_, Application::GetInstance().GetDeviceState());
        }
    } else if (!has_text) {
        progress_override_pct_ = -1;
    }

    const Palette p = GetPalette(IsDarkTheme());
    lv_color_t tint = p.assistant_tint;
    lv_color_t accent = p.assistant_accent;
    if (current_chat_role_ == "user") {
        tint = p.user_tint;
        accent = p.user_accent;
    } else if (current_chat_role_ == "system") {
        tint = p.system_tint;
        accent = p.system_accent;
    }
    lv_obj_set_style_bg_color(bottom_bar_, tint, LV_PART_MAIN);
    lv_obj_set_style_border_color(bottom_bar_, accent, LV_PART_MAIN);

    const bool show_bar = has_text && !hide_subtitle_;
    if (show_bar) {
        lv_obj_remove_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
    }
    UpdateStageLayout();
}

void FreenoveLcdDisplay::RemoveChatMessage(const char* role, const char* content) {
    (void)role;
    DisplayLockGuard lock(this);
    if (chat_message_label_ == nullptr || content == nullptr) {
        return;
    }
    if (strcmp(lv_label_get_text(chat_message_label_), content) != 0) {
        return;
    }
    lv_label_set_text(chat_message_label_, "");
    if (bottom_bar_ != nullptr) {
        lv_obj_add_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
    }
    UpdateStageLayout();
}

void FreenoveLcdDisplay::ClearChatMessages() {
    DisplayLockGuard lock(this);
    if (chat_message_label_ != nullptr) {
        lv_label_set_text(chat_message_label_, "");
    }
    if (bottom_bar_ != nullptr) {
        lv_obj_add_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
    }
    UpdateStageLayout();
}

void FreenoveLcdDisplay::SetPreviewImage(std::unique_ptr<LvglImage> image) {
    DisplayLockGuard lock(this);
    if (preview_image_ == nullptr) {
        return;
    }

    if (image == nullptr) {
        esp_timer_stop(preview_timer_);
        preview_visible_ = false;
        if (avatar_frame_ != nullptr) {
            lv_obj_remove_flag(avatar_frame_, LV_OBJ_FLAG_HIDDEN);
        }
        lv_obj_add_flag(preview_image_, LV_OBJ_FLAG_HIDDEN);
        preview_image_cached_.reset();
        if (gif_controller_) {
            gif_controller_->Start();
        }
        UpdateStageLayout();
        return;
    }

    preview_image_cached_ = std::move(image);
    auto* img_dsc = preview_image_cached_->image_dsc();
    lv_image_set_src(preview_image_, img_dsc);
    if (img_dsc->header.w > 0 && img_dsc->header.h > 0) {
        int32_t scale_w = (180 * 256) / img_dsc->header.w;
        int32_t scale_h = (160 * 256) / img_dsc->header.h;
        int32_t scale = (scale_w < scale_h) ? scale_w : scale_h;
        if (scale > 256) {
            scale = 256;
        }
        lv_image_set_scale(preview_image_, scale);
    }

    preview_visible_ = true;
    if (gif_controller_) {
        gif_controller_->Stop();
    }
    if (clock_panel_ != nullptr) {
        lv_obj_add_flag(clock_panel_, LV_OBJ_FLAG_HIDDEN);
    }
    if (avatar_frame_ != nullptr) {
        lv_obj_add_flag(avatar_frame_, LV_OBJ_FLAG_HIDDEN);
    }
    if (avatar_hint_label_ != nullptr) {
        lv_obj_add_flag(avatar_hint_label_, LV_OBJ_FLAG_HIDDEN);
    }
    lv_obj_remove_flag(preview_image_, LV_OBJ_FLAG_HIDDEN);
    esp_timer_stop(preview_timer_);
    ESP_ERROR_CHECK(esp_timer_start_once(preview_timer_, PREVIEW_IMAGE_DURATION_MS * 1000));
}

void FreenoveLcdDisplay::SetTheme(Theme* theme) {
    if (theme == nullptr) {
        return;
    }
    DisplayLockGuard lock(this);
    auto* lvgl_theme = static_cast<LvglTheme*>(theme);

    ApplyFonts(lvgl_theme->text_font()->font(), lvgl_theme->icon_font()->font());
    Display::SetTheme(lvgl_theme);
    ApplyPalette();
}

void FreenoveLcdDisplay::SetHideSubtitle(bool hide) {
    DisplayLockGuard lock(this);
    hide_subtitle_ = hide;
    if (bottom_bar_ != nullptr) {
        const char* text =
            (chat_message_label_ != nullptr) ? lv_label_get_text(chat_message_label_) : nullptr;
        const bool show = (!hide && text != nullptr && text[0] != '\0');
        if (show) {
            lv_obj_remove_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(bottom_bar_, LV_OBJ_FLAG_HIDDEN);
        }
        UpdateStageLayout();
    }
}

void FreenoveLcdDisplay::UpdateStatusBar(bool update_all) {
    LvglDisplay::UpdateStatusBar(update_all);

    auto& board = Board::GetInstance();
    int level = 0;
    bool charging = false;
    bool discharging = false;
    const bool has_battery = board.GetBatteryLevel(level, charging, discharging);
    const auto state = Application::GetInstance().GetDeviceState();

    UpdateChipTemperature();
    MaybeStartWeatherSync(state);

    DisplayLockGuard lock(this);
    if (has_battery && battery_pct_label_ != nullptr &&
        (update_all || level != last_battery_level_)) {
        last_battery_level_ = level;
        char pct[12];
        snprintf(pct, sizeof(pct), "%d%%", level);
        SetLabelTextIfChanged(battery_pct_label_, pct);
    }

    UpdateXpBar(last_battery_level_, state);
    UpdateVisualState(state);
    UpdateStandbyClock(update_all);
}

void FreenoveLcdDisplay::SelectColorPreset(int preset_index, bool save_to_nvs) {
    if (preset_index < 0 || preset_index >= kColorPresetCount) {
        return;
    }
    color_preset_ = preset_index;
    if (save_to_nvs) {
        Settings settings("display", true);
        settings.SetInt("accent", color_preset_);
    }
    ApplyPalette();
}

void FreenoveLcdDisplay::RefreshSettingsValues() {
    auto& board = Board::GetInstance();
    if (auto* codec = board.GetAudioCodec(); codec != nullptr) {
        int vol = codec->output_volume();
        if (vol > 0) {
            last_nonzero_volume_ = vol;
        }
        if (vol_slider_ != nullptr) {
            lv_slider_set_value(vol_slider_, vol, LV_ANIM_OFF);
        }
        if (vol_value_label_ != nullptr) {
            char buf[12];
            snprintf(buf, sizeof(buf), "%d%%", vol);
            lv_label_set_text(vol_value_label_, buf);
        }
    }

    if (auto* backlight = board.GetBacklight(); backlight != nullptr) {
        int br = backlight->brightness();
        if (br < 10) {
            br = 10;
        }
        if (bright_slider_ != nullptr) {
            lv_slider_set_value(bright_slider_, br, LV_ANIM_OFF);
        }
        if (bright_value_label_ != nullptr) {
            char buf[12];
            snprintf(buf, sizeof(buf), "%d%%", br);
            lv_label_set_text(bright_value_label_, buf);
        }
    }

    if (dark_switch_ != nullptr) {
        if (IsDarkTheme()) {
            lv_obj_add_state(dark_switch_, LV_STATE_CHECKED);
        } else {
            lv_obj_remove_state(dark_switch_, LV_STATE_CHECKED);
        }
    }

    if (subtitle_switch_ != nullptr) {
        if (!hide_subtitle_) {
            lv_obj_add_state(subtitle_switch_, LV_STATE_CHECKED);
        } else {
            lv_obj_remove_state(subtitle_switch_, LV_STATE_CHECKED);
        }
    }

    if (device_info_label_ != nullptr) {
        auto& wifi = WifiManager::GetInstance();
        size_t free_kb = SystemInfo::GetFreeHeapSize() / 1024;
        char info[96];
        if (wifi.IsConnected()) {
            if (chip_temp_valid_ && FREENOVE_WEATHER_SHOW_CHIP_TEMP) {
                snprintf(info, sizeof(info), "%s | %s | %.0fC | %uKB", wifi.GetSsid().c_str(),
                         wifi.GetIpAddress().c_str(), static_cast<double>(chip_temp_c_),
                         static_cast<unsigned>(free_kb));
            } else {
                snprintf(info, sizeof(info), "%s | %s | %uKB", wifi.GetSsid().c_str(),
                         wifi.GetIpAddress().c_str(), static_cast<unsigned>(free_kb));
            }
        } else {
            auto ap_ssid = wifi.GetApSsid();
            snprintf(info, sizeof(info), "AP: %s (192.168.4.1) | %uKB",
                     ap_ssid.empty() ? "Xiaozhi" : ap_ssid.c_str(),
                     static_cast<unsigned>(free_kb));
        }
        lv_label_set_text(device_info_label_, info);
    }
}

void FreenoveLcdDisplay::OpenSettingsOverlay() {
    if (settings_overlay_ == nullptr) {
        return;
    }
    if (calendar_overlay_ != nullptr) {
        lv_obj_add_flag(calendar_overlay_, LV_OBJ_FLAG_HIDDEN);
    }
    RefreshSettingsValues();
    lv_obj_remove_flag(settings_overlay_, LV_OBJ_FLAG_HIDDEN);
}

void FreenoveLcdDisplay::CloseSettingsOverlay() {
    if (settings_overlay_ == nullptr) {
        return;
    }
    lv_obj_add_flag(settings_overlay_, LV_OBJ_FLAG_HIDDEN);
}

void FreenoveLcdDisplay::ToggleMute() {
    auto* codec = Board::GetInstance().GetAudioCodec();
    if (codec == nullptr) {
        return;
    }
    int current = codec->output_volume();
    if (current > 0) {
        last_nonzero_volume_ = current;
        codec->SetOutputVolume(0);
    } else {
        codec->SetOutputVolume(last_nonzero_volume_ > 0 ? last_nonzero_volume_ : 70);
    }
    UpdateStandbyClock(true);
}

// -----------------------------------------------------------------------------
// LVGL Event Callbacks
// -----------------------------------------------------------------------------

void FreenoveLcdDisplay::OnTalkClickCb(lv_event_t* e) {
    (void)e;
    Application::GetInstance().ToggleChatState();
}

void FreenoveLcdDisplay::OnTalkLongPressCb(lv_event_t* e) {
    (void)e;
    Application::GetInstance().StartListening();
}

void FreenoveLcdDisplay::OnCalendarClickCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self != nullptr) {
        self->OpenCalendarOverlay();
    }
}

void FreenoveLcdDisplay::OnCalendarCloseCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self != nullptr) {
        self->CloseCalendarOverlay();
    }
}

void FreenoveLcdDisplay::OnSettingsClickCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self != nullptr) {
        self->OpenSettingsOverlay();
    }
}

void FreenoveLcdDisplay::OnSettingsCloseCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self != nullptr) {
        self->CloseSettingsOverlay();
    }
}

void FreenoveLcdDisplay::OnVolumeSliderCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    auto* slider = static_cast<lv_obj_t*>(lv_event_get_target(e));
    if (self == nullptr || slider == nullptr) {
        return;
    }
    int val = lv_slider_get_value(slider);
    if (auto* codec = Board::GetInstance().GetAudioCodec(); codec != nullptr) {
        codec->SetOutputVolume(val);
    }
    if (val > 0) {
        self->last_nonzero_volume_ = val;
    }
    if (self->vol_value_label_ != nullptr) {
        char buf[12];
        snprintf(buf, sizeof(buf), "%d%%", val);
        lv_label_set_text(self->vol_value_label_, buf);
    }
    self->UpdateStandbyClock(true);
}

void FreenoveLcdDisplay::OnBrightnessSliderCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    auto* slider = static_cast<lv_obj_t*>(lv_event_get_target(e));
    if (self == nullptr || slider == nullptr) {
        return;
    }
    int val = lv_slider_get_value(slider);
    if (auto* backlight = Board::GetInstance().GetBacklight(); backlight != nullptr) {
        backlight->SetBrightness(static_cast<uint8_t>(val), true);
    }
    if (self->bright_value_label_ != nullptr) {
        char buf[12];
        snprintf(buf, sizeof(buf), "%d%%", val);
        lv_label_set_text(self->bright_value_label_, buf);
    }
}

void FreenoveLcdDisplay::OnColorSwatchClickCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    auto* target = static_cast<lv_obj_t*>(lv_event_get_target(e));
    if (self == nullptr || target == nullptr) {
        return;
    }
    int idx = static_cast<int>(reinterpret_cast<intptr_t>(lv_obj_get_user_data(target)));
    self->SelectColorPreset(idx, true);
}

void FreenoveLcdDisplay::OnDarkSwitchCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    auto* sw = static_cast<lv_obj_t*>(lv_event_get_target(e));
    if (self == nullptr || sw == nullptr) {
        return;
    }
    const bool want_dark = lv_obj_has_state(sw, LV_STATE_CHECKED);
    if (auto* next = LvglThemeManager::GetInstance().GetTheme(want_dark ? "dark" : "light");
        next != nullptr) {
        self->SetTheme(next);
    }
}

void FreenoveLcdDisplay::OnSubtitleSwitchCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    auto* sw = static_cast<lv_obj_t*>(lv_event_get_target(e));
    if (self == nullptr || sw == nullptr) {
        return;
    }
    const bool show_subtitles = lv_obj_has_state(sw, LV_STATE_CHECKED);
    self->SetHideSubtitle(!show_subtitles);
}

void FreenoveLcdDisplay::OnWifiConfigBtnCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self == nullptr) {
        return;
    }
    self->CloseSettingsOverlay();
    if (self->wifi_config_cb_) {
        auto cb = self->wifi_config_cb_;
        Application::GetInstance().Schedule([cb]() { cb(); });
    }
}

void FreenoveLcdDisplay::OnRebootBtnCb(lv_event_t* e) {
    auto* self = static_cast<FreenoveLcdDisplay*>(lv_event_get_user_data(e));
    if (self != nullptr) {
        self->CloseSettingsOverlay();
    }
    Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
}
