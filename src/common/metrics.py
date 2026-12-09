"""
src/common/metrics.py
Çevriyazı ve sadeleştirme çıktıları için metin kalite metrikleri: chrF ve BERTScore.

OCR'ın CER/WER metrikleri için bkz. src/ocr_htr/metrics.py (bu modül onun yerine
değil, yanında kullanılır — çevriyazı/sadeleştirme çıktısı tam string eşleşmesinden
çok karakter/anlam benzerliğiyle değerlendirilir).
"""

from sacrebleu import CHRF
from bert_score import score as bert_score
import wandb

BERT_MODEL = "dbmdz/bert-base-turkish-cased"

_chrf_scorer = CHRF()


def compute_chrf(references: list[str], hypotheses: list[str]) -> float:
    """
    references/hypotheses: eşit uzunlukta metin listeleri.
    Her çift için chrF hesaplar, 0-100 arası ortalama skor döner.
    """
    if len(references) != len(hypotheses):
        raise ValueError("references ve hypotheses aynı uzunlukta olmalı.")

    scores = [
        _chrf_scorer.sentence_score(hyp, [ref]).score
        for ref, hyp in zip(references, hypotheses)
    ]
    return sum(scores) / len(scores)


def compute_bertscore(references: list[str], hypotheses: list[str]) -> dict:
    """
    dbmdz/bert-base-turkish-cased ile BERTScore precision/recall/F1 hesaplar.
    Dönüş: {"precision": float, "recall": float, "f1": float} (0-1 arası, ortalama)
    """
    if len(references) != len(hypotheses):
        raise ValueError("references ve hypotheses aynı uzunlukta olmalı.")

    precision, recall, f1 = bert_score(
        hypotheses,
        references,
        model_type=BERT_MODEL,
        verbose=False,
    )

    return {
        "precision": precision.mean().item(),
        "recall": recall.mean().item(),
        "f1": f1.mean().item(),
    }


def evaluate_text_generation(references: list[str], hypotheses: list[str]) -> dict:
    """
    chrF ve BERTScore'u birlikte hesaplar, tek bir sonuç sözlüğü döner.
    Çevriyazı ve sadeleştirme test setlerinin değerlendirmesinde ortak kullanılır.
    """
    chrf = compute_chrf(references, hypotheses)
    bert = compute_bertscore(references, hypotheses)

    result = {
        "chrf": chrf,
        "bertscore_precision": bert["precision"],
        "bertscore_recall": bert["recall"],
        "bertscore_f1": bert["f1"],
        "num_samples": len(references),
    }

    print(f"Örnek sayısı: {result['num_samples']}")
    print(f"chrF: {result['chrf']:.2f}")
    print(f"BERTScore F1: {result['bertscore_f1']:.4f}")

    return result


def log_to_wandb(result: dict, project: str, run_name: str | None = None) -> None:
    """
    evaluate_text_generation() çıktısını W&B'ye tek bir run olarak loglar.

    Not: Henüz `wandb login` yapılmadıysa bu fonksiyon hata verir (API key gerekir).
    Hesap aktif olduğunda terminalde `wandb login <API key>` çalıştırman yeterli,
    bu kodda değişiklik gerekmiyor.
    """
    wandb.init(project=project, name=run_name, config={"bert_model": BERT_MODEL})
    wandb.log(result)
    wandb.finish()
