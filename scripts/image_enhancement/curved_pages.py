"""Deterministic geometry probes, isolated from earlier splits."""
import cv2
import numpy as np

CASES = ("flat slope end irregular columns notes mild medium strong cylinder spine s_curve "
         "perspective rotation local variable faint light dense marks").split()


def project(x,y,m):
    z = m[2,0]*x+m[2,1]*y+m[2,2]
    return tuple(((r[0]*x+r[1]*y+r[2])/z).astype(np.float32) for r in m[:2])


def sample(split,case):
    from image_enhancement_manuscript import page
    if split not in ("development","validation") or case not in CASES:
        raise ValueError("unknown probe")
    seed = (121000 if split=="development" else 122000)+CASES.index(case)
    features = ["thin","links","groups","marks"]
    if case=="dense":
        features += ["thick","kashida"]
    if case=="faint":
        features += ["faint"]
    if case=="light":
        features += ["uneven","yellow"]
    if case=="irregular":
        features += ["irregular"]
    clean,_,m = page(dict(features=features,seed=seed,parameters=dict(faint_alpha=.18,light_range=56)))
    h,w = clean.shape[:2]
    yy,xx = np.indices((h,w),np.float32)
    t = np.linspace(0,1,w,dtype=np.float32)
    if case in ("columns","notes"):
        sl = np.s_[:,465:642] if case=="columns" else np.s_[:,:190]
        clean[sl] = 242
        for a in m.values():
            if isinstance(a,np.ndarray):
                a[sl] = 0
        if case=="notes":
            for y in range(75,500,32):
                cv2.line(clean,(12,y),(144,y-13),(38,)*3,2)
            m["body"] |= clean[:,:,0]<100
            m["ink"] |= m["body"]
        for k in ("joins","words","gaps"):
            m[k] = [a for a in m[k] if all(m["body"][y,x] for x,y in a)]
        m["centers"] = [v for v in m["centers"] if m["dots"][v[1],v[0]]]
    natural = np.zeros(w,np.float32)
    if case=="slope":
        natural = (t-.5)*38
    if case=="end":
        natural = 14*np.maximum(0,1-t*5)**2
    shift = np.rint(natural).astype(np.float32)
    if shift.any():
        clean = cv2.remap(clean,xx,yy-shift,0,borderValue=(242,)*3)
        for k,a in m.items():
            if isinstance(a,np.ndarray):
                m[k] = cv2.remap(a.astype(np.uint8),xx,yy-shift,0).astype(a.dtype)
            elif k=="centers":
                m[k] = [[x,int(y+shift[x]),r] for x,y,r in a]
            else:
                m[k] = [[(x,int(y+shift[x])) for x,y in pair] for pair in a]
    baselines = []
    for row in range(5):
        points = [a for a in m["words"] if abs(a[0][1]-70-row*112)<48]
        knots = sorted(p for a in points for p in a)
        x,y = np.array(knots).T
        xs = np.arange(55,w-55,10)
        baselines.append(np.column_stack((xs,np.interp(xs,x,y-shift[x])+shift[xs])))
    amp = dict(mild=7,medium=17,strong=34).get(case,21)
    if split=="validation":
        amp *= -.91
    curve = 4*t*(1-t)
    if case=="cylinder":
        curve = np.sqrt(1-.92*(2*t-1)**2)-np.sqrt(.08)
    if case=="spine":
        curve = 1.5*np.exp(-t*6)
    if case=="s_curve":
        curve = np.sin(2*np.pi*t)
    if case=="local":
        curve = np.exp(-((t-.34)/.14)**2)
    if case in CASES[:6]:
        curve = t*0
    d = (amp*curve).astype(np.float32)
    a = (1+.55*(yy/h-.5)) if case=="variable" else np.ones_like(yy)
    if case=="local":
        a = np.clip((yy-100)/340,0,1)
    delta = d*a
    matrix = np.eye(3)
    if case=="rotation":
        matrix[:2] = cv2.getRotationMatrix2D((w/2,h/2),2,1)
    if case=="perspective":
        matrix = cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),
                                              np.float32([[38,14],[w-24,0],[w-2,h-5],[0,h-23]]))
    fx,fy = project(xx,yy+delta,matrix)
    sx,sy = project(xx,yy,np.linalg.inv(matrix))
    inv = sy.copy()
    for _ in range(7):
        inv = sy-cv2.remap(delta,sx,inv,cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    raw = cv2.remap(clean,sx,inv,cv2.INTER_LINEAR,borderValue=(242,)*3)
    return raw,clean,m,np.array(baselines),fx,fy
