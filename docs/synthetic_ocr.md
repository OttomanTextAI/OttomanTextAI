# Sentetik Osmanlıca OCR satırları

`src/synthetic_ocr` Arap harfli Osmanlıca metinden tek satırlık OCR görüntüleri
çizer. Metin HarfBuzz ile şekillendirilir, FreeType ile rasterleştirilir.
Harf birleşmesi, lam-elif ve hareke yerleşimi fonttan gelir. Ardından isteğe
bağlı olarak hafif bozulmalar (augmentation) uygulanır.

Durum: altyapı ve test örnekleri hazır. Gerçek eğitim verisi henüz
üretilmiyor. Şunlar OCR sorumlusuyla kesinleşene kadar bekliyor:

- Unicode normalizasyon kuralları (`normalization.char_map` şimdilik boş),
- metin havuzu,
- ALTO çıktı biçimi,
- pilot veri üretimi.

Mevcut OCR eğitim, inference ve görüntü iyileştirme modülleri bu çalışmada
değiştirilmedi.

## Kurulum

```bash
pip install -r requirements/synthetic_ocr.txt
```

Bu dosya şu paketleri kurar:

- uharfbuzz, freetype-py, fontTools: şekillendirme, rasterleştirme ve font kapsamı.
- OpenCV: augmentation.
- python-bidi: yalnızca testlerde, Unicode bidi karşılaştırması için.

Paketler kurulu değilse ilgili testler gerekçesiyle atlanır (`SKIPPED ...
is not installed`). Genel `pytest` çalıştırması bu yüzden bozulmaz.

## Fontlar

Font dosyaları repoda tutulmaz. Sabitlenmiş sürümleri resmi GitHub
sürümlerinden indirmek için:

```bash
python scripts/synthetic_ocr/fetch_fonts.py            # indir ve doğrula
python scripts/synthetic_ocr/fetch_fonts.py --check    # yalnızca kurulu dosyaları doğrula
python scripts/synthetic_ocr/fetch_fonts.py --archive-dir D:/indirilenler   # çevrimdışı
```

- Liste ve hash değerleri `configs/synthetic_ocr_fonts.yaml` dosyasındadır.
- Script arşivin ve içinden çıkan her dosyanın SHA-256 değerini kontrol eder ve lisansın SIL OFL 1.1 olduğunu doğrular. Hash tutmazsa hiçbir şey yazılmaz.
- Çıktı `data/raw/fonts/<aile>/` klasörüne gider (git yok sayar). Font dosyaları lisans metniyle (`OFL.txt`) birlikte iner. Sürüm, kaynak ve hash'ler `fonts.lock.json` dosyasına yazılır.

| Font | Sürüm | Eksik karakterler |
|---|---|---|
| Amiri | 1.003 | — |
| Scheherazade New | 4.500 | — |
| Noto Naskh Arabic | 2.021 | Latin `( ) -` |
| Aref Ruqaa | 1.008 | `ۋ` (U+06CB), `٫ ٬` (U+066B/066C) |

Fontta olmayan bir karakter içeren satır başka fontla tamamlanmaz;
`font_coverage` hatasıyla reddedilir.

Font kapsamı raporu `data/processed/synthetic_ocr/font_report.json` ve
`font_report.md` dosyalarına yazılır:

```bash
python scripts/synthetic_ocr/font_report.py
```

Rapor her font için şunları gösterir: karakter grubu kapsamı, harf
birleşmesi, lam-elif, hareke yerleşimi ve RTL sırası.

## Örnek çizim

```bash
python scripts/synthetic_ocr/render_samples.py
python scripts/synthetic_ocr/render_samples.py --font yol/font.ttf --seed 7
```

Script sabit test satırlarını çizer. Çıktı `data/processed/synthetic_ocr/samples/` klasörüne gider:

- `NNN.png`: her kabul edilen satırın görüntüsü,
- `samples.jsonl`: metin, font, parametreler, baseline ve satır çokgeni,
- `rejected.jsonl`: reddedilen satırlar ve hata kodları,
- `preview.png`: tüm görüntülerin alt alta dizildiği önizleme.

Ayarlar `configs/synthetic_ocr.yaml` dosyasındadır: fontlar, boyut, kenar
boşluğu, renkler, yön ve normalizasyon. Aynı seed ve örnek numarası her
zaman aynı görüntüyü verir.

Bir satır şu durumlarda reddedilir; bu kodlar `errors.py` içinde listelenir:

- font kapsamı eksik (`font_coverage`),
- font harfleri birleştirmiyor (`no_arabic_joining`),
- desteklenmeyen bidi yapısı (`unsupported_bidi`): açık yön kontrol karakterleri, satır içi paragraf ayırıcı, eşleştirme verisi olmayan açılış/kapanış işaretleri,
- eksik glif,
- kenara taşma,
- boş görüntü.

## Augmentation

Augmentation `src/synthetic_ocr/augment.py` modülündedir ve varsayılan olarak
kapalıdır (`augmentation.enabled: false`). İşlemler şu sırayla uygulanır:

1. eğiklik (en fazla ±2°)
2. mürekkep kalınlaşma/incelme
3. kâğıt dokusu
4. aydınlatma
5. leke
6. Gaussian blur
7. gürültü

- **Seviyeler:** `low` (varsayılan) ve `medium`. İşlem bazında ayar `operations` altında yapılır, örneğin `blur: {enabled: false}`. Sabit üst sınırları aşan değerler config yüklenirken reddedilir.
- **Bağımsızlık:** her işlem `(seed, örnek no, işlem)` ile tohumlanan kendi rastgele akışını kullanır. Bir işlemi kapatmak diğerlerinin sonucunu değiştirmez.
- **Metadata:** uygulanan işlemler ve parametreleri, seviye ve seed kaydedilir. Eğiklikte baseline ve satır çokgeni görüntüyle aynı matrisle dönüştürülür.
- **Sonradan kontrol:** sonuç şu kodlarla reddedilebilir:
  - `augment_blank`: mürekkep kayboldu,
  - `augment_clipped`: mürekkep veya baseline kenara taştı,
  - `augment_unreadable`: kontrast düştü, mürekkep soldu ya da mürekkep miktarı aşırı değişti.

Orijinal, low ve medium sonuçlarını yan yana gösteren önizleme:

```bash
python scripts/synthetic_ocr/augment_preview.py
```

Çıktı `data/processed/synthetic_ocr/augment_preview/` klasörüne gider:

- `preview.png`: baseline kırmızı, satır çokgeni mavi çizili,
- `preview_plain.png`: aynı görüntü, çizgisiz,
- `metadata.jsonl` ve `rejected.jsonl`.

## Testler

```bash
python -m pytest tests/test_synthetic_ocr.py tests/test_synthetic_ocr_validation.py tests/test_synthetic_ocr_augment.py
SYNTHETIC_OCR_TEST_FONT=data/raw/fonts/aref_ruqaa/ArefRuqaa-Regular.ttf python -m pytest tests/test_synthetic_ocr.py
```

- `test_synthetic_ocr.py`: normalizasyon, bidi, şekillendirme, çizim kontrolleri ve örnekleme. Font seçilmezse önce indirilmiş OFL fontları denenir, sonra sistem fontları. `SYNTHETIC_OCR_TEST_FONT` ile belirli bir font seçilebilir.
- `test_synthetic_ocr_validation.py`:
  - python-bidi ile karşılaştırma: rastgele metinler ve parantez/rakam durumları. Karşılaştırma aynalamasız yapılır; python-bidi parantezleri aynalamaz, HarfBuzz aynalar.
  - Desteklenmeyen metnin reddedilmesi.
  - Font indirme: sahte arşivle hash ve lisans hataları.
  - Font raporu: indirilmiş OFL fontlarında çalışır, fontlar yoksa atlanır.
- `test_synthetic_ocr_augment.py`:
  - seed tekrarlanabilirliği ve işlemlerin bağımsızlığı,
  - seviye sınırları,
  - eğiklikte baseline ve çokgen dönüşümü,
  - sonradan kontroller.

## Bilinen sınırlar

- **Bidi:** basitleştirilmiş UBA kullanılır; satır tek paragraf ve yön sabit kabul edilir. Açık yön kontrolleri desteklenmez; bu tür metin çizilmez, reddedilir.
- **Font:** yedek font kullanılmaz. Eksik karakterli satırlar o fontla üretilmez.
- **Konumlandırma:** glifler tam piksel konumlarına yerleştirilir.
- **Augmentation:** `medium` seviyede örneklerin yaklaşık %5'i kontrollere takılıp reddedilir.
- **Kraken:** uçtan uca eğitim denemesi henüz yapılmadı.
