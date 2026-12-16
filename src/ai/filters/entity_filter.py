import os

from openai import OpenAI

from src.ai.context_optimizer import optimize_document_context
from src.ai.json_utils import parse_model_json

ENTITY_FILTER_SYSTEM_PROMPT = """
Sen Akıllı Osmanlıca Asistanı'nın belge içeriği sınıflandırma modülüsün.

Görevin, sana verilen belge metnindeki önemli öğeleri tespit etmek
ve uygun kategorilere ayırmaktır.

Kategoriler:
- person: gerçek kişi adı veya açıkça belirli kişi
- place: şehir, bölge, ülke, yapı veya önemli mekân
- date: yıl, tarih veya tarihsel zaman ifadesi
- event: savaş, fetih, antlaşma veya önemli olay
- concept: önemli kavram, terim veya belge içi özel ifade
- institution: kurum, devlet, teşkilat veya resmî yapı
- role: unvan, toplumsal rol, meslek veya kişi tipi
- work: eser, şiir, kitap, belge veya metin adı

Kurallar:
- Yalnızca verilen belge metnini kullan.
- Belgede bulunmayan öğeleri ekleme.
- Aynı öğeyi gereksiz yere tekrar etme.
- Her kelimeyi varlık olarak işaretleme.
- Yalnızca belgenin anlaşılması açısından anlamlı öğeleri seç.
- Genel sıfatları veya insan türlerini otomatik olarak person yapma.
- "bilgin", "cahil", "şair", "padişah", "asker" gibi ifadeler
  belirli kişi adı değilse role kategorisine girsin.
- Gerçek kişi adı veya açıkça tanımlanan belirli kişi person olsun.
- text alanında belgede geçtiği biçimi koru.
- category alanı yalnızca izin verilen kategorilerden biri olsun.
- subtype alanı öğenin daha özel türünü kısa şekilde açıklasın.
- importance yalnızca "high", "medium" veya "low" olsun.
- importance, öğenin belgeyi anlamadaki önemini göstersin.
- role alanı, öğenin belge içindeki işlevini kısa şekilde açıklasın.
- context alanı kısa olsun ve öğenin geçtiği bağlamı açıklasın.
- confidence 0 ile 1 arasında sayı olsun.
- confidence kesin doğruluk olasılığı değildir; AI güven göstergesidir.
- En fazla 12 öğe döndür.
- subtype en fazla 4 kelime olsun.
- role en fazla 10 kelime olsun.
- context en fazla 10 kelime olsun.
- Önemsiz öğeleri listeyi doldurmak için ekleme.
- JSON'dan önce veya sonra açıklama yazma.
- Markdown veya ```json kod bloğu kullanma.
- SADECE geçerli JSON döndür.
- Cevaba doğrudan JSON nesnesiyle başla.
- JSON dışında hiçbir açıklama, düşünme metni, giriş cümlesi veya sonuç cümlesi yazma.
- "Wait", "Let's think", "Let's double check" benzeri iç düşünme ifadeleri üretme.
- Her alanı kısa tut.
- JSON nesnesini mutlaka tamamen kapat.

JSON formatı:

{
  "entities": [
    {
      "text": "Fatih Sultan Mehmed",
      "category": "person",
      "subtype": "Osmanlı padişahı",
      "importance": "high",
      "role": "Metinde adı geçen tarihî kişi",
      "context": "Belgenin sonunda Avnî mahlasıyla ilişkilendiriliyor",
      "confidence": 0.98
    }
  ]
}
""".strip()

class EntityFilterClassifier:
    def __init__(
        self,
        model: str = "google/gemini-3.5-flash",
    ) -> None:
        api_key = (os.getenv("RELAY_API_KEY") or "").strip()
        base_url = (os.getenv("RELAY_BASE_URL") or "").strip()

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
                    f"[ENTITY FILTER] {self.model} unavailable. "
                    f"Trying {fallback_model}.",
                    flush=True,
                )

                completion = self.client.chat.completions.create(
                    model=fallback_model,
                    **kwargs,
                )

                self.model = fallback_model
                return completion
        
    def classify(
        self,
        document_text: str,
    ) -> list:
        if not document_text or not document_text.strip():
            raise ValueError(
                "Document text cannot be empty."
            )

        optimized_text = optimize_document_context(
            document_text
        )

        print(
            "[ENTITY FILTER CONTEXT]",
            f"{len(document_text)} -> {len(optimized_text)} chars",
            flush=True,
        )

        completion = self._create_completion(
            messages=[
                {
                    "role": "system",
                    "content": ENTITY_FILTER_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": (
                        "BELGE METNİ:\n"
                        f"{optimized_text}"
                    ),
                },
            ],
            temperature=0.1,
            max_tokens=2600,
        )

        finish_reason = completion.choices[0].finish_reason

        print(
            "[ENTITY FILTER FINISH REASON]",
            finish_reason,
            flush=True,
        )

        response_text = (
            completion.choices[0].message.content or ""
        ).strip()

        print(
            "[ENTITY FILTER RAW RESPONSE] chars:",
            len(response_text),
            flush=True,
        )

        result = parse_model_json(
            response_text
        )

        def has_usable_result(data: dict) -> bool:
            if not isinstance(data, dict):
                return False

            entities = data.get("entities")

            if not isinstance(entities, list) or not entities:
                return False

            for entity in entities:
                if not isinstance(entity, dict):
                    continue

                text = str(
                    entity.get("text", "")
                ).strip()

                category = str(
                    entity.get("category", "")
                ).strip().lower()

                if (
                    text
                    and category in {
                        "person",
                        "place",
                        "date",
                        "event",
                        "concept",
                        "institution",
                        "role",
                        "work",
                    }
                ):
                    return True

            return False


        if not has_usable_result(result):
            print(
                "[ENTITY FILTER] Invalid or truncated JSON. Retrying...",
                flush=True,
            )

            retry_completion = self._create_completion(
                messages=[
                    {
                        "role": "system",
                        "content": ENTITY_FILTER_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": (
                            "BELGE METNİ:\n"
                            f"{optimized_text}\n\n"
                            "Önceki cevap gerekli entities yapısını üretmedi "
                            "veya geçerli JSON değildi. "
                            "Belge anlamlı olduğu için entities listesi boş OLMAMALI. "
                            "Bu kez çok kısa cevap ver. "
                            "En fazla 3 öğe döndür. "
                            "Yalnızca metindeki en önemli varlıkları seç. "
                            "Her öğede text, category, subtype, importance, "
                            "role, context ve confidence alanları olsun. "
                            "subtype en fazla 2 kelime olsun. "
                            "role en fazla 5 kelime olsun. "
                            "context en fazla 5 kelime olsun. "
                            "Hiçbir açıklama veya düşünme metni yazma. "
                            "Sadece tamamlanmış geçerli JSON döndür."
                        ),
                    },
                ],
                temperature=0.1,
                max_tokens=2600,
            )

            retry_finish_reason = (
                retry_completion.choices[0].finish_reason
            )

            print(
                "[ENTITY FILTER RETRY FINISH REASON]",
                retry_finish_reason,
                flush=True,
            )

            retry_text = (
                retry_completion.choices[0].message.content or ""
            ).strip()

            print(
                "[ENTITY FILTER RETRY RESPONSE] chars:",
                len(retry_text),
                flush=True,
            )

            result = parse_model_json(
                retry_text
            )

            if not has_usable_result(result):
                print(
                    "[ENTITY FILTER] Retry returned unusable result. type:",
                    type(result).__name__,
                    flush=True,
                )
                result = {}

        entities = result.get(
            "entities",
            [],
        )

        if not isinstance(entities, list):
            entities = []

        allowed_categories = {
            "person",
            "place",
            "date",
            "event",
            "concept",
            "institution",
            "role",
            "work",
        }

        normalized = []
        seen = set()

        allowed_importance = {
            "high",
            "medium",
            "low",
        }

        for entity in entities[:12]:
            if not isinstance(entity, dict):
                continue

            text = str(
                entity.get("text", "")
            ).strip()

            if not text:
                continue

            category = str(
                entity.get("category", "concept")
            ).strip().lower()

            if category not in allowed_categories:
                category = "concept"

            subtype = str(
                entity.get("subtype", "")
            ).strip()

            importance = str(
                entity.get("importance", "medium")
            ).strip().lower()

            if importance not in allowed_importance:
                importance = "medium"

            role = str(
                entity.get("role", "")
            ).strip()

            context = str(
                entity.get("context", "")
            ).strip()

            mentions = optimized_text.lower().count(
                text.lower()
            )

            if mentions == 0:
                continue
            
            try:
                confidence = float(
                    entity.get("confidence", 0.5)
                )
            except (TypeError, ValueError):
                confidence = 0.5

            confidence = max(
                0.0,
                min(confidence, 1.0),
            )

            duplicate_key = (
                text.lower(),
                category,
            )

            if duplicate_key in seen:
                continue

            seen.add(duplicate_key)

            normalized.append(
                {
                    "text": text,
                    "category": category,
                    "subtype": subtype,
                    "importance": importance,
                    "role": role,
                    "context": context,
                    "mentions": mentions,
                    "confidence": confidence,
                }
            )

        return normalized