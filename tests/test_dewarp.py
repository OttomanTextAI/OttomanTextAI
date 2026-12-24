"""Geometry, correspondence and mutation controls for stage 12."""
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest
import yaml

from src.image_enhancement.dewarp import Field, estimate
from src.image_enhancement import preprocess as pp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts/image_enhancement"))
from curved_pages import sample
from evaluate_dewarp import metrics, transform


def mesh(amplitude=6):
    d = np.zeros((3,121),np.float32)
    d[1] = amplitude*np.sin(np.linspace(0,np.pi,121))
    return Field((101,121),np.array([0,50,100]),d,np.empty((0,)),1.,"test")


def test_coordinates():
    f = mesh()
    p = np.array([[60,25],[60,50],[60,75],[0,100],[120,0]])
    assert np.allclose(f.points(p)[:,1],[28,56,78,100,0])
    rng = np.random.default_rng(12)
    vertices = rng.random((8,35,2))*[120,100]
    assert np.max(abs(f.points(f.points(vertices),forward=True)-vertices))<1e-8
    y,x = np.indices(f.shape,dtype=np.float32)
    v = transform(f,x,y)[1]
    assert np.allclose(v,f.points(np.stack([x,y],axis=2),forward=True)[...,1],atol=1e-5)
    assert f.valid_mask().all()


@pytest.mark.parametrize("amplitude",[21,55,-65,float("nan")])
def test_reject_fold_or_excess_scale(amplitude):
    with pytest.raises(ValueError):
        mesh(amplitude)


def test_no_clipping_or_holes():
    f = mesh()
    a = np.full(f.shape,255,np.uint8)
    a[[0,-1]] = 0
    cv2.circle(a,(60,50),9,0,2)
    a[21,30:90] = 0
    for mode in (0,1,2):
        b = f.apply(a,mode,rows=9)
        assert np.array_equal(b,f.apply(a,mode,rows=120))
        assert not b[[0,-1]].any() and b[44,60]==255
        assert (b[12:26,30:90].min(axis=0)<150).all()


def test_composite():
    f = mesh()
    img = np.zeros(f.shape,np.uint8)
    img[56,58] = 255
    matrix = np.eye(3)
    matrix[0,2] = 2
    assert f.apply(img,homography=matrix)[50,60]==255
    assert not f.valid_mask(img.shape,matrix)[:,:2].any()
    matrix[0,0] = -1
    with pytest.raises(ValueError):
        f.apply(img,homography=matrix)


@pytest.mark.parametrize("method",["legacy","robust"])
def test_composed_pipeline(method):
    from evaluate_dewarp import geometry
    raw = sample("development","rotation")[0]
    global_image,H = geometry(raw,"B4" if method=="legacy" else "B2")
    config = pp._load_preprocessing_config()
    opts = pp.StageSettings(dict(orientation=dict(enabled=False),dewarp=dict(method="guarded"),
                                perspective=dict(enabled=method=="legacy"),deskew=dict(method=method)))
    actual = pp._apply_geometry(raw,config,pp.load_pipeline_parameters(config),opts)
    field = estimate(global_image)
    expected = field.apply(raw,homography=H) if field.dy.any() else global_image
    assert np.array_equal(actual,expected)


@pytest.mark.parametrize("shape",[(1,1),(4,9),(120,240)])
@pytest.mark.parametrize("value",[0,113,255])
def test_blank(shape,value):
    a = np.full(shape,value,np.uint8)
    assert estimate(a).apply(a) is a


@pytest.mark.parametrize("case",["flat","slope","irregular","end","columns","notes"])
def test_abstention(case):
    a = sample("development",case)[0]
    assert estimate(a).apply(a) is a


def test_known_error_mutation():
    raw,clean,m,lines,x,y = sample("development","strong")
    f = estimate(raw)
    assert f.reason=="applied" and len(f.lines)>=3
    b = metrics(raw,m,lines,x,y,np.eye(3),None)[0]
    c = metrics(f.apply(raw),m,lines,x,y,np.eye(3),f)[0]
    assert c["curve"] < b["curve"]*.6 and c["invalid"]==0 and not c["ink_crop"]
    yy,xx = np.indices(x.shape,dtype=np.float32)
    H = np.eye(3)
    H[0,2] = 210
    z = metrics(clean,m,lines,xx,yy,H,None)[0]
    assert z["field"]==pytest.approx(210) and z["ink_crop"]>0
    H[0,0] = -1
    assert metrics(clean,m,lines,xx,yy,H,None)[0]["invalid"]==1


def test_opt_in(tmp_path):
    raw = sample("development","medium")[0]
    opts = {"method":"guarded","min_confidence":.72}
    cfg = yaml.safe_load((ROOT/"configs/image_enhancement.yaml").read_text("utf8"))
    cfg["pipeline"]["dewarp"] = opts
    path = tmp_path/"test.yaml"
    path.write_text(yaml.safe_dump(cfg),encoding="utf8")
    def process(a,extra=None,config=None):
        return pp.preprocess_image(a,profile="manuscript",config_path=config,stage_overrides={
            "orientation":{"enabled":False},"perspective":{"enabled":False},
            "deskew":{"enabled":False},"dewarp":extra or {}})
    before = process(raw)
    out = process(raw,opts)
    assert np.array_equal(out,process(raw,config=path))
    assert np.array_equal(out,process(estimate(raw).apply(raw)))
    assert not np.array_equal(before,out) and len(np.unique(out))>2
    assert np.array_equal(before,process(raw,{"enabled":False},path))
    for bad in ({"method":"mesh"},{"min_confidence":True},{"min_confidence":-1},{"min_confidence":1.5}):
        with pytest.raises((ValueError,TypeError)):
            process(raw,bad)
