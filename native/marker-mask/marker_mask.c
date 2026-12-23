/* Movie Aspect Marker of the ILCE-7M4 (6.02 layout, appFw.so): darken the screen outside the marker.
 *
 * The marker view owns four filled rectangles for this marker. 8 and 9 are its lines across the screen,
 * 10 and 11 its lines from top to bottom. Sony's code shows one pair and hides the other. Instead of
 * hiding that pair it now calls this helper, which lays the pair over the two areas outside the marker. */
#include <stdint.h>

typedef struct { int32_t x, y, w, h; } screen_rect;

enum { SCREEN_W = 640, SCREEN_H = 480, LEVELS = 16, LEFT_AND_RIGHT = 8 };

#pragma GCC visibility push(hidden)
/* color 0 and 1 are the two line colors, any larger number is a color id */
extern void existing_set_fill(void *view, int32_t child, int32_t visible, const screen_rect *r, uint32_t color);
extern const uint32_t existing_mask_colors[LEVELS]; /* black, from clear (0) to solid (15) */
extern const uint32_t existing_mask_level;          /* menu value */
#pragma GCC visibility pop

/* picture: the area the marker was computed for. second_line_end: first position behind the right or
 * lower line. pair: the hidden pair, 8 for the areas left and right, 10 for those above and below. */
void marker_mask(void *view, const screen_rect *picture, int32_t second_line_end, int32_t pair) {
    const int sideways = pair == LEFT_AND_RIGHT;
    const uint32_t level = existing_mask_level;
    /* Level 0, an unknown level and an empty picture leave the pair hidden, as in stock */
    const int dark = level - 1 < LEVELS - 1 && picture->w > 0 && picture->h > 0;
    int32_t from = 0;
    int32_t to = (sideways ? 2 * picture->x + picture->w : 2 * picture->y + picture->h) - second_line_end;
    for (int32_t i = 0; i < 2; i++) {
        const int visible = dark && from < to;
        screen_rect r = {0, 0, 0, 0};
        if (visible && sideways) r = (screen_rect){from, 0, to - from, SCREEN_H};
        else if (visible) r = (screen_rect){0, from, SCREEN_W, to - from};
        existing_set_fill(view, pair + i, visible, &r, visible ? existing_mask_colors[level] : 0);
        from = second_line_end;
        to = sideways ? SCREEN_W : SCREEN_H;
    }
}
