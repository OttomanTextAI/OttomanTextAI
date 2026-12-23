"""Separate deterministic development probes with explicit voids."""
import cv2
import numpy as np
import evaluate_regional as ex


def sample(case):
    a = np.zeros((230,380),np.uint8)
    cv2.rectangle(a,(38,43),(126,152),1,19)
    for i,width in enumerate((1,2)):
        cv2.line(a,(155,55+6*i),(344,55+6*i),1,width)
    for i in range(3):
        for j in range(i+1):
            cv2.circle(a,(172+i*62+j*9,123),3,1,-1)
    cv2.line(a,(220,160),(245,149),1,2)
    if case=="dense":
        a[::4,:]=1
    ink = a>0
    void = np.zeros_like(ink)
    void[55:141,50:115]=True
    void[57:59,155:344]=True
    void &= ~ink
    reverse = np.roll(a[:,::-1],22,axis=0)
    if case=="overlap":
        reverse = np.roll(a,5,axis=1)
    if case=="spots":
        reverse.fill(0)
        for i in range(9):
            cv2.circle(reverse,(150+i*21,103),3,1,-1)
    if case in ("clean","dense","colour","blur"):
        reverse.fill(0)
    weak = case in ("equal","sharp","overlap","mixed")
    d = a.astype(np.float32)*(35 if weak else 170)
    b = reverse.astype(np.float32)*(170 if case=="spots" else 35)
    if case in ("equal","mixed","overlap"):
        b = cv2.GaussianBlur(b,(7,7),1.3)
    if case in ("blur","mixed"):
        d = cv2.GaussianBlur(d,(7,7),1.2)
    img = np.repeat((232-d-b)[...,None],3,axis=2)
    if case=="colour":
        img[ink & (np.indices(a.shape)[1]>140)] = (55,30,180)
    if case=="mixed":
        img += np.random.default_rng(11).normal(0,5,img.shape)
    return np.clip(img,0,255).astype(np.uint8),ink,void,(reverse>0)&~ink


if __name__=="__main__":
    root = ex.OUT/"stress"
    root.mkdir(parents=True,exist_ok=True)
    rows = []
    for case in "clean equal sharp blur overlap spots colour dense mixed".split():
        src,ink,void,reverse = sample(case)
        gray = ex.base.s9.run(np.tile(src,(3,3,1)),"B1")[0][230:460,380:760]
        x,c = ex.base.recover(gray,source=src,confidence_map=True)
        data = ex.fuse(x,src,c,diagnostics=True)
        for k in ("multi","trust","E1","E2","E3","E4","E5","E6"):
            pred = data[k]==0
            rows.append(dict(case=case,method=k,recall=ex.ratio(pred,ink),
                void_kept=ex.ratio(~pred,void),leakage=ex.ratio(pred,reverse),
                extra=ex.ratio(pred,~ink)))
        ex.save(root,case,np.vstack([np.hstack([ex.base.grey(src),x,data["uncertain"]]),
                        np.hstack([data[k] for k in ("multi","trust","E6")])]))
    ex.base.table(root/"stress.csv",rows)
