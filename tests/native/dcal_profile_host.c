/* Runs the real camera side of the LCD calibration (screen and bridge) on a computer. This file plays the camera
 * around it: a folder stands for the memory cards and /setting, and `cp` keeps what the camera processor was sent.
 * Nothing here comes from Sony's software. */
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

/* "A:/x" is <folder>/A/x and "/setting/x" is <folder>/setting/x. Two buffers, because a rename needs two paths. */
static char folder[256];
static const char *at(const char *path) {
    static char full[2][512];
    static unsigned turn;
    char *out = full[turn++ & 1u];
    if (path[1] == ':') snprintf(out, sizeof(full[0]), "%s/%c%s", folder, path[0], path + 2);
    else snprintf(out, sizeof(full[0]), "%s%s", folder, path);
    return out;
}

#define OG_HOST
#define openat(directory, path, flags, mode) open(at(path), flags, mode)
#define renameat(directory, from, other, to) rename(at(from), at(to))
#define unlinkat(directory, path, flags) unlink(at(path))
#define __asm__ /* memory barriers and cache flushes have no meaning here */
#define volatile(...)
#include "../../native/display-color-calibration/ap_dcal_bridge.c"
#include "../../native/display-color-calibration/ap_dcal_ui.c"
#undef volatile
#undef __asm__

/* ---- memory card ---- */
int32_t fsys_open_plt(const char *path, void **handle, uint32_t mode) { (void)mode; *handle = fopen(at(path), "rb"); return *handle ? 0 : -1; }
int32_t fsys_read_plt(void *handle, void *buffer, uint32_t bytes) { return (int32_t)fread(buffer, 1, bytes, handle); }
int32_t fsys_close_plt(void *handle) { return fclose(handle); }
int32_t fsys_remove_plt(const char *path) { return remove(at(path)); }
int32_t fsys_rename_plt(const char *from, const char *to) { return rename(at(from), at(to)); }

/* ---- camera processor ---- */
static dcal_profile_t cp;
static uint32_t cp_answers, cp_applied;
uintptr_t previous_cp_movie_format(uintptr_t where, const void *in, uintptr_t in_bytes, uintptr_t command, void *out, uintptr_t out_bytes) {
    (void)where; (void)in_bytes; (void)command; (void)out_bytes;
    if (!cp_answers) return 0u;
    uint32_t arg = dcal_rd32((const uint8_t *)in + 12), value = DCAL_STATUS_OK;
    switch (((const uint8_t *)in)[11]) {
    case DCAL_OP_SET_FLAGS: cp.flags = arg & 0x3Fu; break;
    case DCAL_OP_SET_GAIN: cp.gain_q8[(arg >> 16) & 3u] = (uint16_t)arg; break;
    case DCAL_OP_SET_MTX2: cp.mtx2[(arg >> 16) & 15u] = (int16_t)arg; break;
    case DCAL_OP_SET_GAMMA_PAIR: {
        uint32_t channel = (arg >> 28) & 3u, i = (arg >> 22) & 63u;
        cp.gamma[channel][i] = (uint16_t)((arg >> 11) & 0x7FFu);
        if (i + 1u < 49u) cp.gamma[channel][i + 1u] = (uint16_t)(arg & 0x7FFu);
        break;
    }
    case DCAL_OP_COMMIT: cp_applied++; break;
    case DCAL_OP_GET_STATUS: value = cp_applied; break;
    case DCAL_OP_RESET_PROFILE: memset(&cp, 0, sizeof(cp)); break;
    default: value = DCAL_STATUS_ERR; break;
    }
    dcal_wr32(out, 0x40000001u);
    memcpy((uint8_t *)out + 4, (const uint8_t *)in + 4, 4);
    dcal_wr32((uint8_t *)out + 8, value);
    return 0u;
}

/* ---- the screen draws nothing here ---- */
static uint32_t mode = 4u, language = 25u;
volatile uint32_t dcal_ui_draw_state_var;
const volatile uint32_t *native_mode(void) { return &mode; }
const volatile uint32_t *native_language_get(void) { return &language; }
void *dcal_ui_gfxeng_plt(void) { return 0; }
int32_t dcal_ui_draw_fb_plt(void *g) { (void)g; return 0; }
int32_t dcal_ui_reg_draw_comp_plt(int32_t (*callback)(void *, void *), uint64_t magic) { (void)callback; (void)magic; return 0; }
int32_t dcal_ui_bmp_get_rect_plt(void *b, const int16_t **r) { (void)b; (void)r; return -1; }
int32_t dcal_ui_bmp_get_fmt_plt(void *b, uint32_t *f) { (void)b; (void)f; return -1; }
int32_t dcal_ui_bmp_get_size_plt(void *b, uint64_t *s) { (void)b; (void)s; return -1; }
int32_t dcal_ui_bmp_wlock_plt(void *b, int32_t t, void **bits) { (void)b; (void)t; (void)bits; return -1; }
int32_t dcal_ui_bmp_wunlock_plt(void *b) { (void)b; return 0; }
int32_t dcal_ui_bmp_rlock_plt(void *b, int32_t t, void **bits) { (void)b; (void)t; (void)bits; return -1; }
int32_t dcal_ui_bmp_runlock_plt(void *b) { (void)b; return 0; }
void dcal_ui_post_mouse_move_plt(void *w, uint32_t i, int32_t x, int32_t y, const void *m) { (void)w; (void)i; (void)x; (void)y; (void)m; }
void dcal_ui_post_mouse_press_plt(void *w, uint32_t i, uint32_t b, const void *m) { (void)w; (void)i; (void)b; (void)m; }
void dcal_ui_post_mouse_rel_plt(void *w, uint32_t i, uint32_t b, const void *m) { (void)w; (void)i; (void)b; (void)m; }
void dcal_ui_post_touch_orig(void *s, void *a) { (void)s; (void)a; }
void *dcal_ui_cp_values_orig(void) { return 0; } /* these two are for a screen that hides Sony's exposure values */
void dcal_ui_cp_values_hide_orig(void *values, uint32_t hidden) { (void)values; (void)hidden; }
uint32_t dcal_ui_dispatch_event_orig(void *s, void *event, uint32_t a, uint32_t b) { (void)s; (void)event; (void)b; return a; }

/* ---- called by the tests ---- */
void host_wait(uint32_t ticks) { while (ticks--) ap_dcal_stage0_poll(); } /* 50 ticks are one second */
void host_boot(const char *path) {
    snprintf(folder, sizeof(folder), "%s", path);
    cp_answers = 1u;
    ap_dcal_stage0_enable();
    ap_dcal_on_cp_ready();
}
void host_sleep_and_wake(void) { /* the camera processor forgets the profile while the camera sleeps */
    memset(&cp, 0, sizeof(cp));
    cp_applied = 0u;
    ap_dcal_on_power_on();
    ap_dcal_on_cp_ready();
}
void host_cp_answers(uint32_t yes) { cp_answers = yes; }
void host_cp(dcal_profile_t *out) { *out = cp; }
void host_open(void) { ui_open_overlay(); }
void host_touch(int32_t x, int32_t y) { port_dcal_ui_post_mouse_move(0, 1u, x, y, 0); port_dcal_ui_post_mouse_press(0, 1u, 1u, 0); }
void host_release(void) { port_dcal_ui_post_mouse_rel(0, 1u, 1u, 0); }
void host_adjust(int32_t parameter, int32_t value) { ui_adjust_param(parameter, value); }
void host_preset(uint32_t index) { ui_apply_preset(index); }
void host_reset(void) { ui_trigger_reset(); }
int32_t host_value(int32_t parameter) { return g_ui.val[parameter]; }
uint32_t host_switched_off(void) { return g_ui.bypass; }
