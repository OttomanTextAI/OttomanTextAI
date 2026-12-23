"""Synthetic signal and topology controls for stage 11."""
import sys
from pathlib import Path
import cv2
import numpy as np
import pytest
import yaml

from src.image_enhancement.regional_ink import grow, fuse
from src.image_enhancement.ink_threshold import binarize
from src.image_enhancement import preprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts/image_enhancement"))
from regional_stress import sample


def test_geodesic_reference():
    mask = np.ones((13,19),bool)
    mask[:,10] = False
    seed = np.zeros_like(mask)
    seed[4,7] = True
    y,x = np.indices(mask.shape)
    assert np.array_equal(grow(seed,mask,5),(np.maximum(abs(y-4),abs(x-7))<=5)&(x<10))


@pytest.mark.parametrize("tone",[0,1,110,255])
def test_empty(tone):
    for shape in [(1,1),(2,7),(41,23)]:
        x = np.full(shape,tone,np.uint8)
        assert (fuse(x,x,x)["E6"]==255).all()


def test_stripe_coordinate_and_baselines():
    src = sample("mixed")[0]
    x = cv2.cvtColor(src,cv2.COLOR_BGR2GRAY)
    c = np.random.default_rng(15).integers(0,256,x.shape,np.uint8)
    before = [a.copy() for a in (x,src,c)]
    a = fuse(x,src,c,diagnostics=True,rows=500)
    b = fuse(x,src,c,diagnostics=True,rows=21)
    for k in a:
        assert np.array_equal(a[k],b[k]), k
    assert np.array_equal(a["multi"],binarize(x)[0])
    assert np.array_equal(a["trust"],binarize(x,confidence=c)[0])
    assert np.array_equal(a["E1"],np.maximum(a["multi"],a["trust"]))
    assert np.array_equal(a["E2"],np.minimum(a["multi"],a["trust"]))
    assert all(np.array_equal(u,v) for u,v in zip(before,(x,src,c)))


def test_mutate_source_and_void():
    src,ink,void,_ = sample("clean")
    x = src[:,:,0].copy()
    c = np.full_like(x,255)
    result = fuse(x,src,c)["E6"]
    assert (result[void]==255).all() and (result[ink]==0).all()
    assert (fuse(x,np.full_like(src,232),c)["E6"]==255).all()
    src[:,72:76] = 232
    assert (fuse(x,src,c)["E6"][:,72:76]==255).all()


def test_invalid():
    x = np.ones((30,40),np.uint8)
    for opt in (dict(method="E1"),dict(margin=True),dict(margin=100),dict(rows=0)):
        with pytest.raises(ValueError):
            fuse(x,x,x,**opt)
    with pytest.raises(ValueError):
        fuse(x,x.T,x)
    with pytest.raises(ValueError):
        preprocess.preprocess_image(x,stage_overrides={"local_threshold":{"method":"regional","ink_margin":-1}})


def test_registered_pipeline(tmp_path,monkeypatch):
    src = np.tile(sample("colour")[0],(3,3,1))
    opts = {"method":"regional","ink_margin":23}
    config = yaml.safe_load((ROOT/"configs/image_enhancement.yaml").read_text("utf8"))
    config["pipeline"]["local_threshold"].update(opts)
    path = tmp_path/"regional.yaml"
    path.write_text(yaml.safe_dump(config),encoding="utf8")
    def run(**kw):
        return preprocess.preprocess_image(src,profile="manuscript",**kw)
    assert np.array_equal(run(),run(config_path=path))
    calls = []
    old = preprocess.recover
    def record(*args,**kwargs):
        x,c = old(*args,**kwargs)
        calls.append((x,kwargs["source"],c))
        return x,c
    monkeypatch.setattr(preprocess,"recover",record)
    for mode in ("none","guarded"):
        settings = {"threshold":{"enabled":True},"faint_ink":{"method":mode}}
        out = run(config_path=path,stage_overrides=settings)
        assert len(calls)==1
        assert np.array_equal(out,fuse(*calls.pop(),margin=23)["E6"])
        assert np.array_equal(out,run(stage_overrides={**settings,"local_threshold":opts}))
        calls.clear()
