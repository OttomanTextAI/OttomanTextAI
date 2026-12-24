"""Isolated dewarp measurements, one first call and 20 warm calls."""
import json
import platform
import subprocess
import sys
import time

import cv2
import numpy as np
from evaluate_dewarp import OUT, estimate, base, sample, pp


def worker(scale,integrated):
    path = OUT/f"size{scale}.png"
    img = cv2.imread(str(path))
    if integrated:
        config = pp._load_preprocessing_config()
        params = pp.load_pipeline_parameters(config)
        settings = pp.StageSettings(dict(orientation=dict(enabled=False),dewarp=dict(method="guarded")))
    rows = []
    for i in range(21):
        rss = base.s9.s8.previous._peak_mb
        _,before = rss()
        times = {}
        t = time.perf_counter()
        if integrated:
            result = pp._apply_geometry(img,config,params,settings)
            elapsed = time.perf_counter()-t
            peak,after = rss()
            rows.append(dict(scale=scale,call=i,total=elapsed,peak=peak,before=before,after=after))
            del result
            continue
        f = estimate(img,timings=times)
        mid = time.perf_counter()
        result = f.apply(img)
        stop = time.perf_counter()
        peak,after = rss()
        rows.append(dict(scale=scale,call=i,pixels=int(np.prod(img.shape[:2])),total=stop-t,
                         lines=times["lines"],field=mid-t-times["lines"],remap=stop-mid,
                         peak=peak,before=before,after=after,reason=f.reason,
                         map_mib=2*96*img.shape[1]*4/2**20,mesh_bytes=f.dy.nbytes))
        del result,f
    print(json.dumps(rows))


def main(integrated):
    OUT.mkdir(exist_ok=True,parents=True)
    (OUT/"environment.json").write_text(json.dumps(dict(cpu=platform.processor(),cv=cv2.__version__,
        numpy=np.__version__,threads=cv2.getNumThreads(),python=platform.python_version())))
    raw = sample("development","strong")[0]
    rows,summary = [],[]
    for scale in (1,2,3):
        img = cv2.resize(raw,None,fx=scale,fy=scale)
        if not cv2.imwrite(str(OUT/f"size{scale}.png"),img):
            raise OSError(scale)
        cmd = [sys.executable,__file__,str(scale)]
        cold,*warm = json.loads(subprocess.check_output(cmd+(["--integrated"] if integrated else []),text=True))
        rows.extend([cold,*warm])
        if integrated:
            median,p95 = np.percentile([r["total"] for r in warm],[50,95])
            summary.append(dict(scale=scale,cold=cold["total"],median=median,p95=p95,
                                peak=max(r["peak"] for r in [cold,*warm]),n=len(warm)))
            base.table(OUT/"integrated.csv",summary)
            base.table(OUT/"integrated_samples.csv",rows)
            continue
        row = dict(scale=scale,reason=cold["reason"],cold=cold["total"],peak=max(r["peak"] for r in [cold,*warm]),
                   n=len(warm),map_mib=cold["map_mib"])
        for k in ("total","lines","field","remap"):
            row[k],row[k+"_p95"] = np.percentile([r[k] for r in warm],[50,95])
        summary.append(row)
        base.table(OUT/"performance.csv",summary)
        base.table(OUT/"samples.csv",rows)


if __name__=="__main__":
    integrated = "--integrated" in sys.argv
    if len(sys.argv)>1 and sys.argv[1].isdigit():
        worker(int(sys.argv[1]),integrated)
    else:
        main(integrated)
