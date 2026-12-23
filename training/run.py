"""Small Agent entry points; no camera control, GUI or automatic publication."""
from pathlib import Path
import argparse
import json
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'source'))
DEFAULT_NAME='My look'
NAME_BYTES=63
LARGE_ERROR=dict(mean=3,p95=8)  # a converted LUT normally stays below 2 and 5


def read_lut(parser,args):
    """The LUT is read before the model, so that a wrong file is reported at once."""
    from cube_target import expects_log,names_log,read_cube
    try:
        cube=read_cube(args.target_cube)
    except (ValueError, OSError) as error:
        parser.error(f'--target-cube: {error}')
    if args.cube_input is None and (expects_log(cube) or names_log(cube.title) or names_log(args.target_cube.stem)):
        parser.error('This LUT looks like one for log footage. Add --cube-input slog3 if it was made for '
                     'S-Log3/S-Gamut3.Cine, or --cube-input picture to apply it to a finished picture anyway. '
                     'Other log formats are not supported.')
    if args.cube_input is None:
        print('The LUT is applied to a finished Rec.709/sRGB picture. If it was made for S-Log3/S-Gamut3.Cine footage, '
              'stop here and add --cube-input slog3.',file=sys.stderr)
    return cube


def look_name(parser,args,fmt):
    """The camera format limits names; reject one now instead of after the whole fit."""
    if args.name is None:
        stem=args.target_cube.stem.strip() if args.target_cube else ''
        stem=stem.encode()[:NAME_BYTES].decode(errors='ignore').strip()
        try:
            fmt.text(stem,NAME_BYTES)
        except fmt.FormatError:
            stem=''
        return stem or DEFAULT_NAME
    try:
        fmt.text(args.name,NAME_BYTES)
    except fmt.FormatError as error:
        parser.error(f'--name: {error} (limit: {NAME_BYTES} UTF-8 bytes, about 21 Chinese characters)')
    if not args.name.strip():
        parser.error('--name must not be empty')
    return args.name


def load_target(parser,args,model,dataset,cube,standard):
    """Chart colours that the look should show, 0..1, and a description for the receipt."""
    import numpy as np
    import support as w
    if cube is not None:
        from cube_target import chart_target
        kind=args.cube_input or 'picture'
        target=chart_target(cube,standard.picture,standard.linear,kind)
        info=dict(kind='cube',file=w.pin(args.target_cube),title=cube.title,size=len(cube.table),input=kind,standard=w.pin(args.raw))
    elif args.target_tiff is not None:
        from chart_target import load_tiff
        try:
            target,info=load_tiff(args.target_tiff,dataset,assume_srgb=args.assume_srgb)
        except (ValueError, OSError) as error:
            parser.error(str(error))
    else:
        film=args.film or 'CC'
        path=model.assets/'charts/fuji_targets.npz'
        with np.load(path,allow_pickle=False)as z:
            if film not in z:parser.error('Film not in target dataset: '+film)
            return z[film].copy(),dict(kind='bundled-fuji',film=film,file=w.pin(path))
    info['recipe_notes']=args.target_notes
    return target,info


def chart_error(result):
    """Mean and P95 of the chart for the console, with a warning if the look is not much like the target."""
    try:
        error={key:result['after']['all'][key] for key in LARGE_ERROR}
    except KeyError:
        return {}
    if any(error[key] > limit for key,limit in LARGE_ERROR.items()):
        print('The look differs clearly from the target. The LUT may ask for more than a look can do, '
              'or it was made for another input. Compare both before you use it.',file=sys.stderr)
    return dict(chart_deltaE00={key:round(value,2) for key,value in error.items()})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['doctor','render-chart','render','fit-chart'])
    parser.add_argument('--assets',required=True,type=Path)
    parser.add_argument('--sony-edit',type=Path,help='Locally supplied supported Edit Mach-O universal binary')
    parser.add_argument('--srsettings',type=Path,help='Locally supplied srsettings0000.tbl')
    parser.add_argument('--device',default='auto',choices=['auto','cpu','cuda'])
    parser.add_argument('--native',type=Path,help='Validated camera-look v2 JSON. fit-chart changes only its grid; '
                        "without this option it fits all colour parameters, starting from Sony's Standard")
    parser.add_argument('--raw',type=Path,help='render: the photo. --target-cube, and fit-chart without --native: '
                        "any ARW from your ILCE-7M4; Sony's Standard is read from it")
    targets=parser.add_mutually_exclusive_group()
    targets.add_argument('--film',help='Bundled Fuji target key; defaults to CC when no TIFF is supplied')
    targets.add_argument('--target-tiff',type=Path,help='User-exported RGB16 sRGB dense chart')
    targets.add_argument('--target-cube',type=Path,help='3D LUT (.cube) to convert into a look')
    parser.add_argument('--cube-input',choices=['picture','slog3'],
                        help='What the LUT was made for: a finished Rec.709/sRGB picture, or S-Log3/S-Gamut3.Cine footage')
    parser.add_argument('--assume-srgb',action='store_true',help='Confirm sRGB for a target TIFF without an ICC profile')
    parser.add_argument('--target-notes',default='',help='Editor, LUT, input space, WB and exposure recipe')
    parser.add_argument('--qualification',choices=['per-colour','aggregate'],
                        help='Chart gate: every colour protected (default with --native), '
                             'or lower mean with non-increasing P95 (default without)')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--steps',type=int,help='Default: 1800 with --native, 800 without')
    parser.add_argument('--trust',type=int,help='Largest change of a grid value of the --native look, default 16')
    parser.add_argument('--name',help='Name shown by the camera')
    parser.add_argument('--roi',type=int,nargs=4,metavar=('X','Y','W','H'))
    args=parser.parse_args()
    if (args.target_tiff or args.film or args.target_cube) and args.action not in ('render-chart','fit-chart'):
        parser.error('Target options apply to render-chart and fit-chart')
    if args.assume_srgb and args.target_tiff is None:
        parser.error('--assume-srgb requires --target-tiff')
    if args.target_notes and args.target_tiff is None and args.target_cube is None:
        parser.error('--target-notes requires --target-tiff or --target-cube')
    if args.cube_input and args.target_cube is None:
        parser.error('--cube-input requires --target-cube')
    whole=args.action=='fit-chart' and args.native is None
    if (whole or args.target_cube) and args.raw is None:
        parser.error("Supply --raw with any ARW photo from your ILCE-7M4. Sony's Standard look is read from it, "
                     'because the chart file holds the colour tables of another camera.')
    if whole and args.trust is not None:
        parser.error('--trust limits changes of the look given with --native')
    if (args.steps is not None and args.steps < 1) or (args.trust or 0) < 0:
        parser.error('--steps must be positive and --trust must be non-negative')
    import numpy as np
    import torch
    if args.device=='auto':args.device='cuda'if torch.cuda.is_available()else'cpu'
    import support as w
    if args.action=='fit-chart':
        args.name=look_name(parser,args,w.fmt)
    cube=read_lut(parser,args) if args.target_cube else None
    from camera_model import CameraModel
    model=CameraModel(args.assets,args.sony_edit,args.srsettings,args.device)
    if args.action=='doctor':
        import sony_render  # noqa: F401 - loads the C maths library that rendering needs
        print(json.dumps(dict(ready=True,identity=model.identity,assets=str(model.assets),
                              device=args.device,camera_access=False),ensure_ascii=False,indent=2))
        return
    if args.output is None or args.native is None and not whole:
        parser.error('Supply a new --output directory' + ('' if whole else ' and --native'))
    out=args.output.resolve()
    if out.exists():
        parser.error('Choose a new output directory; previous results are retained')
    if not whole:
        native=w.fmt.parse(args.native.read_bytes());model.check_defaults(native)
    started=time.monotonic()
    summary={}
    if args.action in ('render-chart','fit-chart'):
        from evaluation import metrics
        dataset=w.read(model.assets/'charts/dataset.json')
        standard=None
        if whole or cube is not None:
            from sony_standard import Standard
            try:
                standard=Standard(model,args.raw)
            except (ValueError, OSError) as error:
                parser.error(f'--raw: {error}')
        target,target_info=load_target(parser,args,model,dataset,cube,standard)
        out.mkdir(parents=True)
        w.save(out/'target.json',target_info)
        if whole:
            from native_fit import STEPS,fit as fit_whole
            result=fit_whole(model,standard,target,out,name=args.name,steps=args.steps or STEPS,
                             qualification=args.qualification or 'aggregate')
        elif args.action=='fit-chart':
            from fit_grid import fit
            result=fit(model,native,model.chart_native(native),target,out,name=args.name,steps=args.steps or 1800,
                       trust=16 if args.trust is None else args.trust,qualification=args.qualification or 'per-colour',
                       new_identity=args.target_tiff is not None or cube is not None)
        else:
            prediction=model.sample(model.chart_native(native),model.bake(native))
            with np.load(model.assets/'charts/sony_input.npz',allow_pickle=False)as z:kinds=z['kind'].copy()
            result,de=metrics(prediction,target,kinds)
            np.savez_compressed(out/'samples.npz',prediction=prediction,target=target,deltaE00=de,kinds=kinds)
            w.save(out/'metrics.json',result)
        if args.action=='fit-chart':summary=chart_error(result)
        start=dict(source='Sony Standard',raw=w.pin(args.raw)) if whole else w.pin(args.native)
        result.update(native=start,model=w.pin(model.path),dataset_id=dataset['dataset_id'],target=target_info,
                      seconds_total=time.monotonic()-started,physical_camera_test=False)
        w.save(out/'receipt.json',result)
    else:
        if args.raw is None:parser.error('Supply --raw')
        out.mkdir(parents=True)
        import native_frontend as E
        result=E.decode(args.raw,native,out/'native.tif',dict(identity=model.identity),roi=args.roi)
        import tifffile
        image=tifffile.memmap(out/'native.tif')
        table=model.bake(native)
        from PIL import ImageCms
        icc=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
        target=tifffile.memmap(out/'render.tif',shape=image.shape,dtype='<u2',photometric='rgb',metadata=None,
                              extratags=[(34675,'B',len(icc),icc,False)])
        for y in range(0,len(image),128):
            block=image[y:y+128]
            target[y:y+128]=model.sample(block.reshape(-1,3),table).reshape(block.shape)
        target.flush()
        result.update(raw=w.pin(args.raw),native=w.pin(args.native),model=w.pin(model.path),
                      seconds_total=time.monotonic()-started,output=w.pin(out/'render.tif'))
        w.save(out/'receipt.json',result)
    print(json.dumps(dict(output=str(out),action=args.action,seconds=round(time.monotonic()-started,3),**summary,
                          physical_camera_test=False),ensure_ascii=False))


if __name__=='__main__':main()
