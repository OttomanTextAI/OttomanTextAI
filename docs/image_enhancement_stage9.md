# Aşama 9 — Soluk mürekkep ve kontrast

Referans `e2b260c`. Sentetik karşılaştırma, gerçek el yazısı veya OCR
doğruluk ölçümü olarak yorumlanamaz. Varsayılan profiller değişmedi.
Sadece sızıntı korumalı E5, gri görüntüde çizgi temizliğinin ardından
ve olası eşiklemeden önce isteğe bağlı çalışır. Mevcut ikili
`faint_text_recovery` ayrı bir aşamadır.

```python
from src.image_enhancement.preprocess import preprocess_image

gray = preprocess_image(image, profile="manuscript",
    stage_overrides={"faint_ink": {"method": "guarded", "gain": 1.3}})
```

YAML'de `pipeline.faint_ink.method` varsayılanı `none`, tek alternatif
`guarded`. `gain` 0–2 aralığında ek kontrast katsayısı, varsayılanı 1,3.
Sıfır etkisizdir. Dahili overrides ile enabled=false yöntemi kapatır.
HTTP arayüzünde değişiklik yapılmadı. Çalışma süresi ve yöntem mevcut
perf_log ve debug_log üzerinden izlenir.

## Yöntem

I, mevcut profilin gri görüntüsü. 640 piksel uzun kenarlı önizlemede
önceki çizgi genişliği tahmininin 75. yüzdeliği özgün ölçeğe taşınır.
r = clip(round(0,75 × genişlik), 3, 10). Yarıçapı r ve 2r olan eliptik
kapanışlarla yerel kâğıt tahmini yapılır. Her ölçekte koyuluk D = kapanış(I) − I.
İki ölçeğin maksimumu esas alınır. Bu kapanışlar çıktı olarak kullanılmaz.

* D üzerinde yatay, düşey ve iki çapraz üçlü boyunca en küçük değerin
  yönler arası maksimumu alınır. Küçük noktalar için 3 × 3 ortalamanın
  0,8 katı da adaydır. Büyük olanın D'ye oranı kalem sürekliliği desteğidir.
* D için 6–20 aralığında artan, 70–120 aralığında azalan rampalar
  ve I için 65–125 aralığında artan rampa koyu gövdeleri ve zayıf
  arka plan değişimlerini korur. Tüm rampalar [0,1] ile sınırlıdır.
* E5, mevcut sızıntı sınıflandırmasındaki Sobel büyüklüğünü
  paper_background.gradient_magnitude üzerinden kullanır. Keskinliğin
  koyuluğa oranı ve dar/geniş ölçek tutarlılığı güveni çarpar.
  Ön yüzdeki yazıyı silen bir bileşen kararı yoktur.
* Eşlenmiş, gri dönüşümden önceki kaynakta yerel keskin geçiş, koyuluk
  tepesi, kısmi yoğunluklu kenarların 9 × 9 alandaki payı, 3 × 3 medyan
  kalıntısının 15 × 15 ortalaması ve yerel kanal açıklığı farkı ölçülür.
  Kromatik ayrıntı ve doku kazancı azaltır. Kaynak görüntü, işlenen
  görüntüyle aynı geometridedir. Algoritma referans maskesi almaz.
* Sonuç I − min(gain × güven × D, 76, max(I − 1, 0)). Yalnızca koyu
  kalıntı bulunan pikseller koyulaşabilir. 96 satırlık şeritler
  5r + 4 satır örtüşme ile float32 işlenir. İstenen güven görseli
  0–255'e yuvarlanır. Güven değeri kalibre edilmiş olasılık değildir.

E1 ilk iki adımı uygular. E4 önce Aşama 8 aydınlatmasını kullanır, sonra
E1'i uygular. E1, E4 ve E5 aynı gain değerini kullanır. E5'te renk ve doku
denetimi development aşamasında, yumuşak sızıntıların koyulaşması üzerine
eklendi. Aynı görüntüde keskin arka yüz izleri ve soluk ön yüz çizgileri
her zaman güvenle ayırt edilemez.

## Deneysel karşılaştırmalar

B0 ham, B1 manuscript, B2 auto legacy, B3 Lab, B4 background stretch,
B5 Aşama 8 ink_illumination, B6 guided_ink. E1–E3, E5 ve E6 için temel
gri girdi B1, E4 için B5. Geometri kalite ölçümünde kapalı.
E5'in güven haritası için tekrar hesaplanan sonuç pipeline ile eşit
olmadığında değerlendirme durur.

E2, 3, 12 ve 36 piksel standart sapmalarda 3σ yarıçaplı Gaussian ile
R = ortalama[log(1 + I) − log(1 + Gσ(I))] hesaplar. Bu matematiksel
referans uint8 gösterim için clip(235 + 100R, 0, 255) olarak eşlenir.
E3 aynı R için yalnızca negatif yanıtı, r = 5 gri kalem güveni ve
min(1,3D, 76) üst sınırı ile kullanır. İki sürüm 160 satırlık şeritlerde
108 satır örtüşme ile hesaplanır. B5 küçültülmüş ızgarada örnek ağırlıklı
aydınlatma yüzeyini tahmin eder, Retinex ise farklı çevre ölçeklerine göre
logaritmik yansıtmayı ölçer.

E6, 900 piksel uzun kenarı aşmayan kopyanın log(1 + I) spektrumunda
exp(−2π²σ²(fx² + fy²)) ile aydınlatmayı ayırır. σ küçültme oranı × 18'dir.
Tam boy I için log(236) + 1,15 × (log(1 + I) − yeniden boyutlandırılmış
aydınlatma) ters dönüştürülür ve kırpılır. FFT'nin periyodik kenar varsayımı
ve ayrı denetimsiz kazanç risk taşır. Bunlar sadece deney betiğindedir.

## Ölçümler

[Aşama 7 metrikleri](image_enhancement_stage7.md) değişmedi.
Sinyal ölçümü yalnızca değerlendirmede referans bölgelerini kullanır.
S = yerel kâğıt − gri yoğunluk, 8 bit birimindedir. Kâğıt, mürekkepten
dört pikselden uzak, lif/leke/sızıntı dışındaki 41 × 41 komşulukta
ortalama alınarak tahmin edilir. Desteksiz alanlar dışlanır.

* S ≥ t için t ∈ {4,8,12,16,24,32,48,64,96,128}. Tüm mürekkep için
  precision ve recall ayrıca yazılır. Soluk precision hesaplanırken
  diğer gerçek mürekkep pikselleri paydadan dışlanır. Soluk recall,
  eşik üstündeki soluk piksellerin payıdır. recall_mean bu on ölçümün
  aritmetik ortalamasıdır. Eğri altındaki alan değildir.
* CNR = (μ_soluk − μ_kâğıt) / max(1, σ_kâğıt). dprime aynı farkı
  max(1, sqrt((var_soluk + var_kâğıt)/2)) ile böler. Tek gri seviye
  tabanı sıfır gürültüde taşmayı önler. İşaretli değerler lineer ölçektedir.
* continuity, en fazla üç piksel kalınlıklı referans bağlantıların
  48 piksellik orta hattı boyunca S ≥ 12 koşulunu kesintisiz sağlayan
  örneklerin payıdır. Geometrik sapmaya duyarlıdır.
* Bölgesel sinyal ortalamaları ve ham girdiye göre farklar ayrıca
  saklanır. Sızıntı, lif ve leke için gerçek mürekkep kesişimi çıkarılır.
  Tanımsız sonuçlar boştur. Otsu kaybı, sinyal düşüşü ve nesne kaybı
  ayrı yorumlanmalıdır. Birleşik skora yeni ağırlık eklenmedi.

## Tekrar çalıştırma

```sh
python -m pytest -q tests/test_faint_ink.py
python scripts/image_enhancement/evaluate_faint.py --only development
python scripts/image_enhancement/evaluate_faint.py --only validation
python scripts/image_enhancement/evaluate_faint.py --only performance --repeats 5
python scripts/image_enhancement/report_faint.py
```

Çıktılar `data/processed/image_enhancement/stage9/` altında Git dışında kalır.
Her kümede 24 senaryo, 13 yöntem ve 3120 eşik satırı vardır. Panel sırası
B0–B6, E1–E6 ve E1/E5 güven haritalarıdır. Sadece development ve validation
üretilebilir. Locked sayfalar okunmaz. Raporun bağlantıları göreli olduğundan
paylaşılırken klasör yapısı korunmalıdır.

Performans eski sentetik sayfa 3'te, yön tespiti kapalıyken ölçülür.
Her yöntem, boyut ve tekrarda yeni süreçte ilk ve ikinci çağrı zamanlanır.
İçe aktarma ve görüntü okuma hariçtir. İlk ölçek, küçük görüntüler için
profilin kendi büyütmesini içerebilir. samples.csv ham RSS, süre ve süreç
tepesini, performance.csv medyanları, doğrusal P95 ve en yüksek RSS'yi
verir. Sıcak tepe önceki çağrıyı da kapsar. Beş tekrar sınırlı bir örneklemdir.
