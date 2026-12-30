# Kraken v5 ve seg_ep17 değerlendirmesi

Bu araç yalnızca yerel değerlendirme içindir. Ham fotoğraflarla eğitilen okuyucuda
iyileştirme ters etki yapabilir. Karşılaştırmanın başlangıç noktası her zaman
`raw`. Üretim çağrısı, varsayılan modeller ve eski `evaluate_ocr.py` değişmez.
Eski araçtan YAML doğrulama, SHA-256, Git bilgisi, sürümler, NFC kuralları,
Levenshtein hizalama ve metin puanları kullanılır.

## Zehra'dan gereken paket

- Okuyucu v5 ve segmenter seg_ep17 dosyaları, SHA-256 değerleri, biçimleri,
  okul bilgisayarındaki Python, Kraken, Torch sürümleri, CPU/GPU ve çalışan
  komutlar. Sürüm adındaki v5, Kraken paketinin sürümü değildir.
- Son `satir_duzelt.py`, SHA-256, varsa sayfa bazlı ayarlar, giriş ve çıkış
  ALTO örneği, tek ve çift yaprak için doğrulanmış okuma sırası.
  Depodaki kopyanın aynı olduğu henüz onaylanmadı. Yalnız güvenilir kod kullanın.
- Orijinal fotoğraflar, UTF-8 sayfa metinleri, sıralı satır kutuları veya
  ALTO, geliştirme/doğrulama/test ayrımı ve her iki modelin eğitim envanteri.
  Kaynak eseri ve tekrar çekimleri tanımlayan kalıcı kimlikler gerekli.
- Mutabık kalınan Unicode, hareke, noktalama, boşluk, ZWNJ ve satır sonu
  kuralları ile okul hattının çıktısını karşılaştırabileceğimiz küçük bir
  development örneği.

## İzole ortam

Komutları proje kökünde çalıştırın. Okul ortamının paket listesini önce
kaydedin. Ayrı bir venv içinde okulda doğrulanan Python ve Torch dağıtımını
kullanın. Linux/WSL altında ortamı Linux dosya sisteminde kurun. Windows'ta
`py -m venv` ve `Scripts\python.exe` kullanın. Windows tekerlekleri veya
yerel kütüphaneler uyumsuzsa WSL ile karşılaştırın. Windows venv'ini WSL'de
paylaşmayın. Aşağıdaki taslak sürüm bilgisi geldikten sonra uygulanır.

```sh
python -m venv ../ocr-v5-env
. ../ocr-v5-env/bin/activate
python -m pip install -r /path/to/confirmed-school-requirements.txt
python -m pip install psutil pytest numpy Pillow PyYAML scikit-image
# Ortamda cv2 yoksa uyumlu tek OpenCV dağıtımı kurun.
python -m pip check
python -m pytest tests/test_ocr_evaluation_v5.py -q
python -m pip freeze > outputs/v5-environment.txt
```

Ana ortamı, boş `requirements/ocr.txt` dosyasını ve Dockerfile'ı değiştirmeyin.
Önceki Kraken 7.0.2 denemesi sentetik ALTO için compile ve bir CPU epoch'u
kapsıyordu. Bu sürüm v5 için sabitlenmedi. Adaptör, Kraken'in
[segment](https://github.com/mittagessen/kraken/blob/7.0.2/kraken/blla.py),
[ALTO](https://github.com/mittagessen/kraken/blob/7.0.2/kraken/serialization.py)
ve [rpred](https://github.com/mittagessen/kraken/blob/7.0.2/kraken/rpred.py)
arayüzlerini hedefler. Özellikle segmentasyon yükleyicisini, model formatını,
ALTO ad alanını, satır kimliklerini ve kutu/baseline desteğini okul ortamında
kontrol edin. Farklı API veya özel temizleyici ayarları adaptör değişikliği
gerektirebilir. Otomatik model indirme veya eski modele geçiş yoktur.

## Dosyalar ve manifest

`configs/ocr_evaluation_v5.yaml` dosyasını yerelde `outputs/v5-local.yaml`
olarak kopyalayın. Yollar proje köküne göredir. Önerilen yerler
`models/ocr_htr/v5.mlmodel`, `models/segmentation/seg_ep17.mlmodel` ve
`data/raw/ocr/v5/manifest.json`. Uzantıları teslim edilen dosyalara göre
düzeltin. Yerel ayarlara onaylanmış `kraken_version` metnini ve B için
`cleaner`, `cleaner_sha256` değerlerini girin. Model hash'lerini teslim
listesiyle elle karşılaştırın. Raporlar, model ve veri dosyaları Git dışında kalır.

Manifest bir JSON dizisidir. Aşağıdaki kısaltılmış hash alanlarına gerçek
64 haneli küçük harfli SHA-256 yazılır. Dosya yolları manifeste göredir.

```json
[
  {
    "document": "defter-01", "page": "001", "source": "arsiv-fon-eser-01",
    "image": "001.png", "reference": "001.txt", "lines": "001.json",
    "split": "development", "kind": "manuscript", "leaves": 2,
    "degradations": ["shadow", "faint"],
    "sha256": {"image": "...", "reference": "...", "lines": "..."}
  }
]
```

`document,page` çifti benzersizdir. `source` ortak koleksiyon yerine kaynak
eserin kimliğidir. `kind` için manuscript veya printed, `leaves` için 1 veya 2,
`split` için train, development, validation veya test kullanın.
Görüntü tek kareli L/RGB olmalı, EXIF yön düzeltmesi gerektirmemelidir.
Aynı belge, eser veya birebir aynı fotoğraf farklı kümelerde reddedilir.
Tüm listedeki dosya hash'leri kontrol edilir. Seçilen kümenin referans içeriği
ve geometrisi ayrıca doğrulanır. Yakın kopyalar, yeniden sıkıştırılmış, kırpılmış
veya listede olmayan eğitim örnekleri bu yöntemle saptanamayabilir. Test
kilidinden önce kaynak envanterini elle gözden geçirin.

Satır dosyası örneği (piksel, sol üst dahil, sağ alt hariç):

```json
[{"id":"r1","box":[600,40,980,90]}, {"id":"l1","box":[20,40,420,90]}]
```

Alternatif olarak aynı çözünürlükte tek sayfalık ALTO XML verilebilir.
TextLine ID, HPOS, VPOS, WIDTH ve HEIGHT zorunlu. A kutuları kullanır,
poligon maskesi uygulamaz. Manuel olarak doğrulanmış dosya sırasını
koruyun, önce sağ yaprak. UTF-8 metinde her kutuya aynı sırada bir dolu
satır verin. B için yalnızca sayfa metni yeterlidir, bu durumda lines ve
karşılık gelen hash çıkarılabilir. Referans satır sayısı metinden türetilir.

## Çalıştırma

Ön kontrol model yüklemez. Mevcut çıktı dizininin üzerine yazılmaz.
Eksik bileşenler `preflight.json` içinde görünür, çıkış kodu 2 olur.
Başarılı ön kontrolün ardından farklı bir dizinde açıkça execute kullanın.

```sh
python -m scripts.image_enhancement.evaluate_ocr_v5 --experiment A --out outputs/check-a
python -m scripts.image_enhancement.evaluate_ocr_v5 --experiment B --out outputs/check-b
python -m scripts.image_enhancement.evaluate_ocr_v5 --config outputs/v5-local.yaml --experiment A --split development --execute --out outputs/dev-a
python -m scripts.image_enhancement.evaluate_ocr_v5 --config outputs/v5-local.yaml --experiment B --split development --execute --out outputs/dev-b
```

Önce küçük development örneğinde raw çıktısını okul hattıyla karşılaştırın.
Kutu kesimlerini, sağ yaprak sırasını, temizleme sayılarını ve başarısız
çağrıları inceleyin. Development üzerinde aday seçin, validation ile doğrulayın.
Model, veri ve kuralları dondurun. Son test için `--split test --unlock-test`
gerekir. Test sonuçlarıyla parametre ayarlamayın. Train çalıştırılamaz.

## Deneyler ve matris

- A aynı okuyucu, aynı kimlik ve aynı sırayla satırları ayrı puanlar.
  Satır sonları sınırdır. Sayfa ve belge sayımları satır toplamıdır.
  Manuel kutu ile okuma okul hattındaki baseline kesiminden farklı olabilir.
- B her sayfayı seg_ep17 ile yeniden böler, ALTO üretir, temizleyicinin
  sayfa fonksiyonuna XML ve kayıpsız PNG verir. Sağ yaprak önce gelir.
  Yaprak sayısı uyuşmazlığı teknik hatadır. v5 temizlenmiş baseline ve
  poligonları RTL (horizontal-rl, BiDi R) ile okur. Metinler LF ile birleşir.
  Sayfa hizalaması satır sınırlarını geçebilir. Eşleşmeyen tahminlere yapay
  satır referansı atanmaz. Anotasyon ve güvenilir eşleme varsa temizlenmiş
  kutularda IoU ≥ 0,5 ile en yüksek örtüşmeden başlayan birebir eşleme,
  precision ve recall verilir. Bu yaklaşık ölçü baseline metriği değildir.
- Raw doğrudan orijinal dosyanın PIL piksel kopyasını kullanır. Dış resize,
  threshold, CLAHE veya kontrast adımı yoktur. Kraken'in model girdisi için
  yaptığı satır çıkarımı, boyutlandırma, padding ve tensör dönüşümü korunur.
  Okuyucu ve gerekiyorsa segmenter çalıştırma başına bir kez yüklenir.
- current_auto değişmemiş üretim profilidir. Geometri izi tam olmadığından
  A için unsupported, B için kutu örtüşmesi olmadan sayfa değerlendirmesi yapılır.
- Manuscript gri tabanında orientation, perspective, deskew, crop ve upscale
  kapalıdır. Adaylar ink_illumination, guided_ink, guarded faint_ink (1,3),
  ayrıca E5 ile threshold açık multi, trust ve regional (ink_margin 24).
  Guarded dewarp tek başına ve E5 ile denenir. Mevcut Field önce piksele,
  gerçekten uygulanmışsa aynı alanın ileri dönüşümü kutunun üst ve alt
  kenarındaki her piksel merkezine uygulanır. Dikey eğrilikte çevreleyen kutu
  genişleyebilir. Yalnız dört köşe eğrinin iç uçlarını kaçırabilir. Bu yüzden
  her sütundaki piksel merkezleri hesaba katılır. A'da dönüşüm sonrası iki
  kutu kesişirse veya kutu sayfa dışına çıkarsa o sayfa desteklenmiyor
  olarak işaretlenir. Girdi kutularını önceden elle doğrulayın. Kutu, ALTO
  poligonunun dışında kalan mürekkebi içerebilir. Enterpolasyon ve anotasyon
  hatalarının etkisini gerçek sayfalarda görsel olarak da kontrol edin.
  Kararsızlıkta kimlik dönüşümü ve karar kaydedilir.
  Matris YAML'dan daraltılabilir. Raw ilk ve tek temel aday olmalıdır.

## Puanlama ve rapor

Raw Unicode kod noktalarını korur. B'de CRLF, LF ve son satır sonu farkları
CER'e girer. WER mevcut boşluk tabanlı split kullanır. nfc eski NFC, satır
sonlarını boşluğa çevirme, fazla boşlukları daraltma ve kenar boşluklarını
silme kurallarıdır. custom için approved_by zorunlu. Noktalama ve ZWNJ
silme, hareke (U+064B–0652, U+0670), tatweel, strip, collapse_whitespace,
line_breaks (keep/space), unicode_form ve character_map açıkça seçilir.
custom içinde CRLF ve CR önce LF olur. İki taraf aynı kuralları kullanır.
Sentetik U+064A/U+0649 → U+06CC ve U+0643 → U+06A9 eşlemeleri
kendiliğinden etkinleşmez.

CER ve WER oran olup 1'i aşabilir. Boş tahmin silme olarak sayılır.
İstisna veya eksik kayıt technical_error, güvenilmez eşleme unsupported olur.
Okuma sırasında Kraken uyarısı ile birlikte boş kayıt dönerse sayfa teknik
hata olarak ayrılır. Uyarı metinleri recognition_warnings alanında saklanır.
Kütüphanenin sessizce boş kayda çevirdiği hatalar için stderr'i de saklayın.
Bir sayfası bile başarısız olan belge ilgili yöntemin eşleştirmesine girmez.
Aday bazında raw ile ortak tam belge sayısı ve durum dağılımını kontrol edin.
JSON ve summary.csv içindeki target_pages ve target_documents hedef sayıları,
successful_pages ve successful_documents başarı sayılarını verir. Teknik hata
ve desteklenmeyen sayfa sayıları ayrıdır. page_success_rate ve
document_success_rate kendi hedeflerine bölünür. paired_coverage ham ile
eşleşen tam belge sayısının hedef belge sayısına oranıdır. excluded_documents
alanı dışlanan belgeleri, ilgili yöntem, sayfa ve nedenleriyle saklar. Aynı
bilgiler HTML kapsama tablosunda yer alır. Bütün sayfalarda desteklenmeyen
yöntemler dışında tüm yöntemlerin ve raw'ın başarılı olduğu kesişim
common_documents, common_cer, common_wer ve common_macro_* alanlarındadır.
Boş kesişimde puan yoktur. Farklı alt kümelerin CER/WER değerlerini doğrudan
karşılaştırmayın. Ortak küme bile zor belgelerin sistematik olarak elenmesinden
kaynaklanan seçim yanlılığını gidermez. Kapsamayı puanlarla birlikte raporlayın.
Her özet etkin normalizasyon politikasını ve kurallarını içerir.
Micro toplam hata / toplam referans, macro belge oranlarının ortalamasıdır.
Δ aday eksi aynı belgelerdeki raw oranıdır. Negatif değer iyileşmedir.
En az 20 eşleşmiş belgede varsayılan 2000 tekrarlı, sabit tohumlu belge
bootstrap ile micro Δ için yüzdelik %95 aralık verilir. Küçük örneklem
ve aynı kaynaktan ilişkili belgeler genelleme için yeterli olmayabilir.

`result.json`, `summary.csv`, `documents.csv`, `pages.csv`, `lines.csv` ve
yerel `index.html` üretilir. JSON ham metin için yetkili kayıttır.
CSV formül başlangıçlarına koruma eklenir. Grafikler, hata dağılımı,
artan Δ sıralaması ve görüntüler yerel kalmalıdır. Kısmi teknik hata
çıkış kodu 1'dir. Süreler saniye, RSS 10 ms örnekli süreç tepe belleğidir
(MiB, önbellek ve modeller dahil). GPU belleği ve kısa pikler kapsanmaz.
Sayfa toplamı puanlama ve PNG kaydını içerir. OCR süresi B'de segmentasyon
ve temizlemeyi de içerir. Ortam, tarih, tohum, Git, yapılandırma ve hash'ler
kaydedilir. Kirli ağaçta commit tek başına kodu tanımlamaz. Gerçek çalışmada
temiz ve sabit sürüm kullanın. Donanım, süre ve RSS birebir tekrarlanamaz.
