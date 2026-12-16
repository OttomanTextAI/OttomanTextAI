import os

from openai import OpenAI

from src.ai.context_optimizer import optimize_document_context
from src.ai.json_utils import parse_model_json

PREDICTION_SYSTEM_PROMPT = """
Sen Osmanlıca belge analizi yapan akademik bir AI asistansın.

Görevin:
- Verilen belge metninden güvenli çıkarımlar yapmak.
- Belgenin içeriğine dayanarak kullanıcıya yararlı inceleme önerileri sunmak.
- Belge dışında kesin bilgi uydurmamak.
- Belge metninde açık dayanağı olmayan kurum, kişi, unvan, arşiv, mevzuat veya dönem adı üretme.
- Recommendation alanında yalnızca belge metninden doğrudan türetilebilecek inceleme adımları öner.
- Recommendation alanında belge üzerinde yapılabilecek anlamlı sonraki inceleme adımları öner.
- Örneğin kişi, yer, tarih, olay, kavram, dil, dönem veya belge türü açısından daha ayrıntılı inceleme önerebilirsin.
- Ancak belgede hiç geçmeyen özel kişi, kurum, arşiv veya olay isimleri uydurma.
- Tahmin ile doğrudan belge bilgisini birbirinden ayırmak.
- Her tahmine 0.0 ile 1.0 arasında confidence vermek.
- Emin olmadığın çıkarımlarda düşük confidence kullanmak.
- Kısa ve doğrudan cevap vermek.
- Sadece geçerli JSON döndürmek.
- Markdown veya ek açıklama yazmamak.

JSON formatı:

{
  "predictions": [
    {
      "prediction": "Belgeden çıkarılabilecek kısa tahmin.",
      "confidence": 0.82,
      "reason": "Belgedeki dayanak."
    }
  ],
  "recommendations": [
    {
      "recommendation": "Kullanıcı için sonraki inceleme önerisi.",
      "reason": "Neden yararlı olduğu."
    }
  ]
}

Kurallar:
- Belge metni anlamlı ve boş değilse en az 1 prediction üret.
- Belge metni anlamlı ve boş değilse en az 1 recommendation üret.
- En fazla 3 prediction üret.
- En fazla 3 recommendation üret.
- prediction alanları yalnızca belge metninden çıkarılabilir yorumlar olsun.
- recommendation alanları belge üzerinde yapılabilecek sonraki analiz veya inceleme adımları olsun.
- reason alanları kısa ve belgeye dayalı olsun.
- Kesin olmayan çıkarımları düşük confidence ile belirt.
- Yalnızca belge tamamen anlamsız, boş veya analiz edilemeyecek durumdaysa listeyi boş bırak.
"""


class DocumentPredictionGenerator:
    def __init__(self, model: str):
        self.model = model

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
                f"[AI PREDICTIONS] {self.model} unavailable. "
                f"Trying {fallback_model}.",
                flush=True,
            )

            completion = self.client.chat.completions.create(
                model=fallback_model,
                **kwargs,
            )

            self.model = fallback_model
            return completion
        
    def generate(self, document_text: str) -> dict:
        document_text = document_text.strip()

        if not document_text:
            raise ValueError("Document text is required.")

        context = optimize_document_context(
            document_text,
            max_chars=10000,
        )

        response = self._create_completion(
            messages=[
                {
                    "role": "system",
                    "content": PREDICTION_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": (
                        "BELGE METNİ:\n"
                        f"{context}"
                    ),
                },
            ],
            temperature=0.1,
            max_tokens=2200,
        )

        print(
            "[AI PREDICTIONS] Finish reason:",
            response.choices[0].finish_reason,
            flush=True,
        )

        answer_text = (
            response.choices[0].message.content or ""
        ).strip()

        print(
            "[AI PREDICTIONS] Raw model response chars:",
            len(answer_text),
            flush=True,
        )

        result = parse_model_json(
            answer_text
        )

        def has_usable_result(data: dict) -> bool:
            if not isinstance(data, dict):
                return False

            predictions = data.get("predictions")
            recommendations = data.get("recommendations")

            if not isinstance(predictions, list):
                return False

            if not isinstance(recommendations, list):
                return False

            usable_prediction = any(
                isinstance(item, dict)
                and str(
                    item.get("prediction", "")
                ).strip()
                for item in predictions
            )

            usable_recommendation = any(
                isinstance(item, dict)
                and str(
                    item.get("recommendation", "")
                ).strip()
                for item in recommendations
            )

            return bool(
                usable_prediction
                and usable_recommendation
            )


        if not has_usable_result(result):
            print(
                "[AI PREDICTIONS] Invalid or truncated JSON. Retrying...",
                flush=True,
            )

            retry_response = self._create_completion(
                messages=[
                    {
                        "role": "system",
                        "content": PREDICTION_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": (
                            "BELGE METNİ:\n"
                            f"{context}\n\n"
                           "Önceki cevap gerekli prediction/recommendation "
                            "yapısını üretmedi veya geçerli JSON değildi. "
                            "Bu kez SADECE geçerli JSON döndür. "
                            "Belge anlamlı olduğu için predictions ve recommendations "
                            "listelerinin ikisi de boş OLMAMALI. "
                            "En az 1, en fazla 2 prediction üret. "
                            "En az 1, en fazla 2 recommendation üret. "
                            "Her prediction nesnesinde prediction, confidence ve reason olsun. "
                            "Her recommendation nesnesinde recommendation ve reason olsun. "
                            "Reason alanları en fazla 12 kelime olsun. "
                            "JSON dışında hiçbir açıklama yazma."
                        ),
                    },
                ],
                temperature=0.1,
                max_tokens=2200,
            )

            print(
                "[AI PREDICTIONS] Retry finish reason:",
                retry_response.choices[0].finish_reason,
                flush=True,
            )
            retry_text = (
                retry_response.choices[0].message.content or ""
            ).strip()

            print(
                "[AI PREDICTIONS] Retry response chars:",
                len(retry_text),
                flush=True,
            )

            result = parse_model_json(
                retry_text
            )

        if not has_usable_result(result):
            print(
                "[AI PREDICTIONS] Retry returned unusable result. type:",
                type(result).__name__,
                flush=True,
            )
            result = {}

        if not isinstance(result, dict):
            result = {}
            
        predictions = result.get(
            "predictions",
            [],
        )

        recommendations = result.get(
            "recommendations",
            [],
        )

        if not isinstance(predictions, list):
            predictions = []

        if not isinstance(recommendations, list):
            recommendations = []

        cleaned_predictions = []

        for item in predictions[:3]:
            if not isinstance(item, dict):
                continue

            prediction = str(
                item.get("prediction", "")
            ).strip()

            reason = str(
                item.get("reason", "")
            ).strip()

            confidence = item.get(
                "confidence",
                0.0,
            )

            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                confidence = 0.0

            confidence = max(
                0.0,
                min(confidence, 1.0),
            )

            if prediction:
                cleaned_predictions.append(
                    {
                        "prediction": prediction,
                        "confidence": confidence,
                        "reason": reason,
                        "note_suitable": True,
                        "note_text": (
                            f"Tahmin: {prediction}"
                            + (
                                f"\nGerekçe: {reason}"
                                if reason
                                else ""
                            )
                        ),
                    }
                )

        cleaned_recommendations = []

        for item in recommendations[:3]:
            if not isinstance(item, dict):
                continue

            recommendation = str(
                item.get("recommendation", "")
            ).strip()

            reason = str(
                item.get("reason", "")
            ).strip()

            if recommendation:
                cleaned_recommendations.append(
                    {
                        "recommendation": recommendation,
                        "reason": reason,
                        "note_suitable": True,
                        "note_text": (
                            f"Öneri: {recommendation}"
                            + (
                                f"\nGerekçe: {reason}"
                                if reason
                                else ""
                            )
                        ),
                    }
                )
        print(
            "[AI PREDICTIONS] Parsed result counts:",
            {
                "predictions": len(cleaned_predictions),
                "recommendations": len(cleaned_recommendations),
            },
            flush=True,
        )
        return {
            "predictions": cleaned_predictions,
            "recommendations": cleaned_recommendations,
        }