"""One fresh process per size and method. Full path, no orientation."""
import cProfile
import hashlib
import json
import platform
import pstats
import subprocess
import sys
import time

import cv2
import numpy as np

import evaluate_regional as ex
from src.image_enhancement.preprocess import preprocess_image

root = ex.OUT
methods = dict(B5="multi",B6="trust",E6="regional")


def worker(scale, code):
    img = cv2.imread(str(root/f"page{scale}.png"))
    options = dict(orientation=dict(enabled=False), threshold=dict(enabled=True),
                   faint_ink=dict(method="guarded"),local_threshold=dict(method=methods[code]))
    samples = []
    for i in range(21):
        rss = ex.base.s9.s8.previous._peak_mb
        _,before = rss()
        start = time.perf_counter()
        out = preprocess_image(img,profile="manuscript",stage_overrides=options)
        elapsed = time.perf_counter()-start
        peak,after = rss()
        samples.append(dict(scale=scale,method=code,call=i,seconds=elapsed,before=before,
                            after=after,peak=peak,digest=hashlib.sha256(out).hexdigest()))
        del out
    assert len({r["digest"] for r in samples})==1
    print(json.dumps(samples))


def profile():
    for kind in ("normal","dense"):
        img = cv2.imread(str(root/"page3.png"))
        if kind=="dense":
            img[::5] = 198
        gray = ex.base.s9.run(img,"B1",geometry=True)[0]
        if gray.shape != img.shape[:2]:
            gray = ex.base.grey(img)
        def run(shared):
            x,c = ex.base.recover(gray,source=img,confidence_map=True)
            if shared:
                return ex.fuse(x,img,c,diagnostics=True)
            m = ex.base.threshold(x,"multi")[0]
            _,second = ex.base.recover(gray,source=img,confidence_map=True)
            return dict(multi=m,trust=ex.base.threshold(x,"trust",second)[0])
        for shared in (False,True):
            pr = cProfile.Profile()
            data = pr.runcall(run,shared)
            with (root/f"{kind}_{shared}.txt").open("w") as stream:
                pstats.Stats(pr,stream=stream).strip_dirs().sort_stats("cumulative").print_stats(55)
            if shared:
                for k in reference:
                    assert np.array_equal(reference[k],data[k])
            else:
                reference = data


def main():
    root.mkdir(exist_ok=True,parents=True)
    (root/"environment.json").write_text(json.dumps(dict(cv=cv2.__version__,numpy=np.__version__,
        threads=cv2.getNumThreads(),python=platform.python_version(),cpu=platform.processor())))
    samples,stats = [],[]
    for s in (1,2,3):
        img = ex.base.s9.s8.previous.evaluation_set.evaluation_page(3,s)[0]
        ex.save(root,f"page{s}",img)
        for code in methods:
            line = subprocess.check_output([sys.executable,__file__,str(s),code],text=True)
            rows = json.loads(line.splitlines()[-1])
            samples.extend(rows)
            ex.base.table(root/"samples.csv",samples)
            med,p95 = np.percentile([r["seconds"] for r in rows[1:]],[50,95])
            row = dict(scale=s,method=code,cold=rows[0]["seconds"],n=20,median=med,p95=p95,
                       peak=max(r["peak"] for r in rows))
            stats.append(row)
            ex.base.table(root/"performance.csv",stats)
            print(row,flush=True)
    profile()


if __name__=="__main__":
    if len(sys.argv)>1:
        worker(int(sys.argv[1]),sys.argv[2])
    else:
        main()
