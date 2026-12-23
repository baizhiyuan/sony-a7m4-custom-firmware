# LUT training methods, models and dense RAW chart

[中文](README.md) · [Agent execution guide](../docs/custom-lut-training/AGENT_TRAINING.en.md) · [M4 model](MODEL.en.md) · [Dataset](DATASETS.en.md)

An AI Agent uses the frozen M4 computer model, the same RAW input and paired target colours to search native camera parameters and export a JSON look for the custom LUT menu. Within the model's qualified scope, iterations run on the computer without importing each candidate into the camera and photographing again.

Colour LUTs from different sources and global grading recipes can supply targets. Apply the desired look to the supplied Sony chart and export a TIFF for fitting. The twelve bundled Fujifilm targets provide ready-made examples.

This directory contains research code and composable command entry points. It is intended for an Agent to read and adapt, with no desktop training application. Frozen model files, dense-chart RAWs and target samples are separate training assets, outside source history. Users obtain Sony reference files themselves.

## Prerequisites

| Item | Source |
|---|---|
| Training and third-party source | This repository; retain third-party licence texts |
| Frozen models and chart assets | Separate training asset attachment in project [Releases](https://github.com/Erlla/sony-a7m4-custom-firmware/releases); identities in [Model](MODEL.en.md) and [Dataset](DATASETS.en.md) |
| Sony reference files | Supported macOS Edit universal binary and `srsettings0000.tbl`, obtained separately; only constants are read on Windows |
| Starting native look | Optional: without `--native` a fit starts from Sony's Standard, read from any ARW taken with your own A7M4. A valid M4 JSON also works; finished look packs remain separate Release downloads |
| Target style | A 3D LUT (`.cube`), same-RAW target TIFFs or an explicit target-generation recipe; assets also contain existing target samples for twelve Fujifilm simulations |

## Environment and commands

The preparation was verified on Windows x64 with Python 3.12. Install `requirements.txt` and select an appropriate CPU/CUDA PyTorch build using its official instructions. Formal CUDA RGB16 replay additionally requires CUDA Toolkit/NVRTC; CPU can be selected explicitly. These tools neither install camera drivers nor access USB.

Linux x64 works on the CPU (`--device cpu`): rescoring twelve Fujifilm looks reproduced the mean errors of the [published evaluation](../docs/custom-lut-training/README.en.md). CUDA on Linux has not been tested.

```powershell
python -m pip install -r training/requirements.txt
$assets = 'D:\M4-training-assets'
$edit = 'D:\Sony-reference\Edit'
$sr = 'D:\Sony-reference\srsettings0000.tbl'
python training/run.py doctor --assets $assets --sony-edit $edit --srsettings $sr
python training/run.py render-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --native 'D:\looks\my-look.json' --target-tiff 'D:\targets\my-look.tif' --output 'D:\runs\baseline'
python training/run.py render --assets $assets --sony-edit $edit --srsettings $sr `
  --raw 'D:\photos\scene.ARW' --native 'D:\looks\my-look.json' --output 'D:\runs\scene'
```

## Convert a .cube LUT directly

`--target-cube` reads a 3D LUT. It needs no editor, no target TIFF and no starting JSON:

```powershell
python training/run.py fit-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --raw 'D:\photos\any.ARW' --target-cube 'D:\LUT\my-look.cube' --output 'D:\runs\my-look'
```

`--raw` takes any ARW from your own A7M4, whatever it shows. Only the colour parameters of Sony's Standard look are read from it. The large chart cannot replace it: that file comes from an A7R5 and holds the parameters of the A7R5.

The look is named after the file, shortened if it is too long, unless `--name` is given. `candidate.json` in the output folder is the look candidate for the camera.

A LUT only says which colour becomes which. The picture it was made for has to be known:

| Made for | Option | Target colours |
|---|---|---|
| Finished pictures (Rec.709/sRGB photographs or video) | none | The LUT applied to Sony's Standard picture |
| S-Log3/S-Gamut3.Cine footage | `--cube-input slog3` | The LUT applied to the S-Log3 signal calculated from the linear RAW values |

Without `--cube-input`, the command judges by the tones, the title and the file name whether a LUT was made for log footage. If it looks like one, the command stops with a message. This can miss a LUT, so the command also shows which kind of picture it assumes; please check it. Other log formats (Canon Log, F-Log, V-Log, Apple Log and so on) are not supported; use the Rec.709 or S-Log3 version of the LUT. S-Log3 covers about two stops more above middle grey than a photograph, so the highlights of the photograph are gradually extended until its white meets the white of the LUT.

A LUT holds no grain or diffusion. Completely blown highlights stay neutral white; a tint that the LUT gives them is not carried over. Very saturated colours and tones close to white deviate more. At the end the command shows the mean error and P95 of the chart, with a warning if they are large. The result is a chart candidate: check real photographs and gradients as described in the [guide](../docs/custom-lut-training/AGENT_TRAINING.en.md) before using it.

### Fitting without a starting look

Without `--native`, `fit-chart` reads Sony's Standard look from the `--raw` photo and fits the matrix, colour gains, Gamma and the 1215 grid values together. This also works with `--film` and `--target-tiff`. With `--native`, only the grid of that look is optimised and its other parameters stay.

The large chart holds very many vivid colours and few mild ones such as skin; photographs are the opposite. The full fit therefore weights the tiles by how common their colour is in photographs, and gives the greys and the 24 ColorChecker patches the most weight, because a tint shows there first. The price is a larger error for very vivid colours.

The first run calculates a colour table and saves it. On a CPU this takes about two minutes and 1.2 GB of memory at the peak. After that, each look takes about 20 seconds and 0.7 GB (one CPU thread).

Simulated error over the 99,372 colours of the large chart (ΔE00, 2026-12-24, default options):

| Target | Count | Mean, all tiles | P95, all tiles | Mean, ColorChecker |
|---|---:|---:|---:|---:|
| Own LUTs for finished pictures: contrast, warm/cold, faded, black and white and so on | 10 | 0.21–0.84 | 0.52–2.39 | 0.16–0.69 |
| Film simulation LUTs for S-Log3 | 12 | 1.10–1.94 | 2.66–4.99 | 0.62–1.17 |
| The 12 Fujifilm targets of this repository (`--film`) | 12 | 0.89–1.99 | 2.48–5.14 | 0.82–1.38 |

These numbers describe the chart in a computer simulation, not photos from the camera.

## Apply a LUT and fit your own look

Use this TIFF route when the target includes the development of your editor or adjustments besides the LUT.

1. Open `charts/SONY-v4.5-100MP-5300K.ARW` in an editor that supports this synthetic RAW.
2. Fix the development profile, as-shot WB and exposure settings. Disable automatic grading, lens geometry correction and local effects. Set the input colour space and transfer curve required by the LUT, then apply it or your global grading recipe. The editor's base development contributes to the target appearance.
3. Convert to sRGB and export a flattened **16-bit RGB TIFF, 11648×8736, with the original orientation and tile layout**, embedding sRGB ICC (judged by what the profile does, not by its name). Uncompressed, ZIP and LZW exports are supported. Preserve the 32×32 tile positions and check effective RAW cropping. See [target requirements](DATASETS.en.md).
4. Give the TIFF and recipe to the Agent, score the starting look, then fit it using the command below.

The command below names a starting look with `--native`, so it optimises only the grid, and then formally replays the exported integer JSON. Custom TIFF fitting assigns a new look ID so the candidate can coexist with the seed.

```powershell
python training/run.py fit-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --native 'D:\looks\my-look.json' --target-tiff 'D:\targets\my-look.tif' --name 'My look' `
  --target-notes 'Global LUT, matching input space, as-shot WB, exposure 0, sRGB export' `
  --qualification aggregate --steps 1800 --trust 16 --output 'D:\runs\my-look-proposal'
```

Record the actual editor, LUT, input space, WB and exposure in `--target-notes`. For an untagged TIFF, `--assume-srgb` records your confirmation that the exported pixels are sRGB. Convert files carrying another ICC profile in the editor before export.

| Output | Contents |
|---|---|
| `candidate.json` | Parsed and compiled look candidate |
| `target.json` | Identity of the target TIFF or LUT, input space, sampling and recipe notes |
| `fit.json` | Before/after scores, optimisation history, chart gate and local regressions |
| `paired_outputs.npz` | All chart targets, baseline/candidate colours and per-colour errors |
| `receipt.json` | Input, target, model and result record |

`--qualification aggregate` requires a lower mean ΔE00 and P95 no higher than the baseline plus 1e-4. It reports the number of regressed colours, largest per-colour regression and overall maximum error, allowing trade-offs when fitting a new style, and is the default without `--native`. With `--native` the default is `per-colour`: a lower mean and every colour within its baseline error plus 1e-4. Keep the chosen references fixed during the run.

`chart_candidate_qualified` reports the selected chart gate. The Agent uses paired photographs and gradient checks from the [guide](../docs/custom-lut-training/AGENT_TRAINING.en.md) to decide adoption. `candidate_accepted` stays `false`, and physical-camera results are recorded separately.

Bundled targets remain accessible with `--film CC` and other keys. Only one of `--film`, `--target-tiff` and `--target-cube` can be given; omitting all of them retains CC. Custom TIFF fitting uses the shared model, Sony inputs and your target image.

Global hue, saturation, curves and colour mappings suit this workflow. Grain, soft focus, local masks and subject-aware effects require spatial or scene information beyond uniform colour tiles. Reproduction depends on camera parameter capacity, model coverage and target gamut.

## Method

1. Freeze the camera model, inputs, targets and WB/exposure settings; score the starting look.
2. Start with the 1215 integer grid values (`3×5×9×9`, `−64…63`) if a look close to the target exists; otherwise use the complete fit above. Keep photo/live branches consistent.
3. Evaluate ΔE00, tail errors, neutral shadows, skin shadows and continuity; use RGB histograms as diagnostics.
4. When grid-only fitting stalls, measure native Gamma/matrix/base-coefficient responses and use joint signed-integer proposals. The source includes 116 selected native directions and a MILP solver primitive.
5. Reload the exported JSON and rescore through the formal `129³` table and RGB16 kernel, including all protected data, before adoption.

`response_network.py` is the frozen camera response, not a network to retrain for each look. `fit_grid.py` changes the grid of a filter and `native_fit.py` all of its colour parameters. `integer_search.py` only proposes changes: exact re-rendering remains required. Recompute the native frontend when native parameters change; grid-only changes can reuse an identical frontend.

The native frontend uses Sony Look Bridge's explicit Edit arithmetic followed by the calibrated M4 bridge and grid response. No running Sony application or connected camera is required. The grid stage remains empirical M4 calibration, rather than a proven bit-exact reconstruction of the complete BIONZ hardware pipeline. New looks can normally reuse existing RAWs, targets and models; new bodies or unqualified ISO/WB/menu/native contexts require additional coverage evidence. Final camera checks can be grouped after offline optimisation.

Special thanks to **Hearts-Ace**, author of [sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware), for substantial support with the training methodology and research into native parameters, grid optimisation and dense synthetic charts. Thanks also to [751K/sony-look-bridge](https://github.com/751K/sony-look-bridge) for native rendering research and its MIT implementation. See [third-party notices](../THIRD_PARTY_NOTICES.md).
