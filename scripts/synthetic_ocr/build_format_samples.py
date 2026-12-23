"""
Build the first format-check package: the same ten lines as page PNG + ALTO XML
and as line PNG + .gt.txt, with previews, sources, check results and a README.

    python scripts/synthetic_ocr/build_format_samples.py
    python scripts/synthetic_ocr/build_format_samples.py --xsd alto-4-4.xsd --xlink xlink.xsd \
        --kraken-check kraken_check.json

The lines in configs/synthetic_ocr_format_samples.yaml are unverified
placeholders; the result is not training data. --xsd/--xlink add validation
against the official schema (needs lxml). --kraken-check takes the report of
check_kraken.py; it is only accepted if it was made from identical files.
Without them the README states that these checks were not run.

Writes <name>/ and <name>.zip to data/processed/synthetic_ocr/ (ignored by git).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import unicodedata
import zipfile
from pathlib import Path

import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.synthetic_ocr import LoadedFont, RenderConfig, load_config  # noqa: E402
from src.synthetic_ocr import export, export_check  # noqa: E402
from src.synthetic_ocr.font_report import markdown_table, measure  # noqa: E402
from scripts.synthetic_ocr.check_kraken import sample_hashes  # noqa: E402

DPI = 300
BLUE, RED, GREEN, GREY = (40, 90, 230), (220, 30, 30), (0, 140, 60), (90, 90, 90)


def save_png(image, path: Path) -> None:
    image = image if isinstance(image, Image.Image) else Image.fromarray(image)
    image.save(path, dpi=(DPI, DPI))


def page_overlay(xml_path: Path, scale: int = 2) -> Image.Image:
    """Boxes (blue), baselines (red) and reading start (green), drawn from the written files, enlarged."""
    data = export_check.read_alto(xml_path)
    image = Image.fromarray(export_check.read_gray(xml_path.parent / data["image"])).convert("RGB")
    image = image.resize((image.width * scale, image.height * scale), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(image)

    def up(points):   # centre of the enlarged pixel
        return [(x * scale + scale // 2, y * scale + scale // 2) for x, y in points]

    for line in data["lines"]:
        draw.polygon(up(line["polygon"]), outline=BLUE, width=2)
        draw.line(up(line["baseline"]), fill=RED, width=3)
        right, base = up(line["baseline"])[-1]
        draw.polygon([(right + 28, base), (right + 64, base - 18), (right + 64, base + 18)], fill=GREEN)
        draw.text((right + 84, base - 24), line["id"][-3:], fill=GREY, font_size=44)
    return image


def line_sheet(directory: Path, ids: list) -> Image.Image:
    """Line PNGs under each other, each with its file name."""
    images = [Image.open(directory / f"{i}.png").convert("RGB") for i in ids]
    width, label = max(im.width for im in images), 230
    sheet = Image.new("RGB", (width + label + 40, sum(im.height + 24 for im in images) + 24), (235, 235, 235))
    draw = ImageDraw.Draw(sheet)
    y = 24
    for name, image in zip(ids, images):
        draw.text((16, y + image.height // 2 - 12), f"{name}.png", fill=GREY, font_size=22)
        sheet.paste(image, (label + 20 + width - image.width, y))
        y += image.height + 24
    return sheet


def font_comparison(pages: dict) -> Image.Image:
    """The same lines in every font, next to each other."""
    images = [(name, Image.fromarray(page.image).convert("RGB")) for name, page in pages.items()]
    sheet = Image.new("RGB", (sum(im.width for _, im in images), max(im.height for _, im in images) + 60), "white")
    draw = ImageDraw.Draw(sheet)
    x = 0
    for name, image in images:
        draw.text((x + 120, 16), name, fill=GREY, font_size=32)
        sheet.paste(image, (x, 60))
        x += image.width
    return sheet


def text_facts(text: str) -> dict:
    return {
        "codepoints": " ".join(f"U+{ord(ch):04X}" for ch in text),
        "changes_under_nfc": unicodedata.normalize("NFC", text) != text,
        "changes_under_nfd": unicodedata.normalize("NFD", text) != text,
    }


def readme(spec, entries, font_table, checks, kraken) -> str:
    def status(result):
        if result is None:
            return "ÇALIŞTIRILMADI"
        return "geçti" if not result else "HATA: " + "; ".join(result)

    if kraken is None:
        kraken_text = ("Kraken bu paket hazırlanırken çalıştırılmadı. **Eğitim hattıyla uyumluluk doğrulanmış değildir.** "
                       "Kendi ortamında denemek için: `python check_kraken.py --samples .`")
    else:
        parts = [f"`-f {name}`: {r['lines']} satır, metin {'bire bir aynı' if r['text_identical'] else 'FARKLI'}"
                 for name, r in kraken["compile"].items()]
        trials = kraken.get("train") or {}
        if trials:
            train_text = "Baz modelle 1 epoch'luk eğitim denemesi (" + trials["raw"]["device"] + "): " + "; ".join(
                f"{'ham metin' if name == 'raw' else '`-u NFD`'}: {'tamamlandı' if r['exit_code'] == 0 else 'HATA'}, "
                f"modele eklenen yeni karakter: {r['new_characters']}" for name, r in trials.items()
            ) + ". Bu, komutun çalıştığını gösterir; model başarısı hakkında bir şey söylemez. "
        else:
            train_text = "`ketos train` denenmedi. "
        kraken_text = (
            f"`ketos compile` Kraken {kraken['kraken']} ile ({kraken['system']}, Python {kraken['python']}, "
            f"torch {kraken['torch']}) {'başarılı' if kraken['passed'] else 'BAŞARISIZ'}: " + "; ".join(parts) + ". "
            f"Derlenen dosyalar geri okunup kaynak metinle karşılaştırıldı.\n\n{train_text}"
            "Kaggle GPU'da ve senin kurulumunda "
            "denenmedi; aynı kontrolü orada çalıştırmak için: `python check_kraken.py --samples .`")
    rows = "\n".join(f"| {e['id']} | {e['text']} | {e['work']} | `{e['source']}` | {e['features']} |" for e in entries)
    return f"""# Sentetik Osmanlıca OCR: format doğrulama örneği (v1)

Aynı 10 satır iki formatta. Amaç yalnızca dosya biçimini ve eğitim hattını denemek.

> **Eğitim verisi değildir.** Metinler geçicidir ve transkripsiyonları doğrulanmamıştır.
> Test ve validation metinleri elimizde olmadığı için **veri sızıntısı kontrolü yapılmadı**.

## İçerik

| Yol | Ne |
|---|---|
| `alto/page_001.png`, `alto/page_001.xml` | Sayfa görüntüsü ve ALTO 4.4 XML |
| `lines/line_001.png` … `line_010.png` | Satır görüntüleri (sayfadaki satır kutularının aynısı) |
| `lines/line_001.gt.txt` … | Satır metinleri, UTF-8, BOM ve satır sonu yok |
| `previews/page_overlay.png` | Satır kutusu mavi, baseline kırmızı, okuma başlangıcı yeşil ok |
| `previews/line_sheet.png` | Satır PNG'leri bir arada |
| `previews/font_comparison.png` | Aynı satırlar Amiri ve Scheherazade New ile |
| `sources/` | Metin ve font kaynakları, satır bazında Unicode kodları |
| `checks.json`, `SHA256SUMS.txt` | Kontrol sonuçları ve dosya özetleri |
| `check_kraken.py` | `ketos compile` kontrolü |

## Biçim

- Koordinatlar piksel, tam sayı. 300 dpi, 8 bit gri, beyaz zemin. Augmentation yok.
- `BASELINE` ve `Polygon` değerleri `x y x y …` biçiminde. Baseline görüntüde soldan sağa gider; Kraken ters yöndeki baseline'da satırı döndürür. Okuma yönü `BASEDIRECTION="rtl"` ile belirtilir.
- Her `TextLine` içinde tek `String` var; `CONTENT` satırın tamamıdır. `LANG="ota"`.
- Metin mantıksal (okuma) sırasındadır ve kaynaktakiyle bire bir aynıdır. NFC/NFD uygulanmadı, ي/ی ve ك/ک birleştirilmedi, tatvil, hareke ve ZWNJ silinmedi.

## Kontroller

| Kontrol | Sonuç |
|---|---|
| ALTO yapısı, metin, kutu ve baseline'ın PNG'deki mürekkeple uyumu | {status(checks['alto'])} |
| Resmî ALTO 4.4 XSD | {status(checks['schema'])} |
| PNG ve `.gt.txt` eşleşmesi, UTF-8, metnin kaynakla aynı olması | {status(checks['pairs'])} |
| Satır PNG'leri ile sayfa pikselleri aynı | {status(checks['pixels'])} |
| RTL glif sırası ve metnin mantıksal sırası | {status(checks['rtl'])} |

{kraken_text}

## Senden netleştirmeni istediklerim

1. **NFD:** Baz model NFD metinle eğitilmiş; karakter kümesinde bileşik `آ` (U+0622) yok. Dosyalar ham kaldığı için senin komutundaki `--resize union`, `آ` için yeni bir sınıf ekler. `ketos train -u NFD` dosyaları değiştirmeden dönüşümü yalnızca eğitim sırasında yapar. Bunu kullanacak mıyız?
2. **ZWNJ (U+200C):** Satır 1 ve 3'te var ve dosyalarda korunuyor. Ama `ketos train` varsayılan RTL sıralamasında bu karakteri hedef metinden düşürüyor, yani model onu öğrenmez. Senin için sorun olur mu?
3. **Validation:** Komutta `-e` yok; bu durumda Kraken satırların %10'unu rastgele validation'a ayırıyor. MAKHZAN'ın 24 belgelik validation bölümünü `-e` ile mi vereceksin?
4. **Epoch sayısı:** Kraken 7.0.2'de `-q fixed` yazılmazsa `--epochs 15` yok sayılıyor; eğitim `--lag 5` ile erken durana kadar sürüyor. 15 epoch istiyorsan komuta `-q fixed` eklenmeli (o zaman `--lag` etkisiz kalır).
5. **Kraken sürümü:** 7.0.2 kesin mi?
6. Doğrulanmış metinler ile test ve validation metinleri ne zaman gelebilir? Pilot üretim ve sızıntı kontrolü bunları bekliyor.

## Metinler (hepsi doğrulanmamış)

`app.js` projenin web arayüzündeki örnek belgelerdir (sürüm {spec['text_source_revision']}).

| Satır | Metin | Eser | Kaynak | Denediği özellik |
|---|---|---|---|---|
{rows}

## Font

Satırlar **{spec['font_title']}** ile çizildi. Fontlar paketin içinde değil; sürüm, kaynak ve özetleri `sources/fonts.json` içinde (ikisi de SIL OFL 1.1).

- **Amiri:** Bulak matbaası nesihini örnek alan bir font. Matbu nesih için önerim bu.
- **Scheherazade New:** Daha sade ve açık bir nesih. Pilotta çeşitlilik için ikinci font olarak uygun.
- İki font da dönemin gerçek hurufatının yerini tutmaz: baskı kusuru, aşınmış harf ve mürekkep yayılması yok.

Kapsam (kapsanan / toplam karakter). Örnek satırlarda eksik glif yok. Lam-elif iki fontta da doğru çiziliyor: `ligature` tek glif, `contextual` iki uyumlu glif demek.

{font_table}"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "synthetic_ocr_format_samples.yaml")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "synthetic_ocr")
    parser.add_argument("--xsd", type=Path, help="alto-4-4.xsd")
    parser.add_argument("--xlink", type=Path, help="xlink.xsd")
    parser.add_argument("--kraken-check", type=Path, help="report written by check_kraken.py")
    args = parser.parse_args(argv)
    if bool(args.xsd) != bool(args.xlink):
        parser.error("--xsd and --xlink go together")

    spec = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    paths = {font.name: font.path for font in load_config(ROOT / "configs" / "synthetic_ocr.yaml").fonts}
    fonts = {name: LoadedFont(paths[name]) for name in dict.fromkeys([spec["font"], *spec["compare_fonts"]])}
    lock = {item["family"]: item for item in
            json.loads((ROOT / "data" / "raw" / "fonts" / "fonts.lock.json").read_text(encoding="utf-8"))}
    spec["font_title"] = f"{lock[spec['font']]['name']} {lock[spec['font']]['version']}"

    texts = [line["text"] for line in spec["lines"]]
    ids = [f"line_{i:03d}" for i in range(1, len(texts) + 1)]
    config = RenderConfig(**spec["render"])
    rendered = {name: [export.render_raw(text, font, config) for text in texts] for name, font in fonts.items()}
    pages = {name: export.compose_page(results, ids=ids, **spec["page"]) for name, results in rendered.items()}
    page = pages[spec["font"]]

    root = args.out / spec["name"]
    if root.exists():
        shutil.rmtree(root)
    for folder in ("alto", "lines", "previews", "sources"):
        (root / folder).mkdir(parents=True)

    xml_path = root / "alto" / "page_001.xml"
    save_png(page.image, root / "alto" / "page_001.png")
    xml_path.write_bytes(export.alto_xml(page, "page_001.png"))
    for line in page.lines:
        save_png(page.crop(line), root / "lines" / f"{line.id}.png")
        (root / "lines" / f"{line.id}.gt.txt").write_bytes(export.gt_txt(line.text))

    checks = {
        "alto": export_check.check_alto(xml_path, texts, ink_pad=spec["page"]["ink_pad"]),
        "schema": export_check.check_schema(xml_path, args.xsd, args.xlink) if args.xsd else None,
        "pairs": export_check.check_line_pairs(root / "lines", dict(zip(ids, texts))),
        "pixels": export_check.check_same_pixels(xml_path, root / "lines"),
        "rtl": [f"{i}: {p}" for i, result in zip(ids, rendered[spec["font"]]) for p in export_check.check_rtl(result)],
    }
    kraken = None
    if args.kraken_check:
        kraken = json.loads(args.kraken_check.read_text(encoding="utf-8"))
        if kraken["samples"] != sample_hashes(root):
            print("The Kraken report was made from different files; run check_kraken.py again.", file=sys.stderr)
            return 1

    save_png(page_overlay(xml_path), root / "previews" / "page_overlay.png")
    save_png(line_sheet(root / "lines", ids), root / "previews" / "line_sheet.png")
    save_png(font_comparison({lock[n]["name"]: pages[n] for n in spec["compare_fonts"]}),
             root / "previews" / "font_comparison.png")

    entries = [{"id": i, "status": spec["text_status"], **line, **text_facts(line["text"]),
                "box": list(placed.box), "baseline": [list(p) for p in placed.baseline]}
               for i, line, placed in zip(ids, spec["lines"], page.lines)]
    reports = [measure(fonts[name]) for name in spec["compare_fonts"]]

    def write(relative, content):
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False, indent=2) + "\n"
        (root / relative).write_bytes(content.encode("utf-8"))

    write("sources/texts.json", {"purpose": spec["purpose"], "status": spec["text_status"],
                                 "source_revision": spec["text_source_revision"], "lines": entries})
    write("sources/fonts.json", [lock[name] for name in spec["compare_fonts"]])
    write("checks.json", {"checks": {k: "not run" if v is None else v or "passed" for k, v in checks.items()},
                          "kraken": kraken or "not run", "leakage_check": "not done: no test/validation texts"})
    shutil.copyfile(ROOT / "scripts" / "synthetic_ocr" / "check_kraken.py", root / "check_kraken.py")
    write("README.md", readme(spec, entries, markdown_table(reports), checks, kraken))
    files = sorted(p for p in root.rglob("*") if p.is_file())
    write("SHA256SUMS.txt", "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}\n"
                                    for p in files))

    archive = args.out / f"{spec['name']}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(f"{spec['name']}/{path.relative_to(root).as_posix()}", (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            handle.writestr(info, path.read_bytes())

    for name, result in checks.items():
        print(f"{name}: {'not run' if result is None else result or 'passed'}")
    print(f"kraken: {'not run' if kraken is None else 'passed' if kraken['passed'] else 'FAILED'}")
    print(archive)
    failed = any(checks.values()) or (kraken is not None and not kraken["passed"])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
