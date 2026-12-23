# More Ratios for the Movie Aspect Marker (`appFw.so`)

Zero-dependency ELF64 patcher for Sony ILCE-7M4 (`6.02`-derived `appFw.so`). It turns on marker ratios that Sony's code already has but hides on this model. Ten read-only data areas, 17 changed bytes, no instruction.

See [methods/24-more-marker-ratios/README.md](../../methods/24-more-marker-ratios/README.md) ([English](../../methods/24-more-marker-ratios/README.en.md)).

## Usage

```powershell
# Seven more ratios, and the entry 15:9 becomes 16:9
python native/more-marker-ratios/patch_marker_ratios.py `
  --input  local/base/appFw.so `
  --output output/appFw.markers.so

# Check an already patched file
python native/more-marker-ratios/patch_marker_ratios.py `
  --input output/appFw.markers.so `
  --verify-only
```

`--mode more` only adds the seven ratios. `--mode 16-9` only changes the entry 15:9.

The tool compares each area, and the option records around it, with the known contents. If anything differs, it stops and writes nothing.
