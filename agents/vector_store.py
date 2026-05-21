"""Institutional learning over past incidents.

We embed each incident's failure message + triage summary into a local
ChromaDB collection. When a new incident lands, ``similar_incidents`` finds
the top-K nearest past incidents so the agent (and humans) can leverage
prior fixes.

ChromaDB is optional — if not installed/available we degrade to a TF-IDF
fallback so the pipeline still works.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class SimilarIncident:
    incident_id: str
    score: float
    text: str
    metadata: dict


class _FallbackStore:
    """Tiny in-memory TF-IDF store used when ChromaDB isn't available.

    Good enough for tests and for users who don't want the extra dep.
    """

    def __init__(self) -> None:
        self._docs: dict[str, tuple[str, dict]] = {}

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        return re.findall(r"[a-zA-Z_][a-zA-Z0-9_]+", text.lower())

    def add(self, incident_id: str, text: str, metadata: dict) -> None:
        self._docs[incident_id] = (text, metadata)

    def query(self, text: str, k: int = 5) -> list[SimilarIncident]:
        query_tokens = set(self._tokenize(text))
        scored: list[SimilarIncident] = []
        for inc_id, (doc_text, meta) in self._docs.items():
            doc_tokens = set(self._tokenize(doc_text))
            if not query_tokens or not doc_tokens:
                continue
            intersection = query_tokens & doc_tokens
            score = len(intersection) / math.sqrt(
                len(query_tokens) * len(doc_tokens)
            )
            if score > 0:
                scored.append(
                    SimilarIncident(
                        incident_id=inc_id,
                        score=round(score, 4),
                        text=doc_text,
                        metadata=meta,
                    )
                )
        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:k]

    def count(self) -> int:
        return len(self._docs)


class IncidentVectorStore:
    """Thin facade. Uses ChromaDB if available, else the fallback store."""

    def __init__(self, persist_dir: Optional[str] = None) -> None:
        self.persist_dir = persist_dir or os.getenv("CHROMA_DIR", "./.chroma")
        self._backend = "fallback"
        self._client = None
        self._coll = None
        self._fallback = _FallbackStore()
        self._try_init_chroma()

    # -- backend init --------------------------------------------------
    def _try_init_chroma(self) -> None:
        try:
            import chromadb  # type: ignore

            os.makedirs(self.persist_dir, exist_ok=True)
            self._client = chromadb.PersistentClient(path=self.persist_dir)
            self._coll = self._client.get_or_create_collection("dra_incidents")
            self._backend = "chroma"
        except Exception:
            self._backend = "fallback"

    # -- public API ----------------------------------------------------
    @property
    def backend(self) -> str:
        return self._backend

    def _demote_to_fallback(self) -> None:
        """Switch the backend to the in-memory store. Used when Chroma's
        embedding model can't be loaded (e.g. offline)."""
        self._backend = "fallback"
        self._coll = None
        self._client = None

    def upsert_incident(
        self,
        incident_id: str,
        *,
        failure_message: str,
        model_name: str,
        category: str,
        root_cause: str,
    ) -> None:
        doc = (
            f"Model: {model_name}\nCategory: {category}\n"
            f"Failure: {failure_message}\nRoot cause: {root_cause}"
        )
        meta = {
            "model_name": model_name,
            "category": category,
            "root_cause": root_cause[:500],
        }
        if self._backend == "chroma" and self._coll is not None:
            try:
                self._coll.upsert(
                    ids=[incident_id], documents=[doc], metadatas=[meta]
                )
                return
            except Exception:
                # Embedding download failed or similar — degrade for the
                # rest of the process.
                self._demote_to_fallback()
        self._fallback.add(incident_id, doc, meta)

    def query(self, text: str, k: int = 5) -> list[SimilarIncident]:
        if self._backend == "chroma" and self._coll is not None:
            try:
                res = self._coll.query(query_texts=[text], n_results=k)
            except Exception:
                self._demote_to_fallback()
                return self._fallback.query(text, k=k)
            ids = (res.get("ids") or [[]])[0]
            docs = (res.get("documents") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            distances = (res.get("distances") or [[0] * len(ids)])[0]
            out: list[SimilarIncident] = []
            for inc_id, doc, meta, dist in zip(ids, docs, metas, distances):
                # Chroma returns distance; smaller is closer. Convert to a
                # similarity-ish score in [0, 1].
                score = max(0.0, 1.0 - float(dist) / 2.0)
                out.append(
                    SimilarIncident(
                        incident_id=inc_id, score=round(score, 4),
                        text=doc, metadata=meta or {}
                    )
                )
            return out
        return self._fallback.query(text, k=k)

    def count(self) -> int:
        if self._backend == "chroma" and self._coll is not None:
            try:
                return self._coll.count()
            except Exception:
                return 0
        return self._fallback.count()
