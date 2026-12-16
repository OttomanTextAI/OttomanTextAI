# Backend güvenlik teslimatı: notlar ve kontrol listesi

Bu belge backend güvenlik çalışmasının (erişim denetimi, istek sınırları,
RAG izolasyonu, hata mesajları, JWT) teslimatı içindir. Gerçek anahtar veya
parola içermez.

## 1. Teslimattan önce bekleyen onaylar

| Kod | Konu | Durum |
|-----|------|-------|
| Y1 | `escapeHtml` tırnak işaretlerini kaçırmıyor. Model çıktısı HTML özniteliğine girdiğinde XSS riski var (`documents.js`). | Frontend sorumlusunun onayını bekliyor. Kodda değişiklik yapılmadı. |
| O5 | `index.html` içindeki `app.js?v=` sürüm değeri artırılmalı. Entity-filter isteği GET'ten POST'a geçti; eski önbellekteki `app.js` 405 hatası alır. | Frontend sorumlusunun onayını bekliyor. Kodda değişiklik yapılmadı. |

## 2. Render'da doğrulanacaklar

- **Y2 – JWT anahtarı.**
  - `JWT_SECRET_KEY` en az 32 karakter olmalı ve rastgele üretilmiş olmalı.
  - Açılış logunda `[startup] UYARI: JWT_SECRET_KEY zayıf` satırı varsa anahtar zayıf demektir.
  - Anahtarı değiştirmek tüm üye ve misafir oturumlarını kapatır. Kullanıcıların tekrar giriş yapması gerekir, parolaları etkilenmez.
- **O2 – Proxy.**
  1. Geçici olarak `PROXY_HEADER_PROBE=true` ayarlayın.
  2. `PROXY_PROBE_EXPECTED_IP` değerine kendi genel IP'nizi yazın.
  3. Birkaç istek gönderin ve logda eşleşen sırayı okuyun.
  4. `TRUSTED_PROXY_COUNT` değerini bu sıraya göre ayarlayın, sonra probe'u kapatın.
  - Doğrulanana kadar IP limitleri ortak bir toplam kota olarak çalışır. Bu güvenli ama sıkı bir varsayılandır.
- **O4 – Eski `app.py`.**
  - Bu dosyada `CORS(*)` ve `debug_masked_key` var.
  - Render'ın `app.py` değil `backend:app` çalıştırdığını doğrulayın (Start Command / Dockerfile CMD).
  - `app.py` dağıtımda kullanılmıyorsa kaldırılması ayrı bir karardır.

## 3. Yeni ortam değişkenleri

Değerler değiştirilmedi. Bunlar varsayılanlardır; ayrıntılar `.env.example` dosyasında.

- `RAG_MAX_CONCURRENT_BUILDS=2`: worker başına aynı anda yapılabilecek en fazla indeksleme sayısı.
- `RAG_BUILD_WAIT_SECONDS=20`: boş indeksleme yeri için en uzun bekleme süresi. Süre dolunca istek `503 rag_busy` alır (`Retry-After: 5`).
  - Çeviri sonrası ön-indeksleme hiç beklemez. Yer yoksa bu adım atlanır ve çeviri etkilenmez.

## 4. İstek sınırları: davranış ve sınırlamalar

- **Kontrol sırası.** AI uçlarında kişisel, IP ve sistem kotaları pahalı işlem başlamadan önce birlikte denetlenir ve sayılır. Herhangi bir kotayı aşan istek hiçbir kotadan düşmez.
- **Kısmi tüketim.**
  - `memory://` ile: kısmi tüketim olmaz. Denetim ve sayım worker içinde tek bir kilit altında yapılır.
  - Ortak Redis ile: her sayaç atomik güncellenir, bu yüzden hiçbir kota aşılmaz. Ancak iki worker son yer için yarışırsa reddedilen istek önceki kotalardan (kişisel, IP) en fazla bir birim tüketebilir.
- **Redis kesintisi.**
  - Tüm limitler, elle sayılanlar dahil, worker belleğindeki sayaçlarla uygulanmaya devam eder.
  - Bu sayaçlar worker başınadır ve sıfırdan başlar. Kesinti sırasında N worker varsa etkin limit N katına çıkabilir.
  - Kesinti sırasında önceki kullanım bilinmez.
  - Redis 30 saniyeden 5 dakikaya kadar artan aralıklarla yeniden denenir. Bağlantı geri gelince log'a "yeniden bağlanıldı" yazılır.
- **Hiçbir sayaç çalışmazsa.**
  - AI uçları ve misafir token'ı verme `503 rate_limit_unavailable` döner. Bu uçlar sınırsız çalışmaz.
  - Ucuz yollar (401 sayacı) engellenmez.
- **`memory://` (varsayılan).** Sayaçlar worker başınadır ve her yeniden başlatma, deploy veya uyku sonrasında sıfırlanır.

## 5. Hata alanları

- Sağlayıcıdan gelen `code` ve `type` yalnızca bilinen değerler listesindeyse loglanır veya döndürülür. Listede olmayan değer `unrecognized` olarak yazılır.
- `request_id` yalnızca bilinen bir kimlik biçimine uyuyorsa (`req_…`, UUID, hex) tutulur, aksi halde atılır.
- Dahili `error_id` korunur. Log satırı ile kullanıcıya dönen yanıt bu kimlikle eşleştirilir.

## 6. Dağıtım sırası

1. Render'da Y2, O2 ve O4 kontrollerini yapın.
2. Y1 ve O5 için frontend onayını alın ve frontend değişikliğini hazırlayın.
3. Backend'i dağıtın. Yeni ortam değişkenleri isteğe bağlıdır; varsayılanlar güvenlidir.
4. Frontend'i (`app.js` ve yeni `?v=`) dağıtın.
5. Duman testi:
   - giriş, misafir token'ı
   - bir çeviri
   - asistan sorusu (`document_text` ile)
   - 429 mesajının görünmesi

## 7. Geri alma planı

- **Ortam değişkenleri.** Değişiklikler çalışan sürece hemen yansımaz; servis yeniden başlatılmalı veya yeniden dağıtılmalıdır. Render'da "Save" ile birlikte deploy seçilmelidir.
  - Yeniden başlatma `memory://` sayaçlarını ve RAG önbelleğini sıfırlar.
- **Hızlı anahtarlar:**
  - `RATE_LIMIT_ENABLED=false`: tüm limitleri kapatır. Yalnızca acil durum içindir.
  - `RATE_LIMIT_<AD>=off`: tek bir limiti kapatır.
  - `GUEST_TOKEN_REQUIRED=false`: geçiş modu. Mevcut varsayılandır.
  - `RAG_MAX_CONCURRENT_BUILDS`: indeksleme sınırını değiştirir.
- **Kod.** Render'da önceki başarılı deploy'a dönün ("Rollback") veya ilgili commit'i `git revert` ile geri alıp yeniden dağıtın.
  - `JWT_SECRET_KEY` değiştirilmediği sürece üye oturumları geri almadan etkilenmez.

## 8. Sonraki çalışmalar (düşük öncelik)

- **D2 – Oturumlar.**
  - `TokenBlocklist` sınırsız büyüyor; süresi dolan kayıtlar temizlenmeli.
  - Üye token'ları 7 gün geçerli.
  - Parola değişikliği diğer oturumları kapatmıyor.
- **D3 – Parola ve giriş.**
  - En az 6 karakter kuralı zayıf.
  - bcrypt 72 baytın ötesini dikkate almıyor.
  - Girişte zamanlama farkı ve kayıtta 409 yanıtı e-posta varlığını ele veriyor.
- **D4 – CSP.** Content-Security-Policy yok. GitHub Pages'te `<meta http-equiv>` ile eklenebilir; frontend kararıdır.
- **D5 – Dil.** Bazı 400 mesajları İngilizce.
- **D6 – Hata ayıklama.** Hata ayrıntıları azaltıldı; çeviri sorumlusu hata ayıklamada `error_id` ile log eşleştirmesi yapmalı.
- **Çeviri sorumlusunun logları.** Ham relay cevabı ve tam completion nesnesi loglarına bilerek dokunulmadı. Bu karar çeviri sorumlusuna aittir.
