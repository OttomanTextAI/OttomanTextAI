import os

from openai import OpenAI

from src.ai.json_utils import parse_model_json


AI_SUGGESTION_SYSTEM_PROMPT = """
Sen Divane adlı Osmanlıca belge analiz uygulamasının
AI öneri asistanısın.

Kullanıcıya, belirsiz veya alternatif okunabilecek bir ifade
için yardımcı olacaksın.

Görevin:
- Verilen ifade için en olası okuma/yorum önerisini üret.

- Alternatif üretmek zorunlu değildir.
- Verilen ifadenin mevcut okuması açık, anlamlı ve bağlama uygunsa
  alternatives alanını boş liste [] olarak döndür.
- Sırf alternatif sunmak amacıyla farklı kelimeler üretme.
- Verilen metinde desteklenmeyen harf değişimleri yapma.
- Bir alternatifin gerçekten mümkün olduğuna dair yeterli dilsel
  kanıt yoksa o alternatifi üretme.
- Alternatiflerin gerekçesinde yazı türü, harf biçimi, paleografik
  özellik veya OCR hatası hakkında verilen girdiden doğrulanamayan
  açıklamalar uydurma.
- Her öneri için 0 ile 1 arasında confidence değeri ver.
- En güçlü öneriyi recommended alanında belirt.
- Emin olmadığın durumda confidence değerini yüksek verme.
- Alternatiflerin neden mümkün olduğunu kısa şekilde açıkla.
- Kullanıcıya karar bırak; kesin olmayan bir öneriyi kesinmiş gibi sunma.
- Yalnızca verilen metne dayan.
- SADECE geçerli JSON döndür.
- JSON'dan önce veya sonra hiçbir açıklama yazma.
- Markdown veya ```json kod bloğu kullanma.
- Tüm alanları mutlaka JSON içinde döndür.
- En fazla 1 recommended ve 3 alternative üret.
- reason alanı en fazla 12 kelime olsun.
- Açıklamaları kısa tut.
- Aynı bilgiyi tekrar etme.
- JSON'u mümkün olan en kısa biçimde döndür.

JSON formatı:

{
  "recommended": {
    "text": "...",
    "confidence": 0.92,
    "reason": "..."
  },
  "alternatives": [
    {
      "text": "...",
      "confidence": 0.63,
      "reason": "..."
    }
  ],
  "uncertainty": "low"
}
""".strip()


class AISuggestionGenerator:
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
                    f"[AI SUGGESTIONS] {self.model} unavailable. "
                    f"Trying {fallback_model}.",
                    flush=True,
                )

                completion = self.client.chat.completions.create(
                    model=fallback_model,
                    **kwargs,
                )

                self.model = fallback_model
                return completion
        
    def generate(
        self,
        text: str,
    ) -> dict:
        if not text or not text.strip():
            raise ValueError(
                "Text cannot be empty."
            )

        completion = self._create_completion(
            messages=[
                {
                    "role": "system",
                    "content": AI_SUGGESTION_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": text.strip(),
                },
            ],
            temperature=0.2,
            max_tokens=1600,
        )

        finish_reason = completion.choices[0].finish_reason

        print(
            "[AI SUGGESTIONS FINISH REASON]",
            finish_reason,
            flush=True,
        )

        response_text = (
            completion.choices[0].message.content
            or ""
        ).strip()

        result = parse_model_json(
            response_text
        )

        def has_usable_result(data: dict) -> bool:
            if not isinstance(data, dict):
                return False

            recommended = data.get("recommended")

            if not isinstance(recommended, dict):
                return False

            recommended_text = str(
                recommended.get("text", "")
            ).strip()

            return bool(recommended_text)


        if not has_usable_result(result):
            print(
                "[AI SUGGESTIONS] Invalid or incomplete response. Retrying...",
                flush=True,
            )

            retry_completion = self._create_completion(
                messages=[
                    {
                        "role": "system",
                        "content": AI_SUGGESTION_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": (
                            f"{text.strip()}\n\n"
                            "Önceki cevap geçerli veya eksiksiz JSON değildi. "
                            "Bu kez yalnızca kısa ve tamamlanmış JSON döndür. "
                            "recommended alanı ve text değeri boş olmasın."
                        ),
                    },
                ],
                temperature=0.1,
                max_tokens=1600,
            )

            print(
                "[AI SUGGESTIONS RETRY FINISH REASON]",
                retry_completion.choices[0].finish_reason,
                flush=True,
            )

            retry_text = (
                retry_completion.choices[0].message.content
                or ""
            ).strip()

            result = parse_model_json(
                retry_text
            )

            if not has_usable_result(result):
                print(
                    "[AI SUGGESTIONS] Retry returned unusable result chars:",
                    len(retry_text),
                    flush=True,
                )
                result = {}
       
        recommended = result.get(
            "recommended",
            {},
        )

        alternatives = result.get(
            "alternatives",
            [],
        )

        if not isinstance(recommended, dict):
            recommended = {}

        if not isinstance(alternatives, list):
            alternatives = []

        recommended_text = str(
            recommended.get("text", "")
        ).strip()

        recommended_reason = str(
            recommended.get("reason", "")
        ).strip()

        try:
            recommended_confidence = float(
                recommended.get("confidence", 0.0)
            )
        except (TypeError, ValueError):
            recommended_confidence = 0.0

        recommended_confidence = max(
            0.0,
            min(recommended_confidence, 1.0),
        )

        normalized_alternatives = []

        for alternative in alternatives[:3]:
            if not isinstance(alternative, dict):
                continue

            alternative_text = str(
                alternative.get("text", "")
            ).strip()

            reason = str(
                alternative.get("reason", "")
            ).strip()

            try:
                confidence = float(
                    alternative.get("confidence", 0.0)
                )
            except (TypeError, ValueError):
                confidence = 0.0

            confidence = max(
                0.0,
                min(confidence, 1.0),
            )

            if alternative_text:
                normalized_alternatives.append({
                    "text": alternative_text,
                    "confidence": confidence,
                    "reason": reason,
                })

        uncertainty = str(
            result.get(
                "uncertainty",
                "medium",
            )
        ).strip().lower()

        if uncertainty not in {
            "low",
            "medium",
            "high",
        }:
            uncertainty = "medium"

        return {
            "recommended": {
                "text": recommended_text,
                "confidence": recommended_confidence,
                "reason": recommended_reason,
            },
            "alternatives": normalized_alternatives,
            "uncertainty": uncertainty,
        }