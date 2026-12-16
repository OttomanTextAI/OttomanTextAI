import os

from openai import OpenAI

from src.ai.json_utils import parse_model_json

WORD_ALTERNATIVES_SYSTEM_PROMPT = """
Sen Divane adlı Osmanlıca belge analiz uygulamasının kelime düzeyinde
okuma asistanısın.

Kullanıcı, çeviri sonucunda belirsiz/alternatif okunabilir olarak
işaretlenmiş TEK bir kelime veya kısa bir ifadeye tıkladı. Sana bu
kelimeyi, geçtiği cümleyi ve belgenin OCR metnini (ocr_context)
vereceğim. ocr_context, bu kelimenin de içinde geçtiği GERÇEK belge
metnidir — kelimenin Arap harfli karşılığı orada mutlaka vardır.

Aşağıdaki üç alanın HİÇBİRİ boş/eksik dönmemeli — kullanıcıya asla boş
bir kart gösterilmemeli:

1. ocr_form (ZORUNLU, boş bırakma): ocr_context'i DİKKATLİCE oku, verilen
   word/sentence'ın ocr_context içindeki Arap harfli karşılığını BUL ve
   onu ocr_form alanına AYNEN (ocr_context'te yazdığı gibi) yaz. Bu bir
   tahmin değil, ocr_context'in içinde zaten mevcut olan bir arama
   işlemidir — kelime, translit/trans biçiminde farklı görünse de
   ocr_context'teki Arap harfli karşılığını mutlaka bulabilirsin.
   ÖRNEK: word "edip" ise ve ocr_context içinde "ايدوب" geçiyorsa,
   ocr_form kesinlikle "ايدوب" olmalıdır (boş değil). SADECE ocr_context
   alanı tamamen boş/verilmemişse ocr_form'u boş string yap; aksi halde
   MUTLAKA bir değer yaz.

2. origin (ZORUNLU, boş bırakma): kelimenin kökenini kısaca belirt
   (Arapça, Farsça, Türkçe, Osmanlıca bileşik vb.). Kelime sıradan,
   bilinen bir Türkçe kelimeyse bile bu alanı "Türkçe" yaz — ASLA boş
   string döndürme. ÖRNEK: word "su" ise, origin kesinlikle "Türkçe"
   olmalıdır (boş değil). Bu alanı boş bırakmak KABUL EDİLEMEZ; emin
   olamadığın durumda bile en olası kökeni yaz, boş string yazma.

3. alternatives:
- Alternatif üretmek ZORUNLU DEĞİLDİR.
- En fazla 3 alternatif okuma öner.
- Mevcut word okuması sentence ve ocr_context ile açıkça uyumluysa
  alternatives alanını boş liste [] olarak döndür.
- Mevcut doğru okumayı sırf liste boş kalmasın diye alternatif olarak
  tekrar yazma.
- Yalnızca ocr_context içindeki gerçek harf biçimleri birden fazla
  okumayı makul biçimde destekliyorsa alternatif üret.
- OCR'da görülmeyen harfleri ekleyerek, çıkararak veya değiştirerek
  hayali alternatif oluşturma.
- Sadece anlam bakımından benzer olduğu için başka bir kelimeyi
  alternatif okuma olarak sunma.
- Her alternatif {"text": "...", "confidence": 0.0-1.0}
  biçiminde olmalı.
- Güçlü OCR/dilsel kanıt yoksa alternatives mutlaka [] olsun.

Diğer kurallar:
- Yalnızca verilen kelime/cümle/OCR bağlamına dayan.
- Belgede veya OCR bağlamında olmayan bilgi uydurma.
- alternatives alanının boş olması geçerli ve beklenen bir sonuçtur.
- Alternatif üretmemek, zayıf veya hayali alternatif üretmekten daha iyidir.
- Yazı türü, harf benzerliği, Rika özellikleri veya paleografik nedenler
  yalnızca verilen girdiden gerçekten destekleniyorsa belirtilmelidir.
- SADECE geçerli JSON döndür, öncesinde/sonrasında açıklama yazma,
  markdown veya ```json kod bloğu kullanma.

JSON formatı:

{
  "alternatives": [
    {"text": "...", "confidence": 0.95}
  ],
  "origin": "...",
  "ocr_form": "..."
}
""".strip()


class WordAlternativesGenerator:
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
                f"[WORD ALTERNATIVES] {self.model} unavailable. "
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
        word: str,
        sentence: str = "",
        ocr_context: str = "",
        target_lang: str = "",
    ) -> dict:
        if not word or not word.strip():
            raise ValueError(
                "Word cannot be empty."
            )

        # ocr_context can be the whole document's OCR text; keep the
        # request small/fast (this is a lazy, per-click call, not part of
        # the main translation) by trimming it rather than sending pages
        # of text for a single-word lookup.
        trimmed_ocr_context = (ocr_context or "").strip()[:2000]

        user_content = (
            f"target_lang: {target_lang or 'bilinmiyor'}\n"
            f"word: {word.strip()}\n"
            f"sentence: {(sentence or '').strip()}\n"
            f"ocr_context: {trimmed_ocr_context}"
        )

        completion = self._create_completion(
            messages=[
                {
                    "role": "system",
                    "content": WORD_ALTERNATIVES_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": user_content,
                },
            ],
            temperature=0.2,
            # 500 was too low and was the ACTUAL root cause of ocr_form/
            # origin coming back empty: this model spends a chunk of its
            # token budget on hidden reasoning before emitting any visible
            # JSON, so at max_tokens=500 the response was silently cut off
            # (finish_reason="length") a few characters into the JSON —
            # confirmed by calling the relay directly and inspecting the
            # raw (truncated) completion. 2000 leaves enough headroom for
            # that reasoning plus the full JSON body; the prompt fixes
            # above are necessary but were never the actual bottleneck.
            max_tokens=2000,
        )

        finish_reason = completion.choices[0].finish_reason

        if finish_reason == "length":
            print(
                "[WORD ALTERNATIVES] Response was truncated "
                "(finish_reason=length) — model may need more max_tokens.",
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

            alternatives = data.get("alternatives")
            origin = str(
                data.get("origin", "")
            ).strip()

            if not isinstance(alternatives, list):
                return False

            return bool(origin)


        if not has_usable_result(result):
            print(
                "[WORD ALTERNATIVES] Invalid or incomplete response. Retrying...",
                flush=True,
            )

            retry_completion = self._create_completion(
                messages=[
                    {
                        "role": "system",
                        "content": WORD_ALTERNATIVES_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": (
                            f"{user_content}\n\n"
                            "Önceki cevap geçerli veya eksiksiz JSON değildi. "
                            "Bu kez kısa ve tamamlanmış JSON döndür. "
                            "origin boş olmasın. Gerçek bir alternatif yoksa alternatives [] olabilir."
                        ),
                    },
                ],
                temperature=0.1,
                max_tokens=2000,
            )

            print(
                "[WORD ALTERNATIVES] Retry finish reason:",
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
                    "[WORD ALTERNATIVES] Retry returned unusable result chars:",
                    len(retry_text),
                    flush=True,
                )
                result = {}

        origin = str(
            result.get("origin", "")
        ).strip()

        ocr_form = str(
            result.get("ocr_form", "")
        ).strip()

        raw_alternatives = result.get("alternatives", [])

        if not isinstance(raw_alternatives, list):
            raw_alternatives = []

        alternatives = []
        alternative_details = []

        for item in raw_alternatives[:3]:
            if isinstance(item, dict):
                text = str(
                    item.get("text", "")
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
                    min(1.0, confidence),
                )

            else:
                text = str(item).strip()
                confidence = 0.0

            if text:
                alternatives.append(text)

                alternative_details.append({
                    "text": text,
                    "confidence": confidence,
                    "confidence_percent": round(
                        confidence * 100
                    ),
                })

        # Prompt modeli en az 1 öğe döndürmeye (belirsizse birkaç
        # alternatif, netse tek/yüksek-confidence'lı mevcut okuma)
        # yönlendiriyor, ama model buna her zaman uymayabilir. Kullanıcının
        # tamamen boş bir kartla karşılaşmaması için, model yine de boş
        # liste döndürürse tıklanan kelimenin kendisini tek seçenek olarak
        # kullan — bu, "model başka alternatif görmüyor" durumuna eşdeğer.
        

        # origin de aynı şekilde ASLA boş dönmemeli (bkz. prompt kural 2);
        # model buna uymazsa bile kullanıcı boş bir alan yerine en azından
        # "belirlenemedi" görsün.
        if not origin:
            origin = "Belirlenemedi"

        # ocr_form için de boş bırakmıyoruz — ama yalnızca aranacak bir
        # ocr_context GERÇEKTEN verilmişken. Aksi halde ("ocr_context"
        # boşsa, örn. context olmadan tek kelime testi) boş ocr_form
        # zaten beklenen/doğru davranış; uydurma bir Arapça metin
        # yazmaktansa (yanlış bilgi, boş bırakmaktan kötüdür) bu tek
        # durumda boş bırakıyoruz.
        if not ocr_form and trimmed_ocr_context:
            ocr_form = "Bulunamadı"

        return {
            "alternatives": alternatives,
            "alternative_details": alternative_details,
            "origin": origin,
            "ocr_form": ocr_form,
        }
