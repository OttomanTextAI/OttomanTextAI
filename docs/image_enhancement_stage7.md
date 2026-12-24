# Aşama 7 — Sentetik el yazısı değerlendirmesi

Referans `ea182f6`. Bunlar geometrik kalem izleri ve isteğe bağlı dizgi
örnekleridir. Tarihî Osmanlıca el yazısı veya OCR eğitim verisi değillerdir.
Üretim profillerini, golden dosyalarını ve önceki skoru değiştirmezler.

## Tekrar çalıştırma

Proje kökünde mevcut değerlendirme ortamını kullanın. Ölçüm için psutil,
isteğe bağlı dizgi için Pillow ve yerel Amiri Regular gerekir.

```sh
python -m pytest tests/test_manuscript_stage7.py -q
python scripts/image_enhancement/evaluate_manuscript.py
python scripts/image_enhancement/evaluate_manuscript.py --only arabic
```

`--only` ile export, quality, regression veya performance ayrı çalışır.
Her çalıştırma ilgili raporu yeniler. Çıktı dizini
`data/processed/image_enhancement/stage7/` Git dışında kalır.
`manifest.json` sayfa başına kaynak, seed, özellikler, parametreler, bağlantı
koordinatları, görüntü ve maske dosyalarının yolları ile SHA-256 özetlerini tutar.
`illumination.png` uygulanan ışık kaybını 0–255 ölçeğinde gösterir.
`clean.png` tam yoğunluklu ve aynı geometrili referanstır. `image.png`
bozulmuş girdidir. İkili maskelerde beyaz piksel ilgili sınıftır.
`amiri.json` isteğe bağlı ve sabit dizgili görsel kontrolü tanımlar.

Üç ayrık 24 sayfalık küme vardır. Development 710000–710023, validation
720000–720023 ve locked 730000–730023. Kaynaklar ve rastgele çizimler ayrıdır.
Aynı üretici ve yerleşim şablonu nedeniyle bağımsız yazar çeşitliliğini ölçmezler.
Geliştirme testleri yalnızca development kullanır. Quality sadece validation
örneklerini aynı tanımdan üretir. Locked görüntüler yalnızca arşivlenir.
Parametre seçimi ve raporlama için açılmaz. Eski 20 sayfa regresyonda kalır.

20 tekil senaryo ve ink, book, paper, all birleşimleri kullanılır. Soluk
yoğunluk, farklı tonlar, ince/kalın uçlar, ayrı noktalar, 1–3 noktalı gruplar,
hareke çizgileri, bağlantılar, keşide, satır düzensizliği ve eğrisi, kâğıt
lifleri, lekeler, arka yüz sızıntısı, sırt gölgesi, aydınlatma farkı, sararma,
renkli mürekkep, bulanıklık ve gürültü ayrı sınanır. Eğri satır, sözcük
yüksekliklerinin sinüs eğrisi boyunca değişmesiyle temsil edilir.
Amiri ile علم، حلم، قلم örnekleri üç yoğunlukta ayrıca görüntülenir.
Bu sayfa nesne ölçümlerine girmez.

## Ölçüm sözleşmesi

`pages.json` sayfa değerlerini ve `summary.json` her yöntem için tanımlı
sayfaların aritmetik ortalamasını ve sayısını verir. Tanımsız oranlar null olur.
`compare_*.png` panelleri sol üstten sağ alta temiz referans, ham, manuscript,
auto legacy, Lab ve background stretch sırasındadır.

Kalite çalışmasında yön, perspektif ve deskew kapalıdır. 1120 × 600 giriş
büyütme sınırının üzerindedir. Boyut farkı ve bildirilen sıfırdan farklı
öteleme dahil her özdeşlik dışı dönüşüm reddedilir. Aynı boyutlu, bildirilmemiş
bir dönüşüm otomatik keşfedilmez. Gelecekte ters eşleme ve kontrol noktaları
doğrulanmadan geometrik çıktılar puanlanmamalıdır.

P gerçek ön plan tahmini, T referans mürekkep maskesi ve R ilgili bölgedir.
İkili çıktı doğrudan, gri çıktı önceki Otsu değerlendirme yolu ile okunur.

| Ölçüm | Tanım |
|---|---|
| F1 | 2 × kesişim alanı / (P alanı + T alanı) |
| Tarihsel skor | Önceki page_metrics çağrısı. Nokta varsa 0,6 F1 + 0,2 nokta + 0,2 (1 − bölünme), yoksa 0,75 F1 + 0,25 (1 − bölünme) |
| Nokta ve hareke recall | Eşlenen nesne sayısı / referans nesne sayısı |
| Nokta precision | Eşlenen nokta sayısı / tahmin edilen nokta sayısı |
| Bölgesel recall ve kalın doluluk | P ile R kesişim alanı / R alanı. Mürekkep, soluk, ince, kalın, nokta, hareke ve keşide için ayrı |
| Çizgi genişlik sapması | Gövdenin uzaklık dönüşümü tepelerinde tahmin ve referans yarıçap farkının mutlak ortalamasının iki katı, piksel |
| Kopuk bağlantı | Aynı bileşene ulaşamayan gerçek bağlantı uçlarının çift sayısı / tüm bağlantı çiftleri |
| Sahte bağlantı | Aynı bileşende görülen ayrı sözcük çiftleri / tanımlı komşu çiftler |
| Kelime parçalanması | Birden fazla tahmin bileşenine dağılan en az 20 piksellik referans gövde bileşenlerinin oranı. Tam silinme recall ile izlenir |
| Sahte mürekkep | P içindeki yanlış pozitif alan / T dışındaki alan |
| Sızıntı | P ile kesişen arka yüz alanı / gerçek mürekkep dışındaki arka yüz alanı |
| Yerel kontrast | Mürekkep veya soluk bölge üzerinde ortalama (B − I) / 255 |
| Arka plan dağılımı | Güvenilir kâğıtta std(B) / 255. Küçük değer daha homojen |
| Halo göstergesi | Mürekkep dışındaki üç piksellik halkada ortalama mutlak (B − I) / 255. Doku ve bulanıklığa da duyarlıdır |

I gri yoğunluktur. B, 41 × 41 komşulukta mürekkepten dört pikselden uzak,
leke, lif ve sızıntı maskeleri dışındaki kâğıdın ortalamasıdır. Geçerli
komşusu olmayan bölgeler kontrasta katılmaz. Bağlantı uçlarında 3 × 3 alan
ve sekiz yönlü bileşenler kullanılır. Nokta adayı en az 4 piksel ve en çok
10 × 10, hareke adayı en az 8 piksel, 11–26 piksel genişlik ve en çok
18 piksel yüksekliktedir. Bir aday referans nesnenin yarısından fazlasını
kapsarsa bir kez sayılır. Bunlar sentetik şekil tanımlarıdır, gerçek belge
için kabul eşiği değildir.

PSNR = 10 log10(255² / MSE). SSIM, 11 × 11 Gaussian pencere, sigma 1,5
ve standart 0,01 / 0,03 sabitleriyle hesaplanır. Bunlar yalnızca bilinen,
aynı türde hizalı çiftlerde test edilir. Temiz renkli sayfa ile ikili OCR
çıktısı arasındaki fark bu ölçülerle puanlanmaz.

## Karar ilkesi ve performans

Toplam skordan bağımsız olarak soluk mürekkep, nokta, hareke ve bağlantı
sonuçları ayrı incelenir. Birindeki kayıp başka birindeki artışla otomatik
kabul edilmez. Yeni ağırlık veya üretim eşiği tanımlanmadı.

`regression.json` önceki 20 sayfanın tamamını ve yalnızca manuscript alt
kümesini ayırır. `performance.json` eski sayfa 3 üzerinde 1×, 2× ve 3×
ölçeklerde her yöntem için yeni bir süreç kullanır. Yön bulma kapalı,
diğer geometri etkin, 64 × 64 ısınma sonrası işlem süresi ölçülür.
Ham yöntem referans döndürür. Dosya okuma ve rapor yazma süreye girmez.
Peak RSS, ısınma ve kütüphaneler dahil tüm süreç tepesidir (MiB).
Tek koşu gecikme garantisi veya Render servis belleği ölçümü değildir.

## Haricî benchmark sözleşmesi

`scripts/image_enhancement/external_benchmarks.py` içindeki CATALOG yalnızca
kaynak işaretçileri içerir. Yerel kayıt alanları dataset, source_url, version,
source_id, split, license, terms, rights_verified, image ve target'tır.
Son ikisi path ve sha256 içerir. Haklar doğrulanmadan veri okunmaz.
PHIBD ve H-DIBCO için ink_value (0 veya 255) zorunludur. Aynı koordinat
sisteminde tek kanallı maske ile precision, recall, F1 hesaplanır.
BADAM önce piksel koordinatlı JSON çizgi listelerine dönüştürülmeli
(her çizgi bir [x, y] noktaları dizisi). Ayrı bir satır tabanı değerlendiricisi
verilir. Yerel adaptör özgün arşiv ayrıştırıcısı veya yarışma uygulaması değildir.
Lisans ve eğitim çakışması kontrolü veri sorumlusuna aittir. Gerçek veri
indirilmedi. Sadece geçici, sentetik dosya çiftleriyle denendi.
