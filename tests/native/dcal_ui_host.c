/* A small stand-in for the camera around ap_dcal_ui.c, so that the LCD calibration screen can be drawn and
 * operated on a computer. Nothing here comes from Sony's software; only the calls the screen makes are answered. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define __asm__ /* memory barriers and cache flushes have no meaning here */
#define volatile(...)
#include "../../native/display-color-calibration/ap_dcal_ui.c"
#undef volatile
#undef __asm__

typedef struct { int16_t rect[4]; uint32_t fmt; uint64_t size; uint8_t *bits; int32_t locks; } bmp_t;

static bmp_t bmp[2];
static uint32_t shown;                                    /* index of the bitmap on the display */
static uint32_t mode, language;
static uint64_t manager[0x480 / 8], engine[0x340 / 8];    /* Sony's screen manager and graphics engine */
static uint32_t row[0x60 / 4], row_calls;                /* Sony's switch for the values drawn by the camera processor */
static int32_t (*present_hook)(void *, void *);
static uint32_t hud, frames, pushes, last_event, live_posts, saves;
static dcal_file_t loaded, card;                         /* the stored profile and the one on the memory card */
static uint32_t probes;
volatile uint32_t dcal_ui_draw_state_var;

const volatile uint32_t *native_mode(void) { return &mode; }
const volatile uint32_t *native_language_get(void) { return &language; }
void *dcal_ui_gfxeng_plt(void) { return engine; }
int32_t dcal_ui_bmp_get_rect_plt(void *b, const int16_t **r) { *r = ((bmp_t *)b)->rect; return 0; }
int32_t dcal_ui_bmp_get_fmt_plt(void *b, uint32_t *f) { *f = ((bmp_t *)b)->fmt; return 0; }
int32_t dcal_ui_bmp_get_size_plt(void *b, uint64_t *s) { *s = ((bmp_t *)b)->size; return 0; }
int32_t dcal_ui_bmp_wlock_plt(void *b, int32_t t, void **bits) { (void)t; ((bmp_t *)b)->locks++; *bits = ((bmp_t *)b)->bits; return 0; }
int32_t dcal_ui_bmp_wunlock_plt(void *b) { ((bmp_t *)b)->locks--; return 0; }
int32_t dcal_ui_bmp_rlock_plt(void *b, int32_t t, void **bits) { return dcal_ui_bmp_wlock_plt(b, t, bits); }
int32_t dcal_ui_bmp_runlock_plt(void *b) { return dcal_ui_bmp_wunlock_plt(b); }
void dcal_ui_post_mouse_move_plt(void *w, uint32_t i, int32_t x, int32_t y, const void *m) { (void)w; (void)i; (void)x; (void)y; (void)m; }
void dcal_ui_post_mouse_press_plt(void *w, uint32_t i, uint32_t b, const void *m) { (void)w; (void)i; (void)b; (void)m; }
void dcal_ui_post_mouse_rel_plt(void *w, uint32_t i, uint32_t b, const void *m) { (void)w; (void)i; (void)b; (void)m; }
void dcal_ui_post_touch_orig(void *s, void *a) { (void)s; (void)a; }
uint32_t dcal_ui_dispatch_event_orig(void *s, void *ev, uint32_t a, uint32_t b) { (void)s; (void)b; last_event = ((uint32_t *)ev)[2]; return a; }
void *dcal_ui_cp_values_orig(void) { return row; }
void dcal_ui_cp_values_hide_orig(void *r, uint32_t m) { ((uint32_t *)r)[0x50 / 4] = m; row_calls++; }
void ap_dcal_stage0_enable(void) {}
int ap_dcal_bridge_get_loaded(dcal_file_t *f) { *f = loaded; return loaded.magic != 0u; }
uint32_t ap_dcal_bridge_sd_probe_seq(void) { return probes; }
void ap_dcal_bridge_request_sd_probe(void) { probes++; }
int ap_dcal_bridge_get_sd_profile(dcal_file_t *f, uint32_t *seq, uint32_t *import) { *f = card; *seq = probes; *import = 0u; return card.magic != 0u; }
uint32_t ap_dcal_bridge_post_live(const dcal_file_t *f, uint32_t d) { (void)f; (void)d; return ++live_posts; }
uint32_t ap_dcal_bridge_post_save(const dcal_file_t *f) { loaded = *f; return ++saves; }
uint32_t ap_dcal_bridge_post_reset(void) { memset(&loaded, 0, sizeof(loaded)); return 0u; }

int32_t dcal_ui_reg_draw_comp_plt(int32_t (*cb)(void *, void *), uint64_t magic) {
    if (magic == DCAL_PRE_PRESENT_MAGIC) { present_hook = cb; return 0; }
    bmp_t *on = &bmp[shown], *off = &bmp[shown ^ 1u];
    if (!present_hook || present_hook(off, on) != 0) return -1;
    shown ^= 1u; pushes++;
    return present_hook(off, 0); /* Sony's present calls the hook once more */
}

/* Sony paints its own icons into the hidden bitmap and shows it */
int32_t dcal_ui_draw_fb_plt(void *g) {
    (void)g;
    bmp_t *off = &bmp[shown ^ 1u];
    memset(off->bits, (int)hud, off->size);
    if (present_hook) (void)present_hook(off, 0);
    shown ^= 1u; frames++; dcal_ui_draw_state_var = 3u;
    return 0;
}

/* ---- called by the tests ---- */
void host_start(uint8_t *a, uint8_t *b, int32_t w, int32_t h, uint32_t fmt, uint32_t start_mode, uint32_t lang) {
    memset(&g_ui, 0, sizeof(g_ui)); memset(manager, 0, sizeof(manager)); memset(row, 0, sizeof(row)); memset(&loaded, 0, sizeof(loaded)); memset(&card, 0, sizeof(card));
    for (int i = 0; i < 2; i++) bmp[i] = (bmp_t){ { 0, 0, (int16_t)w, (int16_t)h }, fmt, (uint64_t)w * (uint64_t)h * (fmt == 2u ? 4u : 2u), i ? b : a, 0 };
    shown = 0; mode = start_mode; language = lang; present_hook = 0; hud = 0;
    probes = row_calls = frames = pushes = last_event = live_posts = saves = 0;
}
void host_frame(void) { (void)port_dcal_ui_draw_fb(engine); }
uint32_t host_key(uint32_t id) { uint32_t ev[94] = { 0 }; ev[2] = id; last_event = 0; return port_dcal_ui_dispatch_event(manager, ev, 1u, 0u); }
void host_touch(int32_t x, int32_t y) { port_dcal_ui_post_mouse_move(0, 1, x, y, 0); port_dcal_ui_post_mouse_press(0, 1, 1, 0); }
void host_drag(int32_t x, int32_t y) { port_dcal_ui_post_mouse_move(0, 1, x, y, 0); }
void host_release(void) { port_dcal_ui_post_mouse_rel(0, 1, 1, 0); }
void host_set_mode(uint32_t m) { mode = m; }
void host_set_hud(uint32_t value) { hud = value; }
void host_menu(uint32_t screen_id) { manager[0x398 / 8] = screen_id ? 1u : 0u; ((uint32_t *)manager)[0x3b8 / 4] = screen_id; }
void host_sony_sets_row(uint32_t m) { row[0x50 / 4] = m; }
uint32_t host_row_mode(void) { return row[0x50 / 4]; }
uint32_t host_row_calls(void) { return row_calls; }
uint32_t host_shown(void) { return shown; }
int32_t host_locks(void) { return bmp[0].locks | bmp[1].locks; }
uint32_t host_last_event(void) { return last_event; }
int32_t host_value(int32_t i) { return g_ui.val[i]; }
int32_t host_selected(void) { return g_ui.param_sel; }
uint32_t host_flag(int32_t what) { return what == 0 ? g_ui.open : what == 1 ? g_ui.drawer_open : what == 2 ? g_ui.bypass : what == 3 ? g_ui.hold_bypass : what == 4 ? g_ui.preset_idx : what == 5 ? g_ui.peeking : g_ui.focus_zone; }
void host_set(int32_t i, int32_t v) { g_ui.val[i] = v; }
void host_choose(uint32_t preset, uint32_t drawer) { g_ui.preset_idx = preset; g_ui.drawer_open = drawer; }
void host_import(void) { loaded.reserved[2] &= ~(uint32_t)DCAL_UI_FLAG_PROFILE_MOD; card = loaded; } /* as if the stored profile came from the memory card */
uint32_t host_has_letter(uint32_t code) { return dcal_find_glyph((uint16_t)code) != 0; }
void host_letter(int32_t x, int32_t y) {
    bmp_t *b = &bmp[0];
    const fb_ctx_t fb = { .bits = b->bits, .w = b->rect[2], .h = b->rect[3], .stride = (int32_t)(b->size / (uint64_t)b->rect[3]), .fmt = b->fmt };
    fb_draw_utf8(&fb, x, y, "D", INK_WHITE);
}
