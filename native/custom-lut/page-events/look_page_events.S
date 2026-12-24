/* Hooks in process_event right after it has called the open page. The custom look pages check the return address of these
 * calls, so the calls themselves stay as they are.
 *
 * Kept by process_event: x20 = copy of the message, x21 = message, [x21] = its kind, [x23] = page object, [x24] = page number.
 * x0-x18 and x30 are free here: the code after the hooks loads them again. */
    .text
    .balign 4

/* 0x01F05B4C, after "blr x3": keys and sensors (kind 0, the page gets the copy) and the remote control (kind 5).
 * Touches (1) and widgets (4) also come here, they belong to the page. The answer goes on in w3. */
    .global look_page_input_hook
    .type look_page_input_hook, %function
look_page_input_hook:
    uxtb w3, w0
    cbnz w3, 2f
    ldr  w4, [x21]
    mov  x1, x20
    cbz  w4, 1f
    mov  x1, x21
    cmp  w4, #5
    b.ne 2f
1:
    ldr  x0, [x23]
    ldr  w2, [x24]
    bl   look_page_unused_event
    mov  w3, w0
2:
    b    look_page_input_cont
    .size look_page_input_hook, .-look_page_input_hook

/* 0x01F05D58, after the second "blr x4": camera notices. The answer goes on in w0. */
    .global look_page_notice_hook
    .type look_page_notice_hook, %function
look_page_notice_hook:
    uxtb w0, w0
    cbnz w0, 3f
    ldr  x0, [x23]
    mov  x1, x21
    ldr  w2, [x24]
    bl   look_page_unused_event
3:
    b    look_page_notice_cont
    .size look_page_notice_hook, .-look_page_notice_hook
