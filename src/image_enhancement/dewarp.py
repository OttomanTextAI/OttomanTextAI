"""Vertical page geometry in pixel centres. Positive dy samples lower source rows."""
from dataclasses import dataclass
import time

import cv2
import numpy as np

from .paper_background import to_working_size
from .background_estimation import estimate_max_stroke_width


@dataclass
class Field:
    shape: tuple
    levels: np.ndarray
    dy: np.ndarray
    lines: np.ndarray
    confidence: float
    reason: str

    def __post_init__(self):
        h,w = self.shape
        if h==1 and self.dy.shape==(2,w) and not self.dy.any():
            return
        if (len(self.levels)<2 or self.levels[0]!=0 or self.levels[-1]!=h-1 or
                np.any(np.diff(self.levels)<=0) or not np.isfinite(self.levels).all() or
                self.dy.shape!=(len(self.levels),w) or not np.isfinite(self.dy).all() or
                self.dy[[0,-1]].any()):
            raise ValueError("invalid mesh")
        sy, shear = self.derivatives()
        if sy.min()<.60 or sy.max()>1.40 or np.max(abs(shear),initial=0)>.55:
            raise ValueError("unsafe scale or shear")

    def derivatives(self):
        if self.shape[0]==1:
            return np.ones((1,self.shape[1])),np.zeros((1,self.shape[1]))
        return np.diff(self.dy,axis=0)/np.diff(self.levels)[:,None]+1, np.diff(self.dy,axis=1)

    def points(self, xy, *, forward=False):
        """Default maps rectified polygons to source. Forward maps source to rectified."""
        p = np.array(xy,dtype=float,copy=True)
        if self.shape[0]==1:
            return p
        x,y = p.reshape(-1,2).T
        if not np.isfinite(p).all() or (x<0).any() or (x>self.shape[1]-1).any():
            raise ValueError("invalid coordinates")
        i = x.astype(int)
        knots = self.levels[:,None]+self.dy[:,i]*(1-(x-i))+self.dy[:,np.minimum(i+1,self.shape[1]-1)]*(x-i)
        plain = np.broadcast_to(self.levels[:,None],knots.shape)
        start,end = (knots,plain) if forward else (plain,knots)
        j = np.clip((start<=y).sum(axis=0)-1,0,len(start)-2)
        k = np.arange(len(y))
        a = (y-start[j,k])/(start[j+1,k]-start[j,k])
        y[:] = end[j,k]*(1-a)+end[j+1,k]*a
        return p

    def apply(self,image,interpolation=cv2.INTER_CUBIC,rows=96,*,homography=None):
        """Optional matrix maps original pixels into this field's source canvas."""
        if (homography is None and image.shape[:2]!=self.shape) or rows<1:
            raise ValueError("mesh registration")
        if homography is None and not self.dy.any():
            return image
        h,w = self.shape
        result = np.empty((h,w)+image.shape[2:],image.dtype)
        inverse = None if homography is None else self.inverse_matrix(homography)
        xs = np.tile(np.arange(w,dtype=np.float32),(rows,1))
        for top in range(0,h,rows):
            y = np.arange(top,min(h,top+rows),dtype=np.float32)
            j = np.minimum(np.searchsorted(self.levels,y,side="right")-1,len(self.levels)-2)
            a = ((y-self.levels[j])/(self.levels[j+1]-self.levels[j])).astype(np.float32)[:,None]
            sy = y[:,None]+(1-a)*self.dy[j]+a*self.dy[j+1]
            sx = xs[:len(y)]
            sy = sy.astype(np.float32,copy=False)
            if inverse is not None:
                mapped = cv2.perspectiveTransform(cv2.merge((sx,sy)),inverse)
                sx,sy = cv2.split(mapped)
            cv2.remap(image,sx,sy,interpolation,dst=result[top:top+rows],
                      borderMode=cv2.BORDER_CONSTANT if inverse is not None else cv2.BORDER_REPLICATE,
                      borderValue=(255,)*4)
        return result

    def inverse_matrix(self, matrix):
        h,w = self.shape
        inv = np.linalg.inv(matrix)
        z = inv[2] @ np.array([[0,w-1,0,w-1],[0,0,h-1,h-1],[1,1,1,1]])
        if (not np.isfinite(inv).all() or min(z)*max(z)<=0 or
                np.any(np.linalg.det(inv)/z**3 <= 0)):
            raise ValueError("invalid global geometry")
        return inv

    def valid_mask(self, source_shape=None, homography=None):
        # Fixed top/bottom and strictly monotone columns cover the full input.
        if homography is None:
            return np.full(self.shape,255,np.uint8)
        inverse = self.inverse_matrix(homography)
        h,w = self.shape
        valid = np.empty(self.shape,np.uint8)
        for top in range(0,h,32):
            y,x = np.mgrid[top:min(top+32,h),:w]
            p = self.points(np.stack((x,y),axis=-1))
            u,v = np.moveaxis(cv2.perspectiveTransform(p,inverse),-1,0)
            valid[top:top+32] = ((u>=0)&(v>=0)&(u<=source_shape[1]-1)&(v<=source_shape[0]-1))*255
        return valid


def detect(image):
    small,_ = to_working_size(image,1120)
    gray = cv2.cvtColor(small,cv2.COLOR_BGR2GRAY) if small.ndim==3 else small
    h,w = gray.shape
    pen = int(np.clip(estimate_max_stroke_width(gray,percentile=65),2,10))
    ink = cv2.subtract(cv2.blur(gray,(41,41)),gray)
    mask = (ink>10).astype(np.uint8)
    n,labels,stats,_ = cv2.connectedComponentsWithStats(mask)
    keep = (stats[:,2]>=max(3*pen,w*.024)) & (stats[:,3]<h*.20)
    keep[0] = False
    weights = np.minimum(ink,90)*keep[labels]
    xs = np.linspace(.055*w,.945*w,31)
    peaks = []
    for x in xs:
        band = weights[:,max(0,int(x-w*.043)):int(x+w*.043)]
        p = cv2.GaussianBlur(band.mean(axis=1).astype(np.float32)[:,None],(1,0),max(1,pen*.35)).ravel()
        hi = cv2.dilate(p[:,None],np.ones((max(17,4*pen+1),1),np.uint8)).ravel()
        peaks.append(np.flatnonzero((p==hi)&(p>max(2,p.max()*.13))))
    lines = []
    for seed in peaks[15]:
        track = np.full(len(xs),np.nan)
        track[15] = seed
        for sign in (-1,1):
            last = 15
            for k in range(15+sign,31 if sign>0 else -1,sign):
                if len(peaks[k]):
                    v = min(peaks[k],key=lambda y:abs(y-track[last]))
                    if abs(v-track[last])<min(h*.06,max(10,h*.032)*abs(k-last)):
                        track[k] = v
                        last = k
        good = np.isfinite(track)
        if good.sum()<26 or not good[:2].any() or not good[-2:].any():
            continue
        ys = np.interp(xs,xs[good],track[good])
        if lines and np.min(ys-lines[-1])<max(12,pen*2):
            continue
        lines.append(ys)
    return np.array([np.column_stack((xs,y)) for y in lines]).reshape(-1,len(xs),2)*[
        (image.shape[1]-1)/(w-1),(image.shape[0]-1)/(h-1)]


def estimate(image,method="guarded",min_confidence=.72,timings=None):
    if method not in ("poly","shared","mesh","guarded") or isinstance(min_confidence,bool) or not 0<=min_confidence<=1:
        raise ValueError("invalid dewarp settings")
    h,w = image.shape[:2]
    if image.dtype!=np.uint8 or not h or not w or max(h,w)>=32767:
        raise ValueError("unsupported image")
    start = time.perf_counter()
    lines = detect(image) if min(h,w)>=96 else np.empty((0,31,2))
    if timings is not None:
        timings["lines"] = time.perf_counter()-start
    def skip(reason,score=0.):
        return Field((h,w),np.array([0,h-1]),np.zeros((2,w),np.float32),lines,score,reason)
    if len(lines)<(3 if method=="guarded" else 1):
        return skip("few_lines")
    x,y = lines[0,:,0],lines[:,:,1]
    t = np.linspace(-1,1,len(x))
    # Smooth each trace, retaining its chord (natural slope).
    sm = cv2.GaussianBlur(y,(5,1),1,borderType=cv2.BORDER_REPLICATE)
    chord = sm[:,0,None]*(1-t)/2+sm[:,-1,None]*(1+t)/2
    residual = sm-chord
    common = np.median(residual,axis=0)
    rms = np.sqrt(np.mean(common**2))
    errors = np.sqrt(np.mean((residual-common)**2,axis=1))
    confidence = float(np.mean(errors < max(.006*h,.55*rms)) * rms/(rms+np.median(errors)+1e-6))
    if method=="guarded":
        if rms<.009*h or confidence<min_confidence or np.max(abs(common))>.10*h:
            return skip("weak_consensus",confidence)
        if np.max(abs(common[7:-7])) < .50*np.max(abs(common)):
            return skip("ends_only",confidence)
    if method=="poly":
        curves = np.polynomial.polynomial.polyval(t,np.polynomial.polynomial.polyfit(t,residual.T,3))
    elif method=="mesh":
        curves = residual
    else:
        curves = np.broadcast_to(common,y.shape)
    levels = np.r_[0,np.mean(chord,axis=1),h-1]
    dy = np.zeros((len(levels),w),np.float32)
    for row,curve in zip(dy[1:-1],curves):
        row[:] = np.interp(np.arange(w),x,curve)
    try:
        return Field((h,w),levels,dy,lines,confidence,"applied")
    except ValueError:
        return skip("unsafe",confidence)
