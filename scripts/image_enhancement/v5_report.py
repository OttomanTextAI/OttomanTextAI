"""Local, standalone output; never embed unescaped OCR content."""
import csv
from html import escape
import json


def write_csv(path, rows):
    keys = sorted({k for row in rows for k in row})
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            data = {}
            for key, value in row.items():
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, sort_keys=True)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'"+value
                data[key] = value
            writer.writerow(data)


def write_report(out, result):
    (out/"result.json").write_text(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False,
                                             allow_nan=False), encoding="utf8")
    for key in ("summary", "documents", "pages"):
        write_csv(out/f"{key}.csv", result[key])
    write_csv(out/"lines.csv", [
        dict(line, document=r["document"], page=r["page"], method=r["method"])
        for r in result["pages"] for line in r.get("lines", [])])
    html = ['<!doctype html><meta charset="utf-8"><title>OCR v5</title>',
            '<style>body{font:16px system-ui;margin:3%}img{width:48%}pre{white-space:pre-wrap}'
            'td,th{padding:.4em;text-align:left}meter{width:13em}</style>',
            f'<h1>OCR v5 · {escape(result["status"])}</h1><a href="result.json">JSON</a>']
    first = result["summary"][0]
    html.append(f'<p>Deney {escape(first["experiment"])} · {escape(first["policy"])}</p>'
                f'<pre>{escape(json.dumps(first["rules"], ensure_ascii=False))}</pre>'
                '<h2>Kapsama</h2><p>Farklı belge kümelerinde hesaplanan CER/WER doğrudan '
                'karşılaştırılamaz. Başarı ve eşleşme oranlarının paydası hedef kümedir. '
                'Hatalar ve desteklenmeyenler sayfa sayısıdır.</p>'
                '<table><tr><th>Yöntem</th><th>Belge</th><th>Sayfa</th><th>Teknik hata</th>'
                '<th>Desteklenmeyen</th><th>Ham ile eşleşen</th><th>Dışlanan belgeler</th></tr>')
    for r in result["summary"]:
        html.append(f'<tr><th>{escape(r["method"])}</th>'
                    f'<td>{r["successful_documents"]}/{r["target_documents"]} ({r["document_success_rate"]:.1%})</td>'
                    f'<td>{r["successful_pages"]}/{r["target_pages"]} ({r["page_success_rate"]:.1%})</td>'
                    f'<td>{r["technical_errors"]}</td><td>{r["unsupported_pages"]}</td>'
                    f'<td>{r["paired_documents"]} ({r["paired_coverage"]:.1%})</td>'
                    f'<td><details><summary>{len(r["excluded_documents"])} belge</summary><pre>'
                    f'{escape(json.dumps(r["excluded_documents"], ensure_ascii=False, indent=2))}'
                    '</pre></details></td></tr>')
    html.append('</table><h2>Ortak belgeler</h2><p>Tüm sayfalarda desteklenmeyen yöntemler hariç. '
                'Boş kesişimde puan verilmez.</p><table><tr><th>Yöntem</th><th>n</th>'
                '<th>Micro CER / WER</th><th>Macro CER / WER</th></tr>')
    for r in result["summary"]:
        html.append(f'<tr><th>{escape(r["method"])}</th><td>{len(r["common_documents"])}</td>')
        for prefix in ("common_", "common_macro_"):
            rates = " / ".join(f"{r[prefix+k]:.5f}" for k in ("cer", "wer") if prefix+k in r)
            html.append(f'<td>{rates or "—"}</td>')
        html.append("</tr>")
    html.append("</table><h2>Yöntem bazında eşleştirilmiş belgeler</h2>")
    for key in ("cer", "wer", "total_seconds", "peak_rss_mb"):
        html.append(f"<h2>{key}</h2><table>")
        ceiling = max([.001]+[r[key] for r in result["summary"] if key in r])
        for r in result["summary"]:
            if key in r:
                html.append(f'<tr><th>{escape(r["method"])}</th><td><meter max="{ceiling}" '
                            f'value="{r[key]}"></meter> {r[key]:.5f}</td>'
                            f'<td>n={r["paired_documents"]}</td></tr>')
        html.append("</table>")
    for r in result["summary"]:
        html.append(f'<details><summary>{escape(r["method"])} · Δ, sıralama, hatalar</summary>'
                    f'<pre>{escape(json.dumps(r, ensure_ascii=False, indent=2))}</pre></details>')
    raw = {(r["document"], r["page"]): r.get("image") for r in result["pages"] if r["method"] == "raw"}
    for r in result["pages"]:
        title = " / ".join(r[k] for k in ("document", "page", "method", "status"))
        html.append(f'<details><summary>{escape(title)}</summary>')
        for file in (raw[r["document"], r["page"]], r.get("image")):
            if file:
                html.append(f'<img loading="lazy" src="{escape(file)}" alt="{escape(file)}">')
        for key in ("reference", "prediction", "error"):
            if key in r:
                html.append(f'<p>{key}</p><pre dir="auto">{escape(r[key])}</pre>')
        html.append("</details>")
    (out/"index.html").write_text("\n".join(html), encoding="utf8")
