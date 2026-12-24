"""Preprocessing pipelines for Ottoman document images."""

from pathlib import Path
from typing import Any
import copy
import gc
import hashlib
import time

import numpy as np
import cv2

from src.image_enhancement.deskew import deskew_image
from src.image_enhancement.deskew_robust import (
    DEFAULT_ROBUST_DESKEW,
    deskew_image_robust,
)
from src.image_enhancement.threshold_local import apply_local_threshold
from src.image_enhancement.stain_removal import (
    DEFAULT_STAIN_OPTIONS,
    colour_contrast_gray,
    suppress_stains_alternative,
)
from src.image_enhancement.bleed_through_classify import (
    DEFAULT_BLEED_OPTIONS,
    suppress_bleed_through_classified,
)
from src.image_enhancement.contrast_stretch import background_stretch
from src.image_enhancement.auto_quality import (
    analyse_input,
    choose_profile,
    quality_score,
)
from src.image_enhancement.fold_lines import remove_fold_lines_geometric
from src.image_enhancement.perspective import correct_perspective


from src.common.config import load_yaml_config

from src.image_enhancement.bleed_through import (
    suppress_bleed_through,
)

from src.image_enhancement.line_removal import (
    remove_long_lines,
    remove_fold_lines_with_text_protection,
)

from src.image_enhancement.text_region import (
    crop_to_text_region,
    detect_text_regions,
)

from src.image_enhancement.foreground_text import (
    classify_text_regions,
)

from src.image_enhancement.text_mask import (
    create_pixel_text_mask,
    remove_long_artifacts_from_text_mask,
    restore_text_pixels_to_binary,
    restore_text_pixels_by_regions,
)


from src.image_enhancement.background import (
    normalize_background,
    suppress_stains,
)

from src.image_enhancement.faint_ink import recover
from src.image_enhancement.manuscript_filters import correct_illumination, guided_filter
from src.image_enhancement.background_estimation import (
    DEFAULT_BACKGROUND_OPTIONS,
    normalize_background_estimated,
)
from src.image_enhancement.contextual_speckle import (
    remove_isolated_speckles_contextual,
)
from src.image_enhancement.morphology import (
    clean_binary_noise,
    remove_isolated_speckles,
    remove_isolated_speckles_v2,
    remove_isolated_speckles_v3,
    remove_isolated_speckles_v4,
)

from src.image_enhancement.enhance import (
    apply_clahe,
    convert_to_grayscale,
    reduce_noise,
)

from src.image_enhancement.threshold import (
    apply_adaptive_threshold,
    apply_otsu_threshold,
    apply_faint_text_threshold,
)

from src.image_enhancement.utils import (
    read_image,
    save_image,
)

from src.image_enhancement.orientation import (
    correct_document_orientation,
)

from src.image_enhancement.debug import (
    current_run,
    debug_log,
    debug_run,
    perf_log,
    save_debug_image,
)

from src.image_enhancement.pipeline_config import (
    StageSettings,
    load_pipeline_parameters,
    validate_stage_parameters,
    validate_stage_overrides,
)


SUPPORTED_THRESHOLD_METHODS = {
    "otsu",
    "adaptive",
}

DEFAULT_CONFIG_PATH = (
    Path(__file__).resolve().parents[2]
    / "configs"
    / "image_enhancement.yaml"
)

_CONFIG_CACHE: dict[tuple[str, bytes], dict[str, Any]] = {}

AUTO_PROFILES = (
    "printed",
    "printed-degraded",
    "delicate",
    "manuscript",
)

def _create_auto_preview(
    image: np.ndarray,
    max_long_edge: int = 1100,
) -> np.ndarray:
    height, width = image.shape[:2]
    long_edge = max(height, width)

    if long_edge <= max_long_edge:
        return image.copy()

    scale = max_long_edge / long_edge

    return cv2.resize(
        image,
        None,
        fx=scale,
        fy=scale,
        interpolation=cv2.INTER_AREA,
    )

def _score_enhancement_candidate(
    image: np.ndarray,
    reference_image: np.ndarray,
    return_details: bool = False,
) -> float | tuple[float, dict[str, float]]:
    """
    Score a preprocessing candidate.

    Higher score means:
    - original text strokes are preserved,
    - unnecessary new edges are avoided,
    - foreground amount stays close to the source document,
    - large black blobs are avoided,
    - connected components remain structurally reasonable.
    """

    # -------------------------------------------------
    # Convert candidate to grayscale
    # -------------------------------------------------
    if image.ndim == 3:
        grayscale = cv2.cvtColor(
            image,
            cv2.COLOR_BGR2GRAY,
        )
    else:
        grayscale = image.copy()

    # -------------------------------------------------
    # Convert reference to grayscale
    # -------------------------------------------------
    if reference_image.ndim == 3:
        reference_gray = cv2.cvtColor(
            reference_image,
            cv2.COLOR_BGR2GRAY,
        )
    else:
        reference_gray = reference_image.copy()

    # Candidate may be upscaled by some profiles.
    # Resize only for comparison-based metrics.
    if grayscale.shape != reference_gray.shape:
        grayscale_for_compare = cv2.resize(
            grayscale,
            (
                reference_gray.shape[1],
                reference_gray.shape[0],
            ),
            interpolation=cv2.INTER_AREA,
        )
    else:
        grayscale_for_compare = grayscale

    # =================================================
    # 1. FOREGROUND CONSISTENCY
    # =================================================

    # Candidate foreground
    # Candidate binary at original output size.
    # This can still be useful for actual output-related checks.
    _, binary_inv = cv2.threshold(
        grayscale,
        0,
        255,
        cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
    )

    # Candidate binary normalized to reference resolution.
    # Structural scoring must use this version so that
    # upscaled profiles are compared fairly.
    _, binary_inv_compare = cv2.threshold(
        grayscale_for_compare,
        0,
        255,
        cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
    )

    foreground_ratio = float(
        np.mean(binary_inv > 0)
    )

    # Reference foreground
    _, reference_binary_inv = cv2.threshold(
        reference_gray,
        0,
        255,
        cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU,
    )

    reference_foreground_ratio = float(
        np.mean(reference_binary_inv > 0)
    )

    # Compare candidate foreground with source foreground.
    #
    # A candidate should not lose most of the text
    # or create excessive foreground.
    if reference_foreground_ratio > 1e-6:
        foreground_relative_error = abs(
            foreground_ratio
            - reference_foreground_ratio
        ) / reference_foreground_ratio

        foreground_score = max(
            0.0,
            1.0 - foreground_relative_error,
        )
    else:
        foreground_score = (
            1.0
            if foreground_ratio < 0.015
            else 0.0
        )

    # Additional protection against obviously invalid
    # mostly-empty or mostly-black outputs.
    if foreground_ratio < 0.01:
        foreground_score *= (
            foreground_ratio / 0.01
        )

    if foreground_ratio > 0.45:
        foreground_score *= max(
            0.0,
            1.0 - (
                foreground_ratio - 0.45
            ) / 0.35,
        )

    foreground_score = float(
        np.clip(
            foreground_score,
            0.0,
            1.0,
        )
    )
   
    # =================================================
    # 2. EDGE PRESERVATION — PRECISION + RECALL + F1
    # =================================================

    _, reference_compare_binary = cv2.threshold(
        reference_gray,
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU,
    )

    reference_edges = cv2.Canny(
        reference_compare_binary,
        50,
        150,
    )

    _, candidate_compare_binary = cv2.threshold(
        grayscale_for_compare,
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU,
    )

    candidate_edges = cv2.Canny(
        candidate_compare_binary,
        50,
        150,
    )

    kernel = np.ones(
        (3, 3),
        dtype=np.uint8,
    )

    # Tolerance in both directions.
    candidate_edges_dilated = cv2.dilate(
        candidate_edges,
        kernel,
        iterations=1,
    )

    reference_edges_dilated = cv2.dilate(
        reference_edges,
        kernel,
        iterations=1,
    )

    reference_edge_pixels = (
        reference_edges > 0
    )

    candidate_edge_pixels = (
        candidate_edges > 0
    )

    reference_edge_count = int(
        np.count_nonzero(
            reference_edge_pixels
        )
    )

    candidate_edge_count = int(
        np.count_nonzero(
            candidate_edge_pixels
        )
    )

    # Recall:
    # How much of the original edge structure survived?
    if reference_edge_count > 0:
        preserved_reference_edges = (
            np.logical_and(
                reference_edge_pixels,
                candidate_edges_dilated > 0,
            )
        )

        edge_recall = float(
            np.count_nonzero(
                preserved_reference_edges
            )
            / reference_edge_count
        )
    else:
        edge_recall = 0.0

    # Precision:
    # How much of the candidate edge structure
    # corresponds to something in the source?
    if candidate_edge_count > 0:
        valid_candidate_edges = (
            np.logical_and(
                candidate_edge_pixels,
                reference_edges_dilated > 0,
            )
        )

        edge_precision = float(
            np.count_nonzero(
                valid_candidate_edges
            )
            / candidate_edge_count
        )
    else:
        edge_precision = 0.0

    # F1 prevents a profile from winning simply by
    # generating many additional edges.
    if (
        edge_precision
        + edge_recall
        > 1e-8
    ):
        edge_preservation_score = (
            2.0
            * edge_precision
            * edge_recall
            / (
                edge_precision
                + edge_recall
            )
        )
    else:
        edge_preservation_score = 0.0

    # =================================================
    # 3. CONNECTED COMPONENTS — CANDIDATE
    # =================================================

    num_labels, labels, stats, _ = (
        cv2.connectedComponentsWithStats(
            binary_inv_compare,
            connectivity=8,
        )
    )

    image_area = float(
        binary_inv_compare.shape[0]
        * binary_inv_compare.shape[1]
    )

    if num_labels > 1:
        component_areas = stats[
            1:,
            cv2.CC_STAT_AREA,
        ]
    else:
        component_areas = np.array(
            [],
            dtype=np.int32,
        )

    # =================================================
    # 4. LARGE BLACK BLOB PENALTY
    # =================================================

    large_blob_area = 0.0
    max_component_ratio = 0.0

    if len(component_areas) > 0:
        max_component_ratio = float(
            np.max(component_areas)
            / image_area
        )

        large_components = component_areas[
            component_areas
            > image_area * 0.01
        ]

        large_blob_area = float(
            np.sum(large_components)
            / image_area
        )

    blob_score = 1.0

    if max_component_ratio > 0.035:
        blob_score -= min(
            (
                max_component_ratio
                - 0.035
            ) * 8.0,
            0.65,
        )

    if large_blob_area > 0.08:
        blob_score -= min(
            (
                large_blob_area
                - 0.08
            ) * 3.0,
            0.35,
        )

    blob_score = float(
        np.clip(
            blob_score,
            0.0,
            1.0,
        )
    )

    # =================================================
    # 5. COMPONENT STRUCTURE
    # =================================================

    if len(component_areas) > 0:
        character_like_components = (
            component_areas[
                (
                    component_areas >= 3
                )
                & (
                    component_areas
                    <= image_area * 0.003
                )
            ]
        )

        character_like_ratio = (
            len(character_like_components)
            / max(
                len(component_areas),
                1,
            )
        )
    else:
        character_like_components = np.array(
            [],
            dtype=np.int32,
        )

        character_like_ratio = 0.0

    # Candidate component quality.
    #
    # Unlike the old version, do not immediately
    # saturate at 1.0 around 70%.
    character_quality_score = float(
        np.clip(
            character_like_ratio,
            0.0,
            1.0,
        )
    )

    # -------------------------------------------------
    # Reference component count
    # -------------------------------------------------

    reference_num_labels, _, reference_stats, _ = (
        cv2.connectedComponentsWithStats(
            reference_binary_inv,
            connectivity=8,
        )
    )

    reference_component_count = max(
        reference_num_labels - 1,
        1,
    )

    candidate_component_count = max(
        num_labels - 1,
        0,
    )

    # Candidate and reference may have different dimensions
    # because some profiles upscale the output.
    #
    # Normalize component density by image area rather
    # than comparing raw component counts directly.
    if reference_component_count > 0:
        component_density_ratio = (
            candidate_component_count
            / reference_component_count
        )
    else:
        component_density_ratio = 0.0

        # Ideal density ratio is around 1.
        #
        # Allow moderate changes, but increasingly
        # penalize excessive fragmentation or merging.
    if 0.60 <= component_density_ratio <= 1.60:
        fragmentation_score = 1.0

    elif component_density_ratio < 0.60:
        fragmentation_score = max(
            0.0,
            component_density_ratio / 0.60,
        )

    else:
        fragmentation_score = max(
            0.0,
            1.0
            - (
                component_density_ratio
                - 1.60
            ) / 2.00,
        )

    fragmentation_score = float(
        np.clip(
            fragmentation_score,
            0.0,
            1.0,
        )
    )

    # Character-likeness alone should not be enough.
    # A fragmented candidate must also be penalized.
    component_score = (
        0.55 * character_quality_score
        + 0.45 * fragmentation_score
    )

    component_score = float(
        np.clip(
            component_score,
            0.0,
            1.0,
        )
    )

    # =================================================
    # FINAL SCORE
    # =================================================
    # Hard rejection for obviously broken candidates.
    # A mostly-black image with a huge connected blob
    # must never win automatic profile selection.
    if (
        foreground_ratio > 0.45
        and blob_score <= 0.05
    ):
        debug_log(
            "[SCORE REJECTED]",
            {
                "reason": "mostly_black_large_blob",
                "foreground_ratio": round(
                    float(foreground_ratio),
                    4,
                ),
                "blob_score": round(
                    float(blob_score),
                    3,
                ),
            },
            flush=True,
        )

        if return_details:
            return 0.0, {
                "edge_f1": float(edge_preservation_score),
                "foreground": float(foreground_score),
                "blob": float(blob_score),
                "component": float(component_score),
                "character_ratio": float(character_like_ratio),
                "fragmentation": float(fragmentation_score),
                "component_density_ratio": float(component_density_ratio),
            }

        return 0.0

    final_score = (
        0.40 * edge_preservation_score
        + 0.20 * foreground_score
        + 0.25 * blob_score
        + 0.15 * component_score
    )

    debug_log(
        "[SCORE DETAILS]",
        {
            "edge_f1": round(
                float(edge_preservation_score),
                3,
            ),
            "edge_precision": round(
                float(edge_precision),
                3,
            ),
            "edge_recall": round(
                float(edge_recall),
                3,
            ),

            "foreground": round(
                float(foreground_score),
                3,
            ),
            "foreground_ratio": round(
                float(foreground_ratio),
                4,
            ),

            "blob": round(
                float(blob_score),
                3,
            ),

            "component": round(
                float(component_score),
                3,
            ),
            "character_ratio": round(
                float(character_like_ratio),
                3,
            ),
            "fragmentation": round(
                float(fragmentation_score),
                3,
            ),
            "component_density_ratio": round(
                float(component_density_ratio),
                3,
            ),

            "components_total": int(
                candidate_component_count
            ),
            "reference_components": int(
                reference_component_count
            ),

            "final": round(
                float(final_score),
                3,
            ),
        },
        flush=True,
    )

    if return_details:
        return float(final_score), {
            "edge_f1": float(edge_preservation_score),
            "foreground": float(foreground_score),
            "blob": float(blob_score),
            "component": float(component_score),
            "character_ratio": float(character_like_ratio),
            "fragmentation": float(fragmentation_score),
            "component_density_ratio": float(component_density_ratio),
        }

    return float(final_score)


def _apply_geometry(
    image: np.ndarray,
    config: dict[str, Any],
    pipeline_parameters: dict[str, dict[str, Any]],
    stages: StageSettings,
) -> np.ndarray:
    """
    Orientation, perspective and deskew: the geometry stages, which do not
    depend on the profile (auto mode runs them once for all candidates).
    Returns a new array.
    """
    orientation_config = config.get("orientation", {"enabled": False})

    if stages.enabled("orientation", orientation_config.get("enabled", False)):
        (
            orientation_corrected_image,
            rotation_angle,
            orientation_confidence,
        ) = correct_document_orientation(image)
    else:
        orientation_corrected_image = image.copy()
        rotation_angle = 0
        orientation_confidence = 0.0

    options = stages.params("dewarp", pipeline_parameters["dewarp"])
    if options["method"] != "guarded" or not stages.enabled("dewarp", True):
        return _global_warps(orientation_corrected_image, pipeline_parameters, stages)

    from .geometry_trace import trace
    from .dewarp import estimate
    with trace() as matrix:
        deskewed = _global_warps(orientation_corrected_image, pipeline_parameters, stages)
    t = time.perf_counter()
    field = estimate(deskewed, **options)
    if field.reason == "applied":
        try:
            deskewed = field.apply(orientation_corrected_image,
                                   homography=None if np.array_equal(matrix, np.eye(3)) else matrix)
        except (ValueError, np.linalg.LinAlgError):
            field.reason = "unsafe_global"
    perf_log("dewarp", time.perf_counter()-t, confidence=field.confidence,
             lines=len(field.lines), decision=field.reason)
    debug_log("[DEBUG] dewarp:", field.reason, field.confidence, flush=True)
    save_debug_image("geometry_dewarp", deskewed)
    return deskewed


def _global_warps(orientation_corrected_image, pipeline_parameters, stages):
    if stages.enabled("perspective", True):
        perspective_corrected_image = correct_perspective(
            orientation_corrected_image
        )
    else:
        perspective_corrected_image = orientation_corrected_image.copy()

    deskew_config = stages.params("deskew", pipeline_parameters["deskew"])

    if stages.enabled("deskew", True) and deskew_config["method"] == "robust":
        t = time.perf_counter()
        deskewed_image, deskew_info = deskew_image_robust(
            perspective_corrected_image,
            **{key: deskew_config[key] for key in DEFAULT_ROBUST_DESKEW},
        )
        if deskewed_image is perspective_corrected_image:
            deskewed_image = perspective_corrected_image.copy()
        perf_log("deskew", time.perf_counter() - t, method="robust",
                 estimator=deskew_info["estimator"], rotated=deskew_info["rotated"])
        debug_log("[DEBUG] deskew:", deskew_info, flush=True)
    elif stages.enabled("deskew", True):
        try:
            deskewed_image = deskew_image(
                perspective_corrected_image
            )
        except ValueError:
            deskewed_image = (
                perspective_corrected_image.copy()
            )
    else:
        deskewed_image = perspective_corrected_image.copy()

    return deskewed_image


_GEOMETRY_STAGES = ("orientation", "perspective", "deskew", "dewarp")


def _legacy_auto_choice(
    scores: dict[str, float],
    details: dict[str, dict[str, float]],
) -> str:
    """Profile chosen by the legacy score, with its structural tie-break."""
    selected_profile = max(
        scores,
        key=scores.get,
    )

    # -------------------------------------------------
    # Conservative structural tie-break
    # -------------------------------------------------
    ranked_profiles = sorted(
        scores,
        key=scores.get,
        reverse=True,
    )

    best_profile = ranked_profiles[0]
    second_profile = ranked_profiles[1]

    score_gap = (
        scores[best_profile]
        - scores[second_profile]
    )

    # Only reconsider reasonably close candidates.
    # This avoids changing clear profile decisions.
    if 0.015 <= score_gap <= 0.035:
        best_details = details[best_profile]
        second_details = details[second_profile]

        character_gain = (
            second_details["character_ratio"]
            - best_details["character_ratio"]
        )

        component_gain = (
            second_details["component"]
            - best_details["component"]
        )

        # Override only when the runner-up has a clear
        # structural advantage in BOTH metrics.
        if (
            character_gain >= 0.05
            and component_gain >= 0.04
            and best_details["component_density_ratio"] <= 3.0
            and second_details["component_density_ratio"] <= 3.0
        ):
            selected_profile = second_profile

            debug_log(
                "[AUTO TIE-BREAK]",
                {
                    "original": best_profile,
                    "selected": second_profile,
                    "score_gap": round(float(score_gap), 3),
                    "character_gain": round(float(character_gain), 3),
                    "component_gain": round(float(component_gain), 3),
                },
                flush=True,
            )

    debug_log(
            "[AUTO PROFILE]",
            {
                profile: round(score, 3)
                for profile, score in scores.items()
            },
            "selected:",
            selected_profile,
            flush=True,
        )

    return selected_profile


def _auto_selection(
    image: np.ndarray,
    config_path: str | Path | None = None,
    stage_overrides: dict | None = None,
) -> dict[str, Any]:
    """
    Automatic profile selection with its scores (numbers only).

    auto_selection.method "legacy" (default) scores each candidate by its
    similarity to an Otsu threshold of the input; "quality" uses
    auto_quality.quality_score (no reference image needed) and falls back
    to the legacy choice when its confidence is low.
    """
    start = time.perf_counter()
    config = _load_preprocessing_config(config_path)
    pipeline_parameters = load_pipeline_parameters(config)
    stages = StageSettings(stage_overrides)
    options = stages.params("auto_selection", pipeline_parameters["auto_selection"])

    preview = _create_auto_preview(
        image,
        max_long_edge=options["preview_max_long_edge"],
    )

    # The geometry stages do not depend on the profile: run them once on
    # the preview instead of once per candidate. The candidates are the
    # same as before.
    corrected = _apply_geometry(preview, config, pipeline_parameters, stages)
    candidate_overrides = {
        **(stage_overrides or {}),
        **{
            stage: {**(stage_overrides or {}).get(stage, {}), "enabled": False}
            for stage in _GEOMETRY_STAGES
        },
    }

    outputs: dict[str, np.ndarray] = {}

    def candidate(profile_name: str, source: np.ndarray = corrected, cache: dict = outputs) -> np.ndarray:
        if profile_name not in cache:
            cache[profile_name] = preprocess_image(
                source,
                config_path=config_path,
                profile=profile_name,
                stage_overrides=candidate_overrides,
            )
        return cache[profile_name]

    scores: dict[str, float] = {}
    details: dict[str, dict[str, float]] = {}

    def legacy_score(profile_name: str) -> None:
        if profile_name in scores:
            return
        score, candidate_details = _score_enhancement_candidate(
            candidate(profile_name),
            reference_image=preview,
            return_details=True,
        )
        scores[profile_name] = score
        details[profile_name] = candidate_details
        debug_log(
            "[AUTO CANDIDATE]",
            profile_name,
            round(score, 3),
            flush=True,
        )

    result: dict[str, Any] = {"method": options["method"], "prescreen": None}

    if options["method"] == "legacy":
        for candidate_profile in AUTO_PROFILES:
            legacy_score(candidate_profile)
        result.update(selected=_legacy_auto_choice(scores, details), reason="legacy")
    else:
        remaining = list(AUTO_PROFILES)
        prescreen_edge = options["prescreen_max_long_edge"]
        if prescreen_edge and max(corrected.shape[:2]) > prescreen_edge:
            small = _create_auto_preview(corrected, max_long_edge=prescreen_edge)
            small_evidence = analyse_input(small)
            small_outputs: dict[str, np.ndarray] = {}
            screened = {
                name: quality_score(candidate(name, small, small_outputs), small_evidence)[0]
                for name in AUTO_PROFILES
            }
            best_screened = max(screened.values())
            remaining = [
                name for name in AUTO_PROFILES
                if screened[name] >= best_screened - options["prescreen_margin"]
            ]
            result["prescreen"] = {name: round(value, 4) for name, value in screened.items()}

        evidence = analyse_input(corrected)
        quality = {}
        criteria = {}
        for candidate_profile in remaining:
            quality[candidate_profile], criteria[candidate_profile] = quality_score(
                candidate(candidate_profile), evidence
            )
            legacy_score(candidate_profile)

        selected, reason = choose_profile(quality, scores, options)
        if reason == "low quality: legacy choice" and len(scores) < len(AUTO_PROFILES):
            for candidate_profile in AUTO_PROFILES:
                legacy_score(candidate_profile)
            selected = _legacy_auto_choice(scores, details)
        result.update(
            selected=selected,
            reason=reason,
            quality={name: round(value, 4) for name, value in quality.items()},
            criteria={name: {key: round(float(v), 4) for key, v in values.items()}
                      for name, values in criteria.items()},
        )

    result.update(
        legacy_scores={name: round(value, 4) for name, value in scores.items()},
        candidates_run=len(outputs),
        seconds=time.perf_counter() - start,
    )
    debug_log("[AUTO SELECTION]", {key: value for key, value in result.items() if key != "criteria"},
              flush=True)
    perf_log("auto_selection", result["seconds"], method=options["method"],
             candidates=len(outputs), selected=result["selected"])
    return result


def _select_auto_profile(
    image: np.ndarray,
    config_path: str | Path | None = None,
    stage_overrides: dict | None = None,
) -> str:
    return _auto_selection(image, config_path=config_path, stage_overrides=stage_overrides)["selected"]


def preprocess_image(
    image: np.ndarray,
    threshold_method: str | None = None,
    config_path: str | Path | None = None,
    profile: str = "printed",
    stage_overrides: dict | None = None,
) -> np.ndarray:
    """
    Run the preprocessing pipeline (see _preprocess_image for the stages).

    stage_overrides is for internal evaluation only (see
    pipeline_config.py); None keeps the configured behaviour. Intermediate
    images are written to disk and diagnostics printed only when debugging
    is explicitly enabled (see debug.py).
    """
    validated_overrides = validate_stage_overrides(stage_overrides)

    with debug_run():
        start = time.perf_counter()
        result = _preprocess_image(
            image,
            threshold_method=threshold_method,
            config_path=config_path,
            profile=profile,
            stage_overrides=validated_overrides,
        )
        perf_log(
            "preprocess_image",
            time.perf_counter() - start,
            profile=profile,
            width=int(image.shape[1]),
            height=int(image.shape[0]),
        )
        return result


def _preprocess_image(
    image: np.ndarray,
    threshold_method: str | None,
    config_path: str | Path | None,
    profile: str,
    stage_overrides: dict,
) -> np.ndarray:
    """
    Apply the default preprocessing pipeline to an image.

    The pipeline consists of perspective correction, deskewing,
    grayscale conversion, noise reduction, background normalization,
    CLAHE enhancement, and thresholding.

    config_path: Optional path to an image enhancement
            configuration file.

    Args:
        image: Input document image.
        threshold_method: Thresholding method to apply. Supported values
            are "otsu" and "adaptive".
            profile: Preprocessing profile. Supported values are
            "printed" and "manuscript".
    Returns:
        Preprocessed binary image.

    Raises:
        TypeError: If threshold_method is not a string.
        ValueError: If threshold_method is unsupported.
    """
   


    config = _load_preprocessing_config(
        config_path
    )

    pipeline_parameters = load_pipeline_parameters(config)
    stages = StageSettings(stage_overrides)

    profiles = config["profiles"]

    normalized_profile = profile.strip().lower()

    if normalized_profile == "auto":
        normalized_profile = _select_auto_profile(
            image,
            config_path=config_path,
            stage_overrides=stage_overrides,
        )

        if normalized_profile not in profiles:
            supported_profiles = ", ".join(
                sorted(profiles)
            )

            raise ValueError(
                f"Unsupported profile: {profile!r}. "
                f"Supported profiles: {supported_profiles}."
            )

    profile_config = profiles[
        normalized_profile
    ]
    debug_log(
        "\n===== IMAGE ENHANCEMENT DEBUG =====",
        flush=True,
    )

    debug_log(
        "PROFILE:",
        profile,
        flush=True,
    )

    debug_log(
        "PROFILE CONFIG:",
        profile_config,
        flush=True,
    )

    debug_log(
        "THRESHOLD METHOD:",
        profile_config["threshold_method"],
        flush=True,
    )

    debug_log(
        "CLAHE:",
        profile_config["clahe_enabled"],
        flush=True,
    )

    debug_log(
        "STAIN:",
        profile_config["stain_suppression_enabled"],
        flush=True,
    )

    debug_log(
        "===================================",
        flush=True,
    )
    threshold_overrides = stage_overrides.get("threshold", {})

    if threshold_method is not None and "method" in threshold_overrides:
        raise ValueError(
            "Pass the threshold method either as threshold_method "
            "or in stage_overrides['threshold'], not both."
        )

    selected_threshold_method = (
                threshold_method
                if threshold_method is not None
                else threshold_overrides.get(
                    "method",
                    profile_config["threshold_method"],
                )
            )
    normalized_threshold_method = _validate_threshold_method(
                selected_threshold_method
            )
    
    enhancement_config = config[
        "enhancement"
    ]

    threshold_config = config[
        "threshold"
    ]

    adaptive_config = {
        **threshold_config["adaptive"],
        **profile_config.get("adaptive", {}),
    }

    # Stage overrides (internal evaluation only) replace single parameters;
    # without overrides every value below is the configured one.
    adaptive_config.update({
        key: value
        for key, value in threshold_overrides.items()
        if key in ("block_size", "constant")
    })

    denoise_config = stages.params("denoise", {
        **enhancement_config["denoise"],
        **profile_config.get("denoise", {}),
    })
    validate_stage_parameters("denoise", denoise_config)

    clahe_config = stages.params("clahe", {
        "method": "clahe",
        **enhancement_config["clahe"],
        **profile_config.get("clahe", {}),
    })

    background_config = stages.params("background_normalization", {
        **enhancement_config["background_normalization"],
        **profile_config.get(
            "background_normalization",
            {},
        ),
    })

    validate_stage_parameters("background_normalization", background_config)

    stain_config = stages.params("stain_suppression", {
        **DEFAULT_STAIN_OPTIONS,
        **enhancement_config["stain_suppression"],
    })
    
    morphology_config = stages.params("morphology", enhancement_config[
    "morphology"
    ])

    speckle_config = stages.params("speckle_removal", enhancement_config[
    "speckle_removal"
    ])

    speckle_v2_config = stages.params("speckle_removal_v2", enhancement_config[
        "speckle_removal_v2"
    ])

    speckle_v3_config = stages.params("speckle_removal_v3", enhancement_config[
        "speckle_removal_v3"
    ])


    bleed_through_config = stages.params("bleed_through", {
        **DEFAULT_BLEED_OPTIONS,
        **enhancement_config["bleed_through"],
    })

    line_removal_config = stages.params("line_removal", enhancement_config[
        "line_removal"
    ])

    text_region_config = stages.params("text_region_crop", enhancement_config[
    "text_region"
    ])

    upscale_config = stages.params("upscale", {
        "factor": profile_config["upscale_factor"],
        "max_width": pipeline_parameters["upscale"]["max_width"],
    })

    text_protection_config = stages.params(
        "text_protection",
        pipeline_parameters["text_protection"],
    )

    faint_recovery_config = stages.params(
        "faint_text_recovery",
        pipeline_parameters["faint_text_recovery"],
    )

    fold_line_config = stages.params(
        "fold_line_removal",
        pipeline_parameters["fold_line_removal"],
    )

    text_restoration_config = stages.params(
        "text_restoration",
        pipeline_parameters["text_restoration"],
    )

    speckle_v4_config = stages.params(
        "speckle_removal_v4",
        pipeline_parameters["speckle_removal_v4"],
    )

    is_printed_degraded = normalized_profile == "printed-degraded"
    
    deskewed_image = _apply_geometry(image, config, pipeline_parameters, stages)

    text_region_image = deskewed_image

    if stages.enabled("text_region_crop", profile_config["text_region_enabled"]):
        text_region_image = crop_to_text_region(
            deskewed_image,
            horizontal_kernel_width=text_region_config[
                "horizontal_kernel_width"
            ],
            vertical_kernel_height=text_region_config[
                "vertical_kernel_height"
            ],
            min_region_area_ratio=text_region_config[
                "min_region_area_ratio"
            ],
            padding=text_region_config[
                "padding"
            ],
        )

    height, width = text_region_image.shape[:2]

    if (
        stages.enabled("upscale", profile_config["upscale_enabled"])
        and width < upscale_config["max_width"]
    ):
        scale = upscale_config[
            "factor"
        ]

        text_region_image = cv2.resize(
            text_region_image,
            None,
            fx=scale,
            fy=scale,
            interpolation=cv2.INTER_CUBIC,
        )

    # deskewed_image (the intermediate orientation and perspective copies
    # were freed when _apply_geometry returned) was used only to produce
    # text_region_image, which holds what the rest of the pipeline needs,
    # so it can be freed now instead of sitting in memory.
    del deskewed_image
    gc.collect()

    text_protection_mask = None
    faint_text_mask = None
    very_faint_text_mask = None

    # Region listeleri her profil için güvenli şekilde
    # başlangıçta boş tanımlanır.
    foreground_regions = []
    faint_text_regions = []
    very_faint_text_regions = []
    protected_regions = []


    foreground_regions = []
    faint_text_regions = []
    very_faint_text_regions = []
    protected_regions = []

    if stages.enabled("text_protection", is_printed_degraded):

        # -----------------------------------------
        # Text region detection
        # -----------------------------------------

        t = time.perf_counter()

        candidate_regions = detect_text_regions(
            text_region_image
        )

        debug_log(
            "[DEBUG] candidate_regions:",
            len(candidate_regions),
            flush=True,
        )

        perf_log("detect_text_regions", time.perf_counter() - t)


        # -----------------------------------------
        # Region classification
        # -----------------------------------------

        t = time.perf_counter()

        classified_regions = classify_text_regions(
            text_region_image,
            candidate_regions,
        )

        perf_log("classify_text_regions", time.perf_counter() - t)


        # -----------------------------------------
        # Separate region classes
        # -----------------------------------------

        foreground_regions = [
            result["region"]
            for result in classified_regions
            if result["classification"] == "foreground"
        ]

        faint_text_regions = [
            result["region"]
            for result in classified_regions
            if result["classification"] == "faint_text"
        ]

        very_faint_text_regions = [
            result["region"]
            for result in classified_regions
            if result["classification"] == "very_faint_text"
        ]

        protected_regions = (
            foreground_regions
            + faint_text_regions
            + very_faint_text_regions
        )


        # -----------------------------------------
        # Debug: classification counts
        # -----------------------------------------

        classification_counts = {}

        for result in classified_regions:
            label = result["classification"]

            classification_counts[label] = (
                classification_counts.get(label, 0)
                + 1
            )

        debug_log(
            "[DEBUG] classification_counts:",
            classification_counts,
            flush=True,
        )

        debug_log(
            "[DEBUG] foreground_regions:",
            len(foreground_regions),
            flush=True,
        )

        debug_log(
            "[DEBUG] faint_text_regions:",
            len(faint_text_regions),
            flush=True,
        )

        debug_log(
            "[DEBUG] very_faint_text_regions:",
            len(very_faint_text_regions),
            flush=True,
        )


        # -----------------------------------------
        # Debug visualization
        # -----------------------------------------

        if current_run() is not None:
            debug_faint_regions = (
                text_region_image.copy()
            )

            for x, y, w, h in faint_text_regions:
                cv2.rectangle(
                    debug_faint_regions,
                    (x, y),
                    (x + w, y + h),
                    (0, 255, 0),
                    2,
                )

            save_debug_image(f"{normalized_profile}_faint_text_regions", debug_faint_regions)


        # -----------------------------------------
        # Protected text mask
        # -----------------------------------------

        if protected_regions:

            t = time.perf_counter()

            text_protection_mask = create_pixel_text_mask(
                text_region_image,
                protected_regions,
                padding=text_protection_config["mask_padding"],
            )

            perf_log("create_text_protection_mask", time.perf_counter() - t)

        else:

            debug_log(
                "[DEBUG] No protected text regions found. "
                "Protected cleanup stages will be skipped.",
                flush=True,
            )


        # -----------------------------------------
        # Faint text mask
        # -----------------------------------------

        if faint_text_regions:

            faint_text_mask = create_pixel_text_mask(
                text_region_image,
                faint_text_regions,
                padding=text_protection_config["mask_padding"],
            )

            save_debug_image(f"{normalized_profile}_faint_text_mask", faint_text_mask)


        # -----------------------------------------
        # Very faint text mask
        # -----------------------------------------

        if very_faint_text_regions:

            very_faint_text_mask = create_pixel_text_mask(
                text_region_image,
                very_faint_text_regions,
                padding=text_protection_config["mask_padding"],
            )

            save_debug_image(f"{normalized_profile}_very_faint_text_mask", very_faint_text_mask)


        # -----------------------------------------
        # Remove long artifacts from protection mask
        # -----------------------------------------

        if text_protection_mask is not None:

            t = time.perf_counter()

            text_protection_mask = (
                remove_long_artifacts_from_text_mask(
                    text_protection_mask,
                    horizontal_ratio=text_protection_config[
                        "long_artifact_horizontal_ratio"
                    ],
                    vertical_ratio=text_protection_config[
                        "long_artifact_vertical_ratio"
                    ],
                )
            )

            perf_log("remove_long_artifacts", time.perf_counter() - t)


    # Lab conversions of text_region_image, shared by the colour-based
    # alternatives of this run (see paper_background.working_lab)
    colour_cache: dict = {}
    grayscale_config = stages.params("grayscale", pipeline_parameters["grayscale"])

    if grayscale_config["method"] == "colour_contrast":
        t = time.perf_counter()
        grayscale_image, grayscale_info = colour_contrast_gray(
            text_region_image,
            lab_cache=colour_cache,
            colour_gain=grayscale_config["colour_gain"],
            chroma_contrast=grayscale_config["chroma_contrast"],
        )
        perf_log("grayscale", time.perf_counter() - t, method="colour_contrast")
        debug_log("[DEBUG] grayscale:", grayscale_info, flush=True)
    else:
        grayscale_image = convert_to_grayscale(
            text_region_image
        )

    denoise_method = denoise_config.get("method", "bilateral")
    if not stages.enabled("denoise", True):
        denoised_image = grayscale_image.copy()
    elif denoise_method == "bilateral":
        denoised_image = reduce_noise(
            grayscale_image,
            diameter=denoise_config["diameter"],
            sigma_color=denoise_config["sigma_color"],
            sigma_space=denoise_config["sigma_space"],
        )
    else:
        t = time.perf_counter()
        denoised_image, info = guided_filter(
            grayscale_image, protected=denoise_method == "guided_ink",
            **{k: denoise_config[k] for k in ("radius", "epsilon", "adaptive_radius", "ink_delta")
               if k in denoise_config},
        )
        perf_log("denoise", time.perf_counter() - t, method=denoise_method, **info)
        debug_log("[DEBUG] denoise:", info, flush=True)

    del grayscale_image

    normalized_image = denoised_image

    if stages.enabled("background_normalization", profile_config[
        "background_normalization_enabled"
    ]):
        t = time.perf_counter()

        background_method = background_config.get("method", "gaussian")
        adaptive_background_kernel = background_config.get("adaptive_kernel", False)

        if background_method == "ink_illumination":
            normalized_image, info = correct_illumination(
                denoised_image,
                **{k: background_config[k] for k in ("max_side", "max_gain", "ink_delta", "min_support")
                   if k in background_config},
            )
            debug_log("[DEBUG] illumination:", info, flush=True)
        elif background_method == "gaussian" and not adaptive_background_kernel:
            normalized_image = normalize_background(
                denoised_image,
                kernel_size=background_config[
                    "kernel_size"
                ],
            )
        else:
            normalized_image, background_used = normalize_background_estimated(
                denoised_image,
                kernel_size=background_config["kernel_size"],
                method=background_method,
                adaptive_kernel=adaptive_background_kernel,
                **{
                    key: background_config.get(key, DEFAULT_BACKGROUND_OPTIONS[key])
                    for key in (
                        "resolution_ratio",
                        "stroke_width_factor",
                        "max_kernel_ratio",
                        "working_max_kernel",
                    )
                },
            )
            debug_log("[DEBUG] background normalization:", background_used, flush=True)

        perf_log("normalize_background", time.perf_counter() - t, method=background_method,
                 adaptive_kernel=adaptive_background_kernel)

    del denoised_image
    gc.collect()

    bleed_suppressed_image = normalized_image

    bleed_enabled = stages.enabled("bleed_through", profile_config["bleed_through_enabled"])

    if bleed_enabled and bleed_through_config["method"] == "classify":
        t = time.perf_counter()
        bleed_suppressed_image, bleed_info = suppress_bleed_through_classified(
            normalized_image,
            colour_image=text_region_image,
            lab_cache=colour_cache,
            **{
                key: bleed_through_config[key]
                for key in DEFAULT_BLEED_OPTIONS
                if key != "method"
            },
        )
        perf_log("bleed_through", time.perf_counter() - t, method="classify")
        debug_log("[DEBUG] bleed-through:", bleed_info, flush=True)
    elif bleed_enabled:
       bleed_suppressed_image = suppress_bleed_through(
        normalized_image,
        background_kernel_size=bleed_through_config[
            "background_kernel_size"
        ],
        min_contrast=bleed_through_config[
            "min_contrast"
        ],
        foreground_gain=bleed_through_config[
            "foreground_gain"
        ],
        edge_threshold=bleed_through_config[
            "edge_threshold"
        ],
        connectivity_kernel_size=bleed_through_config[
            "connectivity_kernel_size"
        ],
    )


    stain_suppressed_image = (
            bleed_suppressed_image
        )

    stain_enabled = stages.enabled("stain_suppression", profile_config[
        "stain_suppression_enabled"
    ])

    if stain_enabled and stain_config["method"] != "legacy":
        t = time.perf_counter()
        stain_suppressed_image, stain_info = suppress_stains_alternative(
            bleed_suppressed_image,
            colour_image=text_region_image,
            lab_cache=colour_cache,
            **{
                key: value
                for key, value in stain_config.items()
                if key != "kernel_size"
            },
        )
        perf_log("stain_suppression", time.perf_counter() - t, method=stain_config["method"])
        debug_log("[DEBUG] stain removal:", stain_info, flush=True)
    elif stain_enabled:

        stain_suppressed_image = suppress_stains(
                bleed_suppressed_image,
                kernel_size=stain_config[
                    "kernel_size"
                ],
            )

    enhanced_image = stain_suppressed_image

    clahe_enabled = stages.enabled("clahe", profile_config["clahe_enabled"])

    if clahe_enabled and clahe_config["method"] == "background_stretch":
        t = time.perf_counter()
        enhanced_image, contrast_info = background_stretch(
            stain_suppressed_image,
            deadband=clahe_config.get("deadband", 3.0),
            gamma=clahe_config.get("gamma", 0.75),
            ink_percentile=clahe_config.get("ink_percentile", 90.0),
        )
        perf_log("contrast", time.perf_counter() - t, method="background_stretch")
        debug_log("[DEBUG] contrast:", contrast_info, flush=True)
    elif clahe_enabled:
        enhanced_image = apply_clahe(
            stain_suppressed_image,
            clip_limit=clahe_config[
                "clip_limit"
            ],
            tile_grid_size=tuple(
                clahe_config[
                    "tile_grid_size"
                ]
            ),
        )

    line_cleaned_image = enhanced_image

    if stages.enabled("line_removal", line_removal_config["enabled"]):
        line_cleaned_image = remove_long_lines(
            enhanced_image,
            min_line_length_ratio=line_removal_config[
                "min_line_length_ratio"
            ],
            max_line_gap=line_removal_config[
                "max_line_gap"
            ],
            hough_threshold=line_removal_config[
                "hough_threshold"
            ],
            line_thickness=line_removal_config[
                "line_thickness"
            ],
        )


    faint = stages.params("faint_ink", pipeline_parameters["faint_ink"])
    local_threshold_config = dict(stages.params("local_threshold", pipeline_parameters["local_threshold"]))
    binary = stages.enabled("threshold", profile_config["threshold_enabled"])
    want_map = binary and local_threshold_config["method"] in ("trust", "regional")
    enhance = faint["method"] == "guarded" and stages.enabled("faint_ink", True)
    confidence = None
    if enhance or want_map:
        t = time.perf_counter()
        source = text_region_image
        if source.ndim == 3 and source.shape[2] != 3:
            source = convert_to_grayscale(source)
        line_cleaned_image, confidence = recover(line_cleaned_image, source=source,
            gain=faint["gain"] if enhance else 0, confidence_map=want_map)
        perf_log("faint_ink", time.perf_counter()-t, confidence_map=want_map, **faint)
        debug_log("[DEBUG] faint ink:", faint, flush=True)

    if not binary:
        return line_cleaned_image

    # -----------------------------------------
    # Base threshold
    # -----------------------------------------


    save_debug_image(f"{normalized_profile}_00_before_threshold", line_cleaned_image)
    t = time.perf_counter()

    if local_threshold_config["method"] == "regional":
        from .regional_ink import fuse
        decisions = fuse(line_cleaned_image, source, confidence,
                         margin=local_threshold_config["ink_margin"], uncertainty=True)
        binary_image = decisions["E6"]
        save_debug_image(f"{normalized_profile}_regional_uncertain", decisions["uncertain"])
        del decisions, confidence
    elif local_threshold_config["method"] != "none":
        binary_image, threshold_info = apply_local_threshold(
            line_cleaned_image,
            confidence=confidence,
            **local_threshold_config,
        )
        debug_log("[DEBUG] local threshold:", threshold_info, flush=True)
    elif normalized_threshold_method == "otsu":
        binary_image = apply_otsu_threshold(
            line_cleaned_image
        )
    else:
        binary_image = apply_adaptive_threshold(
            line_cleaned_image,
            block_size=adaptive_config[
                "block_size"
            ],
            constant=adaptive_config[
                "constant"
            ],
        )

    perf_log("base_threshold", time.perf_counter() - t,
             method=local_threshold_config["method"] if local_threshold_config["method"] != "none"
             else normalized_threshold_method)

    save_debug_image(f"{normalized_profile}_00_after_threshold", binary_image)

    # -----------------------------------------
    # Faint text recovery
    # -----------------------------------------

    if (
        stages.enabled("faint_text_recovery", is_printed_degraded)
        and faint_text_mask is not None
    ):
        t = time.perf_counter()

        binary_image = apply_faint_text_threshold(
            image=line_cleaned_image,
            base_binary=binary_image,
            faint_text_mask=faint_text_mask,
            block_size=faint_recovery_config["block_size"],
            constant=faint_recovery_config["constant"],
        )

        perf_log("faint_text_threshold", time.perf_counter() - t)


    save_debug_image(f"{normalized_profile}_00_after_faint_recovery", binary_image)


    # -----------------------------------------
    # Fold / artifact removal
    # -----------------------------------------

    fold_geometric = fold_line_config.get("method", "legacy") == "geometric"

    if stages.enabled("fold_line_removal", is_printed_degraded) and fold_geometric:
        # the geometric method also runs without a text-protection mask, so
        # it can be switched on in other profiles for evaluation
        t = time.perf_counter()
        binary_image, fold_info = remove_fold_lines_geometric(
            binary_image=binary_image,
            text_mask=text_protection_mask,
            **{key: value for key, value in fold_line_config.items() if key != "method"},
        )
        perf_log("fold_line_removal", time.perf_counter() - t, method="geometric")
        debug_log("[DEBUG] fold lines:", fold_info, flush=True)
    elif (
        stages.enabled("fold_line_removal", is_printed_degraded)
        and text_protection_mask is not None
    ):
        t = time.perf_counter()

        binary_image = remove_fold_lines_with_text_protection(
            binary_image=binary_image,
            text_mask=text_protection_mask,
            horizontal_ratio=fold_line_config["horizontal_ratio"],
            vertical_ratio=fold_line_config["vertical_ratio"],
            protection_dilation=fold_line_config["protection_dilation"],
        )

        perf_log("fold_line_removal", time.perf_counter() - t)


    # -----------------------------------------
    # Text restoration
    # -----------------------------------------

    if (
        stages.enabled("text_restoration", True)
        and text_protection_mask is not None
    ):
        t = time.perf_counter()

        binary_image = restore_text_pixels_by_regions(
            source_image=text_region_image,
            binary_image=binary_image,
            text_mask=text_protection_mask,
            regions=protected_regions,
            darkness_percentile=text_restoration_config["darkness_percentile"],
        )

        perf_log("restore_text_regions", time.perf_counter() - t)


        save_debug_image(f"{normalized_profile}_01_before_speckle_v4", binary_image)


    # -----------------------------------------
    # Protected speckle removal v4
    # -----------------------------------------

    if (
        stages.enabled("speckle_removal_v4", is_printed_degraded)
        and text_protection_mask is not None
    ):
        t = time.perf_counter()

        if speckle_v4_config["method"] == "contextual":
            binary_image = remove_isolated_speckles_contextual(
                image=binary_image,
                text_mask=text_protection_mask,
                intensity_image=line_cleaned_image,
                **{
                    key: value
                    for key, value in speckle_v4_config.items()
                    if key != "method"
                },
            )
        else:
            binary_image = remove_isolated_speckles_v4(
                image=binary_image,
                text_mask=text_protection_mask,
                max_speckle_area=speckle_v4_config["max_speckle_area"],
                text_protection_margin=speckle_v4_config["text_protection_margin"],
            )

        perf_log("speckle_removal_v4", time.perf_counter() - t, method=speckle_v4_config["method"])

    save_debug_image(f"{normalized_profile}_02_after_speckle_v4", binary_image)

    if stages.enabled("morphology", profile_config["morphology_enabled"]):
        binary_image = clean_binary_noise(
            binary_image,
            kernel_size=morphology_config[
                "kernel_size"
            ],
            iterations=morphology_config[
                "iterations"
            ],
        )
    if stages.enabled("speckle_removal_v2", speckle_v2_config["enabled"]):
        binary_image = remove_isolated_speckles_v2(
            binary_image,
            min_area=speckle_v2_config[
                "min_area"
            ],
            text_anchor_area=speckle_v2_config[
                "text_anchor_area"
            ],
            horizontal_distance=speckle_v2_config[
                "horizontal_distance"
            ],
            vertical_distance=speckle_v2_config[
                "vertical_distance"
            ],
            max_isolated_distance=speckle_v2_config[
                "max_isolated_distance"
            ],
        )

    if stages.enabled("speckle_removal_v3", speckle_v3_config["enabled"]):
        binary_image = remove_isolated_speckles_v3(
            binary_image,
            min_area=speckle_v3_config[
                "min_area"
            ],
            line_kernel_width=speckle_v3_config[
                "line_kernel_width"
            ],
            line_kernel_height=speckle_v3_config[
                "line_kernel_height"
            ],
            line_dilation_iterations=speckle_v3_config[
                "line_dilation_iterations"
            ],
            safe_vertical_margin=speckle_v3_config[
                "safe_vertical_margin"
            ],
        )

    if stages.enabled("speckle_removal", profile_config["speckle_removal_enabled"]):
        binary_image = remove_isolated_speckles(
            binary_image,
            min_area=speckle_config[
                "min_area"
            ],
            anchor_area=speckle_config[
                "anchor_area"
            ],
            horizontal_distance=speckle_config[
                "horizontal_distance"
            ],
            vertical_distance=speckle_config[
                "vertical_distance"
            ],
        )


    save_debug_image(f"{normalized_profile}_03_final_output", binary_image)

    return binary_image


def preprocess_image_file(
    input_path: str | Path,
    output_path: str | Path,
    threshold_method: str = "otsu",
) -> np.ndarray:
    """
    Read, preprocess, and save a document image.

   Args:
    image: Input document image.
    threshold_method: Optional thresholding method. Supported values
        are "otsu" and "adaptive".
    config_path: Optional configuration file path.
    profile: Preprocessing profile. Supported values are
        "printed" and "manuscript".

    Returns:
        Preprocessed binary image.
    """
    image = read_image(input_path)

    processed_image = preprocess_image(
        image,
        threshold_method=threshold_method,
    )

    save_image(
        processed_image,
        output_path,
    )

    return processed_image


def _validate_threshold_method(
    threshold_method: str,
) -> str:
    """
    Validate and normalize a thresholding method name.

    Args:
        threshold_method: Thresholding method name.

    Returns:
        Normalized lowercase thresholding method name.

    Raises:
        TypeError: If threshold_method is not a string.
        ValueError: If threshold_method is unsupported.
    """
    if not isinstance(threshold_method, str):
        raise TypeError(
            "threshold_method must be a string."
        )

    normalized_threshold_method = (
        threshold_method.strip().lower()
    )



    if normalized_threshold_method not in SUPPORTED_THRESHOLD_METHODS:
        supported_methods = ", ".join(
            sorted(SUPPORTED_THRESHOLD_METHODS)
        )

        raise ValueError(
            "Unsupported threshold_method: "
            f"{threshold_method!r}. "
            f"Supported methods: {supported_methods}."
        )

    return normalized_threshold_method

def _load_preprocessing_config(
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Load image enhancement configuration values.

    Args:
        config_path: Optional custom configuration file path.

    Returns:
        Parsed image enhancement configuration.
    """
    resolved_config_path = (
        DEFAULT_CONFIG_PATH
        if config_path is None
        else Path(config_path)
    )

    # Parsing the YAML takes about 30 ms and auto mode loads it once per
    # candidate: keep parsed copies, keyed by the file content, and hand
    # out deep copies so callers cannot change the cached values.
    try:
        content = resolved_config_path.read_bytes()
    except OSError:
        return load_yaml_config(resolved_config_path)
    key = (str(resolved_config_path.resolve()), hashlib.sha256(content).digest())
    cached = _CONFIG_CACHE.get(key)
    if cached is None:
        cached = load_yaml_config(resolved_config_path)
        if len(_CONFIG_CACHE) >= 16:
            _CONFIG_CACHE.clear()
        _CONFIG_CACHE[key] = cached
    return copy.deepcopy(cached)
