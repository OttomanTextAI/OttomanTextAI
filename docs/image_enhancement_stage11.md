# Aşama 11 · Bölgesel mürekkep ayrıştırma

## Kullanım ve çıktı sözleşmesi

Varsayılan Manuscript gri çıktı verir. Aşağıdaki sözlük `stage_overrides` örneğidir.
YAML içinde `pipeline.local_threshold` ve `pipeline.faint_ink` aynı ayarları kabul eder.
Eşiklemeyi ayrıca açmak gerekir.

```yaml
threshold:
  enabled: true
faint_ink:
  method: guarded
local_threshold:
  method: regional
  ink_margin: 24
```

Yalnız Stage11-E6 pipeline'a eklendi. Kazanç kapalıysa güven haritası sıfır kazançla
hesaplanır. Marj 8–96 arasındadır. Şüpheli arka yüz yazısı ile soluk iz birlikte
bulunduğunda seçilebilir. Nokta hassasiyeti öncelikliyse gri aslı koruyun.
Beyaz kâğıt 255, siyah mürekkep 0. Belirsizlik ayrı debug görüntüsünde
`regional_uncertain` son ekiyle beyazdır. Gri geri dönüş için eşiklemeyi kapatın.
Otomatik tür değişikliği yapılmaz.

## Multi ve Trust arasındaki fark

Validation boyunca Multi'nin aldığı, Trust'ın reddettiği piksellerin dökümü aşağıdadır.
Bölgeler örtüşebilir. Keskinlik ve kaynak güveni 0–255 ölçeğinde bölge ortalamalarıdır.

| Bölge | Ret / bölge pikseli | Koyuluk | Keskinlik | E5 güveni |
|---|---:|---:|---:|---:|
| Soluk | 33107 / 62147 | 29,50 | 184,58 | 6,66 |
| Kalın | 8706 / 69012 | 37,15 | 194,39 | 0,18 |
| Sızıntı | 110836 / 124735 | 41,94 | 139,67 | 0 |
| Lif | 4599 / 58279 | 35,17 | 172,48 | 0 |
| Leke | 220 / 3437 | 56,33 | 163,17 | 0 |

Multi yerel koyuluğu geçirir. Yumuşak arka yüz izleri de yeterince koyudur.
Bulanık sınırlar eşik yüzeyinde genişler. Trust düşük güvenli yerlerde 40–56 ek
gri seviye ister. Kalın çizginin ortasında karşılıklı dört piksel desteği ve
iki piksel çekirdek komşuluğu yetersiz kalabilir. Bulanıklık ve doku E5'in
keskinlik desteğini de zayıflatır. Koyu kompakt lekeler nokta gibi görünebilir.
Bu gözlemler tek tek etkenlerin nedensel katkısını izole etmez.

## Algoritma

Aşama 9 E5 çıktısı B3'tür. Aşağıdaki E kodları yalnız Aşama 11'e aittir.
Multi M ve Trust T aynı yerel istatistik yüzeyini ve P90 kalem genişliğini
paylaşır. Aşama 9'un P75 tahmini ayrı tutulur. Şeritler 80 satırdır.
r küçük pencerenin yarıçapıdır. İşlem payı 4r+12 satırdır.

- E1 kesişim, E2 birleşim, E3 Trust tohumlarının Multi içinde iki adımlı
  yayılımı ve özgün Trust maskesidir. Bunlar karşılaştırma referanslarıdır.
- Kayıtlı kaynak üzerinde 2r yarıçaplı siyah şapka D, r komşuluğundaki
  maksimumu P, göreli koyuluk F = D/(P+1). Keskinlik, 1 ve 3 yarıçaplı
  morfolojik gradyanların r komşuluğu maksimumlarının oranıdır (paydaya 1 eklenir).
  u, [0,1] kırpmasıdır. A = u((keskinlik−0,35)/0,5).
  Sızıntı riski R = (1−A) u((90−P)/40). Bu bir sezgisel skordur.
- Kromatik fark C yerel kanal açıklığının 15×15 ortalamadan mutlak sapmasının
  55'e bölünmüş ve kırpılmış değeridir. Doku N, medyan artıklarının 9×9
  ortalamasının 8'e bölünmüş ve kırpılmış değeridir. H, E5 güveni / 255.
  Yerel skor S = u(0,55 u((D−28)/65) + 0,32A + 0,30F + 0,17C + 0,22H − 0,27R − 0,16N).
- E4, M veya T ile desteklenen, D ≥ 6 ve S ≥ 0,50 olan adaylarla güvenilir
  çekirdekleri alır. Çekirdek için T, D ≥ 6 ve (D ≥ 60 veya H ≥ 100/255) gerekir.
- E5, dört doğrultuda karşılıklı komşu koyuluğu en az 0,65D olan çizgileri
  S > 0,41 ile değerlendirir. Kompakt tepe için F > 0,78, A > 0,68 ve
  medyan artık ortalaması < 5 gerekir. 11×11 çevrede D ≥ 8 oranı 0,58'den
  küçükse ayrık işaret desteği vardır. Çekirdek ve kompakt E4 tepeleri,
  F > 0,49 ve (P > 86 veya A > 0,70) olan adaylar içinde en çok min(r,8)
  adım genişler. Her adım kaynak sinyali ve aday maskesi ile sınırlıdır.
- E6 kesin mürekkep olarak çekirdek, ayrık işaret, rekonstrüksiyon veya
  S ≥ 0,56 desteği olan adayları alır. Kalan adaylardan S ≥ 0,22 olanlar,
  E5 yapısal desteği veya T desteği bulunanlar belirsizdir. Diğerleri arka
  plandır. İkili kararda belirsiz pikseller yalnız M ve T birlikte destekliyorsa
  ve F > 0,52 ise geçer. E4–E6 için D ≥ 6 ve M veya T desteği zorunludur.

## Deneyler

24 development sayfası ve ayrı dokuz stres örneği ile incelemeden sonra
parametreler sabitlendi. Önceki 24 validation sayfası tekrar kullanıldı.
Bu sentetik çizimler gerçek Osmanlıca el yazması genellemesini kanıtlamaz.
Kilitli küme kullanılmadı. Maskeler yalnız ölçüm ve görselleştirmede kullanıldı.
B0 ham gri, B1 Manuscript, B2 aydınlatma, B3 optimize E5. Bunların doğrudan
sinyal ve eşik duyarlılığı sonuçları gri tablolarındadır. B4–B7 sırasıyla
B3 üzerine Otsu, Multi, Trust, NICK uygular. İki bölümde toplam 192 ikili
referans satırının tüm metrikleri Aşama 10 ile aynı çıktı.

| Validation | F1 | Soluk recall | Sızıntı | Doluluk | Nokta precision |
|---|---:|---:|---:|---:|---:|
| B4 | .928 | .098 | .289 | .917 | .592 |
| B5 | .932 | .978 | .971 | .988 | .434 |
| B6 | .970 | .463 | .079 | .861 | .584 |
| B7 | .942 | .848 | .822 | .914 | .495 |
| Stage11-E1 | .970 | .463 | .079 | .861 | .584 |
| Stage11-E2 | .932 | .978 | .971 | .988 | .434 |
| Stage11-E3 | .954 | .508 | .185 | .872 | .616 |
| Stage11-E4 | .971 | .613 | .094 | .928 | .407 |
| Stage11-E5 | .964 | .657 | .239 | .932 | .414 |
| Stage11-E6 | .971 | .647 | .117 | .929 | .417 |

Recall–sızıntı Pareto sınırında B6, E4, E6, E5, B7 ve B5 bulunur.
E1 ve E2 gösterilen hassasiyette B6 ve B5 ile örtüşür. E6 iki referansa
her ölçütte üstün değildir. Soluk recall 6, sızıntı ve doluluk 3 geçerli
sayfaya dayanır. E6 belirsiz alan ortalaması %0,81. Belirsiz alan olan
sayfalarda bu alanın ortalama %9,59'u mürekkep, %41,16'sı sızıntıdır.
E6/B6/B5 için sayfa başına eşleşmeyen nokta adayı 19,42/11,71/15,25.
Nokta adayı 10×10 içinde en az dört piksellik bileşendir. Parçalanmış
çizgiler de bu sayıya girebilir. E6 tarihsel skor .97084, B6 .97095.

E6 saf soluk sayfada recall 1, saf sızıntıda sızıntı .0044, birleşik
all sayfasında soluk recall .097 ve F1 .713 verdi. Bulanık sayfada F1 .894.
Stres kümesinde temiz örneğin boşlukları tamamen korundu. Keskin ters yazıda
boşluk korunumu .927, sızıntı .885. Nokta benzeri koyu lekelerin tamamı geçti.
Yoğun örnekte recall .716, birleşik gürültülü örnekte .104.
Sinyal koşulu sahte köprü riskini sıfırlamaz. Gerçek OCR ölçümü yapılmadı.

## Tekrarlama

```sh
python scripts/image_enhancement/evaluate_regional.py development
python scripts/image_enhancement/regional_stress.py
python scripts/image_enhancement/evaluate_regional.py validation
python scripts/image_enhancement/profile_regional.py
python scripts/image_enhancement/report_regional.py
```

Yerel çıktı dizini `data/processed/image_enhancement/stage11/`.
`rapor.html` dizininden ayrıntılı tablolara, grafiklere ve hata maskelerine ulaşılır.
`errors.csv` Multi kabul ve Trust ret bölgelerini, `objects.csv` sahte noktaları içerir.

## Performans ve testler

Python 3.11.9, OpenCV 5.0.0, NumPy 2.4.6, Intel64 Family 6 Model 154,
12 OpenCV iş parçacığı. Her yöntem ve boyut ayrı süreçte bir ilk çağrı ve
20 sıcak çağrı ile ölçüldü. İlk çağrı disk okuma ve import süresini içermez.
Medyan/P95 saniye, tepe çalışma kümesi MiB cinsindendir.

| MP | B5 | B6 | Stage11-E6 |
|---|---|---|---|
| 0,67 | 1,654 / 1,779 / 122,2 | 1,885 / 1,987 / 123,9 | 4,007 / 6,447 / 124,5 |
| 2,7 | 1,365 / 1,488 / 131,9 | 1,502 / 1,622 / 134,4 | 4,260 / 4,411 / 133,7 |
| 6 | 3,331 / 3,542 / 190,4 | 5,648 / 6,023 / 188,0 | 9,297 / 16,129 / 191,7 |

Her üç boyutta F1–süre sınırında ölçülen üç yöntem de bulunur.
B6'ya göre E6'nın F1 farkı yalnız 0,0018. 6 MP medyan maliyet farkı
3,65 saniye. Boyutlar arasında monoton süre görülmedi. İş yükü varyansı
ve tek süreç nedeniyle ayrık ölçümler Render yükünü temsil etmez.

6 MP teşhis profilinde ayrı Multi ve Trust hesaplarına göre E5 çağrısı
2'den 1'e, kalem tahmini 4'ten 2'ye indi. Yüzey süresi 3,262'den 2,349
saniyeye düştü. Ek bölgesel işlemlerle morfoloji çağrıları 22'den 95'e çıktı.
Yoğun çizgi stresinde ayrı yollar 8,058 s, tüm teşhis haritalarıyla ortak
yol 10,338 s sürdü. Bu profiller farklı işler yapar. Kopya çağrıları yaklaşık
0,002 s. Tam boy teşhis haritaları yalnız değerlendirmede ayrılır.
Multi ve Trust çıktıları üç boyutta Aşama 10 ile aynı SHA-256 değerini verdi.

OpenCV 4.13 tam pakette 1238 geçti, 25 sürüme bağlı atlama, 32 beklenen
başarısızlık ve dört JWT uyarısı görüldü. OpenCV 5 seçili 427 test ve
32 frontend testi geçti. Dokuz yeni test şeritleri, kaynak mutasyonlarını,
boşlukları, ortak eşikleri, parametreleri ve YAML entegrasyonunu kapsar.
