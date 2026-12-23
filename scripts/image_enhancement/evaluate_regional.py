"""Stage 11 offline comparison."""
import sys
import cv2
import numpy as np

import evaluate_binary as base
from src.image_enhancement.regional_ink import fuse

OUT = base.OUT.parent/"stage11"


def ratio(mask, area):
    return float(mask[area].mean()) if area.any() else None


def save(folder, name, x):
    if not cv2.imwrite(str(folder/(name+".png")), x):
        raise OSError(name)


def quality(split):
    if split not in ("development","validation"):
        raise ValueError(split)
    root = OUT/split
    root.mkdir(parents=True, exist_ok=True)
    rows, errors, signals, curves = [], [], [], []
    for spec in base.specs():
        if spec["split"] != split:
            continue
        name = spec["case"]
        src, _, truth = base.page(spec)
        gray = base.s9.run(src,"B1")[0]
        x, c = base.recover(gray,source=src,confidence_map=True)
        maps = fuse(x,src,c,diagnostics=True)
        for k in ("multi","trust"):
            assert np.array_equal(maps[k],base.threshold(x,k,c)[0])
        ink = truth["ink"]
        bleed = truth["bleed"] & ~ink
        lost = (maps["multi"]==0) & (maps["trust"]!=0)
        uncertain = maps["uncertain"]>0
        for key in ("ink","faint","thick","dots","marks","bleed","fibres","spots","thin"):
            area = truth[key].copy()
            if key in ("bleed","fibres","spots"):
                area &= ~ink
            mask = lost & area
            errors.append(dict(case=name,region=key,pixels=int(area.sum()),rejected=int(mask.sum()),
                rate=ratio(lost,area),depth=ratio(maps["depth"],mask),sharp=ratio(maps["sharp"],mask),
                confidence=ratio(c,mask),regional=ratio(maps["regional"],mask)))
        for i,img in enumerate((base.grey(src),gray,base.s9.run(src,"B5")[0],x)):
            info = dict(case=name,method=f"B{i}")
            signal, curve = base.signal_metrics(img,truth,np.eye(3))
            signals.append({**info,**base.measure(img,truth,np.eye(3)),**signal})
            curves.extend({**info,**a} for a in curve)
        results = dict(B4=base.threshold(x,"otsu")[0], B5=maps["multi"], B6=maps["trust"],
                       B7=base.threshold(x,"nick")[0], **{f"E{i}":maps[f"E{i}"] for i in range(1,7)})
        for method, binary in results.items():
            u = method=="E6"
            rows.append(dict(case=name,method=method,**base.metrics(binary,truth),
                uncertain=float(uncertain.mean()) if u else None,
                ink_in_uncertain=ratio(ink,uncertain) if u else None,
                bleed_in_uncertain=ratio(bleed,uncertain) if u else None))
        folder = root/name
        folder.mkdir(exist_ok=True)
        for k,img in dict(raw=src,B3=x,**results,regional=maps["regional"],bleed=maps["bleed"],
                          uncertain=maps["uncertain"],disagree=cv2.absdiff(maps["multi"],maps["trust"]),
                          rejected=lost.astype(np.uint8)*255).items():
            save(folder,k,img)
        for k in ("B5","B6","E4","E5","E6"):
            pred = results[k]==0
            for key,mask in dict(lost=ink&~pred,added=~ink&pred,body=truth["thick"]&~pred).items():
                save(folder,k+"_"+key,mask.astype(np.uint8)*255)
        print(name,flush=True)
    for k,data in dict(binary=rows,errors=errors,gray=signals,curves=curves).items():
        base.table(root/(k+".csv"),data)


if __name__=="__main__":
    quality(sys.argv[1])
