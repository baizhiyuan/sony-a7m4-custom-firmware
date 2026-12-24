/* GPL-3.0 / Apache-2.0. Events for the custom Creative Look pages (0xD9 list, 0xDA edit).
 *
 * process_event (0x01F0581C) hands an event to the open page and drops it when the page answers 0. The custom pages answer 0
 * to everything they do not use, so work that has nothing to do with looks is lost while one of them is open:
 *   0x010001E9              end of the change to photo mode: gives the shutter back, neither focus nor photos without it
 *   0x01000145, 0x01000146  card mounted: the same
 *   0x01000208              cards read: no photos without it
 *   0x01000000 - 0x01000007 card inserted or removed
 *   0x0218xxxx              a held key is released: AF-ON, AEL or focus hold stay on
 *   0x0209, 0x0211, 0x0219  a zoom control of a power zoom lens is released: the zoom does not get the order to stop
 *   0x0224xxxx              mode dial and switches: the camera stays in the old mode
 *   0x04xxxxxx              remote control
 *
 * Sony's own look pages pass these events on. The function below gives an event that a custom page did not use to the event
 * function of Sony's page, which the custom page has replaced. */
#include <stdint.h>

typedef int32_t look_page_event_fn(void *controller, const void *message, uint32_t event);

/* Event functions of Sony's pages 0xD9 and 0xDA */
#pragma GCC visibility push(hidden)
extern look_page_event_fn stock_look_page_event, stock_look_edit_page_event;
#pragma GCC visibility pop

enum {
    LOOK_PAGE = 0xD9u,
    LOOK_EDIT_PAGE = 0xDAu,
    MESSAGE_EVENT = 2,       /* u32 index of the event in the message */
    EVENT_FUNCTION = 2,      /* index in the function table of a page */
};

/* Is the event about the state of the camera and not a key for the list? */
static int is_for_sony(uint32_t event)
{
    uint32_t number = event & 0xFFFFu;

    switch (event >> 24) {
    case 0x01u:                       /* camera notice */
    case 0x04u:                       /* remote control */
        return 1;
    case 0x02u:                       /* keys and sensors */
        break;
    default:                          /* touches, widgets */
        return 0;
    }
    switch (event >> 16 & 0xFFu) {
    case 0x07u:                       /* shutter button fully pressed */
    case 0x09u: case 0x0Au: case 0x0Bu:
    case 0x0Cu: case 0x11u: case 0x19u: /* power zoom: lever and ring of the lens, remote controls, custom keys */
    case 0x0Eu:                       /* flash and other units on the hot shoe */
    case 0x10u:                       /* USB connector */
    case 0x17u: case 0x18u:           /* a function that works while its key is held: starts, ends */
    case 0x24u:                       /* mode dial and switches */
        return 1;
    case 0x0Fu:                       /* HDMI, light sensor; lens, microphones, USB host ... */
        return (number >= 0x09u && number <= 0x0Du) || (number >= 0x1Eu && number <= 0xEFu);
                                      /* 0x0E - 0x1D: eye sensor and display, the page passes them on itself. From 0xF0: keys */
    default:                          /* direction keys, wheels, OK, MENU, delete, keys that open or switch something */
        return 0;
    }
}

/* The page answered 0 to the event in message. Returns the answer that process_event uses instead. */
uint32_t look_page_unused_event(void *controller, const uint32_t *message, uint32_t page)
{
    look_page_event_fn *sony = page == LOOK_PAGE ? stock_look_page_event :
                               page == LOOK_EDIT_PAGE ? stock_look_edit_page_event : 0;
    uint32_t event = message[MESSAGE_EVENT];

    if (!sony || !is_for_sony(event))
        return 0u;
    if ((*(look_page_event_fn *const *const *)controller)[EVENT_FUNCTION] == sony)
        return 0u;           /* Sony's own page, it has seen the event */
    return (uint32_t)sony(controller, message, event) & 0xFFu;
}
