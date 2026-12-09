"""
src/transliteration/inference.py

İrem'in ByT5 transliterasyon modülü (configs/transliteration.yaml ile uyumlu).

- MOCK_MODE = True  -> Model yüklenmez, pipeline'ı hızlıca test etmek içindir.
- MOCK_MODE = False -> Eğitilmiş LoRA modelini yükler.

Gerçek modele geçmek için:
  1. Eğitilmiş "byt5_transliteration_lora" klasörünü indir
  2. MODEL_PATH değişkenine yolunu yaz
  3. MOCK_MODE = False yap

Not: Şu anda eğitim verisi yalnızca 3 çift (data/raw/transliteration/pairs.jsonl),
gerçek bir model henüz eğitilmedi — bu modül eğitim tamamlanana kadar MOCK_MODE'da
kalacak.
"""

MOCK_MODE = True

BASE_MODEL_NAME = "google/byt5-small"
MODEL_PATH = "./models/byt5_transliteration_lora"  # Eğitilmiş LoRA adaptörünün yolu

TASK_PREFIX = "Osmanlıca metni Latin harflerine aktar: "

_model = None
_tokenizer = None


def _load_real_model():
    global _model, _tokenizer
    if _model is not None:
        return

    print("[GERÇEK MOD] ByT5 modeli yükleniyor...")
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
    from peft import PeftModel
    import torch

    device = "cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")
    print(f"[GERÇEK MOD] Kullanılan cihaz: {device}")

    _tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL_NAME)
    base_model = AutoModelForSeq2SeqLM.from_pretrained(BASE_MODEL_NAME).to(device)

    _model = PeftModel.from_pretrained(base_model, MODEL_PATH).to(device)
    _model.eval()
    print("[GERÇEK MOD] Model yüklendi.")


def transliterate(ottoman_arabic_text: str) -> str:
    """
    Girdi : Arap harfli Osmanlıca metin (OCR çıktısı) (str)
    Çıktı : Latin harfli Osmanlıca metin (str)
    """
    if MOCK_MODE:
        print("[MOCK] transliterate() çağrıldı — İrem'in gerçek ByT5 kodu henüz bağlı değil")
        return "Osman Gazi bin mikdâr er ile gazâ-yı ekberdür deyüp bu gelen kâfir leşkerinün üzerine bin kişi üç bölük eyledi."

    _load_real_model()
    import torch

    device = next(_model.parameters()).device
    inputs = _tokenizer(TASK_PREFIX + ottoman_arabic_text, return_tensors="pt").to(device)

    outputs = _model.generate(
        **inputs,
        max_new_tokens=256,
        num_beams=4,
        early_stopping=True,
    )
    return _tokenizer.decode(outputs[0], skip_special_tokens=True).strip()
