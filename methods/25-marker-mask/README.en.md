# Method 25: Dark Area outside the Movie Aspect Marker

[中文](README.md) · [Patcher](../../native/marker-mask/README.md) · [Layout Manifest](../../native/marker-mask/reference-layout.json) · [Modification methods](../../README.en.md#2-modification-methods)

`Shooting → Marker Display → Aspect Marker` only draws two thin lines. This method darkens the area outside them, so that only the part you want to keep stands out. `Aspect Marker Level` on the same page sets how dark, in 16 steps:

| Value | Area outside the lines |
|---|---|
| `0` | not darkened, only the two lines as in stock |
| `1`–`14` | half-transparent black, about 7% per step |
| `15` | solid black |

The two lines always stay. According to the drawing order in the code, the dark area lies below the icons and does not cover shooting information.

`Aspect Marker Level` is Sony's own menu entry, and its texts are already in the camera. On other models it belongs to the aspect marker for photos. The A7M4 does not offer it.

> The dark area is only a guide on the screen and does not change the recorded file. It appears under the same conditions as the Aspect Marker: only for movies and S&Q, not while the focus magnifier is on, and not on HDMI.

It works together with [Method 24: More Aspect Markers for Movies](../24-more-marker-ratios/README.en.md), in either order. With both, you can preview a `16:9` or `2.39:1` crop while you shoot OpenGate 3:2.

---

## How it works and what changes

All changes are in `appFw.so`. Addresses and stock contents are the same in official 6.02 and `v0.1.6`.

**Picture**: the marker view owns four rectangles for the Aspect Marker, two horizontal bars and two vertical ones. It shows one pair and hides the other. The patch does not hide that pair any more. It lays it over the two areas outside the lines, up to the edge of the screen. The colors are the 16 steps of black that Sony uses for the photo aspect marker.

| `appFw.so` VA | Effect |
|---|---|
| `0x018ACCA8` (3 instructions) | the rectangle color can also be a color number, besides the two stock line colors |
| `0x018ACD68` (9 instructions) | with lines on the left and right, the horizontal bars cover the areas beside them |
| `0x018ACED0` (6 instructions) | with lines above and below, the vertical bars cover the areas beyond them |
| `0x050BC4E0` (300 bytes) | new helper function, source in [`marker_mask.c`](../../native/marker-mask/marker_mask.c). It uses the free space of 360 bytes behind the first code segment. The patch extends that segment to the end of the helper |

**Menu and setting**: the patch opens Sony's own entry and removes the locks for the model and the shooting mode.

| `appFw.so` VA | Stock | New | Effect |
|---|---|---|---|
| `0x0596F770` | `fc 00 00 00` | `ed 02 00 00` | opens as an ordinary list. No entry of the A7M4 uses the original slider screen |
| `0x0596F778` | `01 00` | `00 01` | from "photos only" to "movies only" |
| `0x0596F7A2` | `00 00` | `01 00` | shows the entry on the A7M4 |
| `0x04028C0C + 0x80 × n` | `01 00` | `00 01` | option `n` (0–15): from "photos only" to "movies only" |
| `0x04028C5A + 0x80 × n` | `00 00` | `01 00` | option `n` (0–15): shown on the A7M4 |
| `0x0092A990` | `0c ff 94 02 00 00 00 00` | `04 ff 94 02 00 00 00 00` | address of the check function in the relocation table, from "this model has no such setting" to "valid" |
| `0x056157B8` | `0c ff 94 02 00 00 00 00` | `04 ff 94 02 00 00 00 00` | the same address in place |
| `0x051AF568`, `0x051ABDF8`, `0x051ABDE8`, `0x051EB048`, `0x051E6F88`, `0x051F04C8`, `0x0521A918`, `0x052266E8` | `01 00 00 00 00 00 00 00` | `00 00 00 00 00 00 00 00` | removes eight conditions that lock the setting. With them, the entry is greyed out for movies and S&Q |

---

## Usage

```powershell
python native/marker-mask/patch_marker_mask.py `
  --input  local/base/appFw.so `
  --output output/appFw.mask.so
```

- `--verify-only` checks whether a file is already patched.
- The tool first compares every stock value, the records around it and three complete functions, and makes sure that the free space is not in use. If anything differs, it stops and writes nothing.

Put the result back at `nflasha15:/lib/appFw.so`, then package and verify it as in [Custom Update Signing](../01-custom-signing/README.en.md).

## Good to know

- **First use**: the default value of this setting in the camera program is `12` (about 80% black), so the area is probably dark right after installation. Choose `0` to get only the two lines.
- **Settings files**: loading a settings file saved before the installation brings back the value in that file, usually `12`. Choose `0` again.
- **Help text**: the help of this entry on the camera speaks of the plus (+) and minus (-) keys. They belong to the slider screen of other models. On the A7M4, choose a value from the list.
- **OpenGate 3:2**: the dark area reaches from the lines to the edge of the screen, so the extra picture above and below in 3:2 is darkened too. Ratios narrower than `16:9` keep the stock line positions, and their frame is smaller than the possible crop; see [Method 24](../24-more-marker-ratios/README.en.md#good-to-know).
- **Photos**: the mask of [Custom Aspect Ratios](../07-custom-aspect-ratios/README.en.md) is always solid black. This setting does not change it.

## Going back

Put the previous `appFw.so` back and package again. When the stock program loads a settings file, it skips this setting and reads the others as usual, so saved settings files need no change. If you also use Method 24 and saved one of its new ratios, follow [its instructions](../24-more-marker-ratios/README.en.md#going-back) first. Otherwise the stock program refuses the whole file.

---

## Validation Scope

- **Files**: unit tests with synthetic data for the tool and the helper. The tool also patched the `appFw.so` of official 6.02 (SHA-256 `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2`) and of `v0.1.6` (SHA-256 `199f41b21a41b09a1ecff028ea04b170c83e74e2d46431faee6b97eb98a1d20b`).
- **Offline emulation**: Sony's code was run from the patched files. The menu code shows the entry and its 16 options. The start-up check no longer locks it, and neither does a change to any of the 30 shooting modes. The drawing code covers exactly the area outside the lines for 15 ratios, three picture areas, landscape and portrait, and mirrored screens. With the value `0`, or with the marker off, the result is the same as in stock.
- **Reading the code**: the menu and the shooting screen use the same layer. Opening the menu destroys the shooting screen, and returning creates it again (`0x01F04414`), so a new value should show as soon as you return.
- **Not done**: whole-package build and on-camera tests. To be confirmed on a camera: how the half-transparent steps look, whether every icon lies above the dark area, the value right after installation, and whether the value survives power-off.
