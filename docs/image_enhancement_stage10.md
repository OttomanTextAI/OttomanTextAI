# Aşama 10 · El yazması eşikleme

Manuscript gri kalır. İkili çıktı gerekiyorsa aşağıdaki örnek `stage_overrides` olarak verilebilir.
YAML dosyasında `pipeline.local_threshold` aynı yöntem ve marjı kabul eder.
Manuscript için eşiklemeyi ayrıca etkinleştirmek gerekir. E5 isteğe bağlıdır.

```yaml
threshold:
  enabled: true
local_threshold:
  method: multi
  ink_margin: 24.0
faint_ink:
  method: guarded
  gain: 1.3
```

## Mevcut bileşenler

Otsu sayfa geneline tek karar verir. Zemin gölgesi ile soluk mürekkep aynı sınıfa düşebilir.
Adaptive Gaussian (51, 8) yakın çevreyi izler. Tek pencere kalın gövde içinde karar
seviyesini aşağı çekebilir, geniş pencere komşu satırdan etkilenebilir.
Sauvola ve Wolf–Jolion zaten satır yüksekliği ve kalem genişliğine göre pencere seçiyor.
Wolf sayfanın minimumuna ve maksimum yerel standart sapmasına duyarlı.
Hysteresis güçlü çekirdeğe bağlı bileşen ararken ayrık işaretleri kaçırabilir.
Hybrid birleşimi dokuyu da kabul edebiliyor. Eski yöntemler aynen çağrılır.
Foreground bölge puanı ve bölgesel Otsu metin maskesi kırpma için yararlı olsa da
zayıf, ayrık işaretlerde geri alınamaz bir eleme yaratabileceği için önkoşul yapılmadı.

Deneysel NICK için [OpenCV ximgproc uygulamasındaki](https://github.com/opencv/opencv_contrib/blob/4.x/modules/ximgproc/src/niblack_thresholding.cpp)
tanım seçildi. Yerel ortalama m ve ikinci moment q ile T = m − 0,15 √max(0, 2q − m²).
Kenar tekrarı, yuvarlanmış uint8 eşik ve I ≤ T kullanılır. NumPy pencere testi
varyans + ikinci moment üzerinden bağımsız hesaplar. Contrib gerektirmez.

## Yeni yöntemler

- `multi` için uzun kenarı en çok 640 piksel olan kopyadaki bileşenlerin uzaklık dönüşümünden
  hesaplanan kalem genişliğinin P90 değeri asıl boyuta taşınır. Yuvarlanıp 4–16 aralığına
  sınırlandırılan r ile pencere kenarları 2r+1, 4r+1 ve 8r+1 olur. Yüzeyler tam çözünürlükte
  128 satırlık şeritler ve 4r+2 satır taşma payıyla hesaplanır. Mevcut boxFilter
  ortalama ve ikinci moment hesapları kullanılır. Tam sayfa integral tamponu gerekmez.
- Ölçek i = 0,1,2 için standart sapma s, piksel I ve marj M (8–96, varsayılan 24).
  Kâğıt tahmini P = min(255, m + min(0,55s, 36)).
  Ağırlık w = (0,25 + clip((m−I)/(s+4), 0, 2)) / (1+s/60+0,25i).
  T, P−M−0,26s değerlerinin w ağırlıklı ortalaması. I < T mürekkeptir.
  Marj artınca daha az piksel geçer. Eski sabit pencere ayarları bu iki yöntemde kullanılmaz.
- `trust` E5'in kayıtlı kaynak görüntüden elde ettiği güveni aynı geçişte alır.
  E5 kapalıysa kazanç sıfırla yalnızca güven hesaplanır. I < T−48 olan çekirdeğin
  5×5 çevresi N=1 olur. C, merkez güveni ve yatay/dikey karşılıklı 1–4 piksel
  uzaklıktaki çiftlerin düşük güvenlerinin maksimumudur (0–1). Yeni eşik
  min(T+10C−(1−C)(56−16N), büyük pencere ortalaması−5).
  Yakınlık tek başına çizgi üretmez. Ayrık işaretler bağımsız geçebilir.
  Boşluk çizilmez. Gerçek sayfalarda sahte bağlantı olmayacağı garanti edilemez.

## Kalite

24 development sayfası ile marj 32'den 24'e indirildi. E5 + multi soluk recall
0,853'ten 0,973'e çıktı, sızıntı 0,938'den 0,975'e yükseldi. Karşılıklı kenar
desteği dahil trust değişiklikleri soluk recall değerini 0,444'ten 0,471'e,
sızıntıyı 0,018'den 0,082'ye taşıdı. Sonrasında parametreler sabitlendi.
Daha önce de kullanılan 24 sentetik validation sayfası bağımsız genelleme kanıtı sağlamaz.
Geometri sabit, referans maskeleri sadece ölçüm ve görselleştirme içindir.
Kilitli küme kullanılmadı. Her bölümde 4 girdi × 9 yöntem × 24 sayfa ölçüldü.

| E5 sonrası | F1 | Soluk recall | Nokta recall | Hareke recall | Doluluk | Sızıntı |
|---|---:|---:|---:|---:|---:|---:|
| Otsu | .928 | .098 | .827 | .760 | .917 | .289 |
| Adaptive | .923 | .983 | .973 | .980 | .984 | .970 |
| Sauvola | .934 | .774 | .924 | .870 | .917 | .831 |
| Wolf | .935 | .054 | .844 | .770 | .871 | .321 |
| NICK | .942 | .848 | .916 | .880 | .914 | .822 |
| Hysteresis | .911 | .757 | .862 | .850 | .934 | .968 |
| Hybrid | .919 | .983 | .973 | .980 | .985 | .971 |
| multi | .932 | .978 | .951 | .980 | .988 | .971 |
| trust | .970 | .463 | .898 | .850 | .861 | .079 |
| Geçerli sayfa | 24 | 6 | 5 | 4 | 3 | 3 |

| Girdi | multi F1 | multi soluk recall | trust F1 | trust soluk recall | Gri soluk sinyal | CNR | d′ | Eşiklerde ort. recall |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Ham | .942 | .699 | .968 | .407 | 28.62 | 22.85 | 18.28 | .522 |
| Manuscript | .931 | .970 | .961 | .196 | 43.31 | 25.75 | 8.75 | .617 |
| Aydınlatma | .926 | .977 | .958 | .199 | 44.66 | 23.63 | 8.54 | .626 |
| E5 | .932 | .978 | .970 | .463 | 57.14 | 38.11 | 10.37 | .700 |

Gri soluk sinyal artışı multi'de yalnızca 0,008 recall artışına karşılık geldi.
trust için artış 0,267 olsa da kayıp yüksek. Gri ölçümler doğrudan sinyali,
ikili ölçümler kararları değerlendirir. Gri CSV'deki yapısal alanlar eski Otsu vekil ölçümleridir.
Makro ortalamada boş paydalar dışlanır. Soluk precision, diğer gerçek mürekkep
piksellerini dışlayarak soluk doğru pozitifleri tüm yanlış pozitiflerle karşılaştırır.
Nokta precision aday sayısına bağlıdır (multi 8, trust 6 geçerli sayfa).

E5 + multi / trust için sırasıyla precision .898/.975, recall .998/.965, soluk precision
.589/.549, nokta precision .434/.584, ince çizgi recall .996/.884, kopukluk
.000/.037, sahte bağlantı .000/.000, parçalanma .003/.028, sahte mürekkep .0139/.0015,
genişlik hatası .254/.326 px ve tarihsel skor .953/.971.
İki yöntemde de groups ve marks örneklerinde ilgili işaret recall değeri 1.
En düşük F1 birleşik all sayfasında .554/.710. Aynı sayfada soluk recall
.902/.014, nokta .800/.667 ve hareke .920/.640. Gri E5'te görülen izler trust ile
kayboluyor. bleed sayfasında sızıntı .996/.000. blur sayfasında multi F1 .854,
mevcut Adaptive .959. Soluk iz önceliğinde multi, belirgin sızıntıda güçlü izleri
ayırmak için trust denenebilir. Gri kaynağı saklayın. NICK özellikle soluk iz ve
sızıntı hedeflerini beraber karşılayamadığından yalnızca karşılaştırmadadır.

## Tekrarlama

```sh
python scripts/image_enhancement/evaluate_binary.py --only development
python scripts/image_enhancement/evaluate_binary.py --only validation
python scripts/image_enhancement/evaluate_binary.py --only performance
python scripts/image_enhancement/report_binary.py
```

Yerel Git nesnesi 6d4df54 gereklidir. Çıktı dizini
`data/processed/image_enhancement/stage10/`. rapor.html ölçüm dizinidir.
Alt sayfalardaki tablolar geçerli sayıları ve en kötü örnekleri, grafikler
eşik duyarlılığını gösterir. PNG panelleri aynı bölgeyi büyütür. Tam sayfa
lost ve added maskelerinde beyaz piksel ilgili hata türünü gösterir.

## Profil ve maliyet

İlk 6 MP profili 6,516 s, recover 6,237 s, 71 morfoloji çağrısı 3,389 s,
kanal min/max indirgemeleri yaklaşık 0,54 s sürdü. Elips çekirdekleri önbelleğe
alındı. Tamsayı siyah şapka farkı uint8 üzerinde kayıpsız hesaplanıp float32'ye
aktarılıyor. Kanal uçları OpenCV ile alınıyor. Şerit yüksekliği 600000 / genişlik
tam kısmının 96–384 arasına sınırlandırılmasıyla seçiliyor. Kaynak desteğinin
tamamen sıfır olduğu şeritlerde çarpımın sıfır olacağı kesin olduğundan ek kanıt
hesabı atlanıyor. Yaklaşık örnekleme eklenmedi. İkinci profilde 1,631 s toplam,
1,420 s recover, 15 morfoloji çağrısında 0,399 s ölçüldü. Bu sayfada yalnızca
bir şerit ek kanıt gerektirdi. Yoğun mürekkepte maliyet artabilir.
48 sayfada gri ve güven haritasında sıfır farklı piksel, üç performans
boyutunda eski ve yeni gri çıktılarda aynı SHA-256 doğrulandı.

Windows, Intel64 Family 6 Model 154, Python 3.11.9, OpenCV 5.0.0 (12 iş parçacığı),
NumPy 2.4.6. Sayfa okuma ve import sonrası ilk çağrı soğuk, sonraki çağrılar
sıcak. Yöntem ve boyut başına dört ayrı süreç, kritik altı yöntemde toplam 20,
diğerlerinde dört sıcak çağrı. 624 ölçüm. Tepe RSS sürecin birikimli en yüksek
çalışma kümesi, giriş/çıkış RSS sıcak çağrı medyanlarıdır.

| MP | E5 | Soğuk medyan / P95 s | Sıcak medyan / P95 s | Giriş / çıkış MiB | Tepe MiB |
|---|---|---:|---:|---:|---:|
| 0,67 | Önce | 4,031 / 6,445 | 3,852 / 5,558 | 51,8 / 54,5 | 96,7 |
| 0,67 | Sonra | 0,928 / 1,315 | 0,809 / 1,272 | 52,0 / 54,9 | 116,8 |
| 2,7 | Önce | 2,920 / 4,583 | 2,746 / 3,265 | 57,9 / 60,8 | 102,4 |
| 2,7 | Sonra | 0,693 / 0,725 | 0,590 / 0,663 | 57,8 / 60,7 | 123,7 |
| 6 | Önce | 9,095 / 11,850 | 6,370 / 12,847 | 67,6 / 73,9 | 144,6 |
| 6 | Sonra | 1,786 / 2,921 | 1,550 / 3,605 | 67,3 / 73,5 | 170,4 |

0,67 MP serisinin 2,7 MP'den yavaş olması ve geniş P95 aralığı nedeniyle
çözünürlüğe göre süre tahmini yapılmamalı. Tekil yöntemler ham griyle,
birleşik yollar geometri açık ve yön tayini kapalı ölçüldü. 6 MP E5 + multi
sıcak medyan/P95 3,227/6,655 s ve 171,1 MiB, E5 + trust 3,569/6,278 s
ve 176,4 MiB. Wolf 208,4 ve NICK 208,3 MiB ile hedefi aştı. Gerçek Render
iş yükü ve eşzamanlı istekler ölçülmedi.

## Doğrulama ve Aşama 11

OpenCV 4.13 / NumPy 2.0.2 tam Python paketinde 1229 geçti, 25 sürüme
bağlı atlama, 32 beklenen başarısızlık ve dört JWT uyarısı görüldü.
OpenCV 5 ortamında golden dahil seçili 418 test ve frontend'de 32 test geçti.
Sonraki deneyde yoğun soluk çizgi içleri, renkli sızıntı ve ayrık işaretler için
yeni development örnekleriyle güven kalibrasyonunu sınayın. Aynı donanımda
boyut sırasını değiştirerek ve yoğun içerikle P95'i yeniden ölçün. Yetkili gerçek
el yazması sayfaları ve hizalı transkripsiyonlar edinildiğinde gri ve ikili
girdileri OCR hatları için ayrı karşılaştırın. CER/WER ölçülmedi.
