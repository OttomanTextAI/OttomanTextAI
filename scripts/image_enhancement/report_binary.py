"""Local, offline stage 10 report. Reuse stage 9 plots, tables and case titles."""
import csv
from statistics import mean

import report_faint as prior

ROOT = prior.root.parent/"stage10"
GRAY = "contrast faint_contrast background_sd halo faint_signal cnr dprime continuity recall_mean thin_signal links_signal dots_signal marks_signal bleed_signal spots_signal fibres_signal".split()
LOW = "broken false_connection fragmentation false_ink leakage width_error_px background_sd halo bleed_signal spots_signal fibres_signal".split()


def read(path):
    with path.open(encoding="utf8") as stream:
        return list(csv.DictReader(stream))


def aggregate(rows, keys):
    for method in dict.fromkeys(r["method"] for r in rows):
        row = dict(method=method)
        for k in keys:
            valid = [(float(r[k]), r["case"]) for r in rows if r["method"] == method and r[k]]
            if valid:
                v, case = (max if k in LOW else min)(valid)
                row[k] = f'{mean(x for x, _ in valid):.4f} ({len(valid)})<br><a href="#{case}">{case} {v:.4f}</a>'
            else:
                row[k] = "—"
        yield row


def summary(rows, keys):
    prior.doc.append('<div><table><tr><th>Girdi / yöntem</th>'+''.join(f'<th>{k}</th>' for k in keys)+'</tr>')
    for r in aggregate(rows, keys):
        prior.doc.append('<tr><td>'+r["method"]+'</td>'+''.join(f'<td>{r[k]}</td>' for k in keys)+'</tr>')
    prior.doc.append('</table></div>')


def generate(split):
    folder = ROOT/split
    gray, binary, curves = [read(folder/(name+".csv")) for name in ("gray","binary","curves")]
    keys = list(binary[0])[3:]
    for r in gray+binary+curves:
        r["method"] = r["input"]+(" / "+r["method"] if "method" in r else "")
    prior.methods = dict.fromkeys(r["input"] for r in gray)
    doc = prior.doc = ['''<!doctype html><html lang="tr"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Mürekkep ve eşikleme</title>
    <style>body{font:16px/1.5 system-ui;color:#183345;background:#f4f5ef;margin:3%}
    h1,h2{line-height:1.15}article,section{background:white;border-top:4px solid #08796c;padding:2%;margin:20px 0}
    a{color:#085d60}div{overflow:auto;max-height:65vh}table{border-collapse:collapse;font:14px monospace}
    td,th{white-space:nowrap;text-align:right;padding:8px;border-bottom:1px solid #cedad8}
    th,td:first-child{background:#193b51;color:white;position:sticky;left:0}th{top:0;z-index:1}th:first-child{z-index:2}
    tr:hover{background:#fff1ca}img{max-width:100%}summary,button{cursor:pointer;padding:8px;font-weight:600}
    </style><script>function toggle(b){document.querySelectorAll('.'+b.dataset.line).forEach(g=>{
    g.style.display=g.style.display?'':'none';b.style.opacity=g.style.display?.45:1})}</script>''']
    add = doc.append
    add(f'<h1 id="top">Aşama 10 · {split}</h1><a href="../rapor.html">Ölçüm dizini</a>')
    add('<p>24 sentetik sayfa · 864 ikili çıktı. OCR ölçülmedi. Validation daha önce kullanıldı. '
        'Hücrelerde ortalama (geçerli sayfa sayısı) ve en kötü senaryo ile değeri gösterilir. '
        'Boş payda — ile işaretlidir. light aydınlatma düzeltmesini, e5 korumalı soluk iz yöntemini gösterir.</p>')
    for title, rows, fields in (("İkili karar",binary,keys),("Gri sinyal",gray,GRAY)):
        add(f'<section><h2>{title}</h2>')
        summary(rows, fields)
        add('</section>')
    add(' · '.join(f'<a href="{n}.csv">{n}.csv</a>' for n in ("gray","binary","summary","curves","equality")))
    for case in dict.fromkeys(r["case"] for r in gray):
        add(f'<article id="{case}"><h2>{prior.titles[case]}</h2><a href="#top">Özet</a>')
        add(f'<p>Manuscript aynı zamanda E5 girdisidir. Eşik yüzeyleri gri düzeylerdedir.</p>'
            f'<a href="{case}.png"><img loading="lazy" src="{case}.png" alt="{case}"></a>')
        for err, title in (("lost","Kayıp mürekkep"),("added","Sahte ön plan")):
            add(f'<h3>{title} · beyaz hata pikselleri</h3>')
            for m in ("multi","trust"):
                path = f"{case}_{m}_{err}.png"
                add(f'<a href="{path}"><img loading="lazy" width="49%" src="{path}" alt="{m}"></a>')
            add('<p>Solda E5 + multi, sağda E5 + trust</p>')
        for title, rows, fields in (("İkili ölçümler",binary,keys),("Gri sinyal",gray,GRAY)):
            add(f'<details><summary>{title}</summary>')
            prior.table([r for r in rows if r["case"]==case], fields)
            add('</details>')
        prior.plot(case, curves)
        add('</article>')
    (folder/"index.html").write_text("".join(doc)+"</html>",encoding="utf8")


if __name__ == "__main__":
    for split in ("development","validation"):
        generate(split)
    prior.doc = [prior.doc[0],'''<h1>Aşama 10 · Mürekkep koruma</h1>
    <h2><a href="development/index.html">Development</a> · <a href="validation/index.html">Validation</a></h2>
    <p>Ölçekler 1 / 2 / 3 sırasıyla 0,67 / 2,7 / 6 MP. Süre saniye, bellek MiB.
    before ve after E5 sürümleridir. Tekil eşikleyiciler ham gri girdiyi kullanır.
    <a href="samples.csv">Örnekler</a> · <a href="performance.json">Ortam</a> ·
    <a href="performance.csv">Dağılımlar</a></p>''']
    rows = read(ROOT/"performance.csv")
    for r in rows:
        r["method"] = " ".join((r["scale"],r["method"],r["state"]))
    prior.table(rows,list(rows[0])[3:])
    (ROOT/"rapor.html").write_text("".join(prior.doc)+"</html>",encoding="utf8")
