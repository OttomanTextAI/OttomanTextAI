"""Independent geometry and stroke evaluation. Development or validation only."""
from unittest.mock import patch
import sys
import cv2
import numpy as np
import evaluate_binary as base
from curved_pages import CASES, sample, project
from src.image_enhancement import preprocess as pp
from src.image_enhancement.dewarp import estimate

OUT = base.OUT.parent/"stage12"


def geometry(image,method):
    # Observe the actual existing BGR warps, excluding estimator previews and masks.
    H = np.eye(3)
    def capture(func):
        def call(src,m,*args,**kwargs):
            nonlocal H
            if src.ndim==3:
                H = (np.vstack([m,[0,0,1]]) if len(m)==2 else m)@H
            return func(src,m,*args,**kwargs)
        return call
    opts = dict(orientation=dict(enabled=False),perspective=dict(enabled=method in ("B3","B4")),
                deskew=dict(enabled=method!="B3",method="robust" if method=="B2" else "legacy"))
    config = pp._load_preprocessing_config()
    with patch.object(cv2,"warpAffine",capture(cv2.warpAffine)), patch.object(cv2,"warpPerspective",capture(cv2.warpPerspective)):
        out = pp._apply_geometry(image,config,pp.load_pipeline_parameters(config),pp.StageSettings(opts))
    return out,H


def transform(field,x,y):
    if field is None or not field.dy.any():
        return x,y
    out = y.copy()
    if np.array_equal(x,np.broadcast_to(np.arange(x.shape[1]),x.shape)) and field.shape==x.shape:
        for i in range(len(field.levels)-1):
            a,b = field.levels[i:i+2]
            lo,hi = a+field.dy[i],b+field.dy[i+1]
            mask = (y>=lo)&(y<=hi)
            np.copyto(out,a+(y-lo)*(b-a)/(hi-lo),where=mask,casting="unsafe")
        return x,out
    for j in range(0,len(x),24):
        sl = slice(j,j+24)
        pts = np.stack((np.clip(x[sl],0,field.shape[1]-1),y[sl]),axis=-1)
        out[sl] = field.points(pts,forward=True)[...,1]
    return x,out


def inside(x,y,shape):
    return (x>=0)&(x<=shape[1]-1)&(y>=0)&(y<=shape[0]-1)


def metrics(out,truth,lines,fx,fy,H,field,first=False):
    h,w = fx.shape
    yy,xx = np.indices(fx.shape,dtype=np.float32)
    if first:
        u,v = project(*transform(field,fx,fy),H)
    else:
        u,v = transform(field,*project(fx,fy,H))
    ok = inside(u,v,out.shape)&inside(fx,fy,(h,w))
    # Pull the observed output back via the known injection followed by
    # the executed geometry. Geometry scores below use independent clean targets.
    registered = cv2.remap(base.grey(out),u,v,cv2.INTER_LINEAR,borderValue=255)
    registered[~ok] = 255
    info = base.measure(registered,truth,np.eye(3))
    dx = u-xx-(out.shape[1]-w)/2
    dy = v-yy-(out.shape[0]-h)/2
    idx = tuple(np.rint(lines[...,::-1]).astype(int).transpose(2,0,1))
    residual = dy[idx]
    x = lines[0,:,0]
    trend = np.polynomial.polynomial
    detrend = residual-trend.polyval(x,trend.polyfit(x,residual.T,1))
    angle = np.arctan2(np.diff(v[idx][:,[0,-1]]),np.diff(u[idx][:,[0,-1]]))
    target = np.arctan2(np.diff(lines[:,[0,-1],1]),np.diff(lines[:,[0,-1],0]))
    err = np.hypot(dx,dy)
    info.update(curve=float(np.sqrt(np.mean(detrend**2))),baseline=float(np.mean(abs(residual))),
                direction=float(np.mean(abs(np.degrees(angle-target)))),field=float(err.mean()),
                crop=1-float(ok.mean()),ink_crop=1-float(ok[truth["ink"]].mean()))
    # Jacobian of the executed source -> corrected transform on an independent grid.
    a,b = np.indices((h,w),dtype=np.float32)
    U,V = (project(*transform(field,b,a),H) if first else transform(field,*project(b,a,H)))
    uy,ux = np.gradient(U)
    vy,vx = np.gradient(V)
    det = ux*vy-uy*vx
    sx,sy = np.hypot(ux,vx),np.hypot(uy,vy)
    info.update(jac_min=float(det.min()),invalid=float((det<=0).mean()),
                scale=float(max(abs(sx-1).max(),abs(sy-1).max())),
                aspect=float(np.max(abs(sx/np.maximum(sy,1e-6)-1))),
                valid=float(inside(U,V,out.shape).mean()))
    if field is not None:
        p = lines.copy()
        p[...,0] = np.clip(p[...,0],0,field.shape[1]-1)
        back = field.points(field.points(p,forward=True))
        info["roundtrip"] = float(abs(back-p).max())
    else:
        info["roundtrip"] = None
    return info,registered,err


def save(folder,name,img):
    if not cv2.imwrite(str(folder/(name+".png")),img):
        raise OSError(name)


def panel(folder,raw,out,f,registered,err,m):
    overlay = raw.copy()
    for line in f.lines:
        cv2.polylines(overlay,[np.rint(line).astype(np.int32)],False,(20,30,245),2)
        for p in line:
            cv2.circle(overlay,tuple(p.astype(int)),3,(0,220,180),-1)
    save(folder,"lines",overlay)
    mesh = raw.copy()
    for y in range(0,len(raw),32):
        xy = np.column_stack((np.arange(raw.shape[1]),np.full(raw.shape[1],y)))
        cv2.polylines(mesh,[np.rint(f.points(xy)).astype(np.int32)],False,(240,100,0),1)
    mesh[:,::40] = (230,130,40)
    save(folder,"mesh",mesh)
    yy,xx = np.indices(f.shape,dtype=np.float32)
    dy = f.apply(yy)-yy
    for name,v in (("dy",dy),("dx",xx*0),("error",err)):
        save(folder,name,cv2.applyColorMap(np.clip(128+v*4,0,255).astype(np.uint8),cv2.COLORMAP_TURBO))
    lost = m["ink"] & (cv2.threshold(registered,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)[1]>0)
    save(folder,"lost",lost.astype(np.uint8)*255)
    save(folder,"zoom",cv2.resize(np.vstack([a[108:198,:413] for a in (raw,out)]),None,
                                    fx=2,fy=2,interpolation=cv2.INTER_NEAREST))


def run(split):
    root = OUT/split
    rows = []
    for case in CASES:
        raw,clean,m,lines,fx,fy = sample(split,case)
        folder = root/case
        folder.mkdir(exist_ok=True,parents=True)
        save(folder,"raw",raw)
        save(folder,"clean",clean)
        np.savez_compressed(folder/"truth.npz",fx=fx,fy=fy,baselines=lines,**m)
        def record(name,out,H=np.eye(3),f=None,first=False):
            info,registered,err = metrics(out,m,lines,fx,fy,H,f,first)
            rows.append(dict(case=case,method=name,reason=f.reason if f else "base",
                score=f.confidence if f else None,count=len(f.lines) if f else None,
                changed=int(f.dy.any()) if f else int(not np.allclose(H,np.eye(3))),**info))
            save(folder,name,out)
            if name=="E4":
                panel(folder,raw,out,f,registered,err,m)
                np.savez_compressed(folder/"estimate.npz",levels=f.levels,dy=f.dy,lines=f.lines,valid=f.valid_mask())
        record("B0",raw)
        for k in ("B1","B2","B3","B4"):
            global_image,H = geometry(raw,k)
            record(k,global_image,H)
        for i,method in enumerate(("poly","shared","mesh","guarded"),1):
            f = estimate(raw,method)
            record(f"E{i}",f.apply(raw),f=f)
        other = estimate(global_image)
        record("after",other.apply(global_image),H,other)
        record("combined",other.apply(raw,homography=H),H,other)
        before,M = geometry(f.apply(raw),"B4")
        record("before",before,M,f,True)
        for color,image in (("gray",base.grey(raw)),("color",raw)):
            for key,mode in (("linear",1),("cubic",2),("nearest",0)):
                record(color+key,f.apply(image,mode),f=f)
        base.table(root/"metrics.csv",rows)
        print(case,flush=True)


def verify_pipeline(split):
    """Measure the actual guarded path including its fallback."""
    import csv
    if split not in ("development","validation"):
        raise ValueError(split)
    root = OUT/split
    with (root/"metrics.csv").open() as stream:
        rows = [r for r in csv.DictReader(stream) if r["method"]!="integrated"]
    config = pp._load_preprocessing_config()
    settings = pp.StageSettings(dict(orientation=dict(enabled=False),dewarp=dict(method="guarded")))
    for case in CASES:
        folder = root/case
        raw,_,m,lines,fx,fy = sample(split,case)
        result = pp._apply_geometry(raw,config,pp.load_pipeline_parameters(config),settings)
        g,H = geometry(raw,"B4")
        f = estimate(g)
        info = metrics(result,m,lines,fx,fy,H,f)[0]
        rows.append(dict(case=case,method="integrated",reason=f.reason,score=f.confidence,
                         count=len(f.lines),changed=int(f.dy.any() or not np.allclose(H,np.eye(3))),**info))
        save(folder,"integrated",result)
        np.savez_compressed(folder/"geometry.npz",matrix=H,levels=f.levels,dy=f.dy,
                            source_shape=raw.shape[:2],valid=f.valid_mask(raw.shape,H))
    base.table(root/"metrics.csv",rows)


if __name__=="__main__":
    if "--verify" not in sys.argv:
        run(sys.argv[1])
    verify_pipeline(sys.argv[1])
