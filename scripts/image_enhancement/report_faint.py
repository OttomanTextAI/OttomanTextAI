from pathlib import Path
import csv
from html import escape

root = Path(__file__).resolve().parents[2] / "data/processed/image_enhancement/stage9"
def read(name):
    with (root / (name+".csv")).open(encoding="utf8") as f:
        return list(csv.DictReader(f))

methods={"B0":"Ham","B1":"Manuscript","B2":"Auto legacy","B3":"Manuscript + Lab","B4":"Manuscript + stretch",
"B5":"Aydınlatma","B6":"Korumalı guided","E1":"Soluk iz","E2":"MSR","E3":"Korumalı MSR",
"E4":"Aydınlatma + soluk iz","E5":"Sızıntı korumalı soluk iz","E6":"Homomorfik"}
titles={"faint":"Çok soluk mürekkep","mixed":"Karışık yoğunluk","thin":"İnce uç","thick":"Kalın uç","detached":"Ayrık noktalar","groups":"Nokta grupları","marks":"Harekeler","links":"İnce bağlantılar","kashida":"Keşide","irregular":"Düzensiz satır","fibres":"Kâğıt lifleri","spots":"Küçük lekeler","bleed":"Arka yüz sızıntısı","spine":"Kitap sırtı","uneven":"Düzensiz aydınlatma","yellow":"Sararmış kâğıt","coloured":"Renkli mürekkep","blur":"Bulanıklık","noise":"Tarama gürültüsü","curved":"Eğrisel satırlar","ink":"Birleşik kalem","paper":"Birleşik kâğıt","book":"Birleşik kitap","all":"Tüm bozulmalar"}
sections=[("Yapı ve mürekkep","f1 historical_score ink_recall faint_recall faint_contrast dot_recall dot_precision diacritic_recall thin_recall"),("Bağlantılar ve zemin","broken false_connection fragmentation thick_fill false_ink leakage background_sd halo"),("Diğer bölgesel ölçümler","width_error_px contrast kashida dot_pixels mark_pixels"),
("Mürekkep sinyali","recall_mean cnr dprime continuity faint_signal thin_signal links_signal dots_signal marks_signal"),
("Kâğıt ve ham girdiye göre sinyal farkı","fibres_signal spots_signal bleed_signal bleed_signal_delta faint_signal_delta dots_signal_delta marks_signal_delta")]
doc=['''<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Aşama 9 • Osmanlıca belge iyileştirme</title><style>
body{max-width:1300px;margin:auto;padding:3%;background:#f6f7f4;color:#183345;font:16px/1.55 system-ui}
h1,h2{line-height:1.15}a{color:#075c58}article{padding:18px;background:white;margin:20px 0;border-top:4px solid #08796c}
div{overflow:auto}table{width:100%;font:14px monospace;border-collapse:collapse}td,th{padding:7px;text-align:right;border-bottom:1px solid #dde6e9}th{background:#1d4157;color:white}tr:nth-child(2){background:#edf3fa}tr:hover{background:#ffedbd}
summary{cursor:pointer;font-weight:600;margin:14px 0}img{max-width:100%}nav{display:flex;flex-wrap:wrap;gap:12px}p{max-width:95ch}
</style><h1>Aşama 9 · Mürekkep koruma</h1><p>24 sentetik validation sayfası · 312 karşılaştırma</p>
<p>Yerel mürekkep kontrastı gri tonlardan ölçülür. Recall ve sahte ön plan ölçüleri gri çıktılarda Otsu kararına bağlıdır. Boş payda — ile gösterilir. B1 açık mavi renktedir. Önceki skora yeni ağırlık eklenmedi. OCR değerlendirmesi yapılmadı.</p>''']
def table(rows, keys, count=False):
    doc.append('<div><table><thead><tr><th>Yöntem</th>'+''.join('<th>'+k+'</th>' for k in keys)+'</tr></thead><tbody>')
    for r in rows:
        doc.append('<tr><td>'+escape(r["method"])+'</td>')
        for k in keys:
            val=r[k]
            cell=('%.5f'%float(val)) if val else '—'
            if count: cell+=' ('+str(int(r[k+'_n']))+')'
            doc.append('<td>'+cell+'</td>')
        doc.append('</tr>')
    doc.append('</tbody></table></div>')

colours = ["#374151","#0455ce","#705b77","#c04f82","#947405","#257267","#967249",
           "#d64020","#404ad5","#538342","#bd34be","#00805d","#7159c6"]


def plot(case, curves):
    data = [r for r in curves if r['case'] == case]
    faint = any(r['recall'] for r in data)
    keys = ("recall", "precision") if faint else ("ink_recall", "ink_precision")
    doc.append('<h3>Eşik duyarlılığı · '+('Soluk mürekkep' if faint else 'Tüm mürekkep')+'</h3>')
    doc.append('<p>Çizgileri gizlemek veya göstermek için yöntem kodlarını seçin.</p>')
    for name, colour in zip(methods, colours):
        doc.append(f'<button style="color:{colour}" onclick="toggle(this)" data-line="{case}{name}">{name}</button> ')
    for metric in keys:
        doc.append(f'<h4>{metric}</h4><svg viewBox="0 0 900 205" width="100%">')
        for y in (0, .25, .5, .75, 1):
            py = 170-150*y
            doc.append(f'<path d="M50 {py} H875" stroke="#dce2e8"/><text x="2" y="{py+4}">{y}</text>')
        for j, r in enumerate(data[:10]):
            doc.append(f'<text x="{53+89*j}" y="194">{int(r["level"])}</text>')
        for name, colour in zip(methods, colours):
            doc.append(f'<g class="{case}{name}" stroke="{colour}" fill="{colour}">')
            last = None
            for j, r in enumerate(a for a in data if a['method'] == name):
                if not r[metric]:
                    last = None
                    continue
                x, y = 60+89*j, 170-150*float(r[metric])
                if last:
                    doc.append(f'<path d="M{last} L{x} {y}" stroke-width="2"/>')
                doc.append(f'<circle cx="{x}" cy="{y}" r="3"><title>{name} · {float(r[metric]):.4f}</title></circle>')
                last = f"{x} {y}"
            doc.append("</g>")
        doc.append("</svg>")


doc.append("""<script>function toggle(button){
 const hidden=button.style.opacity==='0.4';
 button.style.opacity=hidden?'1':'0.4';
 for(const g of document.getElementsByClassName(button.dataset.line)) g.style.display=hidden?'':'none';
}</script>
<p>Eşikler yerel kâğıt ile piksel arasındaki gri seviye farklarıdır. Eşit aralıklı etiketler deney seviyelerini gösterir.
Sinyal sütunları 8 bit yoğunluk birimindedir. Delta değerleri ham görüntüye göredir. Güven haritalarında açık renk daha fazla destek gösterir.
E1 ve E4 sızıntıyı da koyulaştırabilir. E5 belirsiz bölgeleri değiştirmemeyi hedefler. Birleşik örnekleri ve çok soluk örneği birlikte inceleyin.</p>
<p><a href="validation/scenarios.csv">Sayfa ölçümleri</a> · <a href="validation/curves.csv">Tüm eşikler</a> · <a href="samples.csv">Süreç kayıtları</a></p>""")
def main():
    curves = read("validation/curves")
    assert len(curves) == 3120
    summary=read("validation/summary")
    pages=read("validation/scenarios")
    assert len(pages)==312 and len(summary)==13
    doc.append('<p>'+' · '.join(k+' '+v for k,v in methods.items())+'</p>')
    doc.append('<nav><a href="#perf">Süre ve bellek</a>'+''.join(f'<a href="#{k}">{v}</a>' for k,v in titles.items())+'</nav>')
    for key,title in [('summary','Ortalama ve tanımlı sayfa sayısı'),*titles.items()]:
        rows=summary if key=='summary' else [r for r in pages if r['case']==key]
        assert len(rows)==13
        doc.append(f'<article id="{key}"><h2>{title}</h2>')
        for title2,cols in sections:
            doc.append('<details '+('open' if title2!=sections[-1][0] else '')+'><summary>'+title2+'</summary>')
            table(rows,cols.split(),key=='summary')
            doc.append('</details>')
        if key != 'summary':
            plot(key, curves)
        image=f'validation/{key}.png'
        if (root/image).exists():
            doc.append(f'<a href="{image}"><img loading="lazy" src="{image}" alt="{title}"></a>')
        doc.append('<a href="#">Başa dön</a></article>')
    perf=read("performance")
    assert len(perf)==78
    doc.append('<article id="perf"><h2>Süre ve bellek</h2><p>Tekrar sayısı her satırda n sütunundadır. İlk çağrı soğuk, aynı süreçteki ikinci çağrı sıcak. İçe aktarma ve dosya okuma hariç. Süre saniye, bellek MiB. Delta son RSS ile ilk RSS farkıdır. Süreç tepesi birikimlidir. P95 yalnızca betimleyicidir.</p>')
    for scale,label in enumerate(['0,67','2,7','6,0'],1):
        for state,name in [('cold','Soğuk'),('warm','Sıcak')]:
            doc.append(f'<h3>{label} MP · {name}</h3>')
            table([r for r in perf if r['scale']==str(scale) and r["state"]==state],list(perf[0])[4:])
    doc.append('</article></html>')
    (root/'rapor.html').write_text(''.join(doc), encoding='utf8')


if __name__ == "__main__":
    main()
