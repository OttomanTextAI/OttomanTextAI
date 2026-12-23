# Aşama 8 — Aydınlatma ve guided filter

Aşama 7 referansı `311254e`. Değerlendirme sentetik kalem izleriyle sınırlıdır.
Profil varsayılanları değişmez. Pipeline gri görüntü üretmeye devam eder.
Dahili karşılaştırma örneği aşağıdadır.

```python
from src.image_enhancement.preprocess import preprocess_image

result = preprocess_image(image, profile="manuscript", stage_overrides={
    "denoise": {"method": "guided_ink", "radius": 4, "epsilon": 64.0},
    "background_normalization": {"enabled": True, "method": "ink_illumination"},
})
```

YAML'de `enhancement.denoise.method` seçenekleri bilateral (varsayılan),
guided ve guided_ink. `enhancement.background_normalization.method` için
ek seçenek ink_illumination. Manuscript için bu aşamayı YAML ile açmak
üzere özel yapılandırma kopyasında
`profiles.manuscript.background_normalization_enabled` true olmalıdır.
Profil altındaki denoise ve background_normalization sözlükleri ortak
ayarları, dahili stage_overrides ise profil değerlerini geçersiz kılar.
HTTP arayüzü değişmedi.

## Aydınlatma

Uzun kenarı en fazla max_side olan gri çalışma görüntüsü I için
paper_background.coarse_background yaklaşık üst zarfı verir. Kenarlardaki
%6'lık şeritlerde gölgenin dışlanmasını önlemek üzere zarf, kenara
paralel örneklerin 90. yüzdeliği ile üstten sınırlandırılır. Bu adım
kenar boyunca sürekli koyu yazıyı kâğıt sanabilir.

* Örnek ağırlığı w = clip(1 − (zarf − I) / ink_delta, 0, 1). I < 40 için
  w = 0. Koyu ve soluk kalem izlerinin yüzeyi etkilemesi sınırlanır.
* s = max(2, kısa kenar / 48). Mevcut normalized_convolution ile
  N(s) = G(s)(wI) / G(s)(w) ve N(3s) hesaplanır. Destek yetersizse
  daha geniş komşuluk ve yedek yüzey kullanılır.
* S, 2s yarıçaplı komşuluktaki ortalama ağırlıktır. Güven
  c = clip((S − min_support) / (1 − min_support), 0, 1).
  L = c N(s) + (1 − c) N(3s).
* Aydınlık hedefi T, destekli L değerlerinin 95. yüzdeliği ve 245'in
  küçüğüdür. Kazanç 1 + G(s/2)[c × (clip(T/L, 1, max_gain) − 1)].
  S ≤ min_support veya L ≤ 40 ise çalışma ızgarasında kazanç 1'e döner.
  Geçişlerde doğrusal enterpolasyon komşu kazançları karıştırabilir.
* Sadece kazanç alanı yumuşatılır. 96 satırlık parçalar üzerinde orijinal
  yoğunluklar çarpılır. Doğrudan `correct_illumination(bgr)` çağrısında
  aynı kazanç üç kanala uygulanır ve en parlak kanalın taşması önlenir.
  Sararmış kâğıda beyaz dengesi uygulanmaz. Fonksiyon görüntü ve tanı
  bilgisi döndürür.

Kapanış yalnızca başlangıç tahminidir. Sabit Gaussian, median ve morph_close
yöntemlerinden farklı olarak iki ağırlıklı yüzey yerel destekle karışır.
Background stretch'in aksine bu işlem CLAHE'nin yerine geçmez, kâğıdı
zorunlu olarak beyaza taşımaz, karanlık uç ve kontrast aralığını germez.

## Self-guided filtre

Pencere genişliği 2r+1, μ = box(I), v = max(box(I²) − μ², 0).
a = v / (v + ε), b = μ(1 − a), q = box(a) I + box(b).
Guided_ink ayrıca p = clip((μ − I) / ink_delta, 0, 1) ile
q + p(I − q) döndürür. Bu koyu kalem kalıntılarına öncelik verir.
Aynı özellik kâğıt lifleri ve arkadan görünen yazılarda da bulunabilir.
Semantik bir ön ve arka yüz ayrımı yapılmaz.

Uyarlanabilir seçenek, en fazla 640 piksel uzun kenarlı görüntüde
estimate_max_stroke_width ile bileşen genişliklerinin 75. yüzdeliğini
bulur. Özgün çözünürlüğe geri ölçeklenmiş değerin yarısı 1–16 aralığına
yuvarlanır. Ölçüm yoksa sabit yarıçap kullanılır. İki boxFilter geçişi
için 96 satırlık her şeride iki taraftan 2r satır eklenir. Hesap float32,
çıktı uint8. Deney tablosunda uyarlanabilir seçenek kapalıdır.

| Parametre | Varsayılan | Geçerli aralık |
|---|---:|---|
| denoise.radius | 4 | 1–32 tam sayı |
| denoise.epsilon | 64 | 0,001–65025, 8 bit yoğunluk karesi |
| denoise.adaptive_radius | false | bool |
| Her iki aşamanın ayrı ink_delta değeri | 12 | 1–255 |
| background_normalization.max_side | 640 | 64–1536 tam sayı |
| background_normalization.max_gain | 1,45 | 1–2 |
| background_normalization.min_support | 0,18 | 0,01–0,95 |

## Deneyin tekrarı

```sh
python -m pytest -q tests/test_manuscript_filters.py
python scripts/image_enhancement/evaluate_filters.py --only development
python scripts/image_enhancement/evaluate_filters.py --only validation
python scripts/image_enhancement/evaluate_filters.py --only performance --repeats 3
```

B0 ham, B1 manuscript, B2 auto legacy, B3 manuscript + Lab, B4 manuscript
+ background stretch. E1 manuscript + aydınlatma, E2 ve E3 bilateral yerine
standart ve korumalı guided, E4 korumalı guided ardından aydınlatma.
E1–E4 CLAHE kullanır. Aşama 7 ile aynı kalite protokolü ve ölçüler
[önceki belgede](image_enhancement_stage7.md) açıklanmıştır.
Yön, perspektif ve deskew kalite çalışmasında kapalıdır. Locked seçeneği
yoktur. Üretici yalnızca development veya validation kaydında çağrılır.

Git dışındaki `data/processed/image_enhancement/stage8/` altında her
kümenin scenarios.csv dosyası 24 × 9 ölçüm satırı, summary.csv ise
tanımlı sayfa ortalamaları ve sayıları içerir. Her panelde sıra soldan
sağa ve yukarıdan aşağıya B0–B4, E1–E4. Yakınlaştırma 2× en yakın komşudur.
colour_option.png ayrı renkli fonksiyonun girdi ve sonucudur.

Performans sayfası eski değerlendirme sayfası 3, yön tespiti kapalı,
diğer geometri profil ayarlarında. Her ölçek, yöntem ve tekrar için
yeni süreç açılır. İlk çağrı soğuk, ikinci çağrı sıcak kabul edilir.
Modül yükleme, görüntü okuma ve ölçüm kodu sürenin dışındadır.
B0 işlenmeden dönen görüntüdür. samples.csv çağrı öncesi ve sonrası RSS,
farkı ve o ana kadarki süreç tepesini MiB olarak verir. Sıcak tepe
soğuk çağrıyı da kapsar. performance.csv medyan, doğrusal enterpolasyonlu
P95 ve gözlenen maksimumu içerir. Üç tekrar kuyruk gecikmesini güvenilir
biçimde tahmin etmek için yeterli değildir. 200 MiB yalnızca bağımsız
süreç hedefidir. Sunucu ve eşzamanlı kullanıcılar ölçüme dahil değildir.
