"""Reuse the project alignment and pool complete, paired documents only."""
from collections import Counter
from statistics import mean
import unicodedata

import numpy as np

from . import evaluate_ocr as base
from .v5_manifest import require


def normalizer(cfg):
    if cfg["policy"] == "raw":
        return lambda s: s
    if cfg["policy"] == "nfc":
        return lambda s: base.normalize(s, cfg["normalization"])
    custom = cfg["custom"].copy()
    require(cfg["policy"] == "custom" and (custom.get("approved_by") or "").strip(),
            "approved_by required for custom policy")
    punctuation = custom.pop("remove_punctuation", False)
    zwnj = custom.pop("remove_zwnj", False)
    rules = base.normalization_rules(custom)

    def normalize(s):
        if punctuation:
            s = "".join(c for c in s if not unicodedata.category(c).startswith("P"))
        if zwnj:
            s = s.replace("\u200c", "")
        return base.normalize(s, rules)
    return normalize


def score(ref, hyp, normalize):
    a, b = normalize(ref), normalize(hyp)
    require(a.strip(), "reference empty after normalization")
    result = base.text_scores(a, b)
    _, sub, delete, insert, _ = base.align(a.split(), b.split())
    return dict(result, reference=ref, prediction=hyp, word_substitutions=sub,
                word_deletions=delete, word_insertions=insert)


def segmentation(ref, hyp):
    def iou(a, b):
        def area(box):
            return (box[2]-box[0]) * (box[3]-box[1])
        overlap = max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))
        return overlap / (area(a) + area(b) - overlap)
    pairs = sorted(((iou(a["box"], b["box"]), i, j) for i, a in enumerate(ref)
                    for j, b in enumerate(hyp)), reverse=True)
    left, right = set(), set()
    for overlap, i, j in pairs:
        if overlap >= .5 and i not in left and j not in right:
            left.add(i)
            right.add(j)
    return dict(matches=len(left), precision=len(left)/max(1, len(hyp)), recall=len(left)/len(ref))


COUNTS = ("char_errors", "word_errors", "reference_chars", "reference_words",
          "substitutions", "deletions", "insertions", "word_substitutions",
          "word_deletions", "word_insertions")
RATES = {"cer": ("char_errors", "reference_chars"), "wer": ("word_errors", "reference_words")}


def pool(rows, timings=True):
    d = {key: sum(row[key] for row in rows) for key in COUNTS}
    d.update({name: d[num]/d[den] for name, (num, den) in RATES.items()})
    errors = Counter()
    for row in rows:
        errors.update(row["confusions"])
    if timings:
        for key in ("preprocess_seconds", "ocr_seconds", "total_seconds"):
            d[key] = sum(row[key] for row in rows)
        d["peak_rss_mb"] = max(row["peak_rss_mb"] for row in rows)
    return dict(d, confusions=errors)


def intervals(pairs, cfg):
    if len(pairs) < max(2, cfg["bootstrap_min_documents"]):
        return {}
    rng = np.random.default_rng(cfg["seed"])
    out = {}
    for rate, (num, den) in RATES.items():
        values = np.array([[a[num], b[num], a[den]] for a, b in pairs])
        samples = []
        for _ in range(cfg["bootstrap_samples"]):
            raw, candidate, count = values[rng.integers(len(values), size=len(values))].sum(axis=0)
            samples.append((candidate-raw)/count)
        out[rate] = np.percentile(samples, [2.5, 97.5]).tolist()
    return out


def compare(rows, cfg):
    documents, summary = [], []
    raw, raw_failures = {}, {}
    for pipeline in cfg["pipelines"]:
        name = pipeline["name"]
        pages = [r for r in rows if r["method"] == name]
        counts = Counter(r["status"] for r in pages)
        targets = sorted({r["document"] for r in pages})
        stats = dict(method=name, statuses=dict(counts), target_pages=len(pages),
                     target_documents=len(targets), successful_pages=counts["ok"],
                     successful_documents=0, technical_errors=counts["technical_error"],
                     unsupported_pages=counts["unsupported"], excluded_documents={})
        summary.append(stats)
        paired = []
        for doc in targets:
            group = [r for r in pages if r["document"] == doc]
            issues = [dict(method=name, page=r.get("page"), status=r["status"], reason=r.get("error"))
                      for r in group if r["status"] != "ok"]
            if issues or doc in raw_failures:
                stats["excluded_documents"][doc] = issues + raw_failures.get(doc, [])
            if issues:
                if name == "raw":
                    raw_failures[doc] = issues
                continue
            stats["successful_documents"] += 1
            d = dict(pool(group), document=doc, method=name)
            documents.append(d)
            if name == "raw":
                raw[doc] = d
            if doc in raw:
                paired.append((raw[doc], d))
                for rate in RATES:
                    d["delta_"+rate] = d[rate]-raw[doc][rate]
        stats["paired_documents"] = len(paired)
        stats["page_success_rate"] = counts["ok"]/len(pages)
        stats["document_success_rate"] = stats["successful_documents"]/len(targets)
        stats["paired_coverage"] = len(paired)/len(targets)
        if not paired:
            continue
        baseline, candidate = zip(*paired)
        stats.update(pool(candidate))
        original = pool(baseline)
        for rate in RATES:
            deltas = [r["delta_"+rate] for r in candidate]
            stats["paired_raw_"+rate] = original[rate]
            stats["macro_"+rate] = mean(r[rate] for r in candidate)
            stats["delta_"+rate] = stats[rate]-original[rate]
            stats["delta_macro_"+rate] = mean(deltas)
            stats[rate+"_changes"] = dict(improved=sum(x < 0 for x in deltas),
                                          worse=sum(x > 0 for x in deltas), same=deltas.count(0))
            stats[rate+"_ranking"] = sorted((r["delta_"+rate], r["document"]) for r in candidate)
        stats["ci95_delta"] = intervals(paired, cfg) if name != "raw" else {}
    # Only structurally unsupported methods (e.g. fixed-box auto) are omitted.
    eligible = [s for s in summary if s["unsupported_pages"] != s["target_pages"]]
    common = set(raw)
    for s in eligible:
        common.difference_update(s["excluded_documents"])
    for s in summary:
        group = [d for d in documents if d["method"] == s["method"] and d["document"] in common]
        s["common_documents"] = [d["document"] for d in group]
        if group:
            totals = pool(group)
            for rate in RATES:
                s["common_"+rate] = totals[rate]
                s["common_macro_"+rate] = mean(d[rate] for d in group)
    return summary, documents
