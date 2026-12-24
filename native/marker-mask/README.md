# Dark Area outside the Movie Aspect Marker (`appFw.so`)

Zero-dependency ELF64 patcher for Sony ILCE-7M4 (`6.02`-derived `appFw.so`). It darkens the screen outside the movie Aspect Marker, in 16 steps, with Sony's own rectangles, colors and menu entry. 48 small edits and the size of one segment (128 changed bytes), plus a helper of 300 bytes.

See [methods/25-marker-mask/README.md](../../methods/25-marker-mask/README.md) ([English](../../methods/25-marker-mask/README.en.md)).

## Usage

```powershell
python native/marker-mask/patch_marker_mask.py `
  --input  local/base/appFw.so `
  --output output/appFw.mask.so

# Check an already patched file
python native/marker-mask/patch_marker_mask.py `
  --input output/appFw.mask.so `
  --verify-only
```

The tool compares each place, the records around it and three complete functions with the known contents. If anything differs, or if the space for the helper is taken, it stops and writes nothing.

## Building the helper

The tool holds the built bytes, so it needs no compiler. To build them again with Zig 0.14.1:

```bash
F="-target aarch64-freestanding-none -mcpu=cortex_a53-neon-fp_armv8 -mgeneral-regs-only -mno-outline-atomics \
   -mstrict-align -mbranch-protection=none -fpie -Os -std=c11 -Wall -Wextra -Werror -ffreestanding -fno-builtin \
   -fno-stack-protector -fno-strict-aliasing -fno-sanitize=all -fno-unwind-tables -fno-asynchronous-unwind-tables \
   -fvisibility=hidden"
zig cc $F -c marker_mask.c -o marker_mask.o
zig cc $F -c hooks.S -o hooks.o
zig cc -target aarch64-freestanding-none -nostdlib -static -Wl,-no-pie -Wl,--build-id=none -Wl,-e,marker_mask \
   -Wl,-T,marker_mask.ld marker_mask.o hooks.o -o marker_mask.elf
```

`.text` of the result is `HELPER`. The sections `.text.setter`, `.text.side_lines` and `.text.across_lines` are the three code edits. To put the helper into another code segment, change its address and the `ASSERT` in `marker_mask.ld`, build again, and update these parts of `patch_marker_mask.py`: `HELPER_VA`, `HELPER`, the edits for `.text.side_lines` and `.text.across_lines` (they jump to the helper), and `_helper_rows`, which enlarges the first segment.
