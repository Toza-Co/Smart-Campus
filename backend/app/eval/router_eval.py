"""Evaluation harness for Task 3.4 Intent Classification and Query Router.

Usage (from ``backend/`` or repo root with ``PYTHONPATH=backend``)::

    python -m app.eval.router_eval --labeled backend/tests/data/router_labeled.jsonl
    python -m app.eval.router_eval --labeled backend/tests/data/router_labeled.jsonl --split dev --cache .router_eval_cache.json
    python -m app.eval.router_eval --labeled backend/tests/data/router_labeled.jsonl --split test --cache .router_eval_cache.json

Features:
- Evaluates the keyword pre-check layer (coverage and precision).
- If a live OpenAI-compatible endpoint is configured (``LLM_BASE_URL`` +
  ``LLM_PROVIDER=openai_compatible`` or ``LLM_MODEL`` / ``LLM_API_KEY`` env
  vars) and reachable, evaluates the LLM router with low concurrency (<= 4) and
  optional local JSON response caching.
- If no live endpoint is configured or reachable, clearly reports that live LLM
  accuracy was NOT measured and outputs the keyword layer evaluation plus the
  exact command to run with a Google Colab endpoint.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from pydantic import SecretStr

from app.core.config import settings
from app.llm.base import ChatMessage, LLMClient
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.retry import RetryPolicy
from app.prompts.router_v1 import ROUTER_PROMPT_VERSION
from app.services.router.keywords import KeywordEvalReport, evaluate_keyword_layer
from app.services.router.llm_router import LLMIntentRouter
from app.services.router.types import Intent, RouteAction, RoutingDecision

INTENT_ORDER: Tuple[str, ...] = (
    Intent.ADVISING.value,
    Intent.INTERNSHIPS.value,
    Intent.TRANSCRIPT.value,
    Intent.GENERAL.value,
    Intent.OUT_OF_SCOPE.value,
)
LANGUAGE_ORDER: Tuple[str, ...] = ("ar", "en", "mixed")
SWEEP_THRESHOLDS: Tuple[float, ...] = (0.50, 0.60, 0.70, 0.75, 0.80, 0.85, 0.90)


@dataclass(frozen=True)
class EvalPrediction:
    """Single item evaluation record."""

    item_id: str
    text: str
    language: str
    split: str
    clear: bool
    expected_label: str
    expected_action: str
    predicted_intent: Optional[str]
    predicted_action: str
    confidence: float
    method: str
    reason: str
    latency_ms: float


class CachedLLMClient:
    """Wrapper around :class:`LLMClient` that caches ``complete()`` calls on disk."""

    def __init__(self, inner: LLMClient, cache_path: Optional[Path]) -> None:
        self._inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self._cache_path = cache_path
        self._cache: Dict[str, str] = {}
        if cache_path is not None and cache_path.exists():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._cache = {str(k): str(v) for k, v in loaded.items()}
            except Exception:
                self._cache = {}

    def _key(self, messages: Sequence[ChatMessage], system: Optional[str]) -> str:
        payload = json.dumps(
            {
                "model": self.model,
                "prompt_version": ROUTER_PROMPT_VERSION,
                "system": system or "",
                "messages": [{"role": m.role, "content": m.content} for m in messages],
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def save_cache(self) -> None:
        if self._cache_path is not None:
            self._cache_path.write_text(
                json.dumps(self._cache, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        system: Optional[str] = None,
        *,
        json_mode: bool = False,
    ) -> str:
        key = self._key(messages, system)
        if key in self._cache:
            return self._cache[key]
        reply = await self._inner.complete(messages, system=system, json_mode=json_mode)
        self._cache[key] = reply
        return reply

    def stream(
        self, messages: Sequence[ChatMessage], system: Optional[str] = None
    ) -> Any:
        return self._inner.stream(messages, system=system)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    lower = int(k)
    upper = min(lower + 1, len(sorted_vals) - 1)
    weight = k - lower
    return (
        float(sorted_vals[lower]) * (1.0 - weight) + float(sorted_vals[upper]) * weight
    )


def load_labeled_items(path: Path, split: str = "all") -> List[Dict[str, Any]]:
    """Load and filter labeled items from ``router_labeled.jsonl``."""
    items: List[Dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if split != "all" and obj.get("split") != split:
            continue
        items.append(obj)
    return items


def _resolve_live_llm_config() -> Optional[Tuple[str, str, str]]:
    """Return ``(base_url, api_key, model)`` if a real endpoint is configured in env."""
    env_base_url = os.environ.get("LLM_BASE_URL", "").strip()
    env_api_key = os.environ.get("LLM_API_KEY", "").strip()
    env_model = (
        os.environ.get("LLM_MODEL", "").strip()
        or os.environ.get("DEFAULT_LLM_MODEL", "").strip()
    )
    env_provider = os.environ.get("LLM_PROVIDER", "").strip().lower()

    if env_base_url and (
        env_provider == "openai_compatible" or env_model or env_api_key
    ):
        model = env_model or settings.DEFAULT_LLM_MODEL
        return (env_base_url, env_api_key, model)

    if settings.LLM_PROVIDER == "openai_compatible":
        return (
            settings.LLM_BASE_URL,
            settings.LLM_API_KEY.get_secret_value(),
            env_model or settings.DEFAULT_LLM_MODEL,
        )
    return None


async def _probe_live_client(client: OpenAICompatibleClient) -> Tuple[bool, str]:
    """Send a tiny JSON probe to verify the live endpoint is reachable."""
    try:
        await asyncio.wait_for(
            client.complete(
                [
                    ChatMessage(
                        role="user",
                        content='Respond with JSON only: {"intent": "general", "confidence": 0.99}',
                    )
                ],
                system="Return only a JSON object.",
                json_mode=True,
            ),
            timeout=6.0,
        )
        return True, "ok"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


async def evaluate_with_router(
    router: LLMIntentRouter,
    items: Sequence[Mapping[str, Any]],
    *,
    concurrency: int = 4,
) -> List[EvalPrediction]:
    """Run ``router.route`` across ``items`` with bounded concurrency (<= 4)."""
    sem = asyncio.Semaphore(max(1, min(concurrency, 4)))

    async def _run_one(item: Mapping[str, Any]) -> EvalPrediction:
        raw_history = item.get("history") or []
        history: List[ChatMessage] = []
        if isinstance(raw_history, list):
            for turn in raw_history:
                if isinstance(turn, dict) and turn.get("role") in ("user", "assistant"):
                    content = str(turn.get("content", "")).strip()
                    if content:
                        history.append(ChatMessage(role=turn["role"], content=content))

        async with sem:
            t0 = time.perf_counter()
            decision: RoutingDecision = await router.route(
                str(item["text"]),
                hint_domain=None,
                history=history,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

        pred_intent = (
            decision.intent.value
            if isinstance(decision.intent, Intent)
            else (str(decision.intent) if decision.intent is not None else None)
        )
        return EvalPrediction(
            item_id=str(item["id"]),
            text=str(item["text"]),
            language=str(item["language"]),
            split=str(item["split"]),
            clear=bool(item["clear"]),
            expected_label=str(item["label"]),
            expected_action=str(item["expected_action"]),
            predicted_intent=pred_intent,
            predicted_action=decision.action.value,
            confidence=decision.confidence,
            method=decision.method,
            reason=decision.reason,
            latency_ms=elapsed_ms,
        )

    return list(await asyncio.gather(*(_run_one(item) for item in items)))


def compute_metrics(predictions: Sequence[EvalPrediction]) -> Dict[str, Any]:
    """Compute overall/per-language accuracy, P/R, confusion matrix, clarify rates, and threshold sweep."""
    clear_preds = [p for p in predictions if p.clear]
    amb_preds = [p for p in predictions if not p.clear]

    def _is_clear_correct(p: EvalPrediction) -> bool:
        return (
            p.predicted_action != RouteAction.CLARIFY.value
            and p.predicted_intent == p.expected_label
        )

    clear_total = len(clear_preds)
    clear_correct = sum(1 for p in clear_preds if _is_clear_correct(p))
    overall_acc = (clear_correct / clear_total) if clear_total else 0.0

    per_lang_acc: Dict[str, Dict[str, float | int]] = {}
    for lang in LANGUAGE_ORDER:
        sub = [p for p in clear_preds if p.language == lang]
        sub_corr = sum(1 for p in sub if _is_clear_correct(p))
        per_lang_acc[lang] = {
            "total": len(sub),
            "correct": sub_corr,
            "accuracy": (sub_corr / len(sub)) if sub else 0.0,
        }

    # False clarification rate on clear cases & clarification rate on ambiguous cases
    false_clarify_count = sum(
        1 for p in clear_preds if p.predicted_action == RouteAction.CLARIFY.value
    )
    false_clarify_rate = (false_clarify_count / clear_total) if clear_total else 0.0

    amb_total = len(amb_preds)
    amb_clarified_count = sum(
        1 for p in amb_preds if p.predicted_action == RouteAction.CLARIFY.value
    )
    amb_clarify_rate = (amb_clarified_count / amb_total) if amb_total else 0.0

    # Per-intent precision, recall, and confusion matrix on clear cases
    # Columns: advising, internships, transcript, general, out_of_scope, clarify
    matrix_cols = (*INTENT_ORDER, "clarify")
    confusion: Dict[str, Dict[str, int]] = {
        true_lbl: {col: 0 for col in matrix_cols} for true_lbl in INTENT_ORDER
    }
    for p in clear_preds:
        col = (
            "clarify"
            if p.predicted_action == RouteAction.CLARIFY.value
            or p.predicted_intent is None
            else p.predicted_intent
        )
        if p.expected_label in confusion and col in confusion[p.expected_label]:
            confusion[p.expected_label][col] += 1

    per_intent: Dict[str, Dict[str, float | int]] = {}
    for intent_name in INTENT_ORDER:
        tp = confusion[intent_name][intent_name]
        fn = sum(
            confusion[intent_name][col] for col in matrix_cols if col != intent_name
        )
        fp = sum(
            confusion[other][intent_name]
            for other in INTENT_ORDER
            if other != intent_name
        )
        prec = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
        rec = (tp / (tp + fn)) if (tp + fn) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_intent[intent_name] = {
            "support": tp + fn,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": prec,
            "recall": rec,
            "f1": f1,
        }

    # Threshold sweep (0.5 to 0.9) on clear cases
    sweep: List[Dict[str, float]] = []
    for thresh in SWEEP_THRESHOLDS:
        routed = [
            p
            for p in clear_preds
            if p.predicted_intent is not None and p.confidence >= thresh
        ]
        coverage = (len(routed) / clear_total) if clear_total else 0.0
        acc_on_routed = (
            sum(1 for p in routed if p.predicted_intent == p.expected_label)
            / len(routed)
            if routed
            else 0.0
        )
        end_to_end_acc = (
            sum(1 for p in routed if p.predicted_intent == p.expected_label)
            / clear_total
            if clear_total
            else 0.0
        )
        amb_clar = (
            sum(
                1
                for p in amb_preds
                if p.predicted_intent is None or p.confidence < thresh
            )
            / amb_total
            if amb_total
            else 0.0
        )
        sweep.append(
            {
                "threshold": thresh,
                "clear_coverage": coverage,
                "accuracy_on_routed": acc_on_routed,
                "clear_end_to_end_accuracy": end_to_end_acc,
                "ambiguous_clarify_rate": amb_clar,
            }
        )

    latencies = sorted(p.latency_ms for p in predictions)
    misclassified = [p for p in clear_preds if not _is_clear_correct(p)]

    return {
        "total_items": len(predictions),
        "clear_total": clear_total,
        "clear_correct": clear_correct,
        "overall_clear_accuracy": overall_acc,
        "per_language": per_lang_acc,
        "false_clarify_count": false_clarify_count,
        "false_clarify_rate": false_clarify_rate,
        "ambiguous_total": amb_total,
        "ambiguous_clarified_count": amb_clarified_count,
        "ambiguous_clarify_rate": amb_clarify_rate,
        "per_intent": per_intent,
        "confusion": confusion,
        "threshold_sweep": sweep,
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
        "latency_mean_ms": statistics.mean(latencies) if latencies else 0.0,
        "misclassified": misclassified,
    }


def format_report_text(
    *,
    split: str,
    items: Sequence[Mapping[str, Any]],
    kw_report: KeywordEvalReport,
    live_measured: bool,
    live_status_note: str,
    metrics: Optional[Dict[str, Any]],
) -> str:
    """Render a readable CLI and Markdown evaluation summary."""
    lines: List[str] = []
    lines.append(
        f"=== Router Evaluation (split={split!r}, total_items={len(items)}, "
        f"prompt_version={ROUTER_PROMPT_VERSION}) ==="
    )
    clear_cnt = sum(1 for i in items if i.get("clear"))
    amb_cnt = len(items) - clear_cnt
    by_lang = Counter(str(i.get("language")) for i in items if i.get("clear"))
    lines.append(
        f"Dataset breakdown: clear={clear_cnt} (ar={by_lang['ar']}, en={by_lang['en']}, "
        f"mixed={by_lang['mixed']}), ambiguous={amb_cnt}\n"
    )

    lines.append("--- Keyword Pre-Check Layer (ROUTER_KEYWORD_PRECHECK) ---")
    lines.append(
        f"  Decided  : {kw_report.decided_count}/{kw_report.total_messages} "
        f"(coverage={kw_report.coverage * 100:.1f}%)"
    )
    lines.append(
        f"  Correct  : {kw_report.correct_count}/{kw_report.decided_count} "
        f"(precision={kw_report.precision * 100:.1f}%)"
    )
    lines.append(
        f"  Deferred : ambiguous={kw_report.deferred_ambiguous_count}, "
        f"no_match={kw_report.deferred_no_match_count}\n"
    )

    if not live_measured or metrics is None:
        lines.append("--- Live LLM Router Accuracy ---")
        lines.append(f"  STATUS: NOT MEASURED ({live_status_note})")
        lines.append(
            "  To measure live accuracy against your Google Colab endpoint, run:\n"
            "    LLM_PROVIDER=openai_compatible \\\n"
            "    LLM_BASE_URL=https://<your-ngrok-url>/v1 \\\n"
            "    LLM_API_KEY=colab-local \\\n"
            "    LLM_MODEL=qwen2.5:7b-instruct \\\n"
            "    PYTHONPATH=backend python -m app.eval.router_eval "
            "--labeled backend/tests/data/router_labeled.jsonl --split dev "
            "--cache .router_eval_cache.json"
        )
        return "\n".join(lines)

    lines.append("--- Live LLM Router Results ---")
    lines.append(
        f"  Overall Clear Accuracy : {metrics['clear_correct']}/{metrics['clear_total']} "
        f"({metrics['overall_clear_accuracy'] * 100:.1f}%)"
    )
    for lang in LANGUAGE_ORDER:
        info = metrics["per_language"][lang]
        lines.append(
            f"  Language '{lang}'          : {info['correct']}/{info['total']} "
            f"({float(info['accuracy']) * 100:.1f}%)"
        )
    lines.append(
        f"  Ambiguous Clarify Rate : {metrics['ambiguous_clarified_count']}/{metrics['ambiguous_total']} "
        f"({metrics['ambiguous_clarify_rate'] * 100:.1f}%)"
    )
    lines.append(
        f"  False Clarify Rate     : {metrics['false_clarify_count']}/{metrics['clear_total']} "
        f"({metrics['false_clarify_rate'] * 100:.1f}%)"
    )
    lines.append(
        f"  Router Latency         : p50={metrics['latency_p50_ms']:.2f}ms "
        f"p95={metrics['latency_p95_ms']:.2f}ms mean={metrics['latency_mean_ms']:.2f}ms\n"
    )

    lines.append("--- Per-Intent Precision / Recall (Clear Cases) ---")
    for intent_name in INTENT_ORDER:
        pi = metrics["per_intent"][intent_name]
        lines.append(
            f"  {intent_name:<13} support={pi['support']:<2} "
            f"P={float(pi['precision']) * 100:5.1f}% "
            f"R={float(pi['recall']) * 100:5.1f}% "
            f"F1={float(pi['f1']) * 100:5.1f}%"
        )
    lines.append("")

    lines.append("--- Confusion Matrix (Rows=True Intent, Cols=Predicted) ---")
    cols = (*INTENT_ORDER, "clarify")
    header = f"{'True \\\\ Pred':<14} " + " ".join(f"{c:>12}" for c in cols)
    lines.append(header)
    for row_lbl in INTENT_ORDER:
        row_counts = " ".join(f"{metrics['confusion'][row_lbl][c]:>12}" for c in cols)
        lines.append(f"{row_lbl:<14} {row_counts}")
    lines.append("")

    lines.append("--- Confidence Threshold Sweep (0.50 .. 0.90) ---")
    for row in metrics["threshold_sweep"]:
        lines.append(
            f"  threshold={row['threshold']:.2f} | "
            f"clear_cov={row['clear_coverage'] * 100:5.1f}% | "
            f"routed_acc={row['accuracy_on_routed'] * 100:5.1f}% | "
            f"e2e_acc={row['clear_end_to_end_accuracy'] * 100:5.1f}% | "
            f"amb_clarify={row['ambiguous_clarify_rate'] * 100:5.1f}%"
        )
    lines.append("")

    misclassified: Sequence[EvalPrediction] = metrics["misclassified"]
    lines.append(f"--- Misclassified Clear Messages ({len(misclassified)}) ---")
    if not misclassified:
        lines.append("  (none)")
    else:
        for m in misclassified:
            lines.append(
                f"  [{m.item_id}] lang={m.language} expected={m.expected_label} "
                f"got={m.predicted_intent} (action={m.predicted_action}, "
                f"conf={m.confidence:.2f}, reason={m.reason}) | {m.text}"
            )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="router_eval",
        description="Evaluate the Task 3.4 Intent Router on router_labeled.jsonl.",
    )
    parser.add_argument(
        "--labeled",
        type=Path,
        default=Path(__file__).resolve().parents[2]
        / "tests"
        / "data"
        / "router_labeled.jsonl",
        help="Path to router_labeled.jsonl.",
    )
    parser.add_argument(
        "--split",
        choices=["dev", "test", "all"],
        default="all",
        help="Dataset split to evaluate (default: all).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=None,
        help="Optional local JSON cache file for LLM completions.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=settings.ROUTER_CONFIDENCE_THRESHOLD,
        help="Confidence threshold for routing vs. clarification (default: 0.7).",
    )
    parser.add_argument(
        "--keyword-precheck",
        action="store_true",
        help="Enable ROUTER_KEYWORD_PRECHECK during LLM router evaluation.",
    )
    return parser


async def async_main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.labeled.exists():
        sys.stderr.write(f"Error: labeled dataset not found at {args.labeled}\n")
        return 1

    items = load_labeled_items(args.labeled, split=args.split)
    kw_report = evaluate_keyword_layer(items, threshold=args.threshold)

    live_cfg = _resolve_live_llm_config()
    if live_cfg is None:
        report = format_report_text(
            split=args.split,
            items=items,
            kw_report=kw_report,
            live_measured=False,
            live_status_note="LLM_PROVIDER is 'fake' and no live LLM_BASE_URL/LLM_MODEL was provided in the environment",
            metrics=None,
        )
        print(report)
        return 0

    base_url, api_key, model = live_cfg
    raw_client = OpenAICompatibleClient(
        base_url=base_url,
        api_key=SecretStr(api_key),
        model=model,
        timeout=settings.ROUTER_TIMEOUT_SECONDS,
        retry=RetryPolicy(max_retries=1, base_delay=0.5, max_delay=2.0),
        temperature=0.0,
        max_tokens=80,
    )
    try:
        reachable, probe_note = await _probe_live_client(raw_client)
        if not reachable:
            report = format_report_text(
                split=args.split,
                items=items,
                kw_report=kw_report,
                live_measured=False,
                live_status_note=f"Live endpoint {base_url!r} (model={model!r}) is unreachable: {probe_note}",
                metrics=None,
            )
            print(report)
            return 0

        cached_client = CachedLLMClient(raw_client, args.cache)
        router = LLMIntentRouter(
            cached_client,
            confidence_threshold=args.threshold,
            keyword_precheck=args.keyword_precheck,
        )
        predictions = await evaluate_with_router(router, items, concurrency=4)
        cached_client.save_cache()
        metrics = compute_metrics(predictions)
        report = format_report_text(
            split=args.split,
            items=items,
            kw_report=kw_report,
            live_measured=True,
            live_status_note="ok",
            metrics=metrics,
        )
        print(report)
        return 0
    finally:
        await raw_client.aclose()


def main(argv: Optional[Sequence[str]] = None) -> int:
    return asyncio.run(async_main(argv))


if __name__ == "__main__":
    sys.exit(main())
