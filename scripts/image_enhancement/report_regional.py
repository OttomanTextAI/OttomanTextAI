"""Offline stage 11 review with linked full-resolution maps."""
import sys
from statistics import mean
import cv2

import report_binary as prev
import evaluate_regional as ex

prior = prev.prior
root = ex.OUT
STYLE = """<!doctype html><html lang="tr"><meta charset="utf-8"><title>Aşama 11</title>
<style>body{font:16px/1.5 system-ui;margin:3%;color:#163642;background:#f6f6f0}
article{background:white;padding:16px;border-top:4px solid #08796c;margin:22px auto}
a{color:#00645a}div{overflow:auto}table{font:14px monospace;border-collapse:collapse}
th,td{padding:7px;text-align:right;border-bottom:1px solid #dae3e3;white-space:nowrap}
th,td:first-child{background:#193b51;color:white;position:sticky;left:0}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:12px}
img{width:100%}summary{cursor:pointer;font-weight:bold}tr:hover{background:#fbedba}
</style><script>function toggle(b){document.querySelectorAll('.'+b.dataset.line).forEach(g=>{
g.style.display=g.style.display?'':'none'})}</script>"""
LABELS = dict(raw="Ham",B3="Optimize E5",B5="Multi",B6="Trust",disagree="Anlaşmazlık",
    rejected="Multi kabul, Trust ret",regional="Bölgesel güven",bleed="Sızıntı riski",
    uncertain="Belirsizlik",E1="Kesişim",E2="Birleşim",E3="Çekirdek ve adaylar",
    E4="Bölgesel",E5="Yapısal",E6="Belirsizlik kontrollü",B4="Otsu",B7="NICK")


def pareto(rows, gain, cost):
    return [r["method"] for r in rows if not any(
        a[gain]>=r[gain] and a[cost]<=r[cost] and (a[gain]>r[gain] or a[cost]<r[cost])
        for a in rows)]


def build(split):
    folder = root/split
    binary,gray,curves = [prev.read(folder/(k+".csv")) for k in ("binary","gray","curves")]
    for r in binary:
        img = cv2.imread(str(folder/r["case"]/(r["method"]+".png")),0)
        _,_,stats,_ = cv2.connectedComponentsWithStats((img==0).astype("uint8"))
        w,h,size = stats[1:,2:].T
        n = int(((w<=10)&(h<=10)&(size>=4)).sum())
        r["false_dots"] = str(round(n*(1-float(r["dot_precision"] or 0))))
    ex.base.table(folder/"objects.csv",binary)
    keys = list(binary[0])[2:]
    doc = prior.doc = [STYLE]
    add = doc.append
    add(f'<h1 id="top">Aşama 11 · {split}</h1><a href="../rapor.html">Dizin</a>')
    add('<p>B0 ham gri, B1 Manuscript, B2 aydınlatma, B3 optimize E5. '
        'B4–B7 ve Stage11-E1–E6 girdisi B3. Sentetik sayfalar, tekrarlı validation. '
        'Tablolarda ortalama (geçerli sayfa sayısı) ve uç örnek gösterilir. '
        'Belirsizlik sütunlarında alt satır en yüksek değerdir. Haritalar kalibre edilmiş olasılık içermez.</p>')
    prev.LOW.extend(["false_dots","uncertain","ink_in_uncertain","bleed_in_uncertain"])
    prior.methods = dict.fromkeys(r["method"] for r in gray)
    summary = []
    for m in dict.fromkeys(r["method"] for r in binary):
        group = [r for r in binary if r["method"]==m]
        row = dict(method=m)
        for key in keys:
            vals = [float(r[key]) for r in group if r[key]]
            row[key] = mean(vals) if vals else None
            row[key+"_n"] = len(vals)
        summary.append(row)
    ex.base.table(folder/"summary.csv",summary)
    for r in binary+summary:
        if r["method"].startswith("E"):
            r["method"] = "Stage11-"+r["method"]
    add('<h2>Soluk recall ↑ ve sızıntı ↓ Pareto sınırı</h2>'+', '.join(pareto(summary,"faint_recall","leakage")))
    for label, rows, fields in (("İkili karar",binary,keys),("Gri sinyal",gray,prev.GRAY)):
        add(f'<h2>{label}</h2>')
        prev.summary(rows,fields)
    add(' · '.join(f'<a href="{k}.csv">{k}</a>' for k in "summary objects errors gray curves".split()))
    for case in dict.fromkeys(r["case"] for r in gray):
        add(f'<article id="{case}"><h2>{prior.titles[case]}</h2><a href="#top">Özet</a><section>')
        for k,title in LABELS.items():
            link = f"{case}/{k}.png"
            add(f'<a href="{link}">{k} · {title}<img loading="lazy" src="{link}"></a>')
        add('</section>')
        if case in ("groups","detached","marks","all","ink","paper","links","thick"):
            add('<h3>Yakın plan</h3><section>')
            for k in ("raw","B3","B5","B6","E5","E6"):
                img = cv2.imread(str(folder/case/(k+".png")))
                y = 224 if case=="thick" else 0
                ex.save(folder/case,k+"_crop",cv2.resize(img[y:y+115,0:420],None,fx=3,fy=3,
                                                       interpolation=cv2.INTER_NEAREST))
                link = f"{case}/{k}_crop.png"
                add(f'<a href="{link}">{k}<img loading="lazy" src="{link}"></a>')
            add('</section>')
        for k in ("B5","B6","E4","E5","E6"):
            add(f'<details><summary>{k} · Kayıp, eklenen ve kalın gövde kaybı</summary><section>')
            for error in ("lost","added","body"):
                link = f"{case}/{k}_{error}.png"
                add(f'<a href="{link}"><img loading="lazy" src="{link}"></a>')
            add('</section></details>')
        prior.table([r for r in binary if r["case"]==case],keys)
        prior.table([r for r in gray if r["case"]==case],prev.GRAY)
        prior.plot(case,curves)
        add('</article>')
    (folder/"index.html").write_text("".join(doc)+"</html>",encoding="utf8")


def index():
    doc = prior.doc = [STYLE,"<h1>Aşama 11 · Bölgesel mürekkep ayrıştırma</h1>"]
    for k in ("development","validation"):
        doc.append(f'<h2><a href="{k}/index.html">{k}</a></h2>')
    scores = {r["method"]:float(r["f1"]) for r in prev.read(root/"validation/summary.csv")}
    if (root/"performance.csv").exists():
        rows = prev.read(root/"performance.csv")
        doc.append('<h2>Ölçek 1 / 2 / 3 · 0,67 / 2,7 / 6 MP · saniye ve MiB</h2>')
        for r in rows:
            r["f1"] = scores[r["method"]]
            r["median"] = float(r["median"])
        prior.table(rows,["scale","n","cold","median","p95","peak","f1"])
        for s in ("1","2","3"):
            cases = [r for r in rows if r["scale"]==s]
            doc.append(f'<p>Ölçek {s} · F1 ve medyan süre Pareto sınırı '+", ".join(pareto(cases,"f1","median"))+'</p>')
    doc.append('<h2>Stres · <a href="stress/stress.csv">CSV</a></h2>'
               '<p>Üstte ham, optimize E5, belirsizlik. Altta Multi, Trust ve Stage11-E6.</p><section>')
    for path in sorted((root/"stress").glob("*.png")):
        doc.append(f'<a href="stress/{path.name}">{path.stem}<img src="stress/{path.name}"></a>')
    (root/"rapor.html").write_text("".join(doc)+"</section></html>",encoding="utf8")


if __name__=="__main__":
    if "--index" not in sys.argv:
        for split in ("development","validation"):
            build(split)
    index()
