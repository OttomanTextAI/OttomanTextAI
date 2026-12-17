# Görüntü iyileştirme: çalışma özeti, alternatifler ve değerlendirme

Bu belge `src/image_enhancement` modülünde beş aşamada yapılan çalışmayı,
yapılandırılabilir alternatifleri, sentetik değerlendirme sonuçlarını ve
gerçek OCR (CER/WER) değerlendirmesi için gerekenleri toplar.

> **Önemli:** Buradaki bütün kalite sonuçları sentetik görüntüler üzerindeki
> piksel ölçümleridir (F1, nokta korunması, kelime bölünmesi vb.). Gerçek OCR
> başarısı henüz ölçülmedi; bu sonuçlar OCR doğruluğunda artış olarak
> yorumlanmamalıdır. OCR etkisi Zehra'nın sabit test seti ve Kraken modeliyle
> ölçülecektir (bkz. bölüm 8).

## 1. Durum

- Üretim davranışı değişmedi: bütün alternatifler varsayılan olarak kapalıdır
  ve yalnızca açık yapılandırmayla (YAML `pipeline` bölümü veya dahili
  `stage_overrides`) etkinleşir. `enhance_image()` ve HTTP API
  `stage_overrides` kabul etmez.
- Golden çıktılar (`tests/golden/image_enhancement/`) birinci aşamada
  kaydedildi ve sonraki aşamalarda değişmedi; testler bit düzeyinde aynılığı
  denetler.
- Gerçek örnek görüntülerde (14 dosya × 5 mod, auto seçimi dahil) çıktılar
  her aşamadan sonra öncekiyle aynıdır.

## 2. Beş aşama

| Aşama | Commit | İçerik |
|---|---|---|
| 1 | `a47f715` | Golden regresyon testleri, sentetik probe'lar, bilinen sorun (xfail) testleri, `pipeline_config.py` (aşama parametreleri ve dahili override'lar), güvenli debug/performans logları |
| 2 | `d0e754d` | Bağlama duyarlı benek temizleme (`contextual`), uyarlanabilir arka plan tahmini (`morph_close` / `median`, uyarlanabilir çekirdek) |
| 3 | `f8535c1` | Robust deskew (güven skoru, projeksiyon yedeği, genişletilmiş tuval, kağıt renginde köşeler), yerel eşikleme alternatifleri (gaussian, sauvola, wolf, hysteresis, hybrid) |
| 4 | `af1be19` | Leke giderme (`masked`, `lab`), arka yüz sızıntısı sınıflandırma (`classify`), geometrik katlanma çizgisi temizleme (`geometric`), arka plana göre kontrast germe (`background_stretch`), renk korumalı gri dönüşüm (`colour_contrast`) |
| 5 | bu commit | Birleşik değerlendirme ve ablation, bağımsız sentetik değerlendirme seti, alternatif auto yöntemi (`quality`, önerilmez), paylaşılan hesaplamalar ve bellek optimizasyonu, deskew regresyon testinin güçlendirilmesi, OCR değerlendirme betiği |

## 3. Mevcut ve alternatif algoritmalar

Pipeline sırası: geometri (oryantasyon, perspektif, deskew) → gri dönüşüm →
gürültü azaltma → arka plan normalizasyonu → arka yüz sızıntısı → leke →
kontrast → çizgi temizleme → eşikleme → soluk metin kurtarma → katlanma
çizgisi (yalnızca printed-degraded) → metin onarımı → benek temizleme.

| Aşama | Mevcut (varsayılan) | Alternatif(ler) | Dosya |
|---|---|---|---|
| Deskew | `legacy` (kontur, aynı tuval, beyaz köşe) | `robust` | `deskew_robust.py` |
| Gri dönüşüm | `luminance` | `colour_contrast` (renkli başlıkları korur) | `stain_removal.py` |
| Arka plan | `gaussian` | `morph_close`, `median`, `adaptive_kernel` | `background_estimation.py` |
| Arka yüz sızıntısı | `legacy` (tüm profillerde kapalı) | `classify` | `bleed_through_classify.py` |
| Leke | `legacy` kapanış (tüm profillerde kapalı) | `masked` (gri), `lab` (renk) | `stain_removal.py`, `paper_background.py` |
| Kontrast | `clahe` | `background_stretch` | `contrast_stretch.py` |
| Yerel eşik | `none` (profil Otsu / adaptive) | `gaussian`, `sauvola`, `wolf`, `hysteresis`, `hybrid` | `threshold_local.py` |
| Katlanma çizgisi | `legacy` (yalnızca printed-degraded) | `geometric` | `fold_lines.py` |
| Benek temizleme v4 | `area` | `contextual` | `contextual_speckle.py` |
| Auto profil seçimi | `legacy` (Otsu benzerliği) | `quality` (önerilmez) | `auto_quality.py` |

## 4. Yapılandırma

Varsayılanlar `src/image_enhancement/pipeline_config.py` içindeki
`DEFAULT_PIPELINE_PARAMETERS` ile `configs/image_enhancement.yaml`
dosyasının `pipeline:` bölümünde aynıdır (bir test bunu denetler). Bir
alternatifi açmak için yöntem anahtarı değiştirilir, örnek:

```yaml
pipeline:
  fold_line_removal:
    method: geometric        # legacy | geometric
  speckle_removal_v4:
    method: contextual       # area | contextual
  deskew:
    method: robust           # legacy | robust
  local_threshold:
    method: none             # none | gaussian | sauvola | wolf | hysteresis | hybrid
  grayscale:
    method: luminance        # luminance | colour_contrast
  auto_selection:
    method: legacy           # legacy | quality (önerilmez)
enhancement:
  stain_suppression:
    method: legacy           # legacy | masked | lab (aşama profillerde kapalı)
  bleed_through:
    method: legacy           # legacy | classify (aşama profillerde kapalı)
  clahe:
    method: clahe            # clahe | background_stretch
```

Değerlendirme için aynı ayarlar `preprocess_image(..., stage_overrides=...)`
ile tek çağrıda verilebilir; bilinmeyen aşama, parametre veya geçersiz
değer görüntü işlenmeden hata verir.

## 5. Bağımsız sentetik değerlendirme

- Geliştirme sayfaları: mevcut probe'lar + üreticiden 50000+ seed'li 8 sayfa.
  Kombinasyonlar ve auto skoru yalnızca burada seçildi.
- Değerlendirme sayfaları (`tests/image_enhancement_evaluation_set.py`):
  90000+ seed'li 20 sayfa (printed_clean, printed_degraded, delicate,
  manuscript; farklı boyut, düzen, kağıt, leke, sızıntı, katlanma, başlık).
  Parametre ayarı için kullanılmaz; yalnızca ölçer.
- Sayfa skoru = 0,6 F1 + 0,2 nokta/hareke korunması + 0,2 (1 − kelime
  bölünme oranı). Geometri kapalıdır; deskew ayrıca ölçülür.

### 5.1 Profil bazlı önerilen aday yapılandırmalar (sentetik)

| Profil | Aday | Değerlendirme skoru: varsayılan → aday | Tümü açık | Not |
|---|---|---|---|---|
| printed | `stain_suppression: lab` | 0,917 → 0,937 | 0,828 | leke ön planı 0,197 → 0,057; soluk mürekkep 0,856 → 0,840 |
| printed-degraded | `fold_line_removal: geometric` + `speckle_removal_v4: contextual` | 0,880 → 0,934 | 0,838 | kelime bölünmesi 0,246 → 0,026; nokta 0,977 → 0,991; etkileşim yok (−0,0001) |
| delicate | yok (hiçbir alternatif fayda sağlamadı) | 0,893 | 0,814 | |
| manuscript | `clahe: background_stretch` | 0,897 → 0,930 | 0,930 | **soluk mürekkep 0,927 → 0,778** |
| manuscript (daha güvenli) | `stain_suppression: lab` | 0,897 → 0,914 | | soluk mürekkep 0,914 |

Ablation sonuçları (değerlendirme sayfaları):

- Bütün alternatifleri birlikte açmak üç profilde açıkça kötüdür
  (−0,04 ile −0,09); manuscript'te seçilen adayla eşittir.
- Tek başına zararlı olanlar: `hybrid` eşik (−0,004 ile −0,054), CLAHE kapalı
  (−0,032 ile −0,048), delicate'te `background_stretch` (−0,065) ve `lab`
  (−0,007), printed-degraded'da `classify` (−0,006), printed'da tek başına
  `geometric` (−0,004).
- Leave-one-out: printed-degraded'da `geometric` çıkarılırsa −0,019,
  `contextual` çıkarılırsa −0,035; ikisi de gereklidir.

Tüm tablolar: `python scripts/image_enhancement/evaluate_pipeline.py`
(çıktı `data/processed/image_enhancement/evaluation/`, git dışında).

### 5.2 Eğik sayfalarda deskew (kayıt sonrası ölçüm)

6 sayfa × 3 açı (−3°, 1,5°, 4°):

| Profil | Kombinasyon | Deskew | F1 | 1 px toleranslı korunan mürekkep | Kalan eğim (ort./maks.) |
|---|---|---|---|---|---|
| printed | varsayılan | legacy | 0,704 | 0,963 | 0,20° / 0,85° |
| printed | varsayılan | robust | 0,761 | 0,988 | 0° / 0° |
| printed-degraded | aday | legacy | 0,724 | 0,929 | 0,23° / 1,0° |
| printed-degraded | aday | robust | 0,819 | 0,973 | 0° / 0° |

### 5.3 Auto profil seçimi

| Yöntem | Geliştirme kaybı | Değerlendirme kaybı (ort. / maks.) | En iyi profili seçme | Önizleme ↔ tam çözünürlük uyumu |
|---|---|---|---|---|
| legacy | 0,017 | 0,0098 / 0,060 | %65 | %75 |
| quality | 0,0001 | 0,0186 / 0,090 | %50 | %38 |
| quality + ön eleme 500 px | | 0,0186 / 0,090 | %50 | %50 |

**`quality` yöntemi önerilmez.** Geliştirme sayfalarına aşırı uydu;
bağımsız sayfalarda legacy'den kötüdür ve `delicate`'i fazla sık seçer.
Değerlendirme sayfalarına göre yeniden ayarlanmadı. Ön eleme süreyi
azaltmadı (1,7 s → 2,3 s). Varsayılan `legacy` kalır.

## 6. Performans ve bellek

Her durum ayrı bir süreçte ölçüldü (son bellek optimizasyonundan sonra).
Sayfa: değerlendirme sayfası 3 (manuscript, renkli), ölçek 1×/2×/3×.
`süreç tepe` Python sürecinin tamamıdır (yorumlayıcı, NumPy, OpenCV dahil);
backend'in kendi bellek tüketimi dahil değildir ve bilinmemektedir. Bu
nedenle Render'ın 512 MB sınırına kesin uyum iddia edilmez.

| Durum | 0,67 MP: s / MB | 2,7 MP: s / MB | 6,0 MP: s / MB |
|---|---|---|---|
| printed varsayılan | 0,15 / 54 | 0,24 / 76 | 0,40 / 112 |
| printed-degraded varsayılan | 0,83 / 71 | 1,60 / 128 | 2,97 / 215 |
| manuscript varsayılan | 0,16 / 65 | 0,22 / 76 | 0,40 / 111 |
| printed + lab | 1,08 / 114 | 1,42 / 135 | 1,72 / 213 |
| printed-degraded + geometric + contextual | 1,10 / 81 | 2,55 / 154 | 4,89 / 277 |
| manuscript + background_stretch | 0,49 / 125 | 0,67 / 131 | 0,93 / 224 |
| auto legacy, beşinci aşamadan önceki yöntem | 2,19 / 91 | 1,89 / 88 | 1,94 / 120 |
| auto legacy (şimdiki) | 2,03 / 95 | 1,58 / 96 | 1,77 / 119 |
| auto quality | 2,67 / 99 | 4,02 / 131 | 4,90 / 215 |
| auto quality + ön eleme | 3,05 / 95 | 4,67 / 131 | 5,53 / 217 |

Ölçüm öncesi süreç belleği (yorumlayıcı ve kütüphaneler) 46–64 MB'tır.
Kaynak: `evaluate_pipeline.py --only performance`, OpenCV 5.0, NumPy 2.4.

Beşinci aşama optimizasyonları (hepsi bit düzeyinde aynı çıktı verir):

- Auto modunda geometri adımları (oryantasyon, perspektif, deskew) aday
  başına değil önizlemede bir kez çalışır; YAML yapılandırması içeriğe göre
  önbelleğe alınır (her yükleme yaklaşık 30 ms idi).
- Lab dönüşümü renkli alternatifler arasında paylaşılır;
  `normalized_convolution` boolean indeksleme yerine `np.divide(where=)`
  kullanır.
- `contextual` benek temizlemede integral görüntüler 8 bit maskeden
  hesaplanır: 6 MP printed-degraded adayında süreç tepe belleği 454 MB'tan
  277 MB'a, 2,7 MP'de 232 MB'tan 154 MB'a indi.

## 7. Bilinen sorunlar ve xfail testleri

xfail testleri `strict=True` ile işaretlidir: sorun giderilirse test
başarısız olur ve işaret kaldırılmalıdır. Varsayılan davranış değiştirilmedi.
Toplam 20 test fonksiyonu (parametrelerle 32 durum):

| Test | Sorun | Alternatifle durum |
|---|---|---|
| `test_printed_degraded_keeps_small_dots` | r ≤ 2 px noktaların %30–45'i silinir | `contextual` ile giderilir |
| `test_delicate_keeps_thick_strokes_filled` | ≥ 16 px çizgiler içi boş kalır (2× büyütme sonrası adaptive blok 31) | giderilmedi |
| `test_printed_degraded_keeps_thick_strokes_filled` | ≥ 24 px çizgiler içi boş kalır | `morph_close` + uyarlanabilir çekirdek |
| `test_printed_degraded_keeps_very_thick_strokes_filled` | 40 px çizgiler boş kalır | `morph_close` + uyarlanabilir çekirdek 0,55; `morph_close` + `hybrid` ile giderilir |
| `test_printed_keeps_faint_hairlines` | soluk ince çizgiler kaybolur (tek global Otsu) | giderilmedi |
| `test_deskew_keeps_all_ink` | legacy deskew köşelerden mürekkep keser | `robust` |
| `test_deskew_fills_corners_with_the_paper_tone` | köşeler beyaz | `robust` |
| `test_legacy_deskew_corrects_larger_angles` | büyük açılarda düzeltme yok | `robust` |
| `test_legacy_deskew_does_not_rotate_tiny_angles` | çok küçük açılarda gereksiz döndürme | `robust` |
| `test_auto_picks_a_near_best_profile_on_a_shaded_page` | gölgeli sayfada auto yanlış profil | `quality` bu probe'da düzeltir ama genelde önerilmez |
| `test_fold_line_removal_keeps_word_baselines` | legacy katlanma temizliği taban çizgilerini siler | `geometric` |
| `test_fold_line_removal_keeps_kashida` | keşideler silinir | `geometric` |
| `test_grey_conversion_keeps_faded_coloured_headings` | soluk turuncu başlık kaybolur | `colour_contrast` veya `lab` |
| `test_stains_do_not_become_foreground` | lekeler ön plan olur | printed/manuscript'te `lab`; delicate'te giderilmedi |
| `test_stain_suppression_keeps_faint_ink` | legacy leke temizliği soluk mürekkebi siler | alternatifler 0,72–0,75'te kalır |
| `test_bleed_through_suppression_does_not_add_foreground` | legacy sızıntı temizliği durumu kötüleştirir | `classify` |
| `test_bleed_through_next_to_text_is_removed` | metne değen sızıntı kalır | bilinçli olarak giderilmez |
| `test_hybrid_threshold_after_clahe_keeps_paper_white` | CLAHE + hybrid kağıt dokusunu ön plan yapar | CLAHE kapalı veya `background_stretch` |
| `test_geometric_fold_removal_keeps_text_after_robust_deskew` | **`geometric` katlanma yöntemi eğik taranmış belgelerde (deskew sonrası) kelime parçalarını siler: recall −0,03…−0,05** | giderilmedi; legacy katlanma yöntemi daha fazla kaybeder |
| `test_quality_auto_is_not_worse_than_legacy_on_evaluation_pages` | **`quality` auto bağımsız sayfalarda legacy'den kötü** | önerilmez |

Ayrıca:

- **`background_stretch` (manuscript) soluk mürekkebi azaltabilir**
  (0,927 → 0,778); soluk yazılı el yazmalarında `lab` daha güvenlidir.
- Önceki "eğik sayfada mürekkep miktarı %15/%25 içinde" testi kaldırıldı.
  OpenCV 5.0 ile 4.13 arasındaki fark yalnızca `cv2.warpAffine`
  çıktısından (en fazla 7 gri seviye) gelir; bu fark `geometric` katlanma
  yönteminde metin silinmesine dönüşür. Yeni test hizalama sonrası kalan
  eğimi, recall ve korunan mürekkebi düz sayfayla karşılaştırır ve kasıtlı
  hatalarla (deskew kapalı, ters yönde döndürme, döndürmede çizgi
  incelmesi) doğrulanmıştır.

## 8. Komutlar

```bash
# Testler (görüntü iyileştirme)
python -m pytest tests/test_image_enhancement_*.py -q

# Algoritma karşılaştırmaları (2-4. aşama tabloları ve paneller)
python scripts/image_enhancement/compare_algorithms.py [--only stage2|stage3|stage4]

# Birleşik değerlendirme, ablation, auto, deskew, performans (yaklaşık 30 dk)
python scripts/image_enhancement/evaluate_pipeline.py [--only combinations|deskew|auto|performance]

# Bilinen sorunların ölçümleri
python scripts/image_enhancement/measure_quality.py

# Gerçek OCR değerlendirmesi: önce hazırlık denetimi, sonra çalıştırma
python scripts/image_enhancement/evaluate_ocr.py --dataset <klasör veya manifest.json> --check
python scripts/image_enhancement/evaluate_ocr.py --dataset <klasör veya manifest.json> [--config configs/ocr_evaluation.yaml] [--out <klasör>] [--save-text]
```

Bütün çıktılar `data/processed/image_enhancement/` altına yazılır ve git
tarafından yok sayılır.

## 9. Gerçek CER/WER değerlendirmesi için gerekenler

`evaluate_ocr.py` her belgeyi ham haliyle ve `configs/ocr_evaluation.yaml`
içindeki her pipeline ile işler, sonra hepsini aynı Kraken modeli ve
segmentasyon ayarlarıyla okur. Bunun için `src/ocr_htr/inference.py`
içindeki `run_inference_single()` değiştirilmeden kullanılır
(`--base-dir R`).

Karşılaştırılan pipeline'lar:

- ham görüntü ve mevcut auto;
- auto `quality` (yalnızca karşılaştırma için);
- printed + `lab`;
- printed-degraded için `geometric` + `contextual` birlikte, ayrıca
  `geometric` ve `contextual` tek tek;
- manuscript + `background_stretch` ve manuscript + `lab`.

Raporlananlar:

- CER ve WER, toplam ve belge başına ortalama;
- yer değiştirme, silme ve ekleme sayıları ile en sık karışan karakterler;
- belge bazlı sonuçlar;
- ön işleme ve OCR süresi, ön işleme ve Kraken süreci tepe belleği;
- git commit, paket sürümleri, model dosyalarının boyutu ve SHA-256 özeti,
  test setinin parmak izi ve yapılandırmanın SHA-256 özeti.

Gerekenler:

- **Veri:** Zehra'nın sabit test seti. Her görüntünün yanında aynı adlı
  UTF-8 ground truth (`.gt.txt` veya `.txt`) bulunmalı ya da
  `[{"image": ..., "text": ...}]` biçiminde bir JSON manifest verilmeli.
  Test seti parametre ayarı için kullanılmaz.
- **Modeller:** `models/ocr_htr/ottoman_v2_best/bestOne.mlmodel` ve
  `models/segmentation/ottoman_seg_v1_best.safetensors`. Bunlar
  `inference.py` varsayılanlarıdır ve depoda bulunmaz. Farklı yollar
  `configs/ocr_evaluation.yaml` dosyasındaki `ocr:` bölümünden verilebilir.
- **Bağımlılıklar:** `kraken` komutunun PATH'te olması (Kraken ve PyTorch).
  `psutil` isteğe bağlıdır ve Kraken süreci belleğinin ölçümü için kullanılır.
- **Normalizasyon:** yalnızca nötr kurallar açıktır (NFC, boşluk
  sadeleştirme). Tatvil, hareke ve karakter eşlemeleri Zehra onaylayana
  kadar kapalı ve boş kalır (`approved_by: null`).
- Test seti, Kraken veya modellerden biri yoksa betik hiçbir sonuç
  yazmadan çıkış kodu 2 ile sonlanır.

Açık soru: Kraken modelinin ikili (siyah-beyaz) mi yoksa gri görüntülerle mi
eğitildiği. manuscript profili gri, diğer profiller ikili çıktı verir.
