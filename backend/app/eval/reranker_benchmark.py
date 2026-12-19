"""Task 3.8 Evaluation, Candidate-Count, CPU Optimization, and Threshold Calibration Suite.

Benchmarks real CPU inference on the Smart Campus bilingual corpus (279 chunks) and
36-query evaluation set (14 relevant, 10 difficult/ambiguous, 12 out-of-scope;
21 English, 15 Arabic):

- Reranking disabled (NoOp baseline)
- Candidate counts: Top 3, Top 5, Top 10 (plus optional Top 20 reference)
- Backends & quantization: PyTorch FP32, PyTorch dynamic INT8, ONNX Runtime INT8
- Input lengths: 256, 384, 512 tokens
- Batch sizes: 1, 3, 5, 10
- CPU thread configurations: 2, 4, 6, 8, 10, 12

Produces:
- Structured JSON results (quality, latency, memory, Arabic vs English, threshold sweep)
- Latency vs. Retrieval Quality PNG plot
- Threshold Calibration (FAR / FRR / Decision Accuracy) PNG plot

Usage (from repo root with ``PYTHONPATH=backend``)::

    python -m app.eval.reranker_benchmark --output backend/data/reranker_optimization_results.json
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
import gc
import json
import math
from pathlib import Path
import statistics
import sys
import time
from typing import Any, Sequence

from app.core.config import RerankerBackend, RerankerQuantization
from app.eval.reranker_eval import (
    DEFAULT_DATASET_PATH,
    CorpusCandidateRetriever,
    QueryEvalRecord,
    _get_process_rss_mb,
    _percentile,
    calibrate_thresholds,
    compute_ranking_metrics,
    is_chunk_relevant,
    load_corpus_from_ingest_dirs,
    select_best_threshold,
)
from app.services.reranker import (
    BGEReranker,
    NoOpReranker,
    _load_default_cross_encoder,
)
from app.services.retrieval import RetrievedChunk

FINE_SWEEP_THRESHOLDS: tuple[float, ...] = tuple(
    round(-10.0 + 0.25 * i, 2) for i in range(81)
)


@dataclass(frozen=True)
class ExperimentSpec:
    """Declarative specification for one benchmarked reranker configuration."""

    exp_id: str
    label: str
    model_name: str
    backend: RerankerBackend | None  # None => NoOp baseline
    quantization: RerankerQuantization = "none"
    candidate_top_k: int = 5
    final_top_k: int = 5
    max_length: int = 512
    batch_size: int = 5
    cpu_threads: int | None = None
    onnx_file: str | None = None


def _agg_quality_from_records(
    records: Sequence[QueryEvalRecord],
    prefix: str,
) -> dict[str, float]:
    if not records:
        return {}
    p_vals = [getattr(r, f"{prefix}_p_at_5") for r in records]
    r_vals = [getattr(r, f"{prefix}_r_at_5") for r in records]
    mrr_vals = [getattr(r, f"{prefix}_mrr") for r in records]
    ndcg_vals = [getattr(r, f"{prefix}_ndcg_at_5") for r in records]
    hit5_vals = [
        1.0 if any(getattr(r, f"{prefix}_top5_relevant_flags")) else 0.0
        for r in records
    ]
    hit1_vals = [
        1.0
        if getattr(r, f"{prefix}_top5_relevant_flags")
        and getattr(r, f"{prefix}_top5_relevant_flags")[0]
        else 0.0
        for r in records
    ]
    return {
        "count": float(len(records)),
        "hit_at_1": round(statistics.mean(hit1_vals), 4),
        "hit_at_5": round(statistics.mean(hit5_vals), 4),
        "precision_at_5": round(statistics.mean(p_vals), 4),
        "recall_at_5": round(statistics.mean(r_vals), 4),
        "mrr_at_5": round(statistics.mean(mrr_vals), 4),
        "ndcg_at_5": round(statistics.mean(ndcg_vals), 4),
    }


def _select_calibrated_threshold_with_margin(
    records: Sequence[QueryEvalRecord],
    sweep_rows: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Select optimal threshold maximizing accuracy & safety margin between relevant and irrelevant scores."""
    best = select_best_threshold(sweep_rows)
    best_key = (
        best["overall_decision_accuracy"],
        -best["false_acceptance_rate"],
        best["gated_mrr_at_5"],
        best["not_found_f1"],
    )
    tied = [
        row
        for row in sweep_rows
        if (
            row["overall_decision_accuracy"],
            -row["false_acceptance_rate"],
            row["gated_mrr_at_5"],
            row["not_found_f1"],
        )
        == best_key
    ]
    if len(tied) <= 1:
        return best

    rel_scores = [
        r.rerank_max_score
        for r in records
        if r.expected_status == "ok" and r.rerank_max_score is not None
    ]
    irrel_scores = [
        r.rerank_max_score
        for r in records
        if r.expected_status == "not_found" and r.rerank_max_score is not None
    ]
    if rel_scores and irrel_scores:
        midpoint = (min(rel_scores) + max(irrel_scores)) / 2.0
        return min(tied, key=lambda r: abs(r["threshold"] - midpoint))
    return tied[len(tied) // 2]


def _summarize_experiment(
    spec: ExperimentSpec,
    records: Sequence[QueryEvalRecord],
    *,
    load_ms: float,
    rss_before_mb: float,
    rss_after_load_mb: float,
    rss_peak_mb: float,
) -> dict[str, Any]:
    answerable = [r for r in records if r.expected_status == "ok"]
    relevant_only = [r for r in records if r.category == "relevant"]
    difficult = [r for r in records if r.category == "difficult"]
    ar_answerable = [r for r in answerable if r.language == "ar"]
    en_answerable = [r for r in answerable if r.language == "en"]
    irrelevant = [r for r in records if r.expected_status == "not_found"]

    rerank_lats = sorted(r.rerank_ms for r in records)
    total_lats = sorted(r.total_pipeline_ms for r in records)
    retrieve_lats = sorted(r.baseline_retrieve_ms for r in records)

    rel_max = [
        r.rerank_max_score for r in answerable if r.rerank_max_score is not None
    ]
    irrel_max = [
        r.rerank_max_score for r in irrelevant if r.rerank_max_score is not None
    ]

    sweep = calibrate_thresholds(records, thresholds=FINE_SWEEP_THRESHOLDS)
    best_thresh = _select_calibrated_threshold_with_margin(records, sweep)
    legacy_row = next(
        (row for row in sweep if math.isclose(row["threshold"], -1.5, abs_tol=1e-6)),
        None,
    )

    # Keep a concise summary sweep (every 0.5) for tables & plots
    coarse_sweep = [
        row
        for row in sweep
        if -9.0 <= row["threshold"] <= 3.0
        and math.isclose((row["threshold"] * 2) % 1, 0.0, abs_tol=1e-6)
    ]

    return {
        "spec": asdict(spec),
        "quality": {
            "all_answerable": _agg_quality_from_records(answerable, "rerank"),
            "relevant_only": _agg_quality_from_records(relevant_only, "rerank"),
            "difficult_only": _agg_quality_from_records(difficult, "rerank"),
            "arabic_answerable": _agg_quality_from_records(ar_answerable, "rerank"),
            "english_answerable": _agg_quality_from_records(en_answerable, "rerank"),
        },
        "latency_ms": {
            "model_load_ms": round(load_ms, 2),
            "rerank_mean_ms": round(statistics.mean(rerank_lats), 2),
            "rerank_p50_ms": round(_percentile(rerank_lats, 50), 2),
            "rerank_p95_ms": round(_percentile(rerank_lats, 95), 2),
            "retrieve_mean_ms": round(statistics.mean(retrieve_lats), 2),
            "total_mean_ms": round(statistics.mean(total_lats), 2),
            "total_p50_ms": round(_percentile(total_lats, 50), 2),
            "total_p95_ms": round(_percentile(total_lats, 95), 2),
        },
        "memory_mb": {
            "rss_before_mb": round(rss_before_mb, 2),
            "rss_after_load_mb": round(rss_after_load_mb, 2),
            "rss_delta_mb": round(max(0.0, rss_after_load_mb - rss_before_mb), 2),
            "rss_peak_mb": round(rss_peak_mb, 2),
        },
        "score_distribution": {
            "answerable_min": min(rel_max) if rel_max else None,
            "answerable_median": round(statistics.median(rel_max), 4)
            if rel_max
            else None,
            "answerable_max": max(rel_max) if rel_max else None,
            "irrelevant_min": min(irrel_max) if irrel_max else None,
            "irrelevant_median": round(statistics.median(irrel_max), 4)
            if irrel_max
            else None,
            "irrelevant_max": max(irrel_max) if irrel_max else None,
        },
        "threshold_at_legacy_neg1_5": legacy_row,
        "recommended_threshold": best_thresh,
        "threshold_sweep": coarse_sweep,
        "per_query": [
            {
                "id": r.query_id,
                "category": r.category,
                "language": r.language,
                "expected_status": r.expected_status,
                "max_score": r.rerank_max_score,
                "hit_at_1": bool(
                    r.rerank_top5_relevant_flags and r.rerank_top5_relevant_flags[0]
                ),
                "hit_at_5": any(r.rerank_top5_relevant_flags),
                "mrr_at_5": round(r.rerank_mrr, 4),
                "rerank_ms": round(r.rerank_ms, 2),
            }
            for r in records
        ],
    }


async def evaluate_experiment(
    spec: ExperimentSpec,
    *,
    queries: Sequence[dict[str, Any]],
    preloaded_candidates: dict[str, tuple[list[RetrievedChunk], float, int]],
    shared_model: Any = None,
    shared_load_ms: float | None = None,
    shared_rss_before: float | None = None,
    shared_rss_after: float | None = None,
    local_files_only: bool = True,
) -> dict[str, Any]:
    """Run one complete experiment and return quality, latency, memory, and threshold metrics."""
    gc.collect()
    rss_before_mb = (
        shared_rss_before if shared_rss_before is not None else _get_process_rss_mb()
    )

    if spec.backend is None:
        reranker: Any = NoOpReranker(top_k=spec.final_top_k)
        load_ms = 0.0
        rss_after_load_mb = rss_before_mb
    else:
        if shared_model is not None:
            model = shared_model
            if hasattr(model, "_max_length"):
                model._max_length = spec.max_length
            if hasattr(model, "_cpu_threads"):
                model._cpu_threads = spec.cpu_threads
            load_ms = shared_load_ms or 0.0
            rss_after_load_mb = (
                shared_rss_after
                if shared_rss_after is not None
                else _get_process_rss_mb()
            )
        else:
            t_load0 = time.perf_counter()
            model = _load_default_cross_encoder(
                spec.model_name,
                spec.max_length,
                backend=spec.backend,
                quantization=spec.quantization,
                cpu_threads=spec.cpu_threads,
                onnx_file=spec.onnx_file,
                local_files_only=local_files_only,
            )
            load_ms = (time.perf_counter() - t_load0) * 1000.0
            rss_after_load_mb = _get_process_rss_mb()

        def _factory() -> Any:
            return model

        reranker = BGEReranker(
            model_name=spec.model_name,
            top_k=spec.final_top_k,
            threshold=None,
            batch_size=spec.batch_size,
            max_length=spec.max_length,
            backend=spec.backend,
            quantization=spec.quantization,
            cpu_threads=spec.cpu_threads,
            onnx_file=spec.onnx_file,
            model_factory=_factory,
        )
        await reranker.warmup()

    # Warm-up 1 short call when freshly loaded so steady-state CPU latency is clean
    if spec.backend is not None and shared_model is None and queries:
        first_id = queries[0]["id"]
        warm_cands = preloaded_candidates[first_id][0][: min(2, spec.candidate_top_k)]
        await reranker.rerank(
            queries[0]["query"],
            warm_cands,
            top_k=min(spec.final_top_k, len(warm_cands)),
            threshold=None,
        )

    records: list[QueryEvalRecord] = []
    rss_peak_mb = rss_after_load_mb

    for item in queries:
        qid = item["id"]
        q_text = item["query"]
        all_cands, retrieve_ms, total_rel = preloaded_candidates[qid]
        candidates = all_cands[: spec.candidate_top_k]
        rel_in_cands = sum(1 for ch in candidates if is_chunk_relevant(ch, item))

        effective_k = min(spec.final_top_k, len(candidates))
        base_top = candidates[:effective_k]
        base_flags = [is_chunk_relevant(ch, item) for ch in base_top]
        base_p5, base_r5, base_mrr, base_ndcg = compute_ranking_metrics(
            base_flags, total_rel, k=spec.final_top_k
        )

        res = await reranker.rerank(
            q_text,
            candidates,
            top_k=spec.final_top_k,
            threshold=None,
        )
        cur_rss = _get_process_rss_mb()
        if cur_rss > rss_peak_mb:
            rss_peak_mb = cur_rss

        ranked_top = res.all_ranked_chunks[: spec.final_top_k]
        ranked_scores = [float(ch.score) for ch in ranked_top]
        rr_flags = [is_chunk_relevant(ch, item) for ch in ranked_top]
        rr_p5, rr_r5, rr_mrr, rr_ndcg = compute_ranking_metrics(
            rr_flags, total_rel, k=spec.final_top_k
        )

        records.append(
            QueryEvalRecord(
                query_id=qid,
                category=item["category"],
                language=item["language"],
                domain=item.get("domain"),
                department=item.get("department"),
                query=q_text,
                expected_status=item["expected_status"],
                total_relevant_in_corpus=total_rel,
                relevant_in_top20=rel_in_cands,
                baseline_top5_ids=[ch.chunk_id for ch in base_top],
                baseline_top5_relevant_flags=base_flags,
                baseline_max_score=base_top[0].score if base_top else None,
                baseline_p_at_5=base_p5,
                baseline_r_at_5=base_r5,
                baseline_mrr=base_mrr,
                baseline_ndcg_at_5=base_ndcg,
                baseline_retrieve_ms=retrieve_ms,
                rerank_top5_ids=[ch.chunk_id for ch in ranked_top],
                rerank_top5_scores=[round(s, 4) for s in ranked_scores],
                rerank_top5_relevant_flags=rr_flags,
                rerank_max_score=round(res.max_score, 4)
                if res.max_score is not None
                else None,
                rerank_p_at_5=rr_p5,
                rerank_r_at_5=rr_r5,
                rerank_mrr=rr_mrr,
                rerank_ndcg_at_5=rr_ndcg,
                rerank_ms=res.rerank_ms,
                total_pipeline_ms=retrieve_ms + res.rerank_ms,
            )
        )

    await reranker.aclose()
    del reranker
    if shared_model is None:
        gc.collect()

    return _summarize_experiment(
        spec,
        records,
        load_ms=load_ms,
        rss_before_mb=rss_before_mb,
        rss_after_load_mb=rss_after_load_mb,
        rss_peak_mb=rss_peak_mb,
    )


def generate_latency_vs_quality_plot(
    experiments: Sequence[dict[str, Any]],
    output_path: Path,
) -> None:
    """Render a high-resolution latency vs retrieval-quality scatter plot PNG using Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1440, 840
    bg = (252, 253, 255)
    grid_color = (226, 232, 240)
    axis_color = (51, 65, 85)
    text_color = (15, 23, 42)
    sub_color = (71, 85, 105)

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    font_title: Any
    font_sub: Any
    font_axis: Any
    font_tick: Any
    font_label: Any
    try:
        font_title = ImageFont.truetype("arialbd.ttf", 25)
        font_sub = ImageFont.truetype("arial.ttf", 15)
        font_axis = ImageFont.truetype("arialbd.ttf", 15)
        font_tick = ImageFont.truetype("arial.ttf", 13)
        font_label = ImageFont.truetype("arialbd.ttf", 12)
    except Exception:
        font_title = ImageFont.load_default()
        font_sub = font_title
        font_axis = font_title
        font_tick = font_title
        font_label = font_title

    draw.text(
        (70, 26),
        "Smart Campus Task 3.8: CPU Reranking Latency vs. Retrieval Quality (MRR@5)",
        fill=text_color,
        font=font_title,
    )
    draw.text(
        (70, 58),
        "Real CPU neural inference on 36 bilingual queries (24 answerable: 15 EN, 9 AR; 12 out-of-scope). Log-scale X axis.",
        fill=sub_color,
        font=font_sub,
    )

    left, top, right, bottom = 115, 115, 1020, 720
    plot_w = right - left
    plot_h = bottom - top

    noop_exp = next((e for e in experiments if e["spec"]["backend"] is None), None)
    neural_exps = [e for e in experiments if e["spec"]["backend"] is not None]

    latencies = [max(10.0, e["latency_ms"]["rerank_mean_ms"]) for e in neural_exps]
    min_log_x = math.floor(math.log10(min(latencies) * 0.65))
    max_log_x = math.ceil(math.log10(max(latencies) * 1.4))
    if max_log_x <= min_log_x:
        max_log_x = min_log_x + 1

    min_y, max_y = 0.25, 0.90

    def x_px(ms: float) -> int:
        lv = math.log10(max(10.0, ms))
        frac = (lv - min_log_x) / float(max_log_x - min_log_x)
        return int(left + frac * plot_w)

    def y_px(mrr: float) -> int:
        frac = (mrr - min_y) / float(max_y - min_y)
        return int(bottom - frac * plot_h)

    # Y grid
    for step_idx in range(0, 14):
        val = min_y + step_idx * 0.05
        if val > max_y + 1e-6:
            break
        yy = y_px(val)
        draw.line([(left, yy), (right, yy)], fill=grid_color, width=1)
        draw.text((left - 48, yy - 7), f"{val:.2f}", fill=sub_color, font=font_tick)

    # X grid
    for tick in (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000):
        if 10**min_log_x <= tick <= 10**max_log_x:
            xx = x_px(float(tick))
            draw.line([(xx, top), (xx, bottom)], fill=grid_color, width=1)
            lbl = f"{tick / 1000:.0f}s" if tick >= 1000 else f"{tick}ms"
            draw.text((xx - 15, bottom + 12), lbl, fill=sub_color, font=font_tick)

    draw.rectangle([left, top, right, bottom], outline=axis_color, width=2)
    draw.text(
        (left + plot_w // 2 - 190, bottom + 48),
        "Mean Reranking Latency per Query (ms, log scale) -> Lower is Faster",
        fill=axis_color,
        font=font_axis,
    )
    draw.text((22, top + plot_h // 2 - 12), "MRR@5", fill=axis_color, font=font_axis)

    if noop_exp is not None:
        base_mrr = noop_exp["quality"]["all_answerable"]["mrr_at_5"]
        by = y_px(base_mrr)
        for seg_x in range(left, right, 18):
            draw.line(
                [(seg_x, by), (min(seg_x + 10, right), by)],
                fill=(148, 163, 184),
                width=2,
            )
        draw.text(
            (left + 12, by - 20),
            f"Reranking Disabled Baseline (NoOp Top-5): MRR@5 = {base_mrr:.4f}",
            fill=(100, 116, 139),
            font=font_label,
        )

    palette = {
        "bge_fp32": (220, 38, 38),
        "bge_int8": (234, 88, 12),
        "onnx_int8": (5, 150, 105),
    }

    def pick_color(exp: dict[str, Any]) -> tuple[int, int, int]:
        spec = exp["spec"]
        if spec["backend"] == "onnx":
            return palette["onnx_int8"]
        if spec["quantization"] == "int8":
            return palette["bge_int8"]
        return palette["bge_fp32"]

    used_boxes: list[tuple[int, int, int, int]] = []
    for exp in neural_exps:
        ms = exp["latency_ms"]["rerank_mean_ms"]
        mrr = exp["quality"]["all_answerable"]["mrr_at_5"]
        color = pick_color(exp)
        cx, cy = x_px(ms), y_px(mrr)
        r = 8
        draw.ellipse(
            [cx - r, cy - r, cx + r, cy + r],
            fill=color,
            outline=(255, 255, 255),
            width=2,
        )
        ms_lbl = f"{ms / 1000:.2f}s" if ms >= 1000 else f"{ms:.0f}ms"
        tag = f"{exp['spec']['exp_id']} ({ms_lbl}, {mrr:.3f})"

        offsets = [
            (12, -18),
            (12, 8),
            (-175, -18),
            (-175, 8),
            (12, -36),
            (12, 24),
            (-175, -36),
        ]
        chosen_x, chosen_y = cx + 12, cy - 18
        for ox, oy in offsets:
            tx = max(left + 4, min(right - 180, cx + ox))
            ty = max(top + 4, min(bottom - 20, cy + oy))
            box = (tx, ty, tx + 180, ty + 18)
            if not any(
                not (b[2] < box[0] or b[0] > box[2] or b[3] < box[1] or b[1] > box[3])
                for b in used_boxes
            ):
                chosen_x, chosen_y = tx, ty
                used_boxes.append(box)
                break
        draw.text((chosen_x, chosen_y), tag, fill=color, font=font_label)

    # Legend panel
    leg_x = 1050
    leg_y = 120
    draw.text((leg_x, leg_y), "Inference Families", fill=text_color, font=font_axis)
    leg_y += 28
    for name, color in (
        ("BGE-M3 PyTorch FP32", palette["bge_fp32"]),
        ("BGE-M3 PyTorch INT8", palette["bge_int8"]),
        ("ONNX Runtime INT8 (mMiniLM)", palette["onnx_int8"]),
    ):
        draw.ellipse([leg_x, leg_y + 2, leg_x + 12, leg_y + 14], fill=color)
        draw.text((leg_x + 20, leg_y), name, fill=text_color, font=font_tick)
        leg_y += 24

    leg_y += 14
    draw.line([(leg_x, leg_y), (width - 24, leg_y)], fill=grid_color, width=1)
    leg_y += 14
    draw.text((leg_x, leg_y), "Benchmarked Configurations", fill=text_color, font=font_axis)
    leg_y += 24
    for exp in neural_exps:
        spec = exp["spec"]
        lbl = f"{spec['exp_id']}: {spec['label']}"
        if len(lbl) > 48:
            lbl = lbl[:47] + "..."
        draw.text((leg_x, leg_y), lbl, fill=sub_color, font=font_tick)
        leg_y += 20

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")


def generate_threshold_calibration_plot(
    experiment: dict[str, Any],
    output_path: Path,
) -> None:
    """Render a Threshold vs FAR / FRR / Decision Accuracy calibration chart PNG."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1320, 760
    bg = (252, 253, 255)
    grid_color = (226, 232, 240)
    axis_color = (51, 65, 85)
    text_color = (15, 23, 42)
    sub_color = (71, 85, 105)

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    font_title: Any
    font_sub: Any
    font_axis: Any
    font_tick: Any
    font_label: Any
    try:
        font_title = ImageFont.truetype("arialbd.ttf", 24)
        font_sub = ImageFont.truetype("arial.ttf", 15)
        font_axis = ImageFont.truetype("arialbd.ttf", 15)
        font_tick = ImageFont.truetype("arial.ttf", 13)
        font_label = ImageFont.truetype("arialbd.ttf", 13)
    except Exception:
        font_title = ImageFont.load_default()
        font_sub = font_title
        font_axis = font_title
        font_tick = font_title
        font_label = font_title

    spec = experiment["spec"]
    best = experiment["recommended_threshold"]
    sd = experiment["score_distribution"]
    sweep = experiment.get("threshold_sweep", [])

    draw.text(
        (70, 26),
        f"Threshold Calibration Curve: {spec['label']}",
        fill=text_color,
        font=font_title,
    )
    draw.text(
        (70, 58),
        f"Raw cross-encoder logits (not probabilities). Relevant min={sd['answerable_min']}, Irrelevant max={sd['irrelevant_max']} | Selected={best['threshold']}",
        fill=sub_color,
        font=font_sub,
    )

    left, top, right, bottom = 115, 115, 1240, 620
    plot_w = right - left
    plot_h = bottom - top

    if not sweep:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(output_path), format="PNG")
        return

    min_x = min(row["threshold"] for row in sweep)
    max_x = max(row["threshold"] for row in sweep)
    if max_x <= min_x:
        max_x = min_x + 1.0

    def x_px(val: float) -> int:
        return int(left + ((val - min_x) / (max_x - min_x)) * plot_w)

    def y_px(rate: float) -> int:
        return int(bottom - max(0.0, min(1.0, rate)) * plot_h)

    # Grid Y (0%..100%)
    for pct in range(0, 101, 10):
        yy = y_px(pct / 100.0)
        draw.line([(left, yy), (right, yy)], fill=grid_color, width=1)
        draw.text((left - 48, yy - 7), f"{pct}%", fill=sub_color, font=font_tick)

    # Grid X
    cur_t = math.ceil(min_x)
    while cur_t <= max_x:
        xx = x_px(float(cur_t))
        draw.line([(xx, top), (xx, bottom)], fill=grid_color, width=1)
        draw.text((xx - 14, bottom + 12), f"{cur_t:+.0f}", fill=sub_color, font=font_tick)
        cur_t += 1

    draw.rectangle([left, top, right, bottom], outline=axis_color, width=2)
    draw.text(
        (left + plot_w // 2 - 145, bottom + 48),
        "Raw Relevance Logit Threshold (RERANKER_THRESHOLD)",
        fill=axis_color,
        font=font_axis,
    )
    draw.text((10, top - 28), "Rate (%)", fill=axis_color, font=font_axis)

    # Plot curves: FAR (red), FRR (orange), Overall Decision Accuracy (emerald)
    far_pts = [(x_px(r["threshold"]), y_px(r["false_acceptance_rate"])) for r in sweep]
    frr_pts = [(x_px(r["threshold"]), y_px(r["false_rejection_rate"])) for r in sweep]
    acc_pts = [(x_px(r["threshold"]), y_px(r["overall_decision_accuracy"])) for r in sweep]

    for pts, color in (
        (far_pts, (220, 38, 38)),
        (frr_pts, (234, 88, 12)),
        (acc_pts, (5, 150, 105)),
    ):
        if len(pts) >= 2:
            draw.line(pts, fill=color, width=3)
        for px, py in pts:
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=color)

    # Highlight selected threshold vertical line
    sel_x = x_px(best["threshold"])
    for seg_y in range(top, bottom, 14):
        draw.line([(sel_x, seg_y), (sel_x, min(seg_y + 8, bottom))], fill=(37, 99, 235), width=3)
    draw.text(
        (min(right - 260, sel_x + 10), top + 14),
        f"Selected = {best['threshold']} (Acc={best['overall_decision_accuracy']*100:.1f}%, FAR={best['false_acceptance_rate']*100:.1f}%, FRR={best['false_rejection_rate']*100:.1f}%)",
        fill=(37, 99, 235),
        font=font_label,
    )

    # Legend at bottom (2x2 clean layout to guarantee zero text overlap)
    leg_y = bottom + 82
    items = [
        ("Overall Decision Accuracy (higher is better)", (5, 150, 105), left, leg_y),
        ("False Acceptance Rate - FAR (lower is better)", (220, 38, 38), left + 430, leg_y),
        ("False Rejection Rate - FRR (lower is better)", (234, 88, 12), left, leg_y + 24),
        ("Selected Calibrated Threshold", (37, 99, 235), left + 430, leg_y + 24),
    ]
    for label, color, lx, ly in items:
        draw.rectangle([lx, ly + 3, lx + 16, ly + 13], fill=color)
        draw.text((lx + 24, ly), label, fill=text_color, font=font_tick)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")


def run_micro_ablations(
    model_name: str,
    *,
    backend: RerankerBackend,
    quantization: RerankerQuantization,
    onnx_file: str | None,
    sample_query: str,
    sample_chunks: list[RetrievedChunk],
) -> dict[str, Any]:
    """Benchmark CPU threads, batch sizes, and input lengths on a real query."""
    pairs10 = [(sample_query, ch.content) for ch in sample_chunks[:10]]
    pairs5 = pairs10[:5]
    results: dict[str, Any] = {
        "model": model_name,
        "backend": backend,
        "quantization": quantization,
        "cpu_threads_top5": [],
        "batch_sizes_top10": [],
        "max_lengths_top5": [],
    }

    enc = _load_default_cross_encoder(
        model_name,
        384,
        backend=backend,
        quantization=quantization,
        cpu_threads=8,
        onnx_file=onnx_file,
        local_files_only=True,
    )
    enc.predict(pairs5[:2], batch_size=2)

    # 1. CPU thread sweep (Top 5, L=384, bs=5)
    for threads in (2, 4, 6, 8, 10, 12):
        if backend == "onnx":
            sub_enc = _load_default_cross_encoder(
                model_name,
                384,
                backend=backend,
                quantization=quantization,
                cpu_threads=threads,
                onnx_file=onnx_file,
                local_files_only=True,
            )
            sub_enc.predict(pairs5[:2], batch_size=2)
            t0 = time.perf_counter()
            sub_enc.predict(pairs5, batch_size=5)
            ms = (time.perf_counter() - t0) * 1000.0
            del sub_enc
        else:
            if hasattr(enc, "_cpu_threads"):
                enc._cpu_threads = threads
            t0 = time.perf_counter()
            enc.predict(pairs5, batch_size=5)
            ms = (time.perf_counter() - t0) * 1000.0
        results["cpu_threads_top5"].append({"threads": threads, "ms": round(ms, 2)})

    best_threads = min(results["cpu_threads_top5"], key=lambda r: r["ms"])["threads"]
    results["best_threads"] = best_threads

    if backend == "onnx":
        del enc
        gc.collect()
        enc = _load_default_cross_encoder(
            model_name,
            384,
            backend=backend,
            quantization=quantization,
            cpu_threads=best_threads,
            onnx_file=onnx_file,
            local_files_only=True,
        )
        enc.predict(pairs5[:2], batch_size=2)
    elif hasattr(enc, "_cpu_threads"):
        enc._cpu_threads = best_threads

    # 2. Batch size sweep (Top 10, L=384, best_threads)
    for bs in (1, 3, 5, 10):
        t0 = time.perf_counter()
        enc.predict(pairs10, batch_size=bs)
        ms = (time.perf_counter() - t0) * 1000.0
        results["batch_sizes_top10"].append({"batch_size": bs, "ms": round(ms, 2)})

    # 3. Max length sweep (Top 5, bs=5, best_threads)
    for ml in (256, 384, 512):
        if hasattr(enc, "_max_length"):
            enc._max_length = ml
        t0 = time.perf_counter()
        enc.predict(pairs5, batch_size=5)
        ms = (time.perf_counter() - t0) * 1000.0
        results["max_lengths_top5"].append({"max_length": ml, "ms": round(ms, 2)})

    del enc
    gc.collect()
    return results


async def run_benchmark_suite(
    *,
    dataset_path: Path = DEFAULT_DATASET_PATH,
    output_path: Path = Path("backend/data/reranker_optimization_results.json"),
    latency_plot_path: Path = Path("docs/reranker_latency_vs_quality.png"),
    threshold_plot_path: Path = Path("docs/reranker_threshold_calibration.png"),
    bge_threads: int = 8,
    onnx_threads: int = 10,
    include_fp32: bool = True,
    include_int8: bool = True,
    include_onnx: bool = True,
    run_ablations: bool = True,
) -> dict[str, Any]:
    """Execute the full Task 3.8 benchmark suite with checkpointing after every experiment."""
    queries: list[dict[str, Any]] = json.loads(dataset_path.read_text(encoding="utf-8"))
    entries = load_corpus_from_ingest_dirs()
    retriever = CorpusCandidateRetriever(entries)

    preloaded: dict[str, tuple[list[RetrievedChunk], float, int]] = {}
    for item in queries:
        domain = item.get("domain")
        dept = item.get("department")
        filtered = [
            e.chunk
            for e in entries
            if (domain is None or e.chunk.domain == domain)
            and (dept is None or e.chunk.department is None or e.chunk.department == dept)
        ]
        total_rel = sum(1 for ch in filtered if is_chunk_relevant(ch, item))
        cands20, ret_ms = retriever.search_top_k(
            item["query"], domain=domain, department=dept, top_k=20
        )
        preloaded[item["id"]] = (cands20, ret_ms, total_rel)

    corpus_count = len(entries)
    # Free Stage-1 lexical index (char n-grams + tokenizer) before loading large cross-encoders
    del retriever
    del entries
    gc.collect()

    summary: dict[str, Any] = {
        "corpus_chunks": corpus_count,
        "dataset_queries": len(queries),
        "ablations": {},
        "experiments": [],
    }

    def _checkpoint() -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _log_exp(res: dict[str, Any]) -> None:
        s = res["spec"]
        qa = res["quality"]["all_answerable"]
        qar = res["quality"]["arabic_answerable"]
        qen = res["quality"]["english_answerable"]
        lat = res["latency_ms"]
        th = res["recommended_threshold"]
        print(
            f"  => {s['exp_id']:12s} | Mean={lat['rerank_mean_ms']:7.1f}ms (P50={lat['rerank_p50_ms']:7.1f}ms, P95={lat['rerank_p95_ms']:7.1f}ms) | "
            f"H1={qa['hit_at_1']*100:4.1f}% H5={qa['hit_at_5']*100:4.1f}% MRR={qa['mrr_at_5']:.4f} | "
            f"AR={qar['mrr_at_5']:.4f} EN={qen['mrr_at_5']:.4f} | "
            f"Th={th['threshold']:+5.2f} FAR={th['false_acceptance_rate']*100:4.1f}% FRR={th['false_rejection_rate']*100:4.1f}%",
            flush=True,
        )

    # 1. Baseline: Reranking Disabled (NoOp Top 5)
    print("[benchmark] Running NoOp (Reranking Disabled, Top 5)...", flush=True)
    noop_res = await evaluate_experiment(
        ExperimentSpec("Disabled", "Reranking Disabled (Dense/Lexical Top-5)", "none", None, "none", 5, 5),
        queries=queries,
        preloaded_candidates=preloaded,
    )
    _log_exp(noop_res)
    summary["experiments"].append(noop_res)
    _checkpoint()

    # 2. Micro-ablations on BGE-M3 INT8 and ONNX INT8
    if run_ablations and queries:
        sample_q = queries[0]["query"]
        sample_chunks = preloaded[queries[0]["id"]][0]
        if include_int8:
            print("[benchmark] Running BGE-M3 INT8 micro-ablations (threads, batch, length)...", flush=True)
            bge_abl = run_micro_ablations(
                "BAAI/bge-reranker-v2-m3",
                backend="pytorch",
                quantization="int8",
                onnx_file=None,
                sample_query=sample_q,
                sample_chunks=sample_chunks,
            )
            summary["ablations"]["bge_int8"] = bge_abl
            bge_threads = int(bge_abl["best_threads"])
            print(f"  -> BGE-M3 INT8 ablations done (best_threads={bge_threads})", flush=True)
            _checkpoint()
        if include_onnx:
            print("[benchmark] Running ONNX INT8 micro-ablations (threads, batch, length)...", flush=True)
            onnx_abl = run_micro_ablations(
                "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1",
                backend="onnx",
                quantization="int8",
                onnx_file="onnx/model_quint8_avx2.onnx",
                sample_query=sample_q,
                sample_chunks=sample_chunks,
            )
            summary["ablations"]["mmarco_onnx_int8"] = onnx_abl
            onnx_threads = int(onnx_abl["best_threads"])
            print(f"  -> ONNX INT8 ablations done (best_threads={onnx_threads})", flush=True)
            _checkpoint()

    bge = "BAAI/bge-reranker-v2-m3"
    mmarco = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"

    # 3. ONNX Runtime INT8 (fast reference + Top 3 / 5 / 10 / 20)
    if include_onnx:
        gc.collect()
        rss_b = _get_process_rss_mb()
        t0 = time.perf_counter()
        onnx_model = _load_default_cross_encoder(
            mmarco, 512, backend="onnx", quantization="int8",
            cpu_threads=onnx_threads, onnx_file="onnx/model_quint8_avx2.onnx", local_files_only=True,
        )
        onnx_load_ms = (time.perf_counter() - t0) * 1000.0
        rss_a = _get_process_rss_mb()
        first_c = preloaded[queries[0]["id"]][0][:2]
        onnx_model.predict([(queries[0]["query"], c.content) for c in first_c], batch_size=2)

        onnx_specs = [
            ExperimentSpec("ONNX_K3", "ONNX INT8 mMiniLM (Top-3, L=512)", mmarco, "onnx", "int8", 3, 3, 512, 3, onnx_threads, "onnx/model_quint8_avx2.onnx"),
            ExperimentSpec("ONNX_K5", "ONNX INT8 mMiniLM (Top-5, L=512)", mmarco, "onnx", "int8", 5, 5, 512, 5, onnx_threads, "onnx/model_quint8_avx2.onnx"),
            ExperimentSpec("ONNX_K10", "ONNX INT8 mMiniLM (Top-10, L=512)", mmarco, "onnx", "int8", 10, 5, 512, 5, onnx_threads, "onnx/model_quint8_avx2.onnx"),
            ExperimentSpec("ONNX_K20", "ONNX INT8 mMiniLM (Top-20, L=512)", mmarco, "onnx", "int8", 20, 5, 512, 10, onnx_threads, "onnx/model_quint8_avx2.onnx"),
        ]
        for spec in onnx_specs:
            print(f"[benchmark] Running {spec.exp_id}: {spec.label}...", flush=True)
            res = await evaluate_experiment(
                spec, queries=queries, preloaded_candidates=preloaded,
                shared_model=onnx_model, shared_load_ms=onnx_load_ms,
                shared_rss_before=rss_b, shared_rss_after=rss_a,
            )
            _log_exp(res)
            summary["experiments"].append(res)
            _checkpoint()
        del onnx_model
        gc.collect()

    # 4. BGE-M3 PyTorch INT8 (Top 3 / 5 / 10 + Input Length 256 / 384 / 512)
    if include_int8:
        gc.collect()
        rss_b = _get_process_rss_mb()
        t0 = time.perf_counter()
        int8_model = _load_default_cross_encoder(
            bge, 512, backend="pytorch", quantization="int8",
            cpu_threads=bge_threads, local_files_only=True,
        )
        int8_load_ms = (time.perf_counter() - t0) * 1000.0
        rss_a = _get_process_rss_mb()
        first_c = preloaded[queries[0]["id"]][0][:2]
        int8_model.predict([(queries[0]["query"], c.content) for c in first_c], batch_size=2)

        int8_specs = [
            ExperimentSpec("INT8_K3", f"BGE-M3 INT8 (Top-3, L=512, T={bge_threads})", bge, "pytorch", "int8", 3, 3, 512, 3, bge_threads),
            ExperimentSpec("INT8_K5", f"BGE-M3 INT8 (Top-5, L=512, T={bge_threads})", bge, "pytorch", "int8", 5, 5, 512, 5, bge_threads),
            ExperimentSpec("INT8_K5_L384", f"BGE-M3 INT8 (Top-5, L=384, T={bge_threads})", bge, "pytorch", "int8", 5, 5, 384, 5, bge_threads),
            ExperimentSpec("INT8_K5_L256", f"BGE-M3 INT8 (Top-5, L=256, T={bge_threads})", bge, "pytorch", "int8", 5, 5, 256, 5, bge_threads),
            ExperimentSpec("INT8_K10_L256", f"BGE-M3 INT8 (Top-10, L=256, T={bge_threads})", bge, "pytorch", "int8", 10, 5, 256, 5, bge_threads),
            ExperimentSpec("INT8_K10", f"BGE-M3 INT8 (Top-10, L=512, T={bge_threads})", bge, "pytorch", "int8", 10, 5, 512, 5, bge_threads),
        ]
        for spec in int8_specs:
            print(f"[benchmark] Running {spec.exp_id}: {spec.label}...", flush=True)
            res = await evaluate_experiment(
                spec, queries=queries, preloaded_candidates=preloaded,
                shared_model=int8_model, shared_load_ms=int8_load_ms,
                shared_rss_before=rss_b, shared_rss_after=rss_a,
            )
            _log_exp(res)
            summary["experiments"].append(res)
            _checkpoint()
        del int8_model
        gc.collect()

    # 5. BGE-M3 PyTorch FP32 (Top 3 / 5 / 10)
    if include_fp32:
        gc.collect()
        rss_b = _get_process_rss_mb()
        t0 = time.perf_counter()
        fp32_model = _load_default_cross_encoder(
            bge, 512, backend="pytorch", quantization="none",
            cpu_threads=bge_threads, local_files_only=True,
        )
        fp32_load_ms = (time.perf_counter() - t0) * 1000.0
        rss_a = _get_process_rss_mb()
        first_c = preloaded[queries[0]["id"]][0][:2]
        fp32_model.predict([(queries[0]["query"], c.content) for c in first_c], batch_size=2)

        fp32_specs = [
            ExperimentSpec("FP32_K3", f"BGE-M3 FP32 (Top-3, L=512, T={bge_threads})", bge, "pytorch", "none", 3, 3, 512, 3, bge_threads),
            ExperimentSpec("FP32_K5", f"BGE-M3 FP32 (Top-5, L=512, T={bge_threads})", bge, "pytorch", "none", 5, 5, 512, 5, bge_threads),
            ExperimentSpec("FP32_K10", f"BGE-M3 FP32 (Top-10, L=512, T={bge_threads})", bge, "pytorch", "none", 10, 5, 512, 5, bge_threads),
        ]
        for spec in fp32_specs:
            print(f"[benchmark] Running {spec.exp_id}: {spec.label}...", flush=True)
            res = await evaluate_experiment(
                spec, queries=queries, preloaded_candidates=preloaded,
                shared_model=fp32_model, shared_load_ms=fp32_load_ms,
                shared_rss_before=rss_b, shared_rss_after=rss_a,
            )
            _log_exp(res)
            summary["experiments"].append(res)
            _checkpoint()
        del fp32_model
        gc.collect()

    generate_latency_vs_quality_plot(summary["experiments"], latency_plot_path)
    # Generate threshold calibration plot for the best BGE-M3 INT8 Top-10 or ONNX Top-20 config
    target_exp = next(
        (e for e in summary["experiments"] if e["spec"]["exp_id"] == "INT8_K10"),
        summary["experiments"][-1],
    )
    generate_threshold_calibration_plot(target_exp, threshold_plot_path)
    print(
        f"[benchmark] Saved JSON to {output_path}, plots to {latency_plot_path} & {threshold_plot_path}",
        flush=True,
    )
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Task 3.8 Reranking Benchmark Suite")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("backend/data/reranker_optimization_results.json"),
    )
    parser.add_argument(
        "--latency-plot",
        type=Path,
        default=Path("docs/reranker_latency_vs_quality.png"),
    )
    parser.add_argument(
        "--threshold-plot",
        type=Path,
        default=Path("docs/reranker_threshold_calibration.png"),
    )
    parser.add_argument("--skip-fp32", action="store_true")
    parser.add_argument("--skip-int8", action="store_true")
    parser.add_argument("--skip-onnx", action="store_true")
    parser.add_argument("--skip-ablations", action="store_true")
    args = parser.parse_args(argv)

    asyncio.run(
        run_benchmark_suite(
            dataset_path=args.dataset,
            output_path=args.output,
            latency_plot_path=args.latency_plot,
            threshold_plot_path=args.threshold_plot,
            include_fp32=not args.skip_fp32,
            include_int8=not args.skip_int8,
            include_onnx=not args.skip_onnx,
            run_ablations=not args.skip_ablations,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
