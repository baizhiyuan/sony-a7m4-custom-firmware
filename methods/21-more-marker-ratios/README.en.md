# Method 21: More Aspect Markers for Movies

[中文](README.md) · [Patcher](../../native/more-marker-ratios/README.md) · [Layout Manifest](../../native/more-marker-ratios/reference-layout.json) · [Modification methods](../../README.en.md#2-modification-methods)

`Shooting → Marker Display → Aspect Marker` draws crop lines while you shoot movies or S&Q. The stock A7M4 offers 7 ratios. Sony's menu, texts and drawing code support 15; the others are only switched off for this model. This method turns on seven of them and changes one near-duplicate entry to `16:9`:

| Ratio | Stock | Patched |
|---|---|---|
| `4:3`, `13:9`, `14:9`, `1.66:1`, `1.85:1`, `2.35:1` | yes | unchanged |
| `9:16`, `4:5`, `1:1`, `17:9`, `1.91:1`, `2:1`, `2.39:1` | no | added |
| `15:9` (1.67:1, about 1 pixel away from `1.66:1` on the screen) | yes | becomes `16:9` |

> The marker is only a guide on the screen. It does not crop or change the recorded file. Sony's conditions stay the same: it appears only for movies and S&Q, not while the focus magnifier is on, and it is not sent to HDMI.

---

## How it works and what changes

All changes are in read-only data of `appFw.so`; no instruction changes. Addresses and stock contents are the same in official 6.02 and `v0.1.6`.

Two tables limit the ratios of this model, and both must change:

1. **Menu switches**: every option has a record with one switch for each of 20 camera models. The last one belongs to the A7M4.
2. **Accepted values**: one byte per marker value. At start-up the camera locks every value that this list lacks, and it checks settings files against the same list. With the menu switches alone, the new entries would be greyed out and a settings file with a new ratio could not be loaded.

| Group | `appFw.so` VA | Stock | New | Effect |
|---|---|---|---|---|
| `more` | `0x0401115A` | `00 00` | `01 00` | shows `9:16` in the menu |
| `more` | `0x040111DA` | `00 00` | `01 00` | shows `4:5` in the menu |
| `more` | `0x0401125A` | `00 00` | `01 00` | shows `1:1` in the menu |
| `more` | `0x0401155A` | `00 00` | `01 00` | shows `17:9` in the menu |
| `more` | `0x040116DA` | `00 00` | `01 00` | shows `1.91:1` in the menu |
| `more` | `0x0401175A` | `00 00` | `01 00` | shows `2:1` in the menu |
| `more` | `0x0401185A` | `00 00` | `01 00` | shows `2.39:1` in the menu |
| `more` | `0x04ABA890` | `01 00 00 00 01 01 01 01 00 01 01 00 00 01 00 00 00` | `01 01 01 01 01 01 01 01 01 01 01 01 01 01 01 00 00` | accepts these seven values |
| `16-9` | `0x040113F8` | `8d 61 1c 02 ff ff ff ff 79 61 1c 02` | `8e 61 1c 02 ff ff ff ff 7a 61 1c 02` | names and describes the entry `15:9` as `16:9` |
| `16-9` | `0x037FA114` | `00 06 09 0b 0e 11 14 17 1a 1d 20 23 25 28 2b` | `00 06 09 0b 0e 11 2b 17 1a 1d 20 23 25 28 2b` | draws the `16:9` lines for this entry |

Sony's menu also has its own `16:9` option, which is tied to a paid licence (DCI 4K 24p). This method leaves it alone. It only lets the entry `15:9` use the `16:9` texts and drawing code.

---

## Usage

```powershell
python native/more-marker-ratios/patch_marker_ratios.py `
  --input  local/base/appFw.so `
  --output output/appFw.markers.so
```

- Both groups are applied by default. `--mode more` only adds the seven ratios; `--mode 16-9` only changes `15:9` to `16:9`.
- `--verify-only` checks whether a file is already patched.
- The tool first compares every stock value and the option record around it. If anything differs, it stops and writes nothing.

Put the result back at `nflasha15:/lib/appFw.so`, then package and verify it as in [Custom Update Signing](../01-custom-signing/README.en.md).

## Good to know

- **OpenGate 3:2**: according to the code, the main program always uses a 16:9 picture area for movies. `16:9` and wider ratios depend only on the picture width, so they are in the right place. Narrower ratios such as `1:1` or `9:16` use the height of the 16:9 area, so their frame is smaller than what a 3:2 picture could give.
- **De-Squeeze Display**: at 1.3x or 2.0x, the camera draws every ratio except Off as `2.39:1`. Stock firmware does the same.
- **Remote-control software** may still call the `16:9` entry `15:9`, because the internal value stays the same.

## Going back

1. On the camera, set the Aspect Marker to Off or to one of the stock ratios first. If you keep a settings file, save it again. Firmware without this change refuses a settings file that holds a new ratio.
2. Put the previous `appFw.so` back and package again.

---

## Validation Scope

- **Files**: unit tests with synthetic data. The tool also patched the `appFw.so` of official 6.02 (SHA-256 `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2`) and of `v0.1.6` (SHA-256 `199f41b21a41b09a1ecff028ea04b170c83e74e2d46431faee6b97eb98a1d20b`); 17 bytes changed in each.
- **Offline emulation**: Sony's code was run from the patched files. The start-up check no longer locks the seven new values and still locks Sony's own `16:9` option. The drawing code gives the right frame for every ratio, in the viewfinder and on the rear screen, within 1 pixel.
- **Not done**: whole-package build and on-camera tests.
