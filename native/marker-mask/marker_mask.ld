ENTRY(marker_mask)
SECTIONS {
  .text.setter       0x18acca8 : { *(.text.setter) }
  .text.side_lines   0x18acd68 : { *(.text.side_lines) }
  .text.across_lines 0x18aced0 : { *(.text.across_lines) }
  .text              0x50bc4e0 : { *(.text .text.marker_mask) *(.rodata*) }
  ASSERT(. <= 0x50bc648, "no space left in front of the data segment")
  /DISCARD/ : { *(.eh_frame*) *(.comment*) *(.note*) }
}
existing_set_fill = 0x18acbb4;
existing_mask_colors = 0x37e5b28;
existing_mask_level = 0x7fedf00;
side_lines_continue = 0x18acdac;
across_lines_continue = 0x18acf10;
