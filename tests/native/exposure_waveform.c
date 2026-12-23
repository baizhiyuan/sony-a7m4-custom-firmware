/*
 * Runs both halves of the exposure waveform on a PC: the screen half (wfm2_ap.c) reports how the screen is turned,
 * the metering half (wfm2_cp.c) builds the frame, and the frame is checked. All metering values are made up.
 * The metering half reads fixed camera addresses, so this needs x86-64 Linux, where they can be mapped.
 * Usage: exposure_waveform <name of one check>
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#define const /* The screen half only reads the camera settings; the checks have to set them. */
#include "wfm2_ap.c"
#undef const

void wfm2_cp_on_opd_publish(const uint8_t *controller);
uint32_t wfm2_cp_on_orient_msg(const uint8_t *message, uint32_t source);
void wfm2_cp_pack_notify(const uint16_t *histogram, uint8_t *packet);

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "line %d: %s\n", __LINE__, #x); return 1; } } while (0)
#define CAMERA32(address) (*(volatile uint32_t *)(uintptr_t)(address))
#define CAMERA16(address) (*(volatile uint16_t *)(uintptr_t)(address))
#define CAMERA_FIRST 0x00110000u
#define CAMERA_BYTES 0x01c00000u
#define GRID         0x01000000u /* Unused by the waveform code. */
#define MESSAGE_SIZE 0x00acc73du
#define ZONES_X 48u
#define ZONES_Y 30u
#define MIDTONE 300u
#define SELFIE  4u /* Value of the camera setting while the screen faces forward. */
#define VIEWFINDER  0u /* Values of the camera setting for the display in use. */
#define REAR_SCREEN 1u
#define HDMI_ONLY   2u

/* Camera functions used by the screen half. Only the message to the metering half matters here. */
volatile uint32_t wfm2_native_081b_val, wfm2_native_direction_val, wfm2_native_mapping_val, wfm2_native_display_output_val = REAR_SCREEN;
static uint8_t message[WFM2_IPC_ORIENT_LEN];
static uint32_t message_source;
int ap_plt_osal_alloc(uint32_t queue, void **out, uint32_t size, uint32_t flags) {
    (void)queue; (void)flags; *out = message; return size == sizeof message ? 0 : -1;
}
void ap_plt_osal_set_src(void *msg, uint32_t source) { (void)msg; message_source = source; }
int ap_plt_osal_send(uint32_t queue, void *msg) { (void)queue; return wfm2_cp_on_orient_msg(msg, message_source) == 1u ? 0 : -1; }
int ap_plt_osal_free(uint32_t queue, void *msg) { (void)queue; (void)msg; return 0; }
void *ap_plt_memcpy(void *to, void *from, size_t size) { return memcpy(to, from, size); }
void ap_plt_init_sprite(void *widget, void *sprite, uint16_t count) { (void)widget; (void)sprite; (void)count; }
void ap_plt_vec2_init(struct ux_vec2 *out, float x, float y) { out->x = x; out->y = y; }
void ap_plt_set_rect_pos(void *sprite, uint16_t i, struct ux_vec2 *at) { (void)sprite; (void)i; (void)at; }
void ap_plt_set_rect_size(void *sprite, uint16_t i, float w, float h) { (void)sprite; (void)i; (void)w; (void)h; }
void ap_plt_ccolor_init(struct stella_ccolor *out, uint8_t r, uint8_t g, uint8_t b, uint8_t a) { (void)out; (void)r; (void)g; (void)b; (void)a; }
void ap_plt_set_rect_color(void *sprite, uint16_t i, struct stella_ccolor *color) { (void)sprite; (void)i; (void)color; }
void wfm2_native_setup_trampoline(uint8_t *data) { (void)data; }
void wfm2_native_update_trampoline(uint8_t *data) { (void)data; }

static uint8_t controller[0x188] __attribute__((aligned(8)));
static uint8_t metering[0x24] __attribute__((aligned(8)));
static uint16_t *zones;

static int start_camera(void) {
    void *first = (void *)(uintptr_t)CAMERA_FIRST;
    uint8_t *size_function = (uint8_t *)(uintptr_t)MESSAGE_SIZE;
    static const uint8_t return_12[] = {0xb8, WFM2_IPC_ORIENT_LEN, 0, 0, 0, 0xc3}; /* mov eax, 12; ret */
    if (mmap(first, CAMERA_BYTES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) != first) {
        return -1;
    }
    memcpy(size_function, return_12, sizeof return_12);
    if (mprotect((void *)((uintptr_t)size_function & ~(uintptr_t)0xfff), 0x1000, PROT_READ | PROT_EXEC) != 0) {
        return -1;
    }
    CAMERA32(0x01451ac8u) = 2u;      /* metering runs */
    CAMERA32(0x01c61670u) = 1u;      /* live view histogram is on */
    CAMERA16(0x01a0c4c2u) = 113u;    /* nominal scale */
    CAMERA32(0x010fe678u) = 2u;      /* 3:2 */
    CAMERA32(0x011d12acu) = 1u << 8; /* still image live view */
    zones = (uint16_t *)(uintptr_t)GRID;
    ((uint32_t *)metering)[0] = GRID;
    ((uint32_t *)metering)[1] = 8u; /* upper half of the 64-bit address */
    ((uint16_t *)metering)[6] = ZONES_X;
    ((uint16_t *)metering)[7] = ZONES_Y;
    *(uint8_t **)(controller + 0x180) = metering;
    return 0;
}

static void fill(uint16_t value) {
    for (uint32_t i = 0; i < ZONES_X * ZONES_Y; ++i) {
        zones[i] = value;
    }
}

static struct wfm2_wire_frame frame(uint32_t direction, uint32_t screen) {
    static uint8_t packet[0x10a + WFM2_NOTIFY_AUX_CAP] __attribute__((aligned(4)));
    static const uint16_t histogram[128];
    struct wfm2_wire_frame result;
    wfm2_native_direction_val = direction;
    wfm2_native_mapping_val = screen;
    wfm2_sync_orient_if_needed(wfm2_current_screen_orient(), 0u);
    wfm2_cp_on_opd_publish(controller);
    wfm2_cp_pack_notify(histogram, packet);
    memcpy(&result, packet + 0x10a, sizeof result);
    return result;
}

static uint32_t dots(const struct wfm2_wire_frame *f, uint32_t column) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < WFM2_COL_BYTES; ++i) {
        count += (uint32_t)__builtin_popcount(f->col_stream[column][i]);
    }
    return count;
}

/* Dots in the upper part of one column. The stream holds one 0 bit for every step up and one 1 bit for every dot. */
static uint32_t bright_dots(const struct wfm2_wire_frame *f, uint32_t column) {
    uint32_t level = 0, count = 0;
    for (uint32_t bit = 0; bit < WFM2_COL_BYTES * 8u; ++bit) {
        if ((f->col_stream[column][bit >> 3] >> (bit & 7u)) & 1u) {
            count += level >= 50u;
        } else {
            ++level;
        }
    }
    return count;
}

static int same_waveform(const struct wfm2_wire_frame *a, const struct wfm2_wire_frame *b) {
    return memcmp(a->clip_mask, b->clip_mask, sizeof a->clip_mask) == 0
        && memcmp(a->crush_mask, b->crush_mask, sizeof a->crush_mask) == 0
        && memcmp(a->col_stream, b->col_stream, sizeof a->col_stream) == 0;
}

/* The only column with an overexposure mark: -1 for no mark, -2 for several. */
static int marked_column(struct wfm2_wire_frame f) {
    int found = -1;
    for (uint32_t c = 0; c < WFM2_COLS; ++c) {
        if (wfm2_mask_bit(f.clip_mask, c)) {
            found = found == -1 ? (int)c : -2;
        }
    }
    return found;
}

static void overexpose_column(uint32_t x) {
    for (uint32_t y = 0; y < ZONES_Y; ++y) {
        zones[y * ZONES_X + x] = 4095u;
    }
}

static void overexpose_row(uint32_t y) {
    for (uint32_t x = 0; x < ZONES_X; ++x) {
        zones[y * ZONES_X + x] = 4095u;
    }
}

/* Dark on the left, bright on the right. */
static void fill_slope(void) {
    for (uint32_t y = 0; y < ZONES_Y; ++y) {
        for (uint32_t x = 0; x < ZONES_X; ++x) {
            zones[y * ZONES_X + x] = (uint16_t)(x < 4u ? 0u : x > 42u ? 4095u : 20u * x + 7u * y);
        }
    }
}

/* Left on the screen is left in the waveform, for every way to hold the camera. */
static int waveform_runs_like_the_picture(void) {
    fill(MIDTONE);
    overexpose_column(5u);
    CHECK(marked_column(frame(0u, 0u)) == 5);
    CHECK(marked_column(frame(0u, SELFIE)) == 42);
    fill(MIDTONE);
    overexpose_row(0u);
    CHECK(marked_column(frame(1u, 0u)) == 47);
    CHECK(marked_column(frame(2u, 0u)) == 0);
    return 0;
}

/* The rear screen shows a mirror image while it faces forward, so the waveform has to be mirrored too. */
static int selfie_landscape_is_mirrored(void) {
    fill_slope();
    struct wfm2_wire_frame normal = frame(0u, 0u), selfie = frame(0u, SELFIE);
    CHECK(wfm2_wire_valid(&normal) && wfm2_wire_valid(&selfie));
    for (uint32_t c = 0; c < WFM2_COLS; ++c) {
        uint32_t other = WFM2_COLS - 1u - c;
        CHECK(memcmp(selfie.col_stream[c], normal.col_stream[other], WFM2_COL_BYTES) == 0);
        CHECK(wfm2_mask_bit(selfie.clip_mask, c) == wfm2_mask_bit(normal.clip_mask, other));
        CHECK(wfm2_mask_bit(selfie.crush_mask, c) == wfm2_mask_bit(normal.crush_mask, other));
    }
    CHECK(selfie.peak_ire == normal.peak_ire && selfie.floor_ire == normal.floor_ire && selfie.flags == normal.flags);
    return 0;
}

/* The camera mirrors the rear screen only. In the viewfinder and on HDMI the picture stays as it is. */
static int viewfinder_and_hdmi_are_not_mirrored(void) {
    fill_slope();
    struct wfm2_wire_frame normal = frame(0u, 0u);
    for (uint32_t other = 1; other < SELFIE; ++other) {
        struct wfm2_wire_frame rear = frame(0u, other);
        CHECK(same_waveform(&rear, &normal));
    }
    wfm2_native_display_output_val = VIEWFINDER;
    struct wfm2_wire_frame finder = frame(0u, SELFIE);
    wfm2_native_display_output_val = HDMI_ONLY;
    struct wfm2_wire_frame hdmi = frame(0u, SELFIE);
    CHECK(same_waveform(&finder, &normal));
    CHECK(same_waveform(&hdmi, &normal));
    return 0;
}

/* Turning the screen forward swaps the two portrait directions. */
static int selfie_portrait_swaps_the_directions(void) {
    fill(MIDTONE);
    overexpose_row(0u);
    struct wfm2_wire_frame a = frame(1u, SELFIE), b = frame(2u, 0u), c = frame(2u, SELFIE), d = frame(1u, 0u);
    CHECK(memcmp(a.col_stream, b.col_stream, sizeof a.col_stream) == 0);
    CHECK(memcmp(c.col_stream, d.col_stream, sizeof c.col_stream) == 0);
    CHECK(memcmp(a.col_stream, c.col_stream, sizeof a.col_stream) != 0);
    return 0;
}

/* A bright or dark strip across the whole picture must be marked, wherever it is. */
static int portrait_marks_every_strip(void) {
    static const uint8_t all[WFM2_MASK_BYTES] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    for (uint32_t strip = 0; strip < ZONES_X; ++strip) {
        for (uint32_t bright = 0; bright < 2u; ++bright) {
            fill(MIDTONE);
            for (uint32_t y = 0; y < ZONES_Y; ++y) {
                zones[y * ZONES_X + strip] = bright ? 4095u : 0u;
            }
            struct wfm2_wire_frame f = frame(1u, 0u);
            CHECK(memcmp(bright ? f.clip_mask : f.crush_mask, all, sizeof all) == 0);
            CHECK(bright ? f.peak_ire == 100u : f.floor_ire == 0u);
            CHECK((f.flags & (WFM2_FLAG_CLIP_HI | WFM2_FLAG_CRUSH_LO)) == (bright ? WFM2_FLAG_CLIP_HI : WFM2_FLAG_CRUSH_LO));
        }
    }
    return 0;
}

/* 48 columns show 30 rows of zones, so most columns lie between two rows. A bright row must be marked all the same. */
static int portrait_marks_every_row(void) {
    static const uint8_t none[WFM2_MASK_BYTES];
    for (uint32_t y = 0; y < ZONES_Y; ++y) {
        fill(MIDTONE);
        overexpose_row(y);
        struct wfm2_wire_frame f = frame(1u, 0u);
        CHECK(memcmp(f.clip_mask, none, sizeof none) != 0);
    }
    return 0;
}

/* Parts of the sensor outside the chosen aspect ratio must not change the waveform. 4:3 uses the zone columns 3 to 44. */
static int cropped_zones_do_not_count(void) {
    CAMERA32(0x010fe678u) = 1u; /* 4:3 */
    fill(MIDTONE);
    struct wfm2_wire_frame expected[2] = {frame(0u, 0u), frame(1u, 0u)};
    CHECK(expected[0].aspect_id == WFM2_ASPECT_4_3);
    for (uint32_t x = 0; x < 3u; ++x) {
        overexpose_column(x);
        overexpose_column(ZONES_X - 1u - x);
    }
    struct wfm2_wire_frame landscape = frame(0u, 0u), selfie = frame(0u, SELFIE), cw = frame(1u, 0u), ccw = frame(2u, 0u);
    CHECK(same_waveform(&landscape, &expected[0]) && same_waveform(&selfie, &expected[0]));
    CHECK(same_waveform(&cw, &expected[1]) && same_waveform(&ccw, &expected[1]));
    overexpose_column(3u);
    CHECK(marked_column(frame(0u, 0u)) == 0);
    return 0;
}

/* The dots come from the whole height of the picture: 18 of the 48 zones are bright, so 11 of the 30 dots are. */
static int portrait_dots_cover_the_whole_picture(void) {
    fill(MIDTONE);
    for (uint32_t x = 30u; x < ZONES_X; ++x) {
        for (uint32_t y = 0; y < ZONES_Y; ++y) {
            zones[y * ZONES_X + x] = 2500u;
        }
    }
    struct wfm2_wire_frame f = frame(1u, 0u);
    for (uint32_t c = 0; c < WFM2_COLS; ++c) {
        CHECK(bright_dots(&f, c) == 11u);
    }
    return 0;
}

/* The screen has room for WFM2_MAX_ROWS dots in one column. */
static int portrait_draws_30_dots_per_column(void) {
    fill(MIDTONE);
    struct wfm2_wire_frame f = frame(1u, 0u);
    CHECK(wfm2_wire_valid(&f) && f.active_rows == WFM2_MAX_ROWS);
    for (uint32_t c = 0; c < WFM2_COLS; ++c) {
        CHECK(dots(&f, c) == WFM2_MAX_ROWS);
    }
    return 0;
}

int main(int argc, char **argv) {
    static const struct { const char *name; int (*run)(void); } checks[] = {
        {"waveform_runs_like_the_picture", waveform_runs_like_the_picture},
        {"selfie_landscape_is_mirrored", selfie_landscape_is_mirrored},
        {"viewfinder_and_hdmi_are_not_mirrored", viewfinder_and_hdmi_are_not_mirrored},
        {"selfie_portrait_swaps_the_directions", selfie_portrait_swaps_the_directions},
        {"portrait_marks_every_strip", portrait_marks_every_strip},
        {"portrait_marks_every_row", portrait_marks_every_row},
        {"cropped_zones_do_not_count", cropped_zones_do_not_count},
        {"portrait_dots_cover_the_whole_picture", portrait_dots_cover_the_whole_picture},
        {"portrait_draws_30_dots_per_column", portrait_draws_30_dots_per_column},
    };
    if (argc != 2 || start_camera() != 0) {
        fprintf(stderr, "cannot start: one check name is needed, and the camera addresses must be free\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof checks / sizeof checks[0]; ++i) {
        if (strcmp(argv[1], checks[i].name) == 0) {
            return checks[i].run();
        }
    }
    fprintf(stderr, "unknown check: %s\n", argv[1]);
    return 2;
}
