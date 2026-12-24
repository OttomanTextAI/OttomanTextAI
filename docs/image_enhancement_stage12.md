# Aşama 12 · Eğrisel sayfa geometrisi

## Kullanım

Manuscript gri çıktı verir. Geometri düzeltmesi isteğe bağlıdır. YAML içinde
`pipeline` altına veya doğrudan `stage_overrides` sözlüğüne aşağıdaki bölüm eklenebilir.

```yaml
dewarp:
  method: guarded
  min_confidence: 0.72
```

Varsayılan yöntem `none`. Geçerli güven aralığı [0,1]. `enabled: false`
override'ı aşamayı kapatır. Önizlemede ortak geometri bir kez hesaplanır.
Debug görüntüsü `geometry_dewarp`, zamanlama kaydı `dewarp` adını kullanır.
Mevcut API aynı görüntü türünü döndürür. Belge koordinatı isteyen dahili araç
`src.image_enhancement.dewarp.estimate(image)` ile Field nesnesini saklamalıdır.

## Altyapı ve yöntem araştırması

Deskew tek bir açıyı düzeltir. Eski yöntem satır konturlarının ağırlıklı açı
tahminini ve sabit tuvali kullanır. Robust deskew güven, projeksiyon profili,
minimum açı ve genişleyen tuval seçenekleri sunar. Perspektif aşaması Canny,
morfolojik kapama ve dört köşe ile düzlemsel homografi kurar. Köşe bulunmazsa
girdiyi korur. Homografi doğruyu doğruya taşır. Eğri satır için uzamsal olarak
değişen bir dönüşüm gerekir. Doğal eğim ve satır sonu hareketi aynı sayfada
fiziksel eğrilikle karışabilir.

Metin bölgesi ve foreground puanları yerel kontrast, yatay kapsama ve bileşen
yapısı içerir. Metin maskesinde bölgesel Otsu ve uzun artefakt elemesi vardır.
Kırpma öncesi tam sayfa kullanıldı. Keşidelerin elenmesi ve koordinat kayması
riskine karşı bu maskeler zorunlu tutulmadı. Mevcut P65 kalem tahmininde
bileşen içi uzaklık dönüşümü, küçültmede ortak INTER_AREA yardımcısı kullanıldı.

Aşağıdaki maliyetler yöntem düzeyinde değerlendirmelerdir. N piksel, K kontrol
noktası, L iz, P örnek, I deneme sayısıdır. Denenmeyen tekniklere sayısal
doğruluk atanmamıştır.

| Teknik | Güçlü yön ve hata riski | CPU / bellek | El yazması kararı |
|---|---|---|---|
| Satır tabanlı düzeltme | Çok satır ortaksa güvenilir, doğal kıvrımı silebilir | yaklaşık N / N | ortak kanıtla kullanıldı |
| Yerel projeksiyon | Yoğun yatay izleri bulur, yakın satırlar birleşebilir | N / yükseklik ve profil sayısı | 31 örtüşen dilim |
| Bağlı bileşen | Uzun gövdeyi ayırır, birleşen satırlar zor | N / N etiket | yalnız iz bulmada |
| Baseline tahmini | Gövde yoğunluğu vekilidir, dilsel baseline değildir | LP / LP iz | RTL yönüne bağımsız |
| Kübik polinom | Yumuşak kıvrım, yerel uçta sapma | sabit dereceyle LP / LP | E1 karşılaştırması |
| Sağlam regresyon ve RANSAC | Aykırı noktaları bastırır, yanlış satır çoğunluğu riskli | IP / P | deterministik medyan seçildi |
| Parçalı afin | Yerel üçgenler esnek, türev sınırda sıçrar | ağ kurulumu ve N / K + tampon | serbest üçgenler kullanılmadı |
| Thin Plate Spline | Yumuşak, hatalı kontrol noktası geniş alanı etkiler | doğrudan K³ + NK / K² | seyrek el yazısında ertelendi |
| Düzenli ağ | Sütunlarda sıra ve türev denetlenebilir | N / genişlik × L ve şerit | E2–E4 |
| Silindirik model | Tek yönlü bükülme için anlamlı, S ve kıvrımda zor | kamera uyumu iteratif / örneklere bağlı | düşey sentetik yaklaşım |
| Yoğun alan | Serbest geometri, fazla parametre ve katlanma riski | en az N / iki float32 alan 8N bayt | yalnız şeritlerde üretildi |
| OpenCV remap | Ters örnekleme, interpolasyon hassas | N / şerit ve çıktı | kübik |

Araştırma bağlantıları:

- [Rahnemoonfar ve diğerleri, tarihî belge akış çizgileri](https://www.primaresearch.org/www/assets/papers/ICDAR2011_Rahnemoonfar_FlowLines.pdf)
- [Tian ve Narasimhan, eğri belgelerin üç boyutlu modellenmesi](https://www.cs.cmu.edu/~ILIM/projects/IM/document_rectification/cvpr2011_YuandongTian.pdf)
- [Jiang ve diğerleri, ağ düzenlileştirme](https://openaccess.thecvf.com/content/CVPR2022/papers/Jiang_Revisiting_Document_Image_Dewarping_by_Grid_Regularization_CVPR_2022_paper.pdf)
- [Tarihî belgelerde satır ve baseline tespiti derlemesi](https://link.springer.com/article/10.1007/s10032-025-00526-w)
- [IMPACT projeksiyon ve bileşen analizi](https://www.digitisation.eu/wp-content/uploads/2023/09/IMPACT_D-TR2_Segmentation_and_classification_toolkit.pdf)
- [Parçalı afin dönüşüm](https://scikit-image.org/docs/stable/auto_examples/transform/plot_piecewise_affine.html), [TPS](https://scikit-image.org/docs/stable/auto_examples/transform/plot_tps_deformation.html), [RANSAC](https://scikit-image.org/docs/stable/api/skimage.measure.html#skimage.measure.ransac)
- [OpenCV remap](https://docs.opencv.org/4.x/da/d54/group__imgproc__transform.html)

Dış uygulamadan kod alınmadı. Mevcut OpenCV ve NumPy dışında bağımlılık yok.

## Tahmin, güven ve sınırlar

En uzun kenar en çok 1120 piksele indirilir. 41×41 komşuluk ortalamasına göre
10 gri seviyeden koyu bölgelerden uzun bileşenler seçilir. Minimum genişlik
max(3 kalem genişliği, sayfanın %2,4'ü). Noktalar ve harekeler yalnızca iz
tespitinden elenir. Görüntüye uygulanan dönüşüm bütün pikselleri içerir.
31 örtüşen dikey dilimde yatay yoğunluk tepeleri aranır. Merkezi dilimdeki
çizgiler iki yana izlenir. En az 26 gözlem, iki uçta destek ve satırlar arasında
ayrım gerekir. Eksik iz koordinatlarını doğrusal ara değerlerle tamamlamak
yalnızca geometri tahminine hizmet eder. Sayfa içeriği üretilmez.

Her iz için uçları birleştiren doğru çıkarılır. Kalan rᵢ(x) doğal doğrusal
eğimden arındırılmıştır. E1 her iz için ayrı üçüncü derece en küçük kareler,
E2 sütun medyanı c(x), E3 her iz için yumuşatılmış ayrı ağ kullanır.
Stage12-E4 en az üç iz ile E2 alanını güven kontrolüne bağlar.
A = RMS(c), eᵢ = RMS(rᵢ−c), H görüntü yüksekliği.
Skor, eᵢ < max(0,006H, 0,55A) sağlayan iz oranı ile
A / (A + medyan(eᵢ) + 10⁻⁶) çarpımıdır. Olasılık değildir.
A < 0,009H, tepe > 0,10H, yetersiz güven veya yalnız uçta yoğunlaşan
eğrilikte düzeltme atlanır. Merkezi sütunu boş çok sütunlu sayfalar,
tek satırlar ve yerel düzensizlikler için kasıtlı olarak çekimserdir.
Ortak doğal el yazısı kıvrımı hâlâ yanlış düzeltilebilir.

## Geometri sözleşmesi

Piksel merkezleri (x,y), başlangıç sol üst. Ters örnekleme S(x,y)=(x,y+d(x,y)).
Ağ satırları arasında doğrusal enterpolasyon kullanılır. Üst ve alt kenarda
d sıfır, x sabit. Jacobian determinantı 1+∂d/∂y. Her hücrede [0,60, 1,40]
aralığı ve |∂d/∂x| ≤ 0,55 koşulu aranır. Geçersiz ağ kimliğe döner.
Bu sınırlar deneysel güvenlik önlemleridir. İnce çizgilerin korunması için
ayrı metrik gerekir. Dönüşüm 96 satırlık geçici haritalar kullanır.

- `Field.points(vertices)` düzeltilmiş satır polygon veya baseline noktalarını
  dewarp girdisine taşır. Uzun kenarları önce sık örnekleyin.
- `Field.points(vertices, forward=True)` kaynak sütununda karşılık gelen
  monoton segmenti bulup doğrusal denklemi ters çözer.
- `levels`, `dy`, `lines`, `shape`, `confidence`, `reason` dahili bilgidir.
  `valid_mask()` yalnız bu tam tuvallı aşamada tüm alanı kapsar.
- Önceki global matris G ise özgün belgeye dönüş G⁻¹ S(p), ileri eşleme
  S⁻¹(G(p)). Sonraki crop ve ölçek değişiklikleri de ters sırayla çözülmeli.
  API matrisleri dışarı vermez. G yön düzeltmesi sonrasındaki tuvalden
  başlar. Yön düzeltmesi etkinse o rotasyon da ayrıca ters çevrilmelidir.
  Deney aracı mevcut BGR warp çağrılarını gözleyerek G'yi kaydeder.
  Pipeline içinde `geometry_trace` her çağrıya özel perspektif ve deskew
  matrislerini biriktirir. Global çıktı üzerinden eğri tahmin edilir.
  Güven yeterliyse `Field.apply(raw, homography=G)` yönü düzeltilmiş
  girdiden nihai çıktıyı tek seferde örnekler. Ara global tahmin görüntüsü
  yine üretilir. Geçersiz matris veya düşük güven durumunda mevcut global
  çıktı korunur. Birleşik örneklemede sınır dışı renk beyazdır.
  `Field.valid_mask(source_shape,G)` kaynakta karşılığı olan piksel
  merkezlerini belirtir. Deneydeki `geometry.npz` bu maskeyi ve ağı saklar.
  API, Kraken veya ALTO'ya koordinat aktarımı eklenmedi.

## Deney protokolü

Yeni iki kümede farklı tohumlar ve ters işaretli eğrilikler kullanıldı.
Her kümede 20 sayfa, altı fiziksel olarak düz kontrol, 18 işlem seçeneği var.
Önceki çizim yordamına yeni parametreler verildi. Eski kümeler değiştirilmedi.
Her örnekte raw.png, clean.png, truth.npz (temizden kaynağa fx, fy, baseline
ve maskeler) ile estimate.npz (E4 ağı ve geçerli maske) saklanır.
Temiz referans geometriyi temsil eder. Solukluk ve ışık etkileri korunur.
Sütun koordinatları ve birleşim noktaları sentetik referanstır. Silindir
örneği tam 3B kamera simülasyonu içermez. OCR başarımı ölçülmedi.

Ölçüm için temiz piksel p, bilinen üretim dönüşümü D ve yürütülen işlem F
üzerinden F(D(p)) ile izlenir. Geometrik hedef p'dir. Genişleyen tuvalin
merkez farkı düşülür. Alan hatası ortalama Öklid uzaklığı, baseline hatası
ortalama mutlak düşey sapma, eğrilik doğrusal trend çıkarılmış RMS'tir.
Yön başlangıç ve son nokta açılarının farkıdır. Mürekkep ölçümünde
gerçek çıktı F(D(p)) noktalarından tekrar örneklenerek temiz maskeyle
karşılaştırılır. Böylece geometrik başarı ve örnekleme hasarı ayrılır.
İkinci örneklemenin de kayıp yaratabileceği dikkate alınmalıdır.
Geçerli oran kaynak merkezlerinin çıktıya düşen payı, kırpılma temiz
referansın giriş veya çıkış sınırını aşan payıdır. PSNR ve SSIM kullanılmadı.

Development'ta bağımsız E4 eğrilik RMS ortalaması 3,378'den 0,826 px'e indi.
Gri ve BGR için kübik, lineer ve en yakın yöntemin ince çizgi recall
değerleri sırasıyla 0,9999, 0,9888, 0,9883. Bu nedenle kübik seçildi.
E4 global geometriden sonra 0,824 px, önce 0,826 px eğrilik hatası verdi.
Önce uygulama mutlak konumda daha iyiydi (4,590 ve 4,784 px).
Küçük fark, mevcut global aşamaların korunması ve bağlantılı ince çizgilerin
sonra uygulamada daha iyi korunması nedeniyle sıra yön, perspektif, deskew,
dewarp, metin bölgesi, fotometrik işlemler olarak seçildi. Aydınlatma ve E5
bu deneyde ayrı optimizasyon değişkenleri değildir.

## Tekrarlama

```sh
python scripts/image_enhancement/evaluate_dewarp.py development
python scripts/image_enhancement/evaluate_dewarp.py validation
python scripts/image_enhancement/profile_dewarp.py
python scripts/image_enhancement/profile_dewarp.py --integrated
python scripts/image_enhancement/report_dewarp.py
```

Rapor dizini `data/processed/image_enhancement/stage12/rapor.html`.

## Son ölçümler

İki kümede yirmi sayfa ve on dokuz seçenek üzerinden 760 satır ölçüldü.
Validation verisi yeni tohum ve ters yön kullansa da aynı sentetik çizim
ailesinden geliyor. Ölçülen değerler gerçek belge başarımını temsil etmez.

| Validation | Eğrilik px | Baseline px | Alan px | F1 | İnce iz recall |
|---|---:|---:|---:|---:|---:|
| B0 girdi | 3,073 | 8,876 | 8,609 | 0,9939 | 0,9990 |
| B1 deskew | 3,074 | 9,211 | 9,029 | 0,9936 | 0,9979 |
| B2 robust | 3,074 | 9,186 | 9,668 | 0,9932 | 0,9952 |
| B3 perspektif | 3,073 | 8,876 | 8,609 | 0,9939 | 0,9990 |
| B4 global | 3,074 | 9,211 | 9,029 | 0,9936 | 0,9979 |
| E1 polinom | 1,700 | 6,276 | 6,582 | 0,9937 | 0,9993 |
| E2 ortak | 1,153 | 5,225 | 5,791 | 0,9937 | 0,9993 |
| E3 satır ağı | 1,883 | 6,097 | 6,390 | 0,9938 | 0,9992 |
| E4 bağımsız | 0,994 | 5,058 | 5,659 | 0,9937 | 0,9991 |
| Global ve E4 ardışık | 0,816 | 4,868 | 5,665 | 0,9934 | 0,9970 |
| Entegre guarded | 0,816 | 4,868 | 5,665 | 0,9937 | 0,9994 |

E1 ve E2 altı düz kontrolden beşini, E3 dördünü gereksiz değiştirdi.
E4 tek başına hiçbirini değiştirmedi. Entegre yolda eski deskew doğal eğimli
sayfayı döndürdü. Bu örnekte dewarp ek işlem yapmadı. Düz sayfada doğal
eğim önemliyse ayrıca deskew kapatılabilir. Her iki kümede de entegre
yöntem 20 sayfanın 12'sinde eğrilik düzeltmesi uyguladı.

Entegre validation sonuçlarında nokta ve hareke recall 0,990, kopuk bağlantı
0,062, sahte bağlantı 0, parçalanma 0,052, tarihsel skor 0,9838.
Ardışık örneklemede kopukluk 0,100, her sayfada zorunlu birleşik örneklemede
0,042. Gerçek guarded yolunda düşük güvende eski global çıktı korunduğundan
zorunlu birleşik deneyden farklı sonuç alınır. Soluk iz bulunan tek örnekte
Otsu vekil ölçümü bütün yöntemlerde soluk recall 0 verdi. Bu ölçüm gri sinyalin
yok olduğunu göstermez. Mürekkep kırpılması veya ters Jacobian gözlenmedi.
En küçük sayısal ileri determinant 0,786. En yüksek yerel eksen ölçeği
sapması %62,4 ve oran sapması %38,4 olduğundan kuvvetli eğriliklerde yerel
esneme gözle kontrol edilmeli. Ortalama geçerli kaynak oranı %99,803.
Temiz referans kırpılma oranı %1,422, ham girişte %1,286. Ağ gidiş-dönüş
hatası en çok 1,14 × 10⁻¹³ px, global zincir veya fiziksel doğruluk ölçüsü değildir.

Güçlü eğrilik 7,513'ten 1,300 px'e ve S biçimi 6,935'ten 1,086 px'e düştü.
Yerel bükülme 3,856 px ile en kötü kalan eğrilik. Kitap sırtında eğrilik
2,861'den 0,811'e inerken mutlak baseline hatası 4,030'dan 9,567'ye yükseldi.
Ortak doğrusal eğim ve öteleme tek fotoğraftan geri kazanılamayabilir.
Perspektif örneğinde dış sınır yeterince belirgin olmadığından B3 etkisiz kaldı.

### CPU ve bellek

Python 3.11.9, OpenCV 5.0.0, NumPy 2.4.6, Intel64 Family 6 Model 154,
12 OpenCV iş parçacığı. Her boyut ve yol ayrı süreçte bir ilk ve 20 sıcak
çağrı. Dosya okuma ve import süreleri dışarıda. Entegre seri geometri
aşamalarını kapsar, yön tayini kapalıdır. Süreler milisaniye, tepe bellek MiB.

| MP | Yol | İlk | Medyan | P95 | Tepe |
|---|---|---:|---:|---:|---:|
| 0,67 | E4 | 65 | 44 | 52 | 61,0 |
| 2,69 | E4 | 177 | 92 | 119 | 70,1 |
| 6,05 | E4 | 200 | 176 | 198 | 91,7 |
| 0,67 | Entegre | 227 | 79 | 88 | 67,1 |
| 2,69 | Entegre | 373 | 276 | 316 | 93,9 |
| 6,05 | Entegre | 724 | 543 | 635 | 133,5 |

6,05 MP bağımsız çağrıda satır bulma 45,3 ms, ağ 1,4 ms, remap 126,8 ms
medyan verdi. İki float32 şerit haritası 2,46 MiB tutar. Toplam süreç
belleği diğer geçici tamponları da kapsar. Render yükü ölçülmedi.
Sonraki öncelik gerçek örneklerde baseline, nokta ve ince bağlantı incelemesidir.
Bu verilerle daha serbest bir 2B modelin gerekliliği henüz gösterilemedi.

## Doğrulama

OpenCV 4.13 ortamında tam Python paketinde 1264 test geçti, 25 sürüme
bağlı test atlandı, 32 beklenen başarısızlık korundu ve dört mevcut JWT
uyarısı görüldü. OpenCV 5.0 ortamında golden dahil seçili 453 test geçti.
26 geometri testi bu sayılara dahildir. Frontend'de 32 test geçti.
İki kümede toplam 12 düz kontrolde entegre çıktı, B4 ile piksel düzeyinde
eşleşti. Deney dizininde 1123 okunabilir PNG ve 120 NPZ arşivi doğrulandı.

## Aşama 1–12 kapanış ve devir özeti

- [Aşama 1–5](image_enhancement.md) regresyon ve golden kontrollerini, yapılandırılabilir
  işlem hattını, bağlama duyarlı benek temizliğini, arka plan tahminini, robust
  deskew ve yerel eşikleri kapsar. Leke, sızıntı, kat izi ve kontrast seçenekleri
  karşılaştırıldı, otomatik profil seçimi ve performans ölçümleri tamamlandı.
- Aşama 6'da el yazması restorasyonu ve değerlendirme yöntemleri araştırıldı.
  [Aşama 7](image_enhancement_stage7.md) sentetik mürekkep koruma ölçümlerini,
  [Aşama 8](image_enhancement_stage8.md) aydınlatma ve mürekkep korumalı
  filtreleri, [Aşama 9](image_enhancement_stage9.md) soluk iz kurtarmayı ekledi.
- [Aşama 10](image_enhancement_stage10.md) Multi ve Trust eşiklerini ekledi.
  E5'in 6 MP sıcak medyanı 6,370 s'den 1,550 s'ye indi. 48 sentetik sayfada
  gri çıktı ve güven haritası piksel düzeyinde korundu.
  [Aşama 11](image_enhancement_stage11.md) bölgesel güven füzyonunu,
  Aşama 12 ise satır tabanlı geometriyi ve ters koordinat eşlemeyi ekledi.
  Entegre geometride sentetik eğrilik hatası 3,073'ten 0,816 px'e indi.
  6,05 MP sıcak medyanı 543 ms ve tepe bellek 133,5 MiB ölçüldü.

**Deney önerisi.** Manuscript gri çıktısını karşılaştırma için saklayın.
YAML veya `stage_overrides` ile gölgede `ink_illumination`, dokuda `guided_ink`,
soluk izlerde `faint_ink.method=guarded`, ortak eğrilikte `dewarp.method=guarded`
denenebilir. Bu seçenekler varsayılan olarak kapalıdır. İkili çıktı gerekiyorsa
eşiklemeyi ayrıca açıp `local_threshold.method` için `multi` (ince iz),
`trust` (sızıntı bastırma) veya `regional` (ara çözüm) seçin. Multi sızıntıyı
geçirebilir, Trust soluk gövdeleri silebilir, Regional lekeleri nokta sayabilir.
Kitap sırtında konum sapması ve yerel kıvrımlarda geri dönüş ayrıca incelenmelidir.

**Açık doğrulamalar.** Locked test kümesi kullanılmadı. Gerçek CER/WER için
izinli ve farklı kaynaklardan Osmanlıca sayfalar, satır polygonları, uzman
doğrulamalı hizalı transkripsiyonlar, sabit normalizasyon kuralları, sürümü
kayıtlı Kraken segmentasyon ve tanıma modelleri ile sabit bir vision OCR
yapılandırması gerekir. Aynı sayfaların ham ve işlenmiş sürümlerini belge
bazında ayrılmış değerlendirme kümesinde karşılaştırın. Render'da gerçek
backend ve eşzamanlı isteklerle süre ve toplam bellek henüz ölçülmedi.
OCR kazanımı ve üretim uyumluluğu doğrulanmadı. Wavelet ve derin öğrenme
seçenekleri gerçek belge sonuçlarına göre değerlendirilecektir.
