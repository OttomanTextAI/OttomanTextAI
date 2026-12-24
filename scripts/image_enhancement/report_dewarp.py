"""Generate the stage 12 offline geometry report."""
from statistics import mean

import report_binary as old
from report_regional import STYLE
from evaluate_dewarp import OUT, CASES, base

FIELDS = "curve baseline direction field roundtrip scale aspect jac_min invalid crop ink_crop valid".split()
LABELS = {"raw":"Girdi","lines":"Satır izleri ve örnekler","mesh":"Ters örnekleme ağı",
          "dx":"Yatay yer değiştirme","dy":"Düşey yer değiştirme","E4":"Stage12-E4",
          "clean":"Temiz geometri","zoom":"Nokta, hareke ve ince çizgi · önce / sonra",
          "error":"Konum hatası","lost":"Kayıp mürekkep","after":"Global işlem sonrası",
          "before":"Global işlem öncesi","combined":"Tek örnekleme"}


def build(split):
    folder = OUT/split
    rows = old.read(folder/"metrics.csv")
    methods = list(dict.fromkeys(r["method"] for r in rows))
    if len(rows)!=len(CASES)*len(methods):
        raise ValueError("incomplete split")
    stroke = list(rows[0])[6:-len(FIELDS)]
    summary = []
    for method in methods:
        group = [r for r in rows if r["method"]==method]
        entry = dict(method=method,flat_changed=sum(int(r["changed"]) for r in group
                                                    if r["case"] in CASES[:6])/6)
        for k in FIELDS+stroke:
            valid = [float(r[k]) for r in group if r[k]]
            entry[k] = mean(valid) if valid else None
            entry[k+"_n"] = len(valid)
        summary.append(entry)
    base.table(folder/"summary.csv",summary)
    old.LOW.extend(FIELDS[:7]+["invalid","crop","ink_crop"])
    doc = old.prior.doc = [STYLE]
    add = doc.append
    add(f'<h1 id="top">Aşama 12 · {split}</h1><a href="../rapor.html">Dizin</a> · '
        '<a href="summary.csv">Özet CSV</a> · <a href="metrics.csv">Tüm değerler</a>')
    add('<p>20 sentetik sayfa. Ortalama (geçerli sayı) ve bağlantılı en kötü örnek. '
        'Geometrik hatalar piksel, yön derece, oranlar 0–1 ölçeğindedir. '
        'Ölçek ve en-boy sapmaları 1’den mutlak farktır. Mürekkep sonuçları temiz '
        'koordinatlara geri örneklenmiş çıktıda ölçülür. Boş payda — ile gösterilir.</p>')
    add('<h2>Geometri</h2>')
    old.summary(rows,FIELDS)
    add('<h2>Mürekkep</h2>')
    old.summary(rows,stroke)
    add('<h2>Düz kontrollerde işlem oranı</h2>')
    old.prior.table(summary,["flat_changed"])
    add(' · '.join(f'<a href="#{case}">{case}</a>' for case in CASES))
    for case in CASES:
        group = [r for r in rows if r["case"]==case]
        r = next(r for r in group if r["method"]=="E4")
        add(f'<article id="{case}"><h2>{case} · {r["reason"]}</h2>'
            f'<p>{r["count"]} iz · güven {float(r["score"]):.3f} · <a href="#top">Özet</a> · '
            f'<a href="{case}/truth.npz">Referans</a> · <a href="{case}/estimate.npz">Tahmin</a> · '
            f'<a href="{case}/geometry.npz">Pipeline ağı</a></p>'
            '<p>Merkez renk sıfır, sıcak renkler pozitif, soğuk renkler negatif. '
            'Renk aralığı ±32 px. Kayıp maskesinde beyaz hata anlamına gelir.</p><section>')
        for k in list(LABELS)+[m for m in methods if m not in LABELS]:
            link = f"{case}/{k}.png"
            add(f'<a href="{link}">{LABELS.get(k,k)}<img loading="lazy" src="{link}"></a>')
        add('</section>')
        old.prior.table(group,FIELDS)
        old.prior.table(group,stroke)
        add('</article>')
    (folder/"index.html").write_text("".join(doc)+"</html>",encoding="utf8")


if __name__=="__main__":
    for split in ("development","validation"):
        build(split)
    doc = old.prior.doc = [STYLE,'''<h1>Aşama 12 · Sayfa geometrisi</h1>
    <h2><a href="development/index.html">Development</a> · <a href="validation/index.html">Validation</a></h2>
    <p>B0 ham, B1 deskew, B2 robust deskew, B3 perspektif, B4 mevcut global sıra.
    Stage12-E1 kübik polinom, E2 ortak alan, E3 satır ağı, E4 güven kontrollü ortak alan.
    after ve before E4 işleminin B4’e göre sırasını gösterir.
    combined global dönüşümü ve E4’ü tek örneklemede uygular. integrated gerçek
    guarded yoludur. Düz kontrol oranı integrated için global hareketi de içerir,
    before / after / combined için yalnız ek dewarp hareketini sayar.</p>
    <h2>Bağımsız E4 · saniye ve MiB</h2><p>Ölçek 1, 2, 3 sırasıyla 0,67 / 2,69 / 6,05 MP.
    <a href="environment.json">Ortam</a> · <a href="samples.csv">Ölçümler</a></p>''']
    rows = old.read(OUT/"performance.csv")
    for r in rows:
        r["method"] = r["scale"]+" / "+r["reason"]
    old.prior.table(rows,list(rows[0])[2:-1])
    if (OUT/"integrated.csv").exists():
        doc.append('<h2>Global geometri ve guarded · <a href="integrated_samples.csv">Ölçümler</a></h2>')
        rows = old.read(OUT/"integrated.csv")
        for r in rows:
            r["method"] = r["scale"]
        old.prior.table(rows,["cold","median","p95","peak","n"])
    (OUT/"rapor.html").write_text("".join(doc)+"</html>",encoding="utf8")
