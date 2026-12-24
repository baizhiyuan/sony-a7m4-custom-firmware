/* The three places in Sony's code that marker_mask.c needs. marker_mask.ld puts each section at its address. */

/* Line setter: selector 1 is black and 0 light grey, as in stock. A larger selector (w25) is a color id. */
    .section .text.setter, "ax"
    add  w2, w1, #6
    csel w1, w1, w2, eq
    csel w1, w25, w1, hi

/* Lines on the left and right. Instead of hiding 8 and 9, lay them over the areas outside the lines.
 * x23 view, x20 picture area, w19 width, w0 distance of the lines from the left and right edge */
    .section .text.side_lines, "ax"
    sub  w19, w19, w0           /* stock step, the right line is placed with it */
    ldr  w2, [x20]
    add  w2, w2, w19
    add  w2, w2, #2             /* a line is 4 wide, half of it lies outside */
    mov  x1, x20
    mov  x0, x23
    mov  w3, #8
    bl   marker_mask
    b    side_lines_continue

/* Lines above and below. The same with 10 and 11.
 * x22 view, x20 picture area, w19 upper edge of the lower line */
    .section .text.across_lines, "ax"
    add  w2, w19, #4
    mov  x1, x20
    mov  x0, x22
    mov  w3, #10
    bl   marker_mask
    b    across_lines_continue
