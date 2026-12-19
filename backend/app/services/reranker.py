"""Modular cross-encoder re-ranking and relevance threshold service (Task 3.8).

Sits directly after :class:`app.services.retrieval.RetrievalService`:

1. Receives the user query and ~20 candidate chunks retrieved from PostgreSQL + pgvector.
2. Scores all ``(query, chunk.content)`` pairs using a multilingual cross-encoder
   (:class:`BGEReranker` wrapping ``BAAI/bge-reranker-v2-m3``) or preserves the
   original retrieval ordering when disabled (:class:`NoOpReranker`).
3. Sorts candidate chunks by descending relevance score and selects the top-k
   (``RERANKER_TOP_K``, default 5) while preserving all original chunk content
   and metadata.
4. Applies a calibrated relevance threshold (``RERANKER_THRESHOLD``) to decide
   whether sufficient relevant evidence exists (``status="ok"``) or whether an
   explicit ``status="not_found"`` result should be returned so the generation
   LLM is never invoked on irrelevant or unsupported evidence.
5. Distinguishes between ``"ok"``, ``"not_found"``, and model/infrastructure
   errors (:class:`RerankerError`), ensuring failures are never silently masked
   as ``not_found``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import functools
import gc
import logging
import math
import os
from pathlib import Path
import platform
import time
from typing import Any, Literal, Protocol, runtime_checkable
import warnings

from app.core.config import (
    RerankerBackend,
    RerankerQuantization,
    Settings,
    settings,
)
from app.core.errors import AppError
from app.services.embedding_client import _run_in_daemon_thread
from app.services.retrieval import RetrievedChunk

logger = logging.getLogger("smartcampus.retrieval.reranker")

RerankStatus = Literal["ok", "not_found"]
# Load state reported by /health/ready when re-ranking is enabled.
RerankerLoadStatus = Literal["warming_up", "ready", "failed"]


class RerankerNotReadyError(AppError):
    """Raised when a request needs the re-ranker before warm-up has loaded it.

    Mirrors ``EmbedderNotReadyError``: a request never loads or downloads the
    model itself; it gets a 503 until the startup warm-up has finished.
    """

    status_code = 503
    code = "reranker_not_ready"
    message = "The re-ranking model is still loading. Please retry shortly."


class RerankerError(RuntimeError):
    """Base error raised when re-ranker model loading or inference fails."""


class RerankerModelLoadError(RerankerError):
    """Raised when the underlying cross-encoder model cannot be loaded."""


class RerankerInferenceError(RerankerError):
    """Raised when cross-encoder pair scoring fails during inference."""


class RerankerScoreError(RerankerError):
    """Raised when the cross-encoder returns missing, non-numeric, or non-finite scores."""


class CrossEncoderModel(Protocol):
    """Minimal synchronous protocol satisfied by ``sentence_transformers.CrossEncoder``."""

    def predict(
        self,
        sentences: list[tuple[str, str]] | list[list[str]],
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> Any:
        """Score ``(query, passage)`` pairs and return raw relevance scores."""
        ...


@dataclass(frozen=True)
class RerankResult:
    """Structured outcome of re-ranking and relevance threshold evaluation.

    Attributes:
        status: ``"ok"`` when at least one selected chunk meets the relevance
            threshold; ``"not_found"`` when input candidates are empty or no
            chunk meets the threshold.
        chunks: Selected top-k chunks that passed the threshold, ordered by
            descending relevance score. Empty when ``status == "not_found"``.
        all_ranked_chunks: Top-k re-ranked chunks prior to threshold filtering
            (useful for diagnostics and threshold calibration).
        scores: Relevance scores of ``chunks`` in matching descending order.
        retrieval_scores: Original vector similarity scores corresponding to
            ``chunks`` before re-ranking.
        max_score: Highest relevance score among all scored candidates, or
            ``None`` if no candidates were supplied.
        threshold_applied: The numeric relevance threshold evaluated, or
            ``None`` when threshold filtering was bypassed.
        candidate_count: Total number of candidate chunks passed into ``rerank``.
        rerank_ms: Wall-clock time spent in the re-ranking step in milliseconds.
        model_load_ms: One-time model initialization time in milliseconds if
            the model was lazily loaded during this call, else ``0.0``.
    """

    status: RerankStatus
    chunks: list[RetrievedChunk]
    all_ranked_chunks: list[RetrievedChunk]
    scores: list[float]
    retrieval_scores: list[float]
    max_score: float | None = None
    threshold_applied: float | None = None
    candidate_count: int = 0
    rerank_ms: float = 0.0
    model_load_ms: float = 0.0

    @property
    def is_not_found(self) -> bool:
        """Return ``True`` when insufficient relevant evidence was found."""
        return self.status == "not_found"


@runtime_checkable
class Reranker(Protocol):
    """Pluggable asynchronous interface for re-ranking retrieved document chunks."""

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Score, reorder, select top-k, and threshold-filter ``chunks`` for ``query``."""
        ...

    async def warmup(self) -> None:
        """Idempotently pre-load underlying model weights (if any)."""
        ...

    async def aclose(self) -> None:
        """Release underlying model resources (if any)."""
        ...


def _validate_top_k(top_k: int) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"reranker top_k must be an integer >= 1, got {top_k!r}")
    return top_k


def _validate_threshold(threshold: float | None) -> float | None:
    if threshold is None:
        return None
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError(f"reranker threshold must be a finite number, got {threshold!r}")
    fval = float(threshold)
    if not math.isfinite(fval):
        raise ValueError(f"reranker threshold must be a finite number, got {threshold!r}")
    return fval


def validate_relevance_scores(raw_scores: Any, expected_count: int) -> list[float]:
    """Validate that ``raw_scores`` contains exactly ``expected_count`` finite floats."""
    if raw_scores is None:
        raise RerankerScoreError("reranker model returned None instead of relevance scores")

    try:
        if hasattr(raw_scores, "tolist"):
            score_list = raw_scores.tolist()
        else:
            score_list = list(raw_scores)
    except TypeError as exc:
        raise RerankerScoreError(
            f"reranker model output is not iterable: {type(raw_scores)!r}"
        ) from exc

    if not isinstance(score_list, list):
        score_list = [score_list]

    if len(score_list) != expected_count:
        raise RerankerScoreError(
            f"reranker returned {len(score_list)} scores for {expected_count} chunks"
        )

    validated: list[float] = []
    for idx, item in enumerate(score_list):
        if item is None or isinstance(item, bool):
            raise RerankerScoreError(
                f"reranker score at index {idx} is invalid: {item!r}"
            )
        try:
            fval = float(item)
        except (TypeError, ValueError) as exc:
            raise RerankerScoreError(
                f"reranker score at index {idx} is non-numeric: {item!r}"
            ) from exc
        if not math.isfinite(fval):
            raise RerankerScoreError(
                f"reranker score at index {idx} is non-finite: {item!r}"
            )
        validated.append(fval)
    return validated


def _replace_chunk_score(chunk: RetrievedChunk, new_score: float) -> RetrievedChunk:
    """Return a copy of ``chunk`` with ``score`` updated and all metadata preserved."""
    return chunk.model_copy(update={"score": float(new_score)})


def _validate_cpu_threads(cpu_threads: int | None) -> int | None:
    if cpu_threads is None:
        return None
    if isinstance(cpu_threads, bool) or not isinstance(cpu_threads, int) or cpu_threads < 1:
        raise ValueError(
            f"reranker cpu_threads must be a positive integer or None, got {cpu_threads!r}"
        )
    return cpu_threads


def _default_onnx_intra_threads() -> int:
    """Choose a safe default intra-op thread count avoiding SMT oversubscription."""
    logical = os.cpu_count() or 4
    return max(1, min(logical // 2 if logical >= 4 else logical, 8))


def _batch_indices_by_length(
    pairs: Sequence[tuple[str, str]],
    batch_size: int,
) -> list[list[int]]:
    """Group pair indices into length-sorted micro-batches to minimize padding overhead.

    When all pairs fit into a single batch, preserves original order with zero overhead.
    When split across multiple batches, sorts by character length so short chunks are not
    padded to match long chunks, cutting quadratic self-attention FLOPs on CPU.
    """
    n = len(pairs)
    if n == 0:
        return []
    resolved_bs = max(1, batch_size)
    if n <= resolved_bs:
        return [list(range(n))]
    order = sorted(range(n), key=lambda idx: len(pairs[idx][0]) + len(pairs[idx][1]))
    return [order[start : start + resolved_bs] for start in range(0, n, resolved_bs)]


def _tokenize_query_doc_batch(
    tokenizer: Any,
    queries: list[str],
    docs: list[str],
    *,
    max_length: int,
    return_tensors: str,
) -> dict[str, Any]:
    """Tokenize ``(query, document)`` pairs while preserving the full query whenever possible.

    Prefers ``truncation="only_second"`` so long passages are truncated instead of the user
    query. Falls back to ``"longest_first"`` if a query alone exceeds ``max_length``.
    """
    try:
        encoded = tokenizer(
            queries,
            docs,
            padding=True,
            truncation="only_second",
            max_length=max_length,
            return_tensors=return_tensors,
        )
    except Exception:
        encoded = tokenizer(
            queries,
            docs,
            padding=True,
            truncation="longest_first",
            max_length=max_length,
            return_tensors=return_tensors,
        )
    return dict(encoded)


def _extract_raw_logits(logits: Any) -> list[float]:
    """Convert 1D or 2D sequence-classification logits into a flat list of floats."""
    if hasattr(logits, "detach"):
        logits = logits.detach().cpu()
    if hasattr(logits, "ndim"):
        if logits.ndim == 2:
            if logits.shape[1] == 1:
                logits = logits[:, 0]
            elif logits.shape[1] == 2:
                logits = logits[:, 1]
            else:
                logits = logits[:, 0]
        elif logits.ndim == 0:
            return [float(logits.item())]
        return [float(x) for x in logits.tolist()]
    return [float(x) for x in logits]


def _configure_torch_cpu_threads(cpu_threads: int | None) -> None:
    """Apply intra-op CPU thread limit to PyTorch when explicitly configured."""
    if cpu_threads is None:
        return
    import torch

    try:
        if torch.get_num_threads() != cpu_threads:
            torch.set_num_threads(cpu_threads)
    except Exception as exc:
        logger.warning("Unable to set torch CPU threads to %d: %s", cpu_threads, exc)


def _apply_torch_dynamic_int8(model: Any) -> Any:
    """Apply CPU dynamic INT8 quantization to ``torch.nn.Linear`` layers with low peak RAM.

    Quantizes child modules incrementally in-place with ``gc.collect()`` so FP32
    weights are released as INT8 weights are packed, avoiding the 2x memory spike
    that occurs when ``quantize_dynamic`` deep-copies a 2.3 GB cross-encoder.
    """
    import torch

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        warnings.simplefilter("ignore", UserWarning)
        with torch.no_grad():
            # Quantize individual transformer blocks first when present so peak RAM stays flat
            for attr in ("roberta", "bert", "deberta", "electra", "xlm_roberta"):
                backbone = getattr(model, attr, None)
                encoder = getattr(backbone, "encoder", None) if backbone is not None else None
                layers = getattr(encoder, "layer", None) if encoder is not None else None
                if layers is not None:
                    for idx in range(len(layers)):
                        layers[idx] = torch.ao.quantization.quantize_dynamic(
                            layers[idx],
                            {torch.nn.Linear},
                            dtype=torch.qint8,
                            inplace=True,
                        )
                        if idx % 4 == 3:
                            gc.collect()
                    gc.collect()
                    break

            quantized = torch.ao.quantization.quantize_dynamic(
                model,
                {torch.nn.Linear},
                dtype=torch.qint8,
                inplace=True,
            )
            gc.collect()
            return quantized


class PyTorchCrossEncoder:
    """CPU-optimized PyTorch/Transformers cross-encoder supporting FP32 and INT8.

    Implements :class:`CrossEncoderModel` with:
    * Reused tokenizer and model loaded once in memory
    * Query-preserving truncation (``truncation="only_second"``)
    * Length-bucketed micro-batching to minimize padding waste
    * Optional dynamic INT8 quantization (``torch.qint8`` on ``nn.Linear``)
    * Configurable intra-op CPU threads and ``torch.inference_mode()``
    * Raw relevance logits (not probabilities) for calibrated thresholding
    """

    def __init__(
        self,
        model_name: str,
        *,
        max_length: int = 512,
        quantization: RerankerQuantization = "none",
        cpu_threads: int | None = None,
        local_files_only: bool = False,
        model: Any = None,
        tokenizer: Any = None,
    ) -> None:
        self._model_name = model_name
        self._max_length = max(32, max_length)
        self._quantization: RerankerQuantization = quantization
        self._cpu_threads = _validate_cpu_threads(cpu_threads)

        _configure_torch_cpu_threads(self._cpu_threads)

        if model is not None and tokenizer is not None:
            self._tokenizer = tokenizer
            loaded_model = model
        else:
            from transformers import AutoModelForSequenceClassification, AutoTokenizer

            self._tokenizer = AutoTokenizer.from_pretrained(
                model_name,
                local_files_only=local_files_only,
            )
            try:
                loaded_model = AutoModelForSequenceClassification.from_pretrained(
                    model_name,
                    local_files_only=local_files_only,
                    low_cpu_mem_usage=True,
                )
            except TypeError:
                loaded_model = AutoModelForSequenceClassification.from_pretrained(
                    model_name,
                    local_files_only=local_files_only,
                )

        loaded_model.eval()
        if self._quantization == "int8":
            loaded_model = _apply_torch_dynamic_int8(loaded_model)
            loaded_model.eval()

        self._model = loaded_model

    @property
    def quantization(self) -> RerankerQuantization:
        return self._quantization

    @property
    def max_length(self) -> int:
        return self._max_length

    @property
    def cpu_threads(self) -> int | None:
        return self._cpu_threads

    def predict(
        self,
        sentences: list[tuple[str, str]] | list[list[str]],
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> list[float]:
        """Score ``(query, passage)`` pairs and return raw relevance logits."""
        _ = show_progress_bar
        if not sentences:
            return []

        import torch

        _configure_torch_cpu_threads(self._cpu_threads)
        pairs: list[tuple[str, str]] = [(str(q), str(d)) for q, d in sentences]
        batches = _batch_indices_by_length(pairs, batch_size)
        scores: list[float] = [0.0] * len(pairs)

        with torch.inference_mode():
            for batch_indices in batches:
                queries = [pairs[i][0] for i in batch_indices]
                docs = [pairs[i][1] for i in batch_indices]
                encoded = _tokenize_query_doc_batch(
                    self._tokenizer,
                    queries,
                    docs,
                    max_length=self._max_length,
                    return_tensors="pt",
                )
                outputs = self._model(**encoded)
                batch_logits = _extract_raw_logits(outputs.logits)
                for idx, val in zip(batch_indices, batch_logits):
                    scores[idx] = val
        return scores


def _onnx_cache_dir(model_name: str) -> Path:
    """Return local cache directory for exported ONNX cross-encoder graphs."""
    hf_home = os.environ.get("HF_HOME")
    base = Path(hf_home) if hf_home else (Path.home() / ".cache" / "huggingface")
    slug = model_name.replace("/", "--").replace("\\", "--").replace(":", "_")
    return base / "smartcampus_onnx" / slug


def _candidate_prebuilt_onnx_files(quantization: RerankerQuantization) -> tuple[str, ...]:
    """Ordered list of standard Hugging Face pre-exported ONNX filenames."""
    machine = platform.machine().lower()
    if quantization == "int8":
        if "arm" in machine or "aarch64" in machine:
            return (
                "onnx/model_qint8_arm64.onnx",
                "onnx/model_quint8_avx2.onnx",
                "onnx/model_int8.onnx",
            )
        return (
            "onnx/model_quint8_avx2.onnx",
            "onnx/model_qint8_avx512_vnni.onnx",
            "onnx/model_qint8_avx512.onnx",
            "onnx/model_int8.onnx",
        )
    return (
        "onnx/model_O3.onnx",
        "onnx/model_O2.onnx",
        "onnx/model_O1.onnx",
        "onnx/model.onnx",
        "model.onnx",
    )


def _try_resolve_prebuilt_onnx(
    model_name: str,
    *,
    quantization: RerankerQuantization,
    onnx_file: str | None,
    local_files_only: bool,
) -> Path | None:
    """Resolve an explicit or pre-exported ONNX model from local path or Hugging Face."""
    if onnx_file:
        explicit_path = Path(onnx_file)
        if explicit_path.is_file():
            return explicit_path
        from huggingface_hub import hf_hub_download

        downloaded = hf_hub_download(
            model_name,
            onnx_file,
            local_files_only=local_files_only,
        )
        return Path(downloaded)

    from huggingface_hub import hf_hub_download, try_to_load_from_cache

    candidates = _candidate_prebuilt_onnx_files(quantization)
    for filename in candidates:
        try:
            cached = try_to_load_from_cache(model_name, filename)
            if isinstance(cached, str) and Path(cached).is_file():
                return Path(cached)
        except Exception:
            continue

    if local_files_only:
        return None

    for filename in candidates:
        try:
            downloaded = hf_hub_download(model_name, filename)
            if Path(downloaded).is_file():
                return Path(downloaded)
        except Exception:
            continue
    return None


def _export_or_load_local_onnx(
    model_name: str,
    *,
    max_length: int,
    quantization: RerankerQuantization,
    local_files_only: bool,
) -> Path:
    """Export a PyTorch sequence-classification model to ONNX (and optionally INT8) with disk caching."""
    cache_dir = _onnx_cache_dir(model_name)
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp32_path = cache_dir / "model.onnx"
    int8_path = cache_dir / "model_int8.onnx"

    if quantization == "int8" and int8_path.is_file():
        return int8_path
    if quantization == "none" and fp32_path.is_file():
        return fp32_path

    if not fp32_path.is_file():
        try:
            import onnx  # noqa: F401
        except ImportError as exc:
            raise RerankerModelLoadError(
                f"No pre-exported ONNX file was found for {model_name!r}, and local ONNX export "
                "requires the optional 'onnx' package. Use a model with pre-exported ONNX files "
                "or switch RERANKER_BACKEND='pytorch'."
            ) from exc

        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(
            model_name, local_files_only=local_files_only
        )
        pt_model = AutoModelForSequenceClassification.from_pretrained(
            model_name, local_files_only=local_files_only
        )
        pt_model.eval()

        sample = tokenizer(
            ["sample query"],
            ["sample passage"],
            padding=True,
            truncation="only_second",
            max_length=min(max_length, 64),
            return_tensors="pt",
        )
        input_names = ["input_ids", "attention_mask"]
        dynamic_axes: dict[str, dict[int, str]] = {
            "input_ids": {0: "batch", 1: "seq"},
            "attention_mask": {0: "batch", 1: "seq"},
            "logits": {0: "batch"},
        }
        dummy_inputs: tuple[Any, ...] = (sample["input_ids"], sample["attention_mask"])
        if "token_type_ids" in sample:
            input_names.append("token_type_ids")
            dynamic_axes["token_type_ids"] = {0: "batch", 1: "seq"}
            dummy_inputs = (*dummy_inputs, sample["token_type_ids"])

        class _LogitsWrapper(torch.nn.Module):
            def __init__(self, inner: Any) -> None:
                super().__init__()
                self.inner = inner

            def forward(
                self,
                input_ids: Any,
                attention_mask: Any,
                token_type_ids: Any = None,
            ) -> Any:
                kwargs: dict[str, Any] = {
                    "input_ids": input_ids,
                    "attention_mask": attention_mask,
                }
                if token_type_ids is not None:
                    kwargs["token_type_ids"] = token_type_ids
                return self.inner(**kwargs).logits

        wrapper = _LogitsWrapper(pt_model)
        wrapper.eval()

        tmp_path = cache_dir / "model.onnx.tmp"
        export_kwargs: dict[str, Any] = {
            "input_names": input_names,
            "output_names": ["logits"],
            "dynamic_axes": dynamic_axes,
            "opset_version": 14,
            "do_constant_folding": True,
        }
        try:
            torch.onnx.export(
                wrapper,
                dummy_inputs,
                str(tmp_path),
                dynamo=False,
                **export_kwargs,
            )
        except TypeError:
            torch.onnx.export(
                wrapper,
                dummy_inputs,
                str(tmp_path),
                **export_kwargs,
            )
        tmp_path.replace(fp32_path)

    if quantization == "int8":
        from onnxruntime.quantization import QuantType, quantize_dynamic

        tmp_int8 = cache_dir / "model_int8.onnx.tmp"
        quantize_dynamic(
            model_input=str(fp32_path),
            model_output=str(tmp_int8),
            weight_type=QuantType.QUInt8,
        )
        tmp_int8.replace(int8_path)
        return int8_path

    return fp32_path


class OnnxCrossEncoder:
    """CPU-optimized ONNX Runtime cross-encoder with graph optimizations and optional INT8.

    Implements :class:`CrossEncoderModel` with:
    * ``ORT_ENABLE_ALL`` graph optimization and ``ORT_SEQUENTIAL`` execution
    * Configurable intra-op CPU threads (``inter_op_num_threads=1`` to avoid oversubscription)
    * Support for pre-exported HF ONNX models (e.g. ``onnx/model_quint8_avx2.onnx``)
      or cached local ONNX export + dynamic INT8 quantization
    * Query-preserving document truncation and length-bucketed micro-batching
    """

    def __init__(
        self,
        model_name: str,
        *,
        max_length: int = 512,
        quantization: RerankerQuantization = "none",
        cpu_threads: int | None = None,
        onnx_file: str | None = None,
        local_files_only: bool = False,
        session: Any = None,
        tokenizer: Any = None,
    ) -> None:
        self._model_name = model_name
        self._max_length = max(32, max_length)
        self._quantization: RerankerQuantization = quantization
        self._cpu_threads = (
            _validate_cpu_threads(cpu_threads) or _default_onnx_intra_threads()
        )
        self._onnx_path: Path | None = None

        if session is not None and tokenizer is not None:
            self._tokenizer = tokenizer
            self._session = session
        else:
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise RerankerModelLoadError(
                    "RERANKER_BACKEND='onnx' requires the 'onnxruntime' package to be installed."
                ) from exc
            from transformers import AutoTokenizer

            self._tokenizer = AutoTokenizer.from_pretrained(
                model_name,
                local_files_only=local_files_only,
            )
            resolved_path = _try_resolve_prebuilt_onnx(
                model_name,
                quantization=self._quantization,
                onnx_file=onnx_file,
                local_files_only=local_files_only,
            )
            if resolved_path is None:
                resolved_path = _export_or_load_local_onnx(
                    model_name,
                    max_length=self._max_length,
                    quantization=self._quantization,
                    local_files_only=local_files_only,
                )
            self._onnx_path = resolved_path

            sess_options = ort.SessionOptions()
            sess_options.graph_optimization_level = (
                ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            )
            sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            sess_options.intra_op_num_threads = self._cpu_threads
            sess_options.inter_op_num_threads = 1

            self._session = ort.InferenceSession(
                str(resolved_path),
                sess_options=sess_options,
                providers=["CPUExecutionProvider"],
            )

        self._input_names = {inp.name for inp in self._session.get_inputs()}

    @property
    def onnx_path(self) -> Path | None:
        return self._onnx_path

    @property
    def quantization(self) -> RerankerQuantization:
        return self._quantization

    @property
    def max_length(self) -> int:
        return self._max_length

    @property
    def cpu_threads(self) -> int:
        return self._cpu_threads

    def predict(
        self,
        sentences: list[tuple[str, str]] | list[list[str]],
        batch_size: int = 32,
        show_progress_bar: bool = False,
    ) -> list[float]:
        """Score ``(query, passage)`` pairs via ONNX Runtime and return raw logits."""
        _ = show_progress_bar
        if not sentences:
            return []

        import numpy as np

        pairs: list[tuple[str, str]] = [(str(q), str(d)) for q, d in sentences]
        batches = _batch_indices_by_length(pairs, batch_size)
        scores: list[float] = [0.0] * len(pairs)

        for batch_indices in batches:
            queries = [pairs[i][0] for i in batch_indices]
            docs = [pairs[i][1] for i in batch_indices]
            encoded = _tokenize_query_doc_batch(
                self._tokenizer,
                queries,
                docs,
                max_length=self._max_length,
                return_tensors="np",
            )
            ort_inputs = {
                name: np.asarray(val, dtype=np.int64)
                for name, val in encoded.items()
                if name in self._input_names
            }
            outputs = self._session.run(None, ort_inputs)
            batch_logits = _extract_raw_logits(outputs[0])
            for idx, val in zip(batch_indices, batch_logits):
                scores[idx] = val
        return scores


def _load_default_cross_encoder(
    model_name: str,
    max_length: int,
    *,
    backend: RerankerBackend = "pytorch",
    quantization: RerankerQuantization = "none",
    cpu_threads: int | None = None,
    onnx_file: str | None = None,
    local_files_only: bool = False,
) -> CrossEncoderModel:
    """Lazily construct the configured CPU cross-encoder backend."""
    if backend == "onnx":
        return OnnxCrossEncoder(
            model_name,
            max_length=max_length,
            quantization=quantization,
            cpu_threads=cpu_threads,
            onnx_file=onnx_file,
            local_files_only=local_files_only,
        )
    if backend == "pytorch":
        return PyTorchCrossEncoder(
            model_name,
            max_length=max_length,
            quantization=quantization,
            cpu_threads=cpu_threads,
            local_files_only=local_files_only,
        )
    raise ValueError(
        f"Unsupported reranker backend {backend!r}: must be 'pytorch' or 'onnx'"
    )


class BGEReranker:
    """Asynchronous CPU cross-encoder re-ranker backed by ``BAAI/bge-reranker-v2-m3``.

    * Loads the model only in :meth:`warmup` (started in the background by the
      application lifespan), on a daemon thread. :meth:`rerank` never loads or
      downloads it: before warm-up succeeds it raises
      :class:`RerankerNotReadyError` (503).
    * Serializes CPU model loading and batched inference behind an
      :class:`asyncio.Lock` to avoid thread contention and duplicate memory loads.
    * Preserves all original :class:`RetrievedChunk` fields and metadata.
    * Applies the configured relevance threshold and returns ``status="not_found"``
      when no candidate chunk meets the threshold.
    """

    def __init__(
        self,
        *,
        model_name: str | None = None,
        top_k: int | None = None,
        threshold: float | None = None,
        batch_size: int | None = None,
        max_length: int | None = None,
        backend: RerankerBackend | None = None,
        quantization: RerankerQuantization | None = None,
        cpu_threads: int | None = None,
        onnx_file: str | None = None,
        model_factory: Callable[[], CrossEncoderModel] | None = None,
        app_settings: Settings = settings,
    ) -> None:
        self._settings = app_settings
        self._model_name = (
            model_name if model_name is not None else app_settings.RERANKER_MODEL
        )
        self._default_top_k = _validate_top_k(
            top_k if top_k is not None else app_settings.RERANKER_TOP_K
        )
        self._default_threshold = _validate_threshold(
            threshold if threshold is not None else app_settings.RERANKER_THRESHOLD
        )
        self._batch_size = max(
            1,
            batch_size if batch_size is not None else app_settings.RERANKER_BATCH_SIZE,
        )
        self._max_length = max(
            32,
            max_length if max_length is not None else app_settings.RERANKER_MAX_LENGTH,
        )
        self._backend: RerankerBackend = (
            backend if backend is not None else app_settings.RERANKER_BACKEND
        )
        self._quantization: RerankerQuantization = (
            quantization
            if quantization is not None
            else app_settings.RERANKER_QUANTIZATION
        )
        self._cpu_threads = _validate_cpu_threads(
            cpu_threads
            if cpu_threads is not None
            else app_settings.RERANKER_CPU_THREADS
        )
        self._onnx_file = (
            onnx_file if onnx_file is not None else app_settings.RERANKER_ONNX_FILE
        )
        self._model_factory: Callable[[], CrossEncoderModel] = (
            model_factory
            if model_factory is not None
            else lambda: _load_default_cross_encoder(
                self._model_name,
                self._max_length,
                backend=self._backend,
                quantization=self._quantization,
                cpu_threads=self._cpu_threads,
                onnx_file=self._onnx_file,
            )
        )
        self._model: CrossEncoderModel | None = None
        self._last_load_ms: float = 0.0
        self._status: RerankerLoadStatus = "warming_up"
        self._lock = asyncio.Lock()

    @property
    def model_name(self) -> str:
        """Configured Hugging Face model identifier."""
        return self._model_name

    @property
    def backend(self) -> RerankerBackend:
        """Configured inference backend ('pytorch' or 'onnx')."""
        return self._backend

    @property
    def quantization(self) -> RerankerQuantization:
        """Configured weight quantization mode ('none' or 'int8')."""
        return self._quantization

    @property
    def cpu_threads(self) -> int | None:
        """Configured CPU intra-op thread count, or None for runtime default."""
        return self._cpu_threads

    @property
    def max_length(self) -> int:
        """Configured maximum token sequence length."""
        return self._max_length

    @property
    def batch_size(self) -> int:
        """Configured scoring batch size."""
        return self._batch_size

    @property
    def is_loaded(self) -> bool:
        """Whether the cross-encoder model has been initialized in memory."""
        return self._model is not None

    @property
    def status(self) -> RerankerLoadStatus:
        """``warming_up`` until :meth:`warmup` succeeds, then ``ready``; ``failed`` after a load error."""
        return self._status

    @property
    def last_load_ms(self) -> float:
        """Duration in milliseconds of the most recent model load."""
        return self._last_load_ms

    async def warmup(self) -> None:
        """Load the cross-encoder once (the only place the model is ever loaded).

        Sets :attr:`status` to ``failed`` and re-raises on error, so the
        lifespan's retry loop can try again later.
        """
        async with self._lock:
            if self._model is None:
                self._status = "warming_up"
            try:
                await self._ensure_loaded_locked()
            except asyncio.CancelledError:
                raise
            except Exception:
                self._status = "failed"
                raise
            self._status = "ready"

    async def _ensure_loaded_locked(self) -> tuple[CrossEncoderModel, float]:
        """Load the cross-encoder if not already loaded. Caller must hold ``_lock``."""
        if self._model is not None:
            return self._model, 0.0

        t0 = time.perf_counter()
        try:
            # Daemon thread, not the default executor: a load that is still
            # downloading must not block shutdown when the warm-up is cancelled.
            model = await _run_in_daemon_thread(
                self._model_factory, name="reranker-warmup"
            )
        except RerankerError:
            raise
        except Exception as exc:
            raise RerankerModelLoadError(
                f"Failed to load cross-encoder model {self._model_name!r}: {exc}"
            ) from exc

        if model is None:
            raise RerankerModelLoadError(
                f"Model factory for {self._model_name!r} returned None"
            )

        load_ms = (time.perf_counter() - t0) * 1000.0
        self._model = model
        self._last_load_ms = load_ms
        logger.info(
            "BGE reranker initialized: model=%s backend=%s quantization=%s "
            "cpu_threads=%s max_length=%d batch_size=%d load_ms=%.2f",
            self._model_name,
            self._backend,
            self._quantization,
            self._cpu_threads,
            self._max_length,
            self._batch_size,
            load_ms,
        )
        return self._model, load_ms

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Score ``chunks`` against ``query``, sort descending, select top-k, and threshold."""
        t_start = time.perf_counter()
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        cleaned_query = query.strip()

        resolved_top_k = (
            self._default_top_k if top_k is None else _validate_top_k(top_k)
        )
        resolved_threshold = (
            self._default_threshold
            if threshold is None
            else _validate_threshold(threshold)
        )

        candidate_list = list(chunks)
        if not candidate_list:
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            return RerankResult(
                status="not_found",
                chunks=[],
                all_ranked_chunks=[],
                scores=[],
                retrieval_scores=[],
                max_score=None,
                threshold_applied=resolved_threshold,
                candidate_count=0,
                rerank_ms=elapsed_ms,
                model_load_ms=0.0,
            )

        pairs: list[tuple[str, str]] = [
            (cleaned_query, chunk.content) for chunk in candidate_list
        ]

        # Never load (or download) the model inside a request.
        if self._model is None:
            raise RerankerNotReadyError()

        async with self._lock:
            model = self._model
            if model is None:  # closed while waiting for the lock
                raise RerankerNotReadyError()
            load_ms = 0.0
            t_infer = time.perf_counter()
            try:
                raw_scores = await asyncio.to_thread(
                    model.predict,
                    pairs,
                    batch_size=self._batch_size,
                    show_progress_bar=False,
                )
            except RerankerError:
                raise
            except Exception as exc:
                raise RerankerInferenceError(
                    f"Cross-encoder inference failed for model {self._model_name!r}: {exc}"
                ) from exc
            infer_ms = (time.perf_counter() - t_infer) * 1000.0

        scores = validate_relevance_scores(raw_scores, len(candidate_list))

        # Pair each candidate with its relevance score and original index for stable tie-breaking
        scored_entries: list[tuple[float, int, RetrievedChunk, float]] = [
            (
                rerank_score,
                idx,
                _replace_chunk_score(chunk, rerank_score),
                float(chunk.score),
            )
            for idx, (chunk, rerank_score) in enumerate(zip(candidate_list, scores))
        ]
        # Sort by descending relevance score; ties broken by original retrieval order
        scored_entries.sort(key=lambda item: (-item[0], item[1]))

        max_score = scored_entries[0][0]
        top_entries = scored_entries[:resolved_top_k]
        all_top_chunks = [entry[2] for entry in top_entries]

        if resolved_threshold is not None:
            passing_entries = [
                entry for entry in top_entries if entry[0] >= resolved_threshold
            ]
        else:
            passing_entries = top_entries

        selected_chunks = [entry[2] for entry in passing_entries]
        selected_scores = [entry[0] for entry in passing_entries]
        selected_retrieval_scores = [entry[3] for entry in passing_entries]
        status: RerankStatus = "ok" if selected_chunks else "not_found"

        logger.info(
            "rerank completed: model=%s candidates=%d top_k=%d threshold=%s "
            "max_score=%.4f kept=%d status=%s infer_ms=%.2f load_ms=%.2f",
            self._model_name,
            len(candidate_list),
            resolved_top_k,
            f"{resolved_threshold:.4f}" if resolved_threshold is not None else "None",
            max_score,
            len(selected_chunks),
            status,
            infer_ms,
            load_ms,
        )

        return RerankResult(
            status=status,
            chunks=selected_chunks,
            all_ranked_chunks=all_top_chunks,
            scores=selected_scores,
            retrieval_scores=selected_retrieval_scores,
            max_score=max_score,
            threshold_applied=resolved_threshold,
            candidate_count=len(candidate_list),
            rerank_ms=infer_ms,
            model_load_ms=load_ms,
        )

    async def aclose(self) -> None:
        """Release the loaded cross-encoder reference."""
        async with self._lock:
            self._model = None
            self._status = "warming_up"


class NoOpReranker:
    """Bypass re-ranker that preserves the original retrieval ordering and scores.

    Used when ``RERANKER_ENABLED=false``.
    """

    def __init__(
        self,
        *,
        top_k: int | None = None,
        app_settings: Settings = settings,
    ) -> None:
        self._default_top_k = _validate_top_k(
            top_k if top_k is not None else app_settings.RERANKER_TOP_K
        )

    @property
    def status(self) -> Literal["disabled"]:
        """The bypass re-ranker has no model; readiness reports it as disabled."""
        return "disabled"

    async def warmup(self) -> None:
        """No-op for the bypass re-ranker."""
        return None

    async def rerank(
        self,
        query: str,
        chunks: Sequence[RetrievedChunk],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> RerankResult:
        """Keep original retrieval ordering, optionally slicing to ``top_k``."""
        t0 = time.perf_counter()
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        _ = threshold  # Threshold filtering is only applied to re-ranked scores unless empty

        resolved_top_k = (
            self._default_top_k if top_k is None else _validate_top_k(top_k)
        )
        candidate_list = list(chunks)
        if not candidate_list:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return RerankResult(
                status="not_found",
                chunks=[],
                all_ranked_chunks=[],
                scores=[],
                retrieval_scores=[],
                max_score=None,
                threshold_applied=None,
                candidate_count=0,
                rerank_ms=elapsed_ms,
                model_load_ms=0.0,
            )

        selected = candidate_list[:resolved_top_k]
        selected_scores = [float(c.score) for c in selected]
        max_score = max(float(c.score) for c in candidate_list)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return RerankResult(
            status="ok",
            chunks=selected,
            all_ranked_chunks=list(selected),
            scores=selected_scores,
            retrieval_scores=list(selected_scores),
            max_score=max_score,
            threshold_applied=None,
            candidate_count=len(candidate_list),
            rerank_ms=elapsed_ms,
            model_load_ms=0.0,
        )

    async def aclose(self) -> None:
        """No-op for the bypass re-ranker."""
        return None


def build_reranker(
    *,
    app_settings: Settings = settings,
    model_factory: Callable[[], CrossEncoderModel] | None = None,
) -> Reranker:
    """Construct the configured :class:`Reranker` strategy from ``app_settings``."""
    if app_settings.RERANKER_ENABLED:
        return BGEReranker(
            app_settings=app_settings,
            model_factory=model_factory,
        )
    return NoOpReranker(app_settings=app_settings)


@functools.lru_cache(maxsize=1)
def get_reranker() -> Reranker:
    """Return the process-wide singleton :class:`Reranker`."""
    return build_reranker(app_settings=settings)
