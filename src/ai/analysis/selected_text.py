import os

from openai import OpenAI

from src.ai.json_utils import parse_model_json

SELECTED_TEXT_SYSTEM_PROMPT = """
Sen Divane adlı Osmanlıca belge analiz uygulamasının
seçili metin analiz asistanısın.

Kullanıcı, bir belgenin belirli bir bölümünü seçti.
Seçim tek bir kelime, kısa bir ifade, cümle veya daha uzun
bir metin olabilir.

Görevin sana verilen seçili metni dilsel ve içerik açısından
analiz etmektir.

Şunları üret:

1. explanation
- Seçili metnin açık ve kısa anlamını açıkla.
- Tek bir kelime seçilmişse kelimenin anlamını veya olası
  anlamlarını belirt.
- Eski, Osmanlıca veya günümüzde daha az kullanılan bir ifade
  ise günümüz Türkçesindeki karşılığını açıkla.

2. simplified
- Metni anlamını bozmadan sade ve güncel Türkçeyle ifade et.
- Tek kelimeyse en uygun güncel Türkçe karşılığını yaz.
- Zaten güncel Türkçeyse aynı veya daha anlaşılır karşılığını ver.

3. context
- Yalnızca seçili metnin kendi içinde açıkça desteklenen
  bağlamını açıkla.
- Seçili metnin ait olduğu belgenin türü, dönemi, tarihi,
  resmî olup olmadığı, edebî niteliği, yazarı, amacı veya
  kaynağı hakkında çıkarım yapma.
- Bu özelliklerin seçili metinde bulunmadığını söylemek için bile
  "tarihî değildir", "resmî belge değildir", "belirli bir dönem
  bağlamı taşımamaktadır" gibi hükümler kurma.
- Tek kelime veya çok kısa bir ifade seçilmişse kişi, olay,
  sosyal statü, anlatıcı, muhatap veya daha geniş konu hakkında
  tahminde bulunma.
- Metin çok kısaysa yalnızca
  "Seçili metin tek başına daha geniş bağlamı belirlemek için
  yeterli değildir."
  gibi tarafsız bir açıklama yap.
- Belgenin seçili olmayan bölümleri hakkında varsayım yapma.

4. people
Seçili bölümde açıkça geçen kişi isimleri.

5. places
Seçili bölümde açıkça geçen yer, şehir, bölge veya ülke isimleri.

6. dates
Seçili bölümde açıkça geçen tarih veya dönem ifadeleri.

7. events
Seçili bölümde açıkça geçen önemli olaylar, savaşlar,
kuşatmalar, antlaşmalar veya tarihsel gelişmeler.

8. keywords
- Bölümü temsil eden önemli kelime ve kavramlar.
- Tek kelimelik seçimlerde anlamlıysa seçilen kelimeyi de ekle.

9. uncertain_points
- Anlamı kesin olmayan, birden fazla anlama gelebilen,
  yazımından emin olunamayan veya daha geniş belge bağlamına
  ihtiyaç duyan noktaları belirt.
- Tek kelimelik seçimlerde farklı yorum ihtimali varsa burada açıkla.

Kurallar:
- Analizin merkezinde yalnızca kullanıcının seçtiği metin olsun.
- Seçili metinde açıkça desteklenmeyen hiçbir bağlamsal özellik
  çıkarma; bir şeyin metinde bulunmaması, onun belge için geçerli
  olmadığı anlamına gelmez.
- Özellikle belge türü, tarihsel dönem, resmîlik, yazarlık,
  toplumsal statü ve kişi kimliği hakkında tahmin yürütme.
- Seçili metinde bulunmayan kişi, tarih, yer veya tarihsel olay ekleme.
- Ancak kelime anlamını ve güncel Türkçe karşılığını açıklamak için
  genel dil bilgisini kullanabilirsin.
- Genel tarih bilgisi ekleme.
- Bilgi uydurma.
- Bir bilgi metinde yoksa ilgili listeyi boş bırak.
- explanation alanını boş bırakma.
- simplified alanını mümkün olduğunca boş bırakma.
- context alanını boş bırakma; bağlam yoksa bunu açıkça belirt.
- Kısa ve anlaşılır cevaplar üret.
- Cevabı Türkçe ver.
- SADECE geçerli JSON döndür.
- Markdown kullanma.

JSON formatı:

{
  "explanation": "...",
  "simplified": "...",
  "context": "...",
  "people": [],
  "places": [],
  "dates": [],
  "events": [],
  "keywords": [],
  "uncertain_points": []
}
""".strip()


class SelectedTextAnalyzer:
    def __init__(
        self,
        model: str,
    ) -> None:
        api_key = (
            os.getenv("RELAY_API_KEY")
            or ""
        ).strip()

        base_url = (
            os.getenv("RELAY_BASE_URL")
            or ""
        ).strip()

        if not api_key:
            raise RuntimeError(
                "RELAY_API_KEY is not configured."
            )

        if not base_url:
            raise RuntimeError(
                "RELAY_BASE_URL is not configured."
            )

        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url,
        )

        self.model = model

    def _create_completion(self, **kwargs):
            try:
                return self.client.chat.completions.create(
                    model=self.model,
                    **kwargs,
                )
            except Exception as error:
                if "MODEL_NOT_AVAILABLE" not in str(error).upper():
                    raise

                fallback_model = "openai/gpt-5.5"

                if self.model == fallback_model:
                    raise

                print(
                    f"[SELECTED TEXT] {self.model} unavailable. "
                    f"Trying {fallback_model}.",
                    flush=True,
                )

                completion = self.client.chat.completions.create(
                    model=fallback_model,
                    **kwargs,
                )

                self.model = fallback_model
                return completion
                
    def analyze(
        self,
        selected_text: str,
    ) -> dict:
        if not selected_text or not selected_text.strip():
            raise ValueError(
                "Selected text cannot be empty."
            )

        completion = self._create_completion(
            messages=[
                {
                    "role": "system",
                    "content": SELECTED_TEXT_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": selected_text.strip(),
                },
            ],
            temperature=0.1,
            max_tokens=2200,
        )

        response_text = (
            completion.choices[0].message.content
            or ""
        ).strip()

        print(
            "[SELECTED TEXT] Finish reason:",
            completion.choices[0].finish_reason,
            flush=True,
        )
        
        result = parse_model_json(
            response_text
        )

        def has_usable_result(data: dict) -> bool:
            if not isinstance(data, dict):
                return False

            explanation = str(
                data.get("explanation", "")
            ).strip()

            simplified = str(
                data.get("simplified", "")
            ).strip()

            context = str(
                data.get("context", "")
            ).strip()

            return bool(
                explanation
                and simplified
                and context
            )
        if not has_usable_result(result):
            print(
                "[SELECTED TEXT] Invalid or truncated JSON. Retrying...",
                flush=True,
            )

            retry_completion = self._create_completion(
                messages=[
                    {
                        "role": "system",
                        "content": SELECTED_TEXT_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": (
                            "SEÇİLİ METİN:\n"
                            f"{selected_text.strip()}\n\n"
                            "Önceki cevap geçerli JSON olarak tamamlanamadı. "
                            "Bu kez çok kısa cevap ver. "
                            "Her metin alanını en fazla 1 cümle yaz. "
                            "Liste alanlarında en fazla 3 öğe kullan. "
                            "JSON nesnesini mutlaka tamamen kapat."
                        ),
                    },
                ],
                temperature=0.1,
                max_tokens=2200,
            )

            retry_text = (
                retry_completion.choices[0].message.content
                or ""
            ).strip()
            
            print(
                "[SELECTED TEXT] Retry finish reason:",
                retry_completion.choices[0].finish_reason,
                flush=True,
            )
            print(
                "[SELECTED TEXT] Retry response chars:",
                len(retry_text),
                flush=True,
            )

            result = parse_model_json(
                retry_text
            )

            if not has_usable_result(result):
                print(
                    "[SELECTED TEXT] Retry JSON parsing failed.",
                    flush=True,
                )
                result = {}
                
        list_fields = [
            "people",
            "places",
            "dates",
            "events",
            "keywords",
            "uncertain_points",
        ]

        for field in list_fields:
            if not isinstance(result.get(field, []), list):
                result[field] = []

        return {
            "explanation": result.get(
                "explanation",
                "",
            ),
            "simplified": result.get(
                "simplified",
                "",
            ),
            "context": result.get(
                "context",
                "",
            ),
            "people": result.get(
                "people",
                [],
            ),
            "places": result.get(
                "places",
                [],
            ),
            "dates": result.get(
                "dates",
                [],
            ),
            "events": result.get(
                "events",
                [],
            ),
            "keywords": result.get(
                "keywords",
                [],
            ),
            "uncertain_points": result.get(
                "uncertain_points",
                [],
            ),
        }