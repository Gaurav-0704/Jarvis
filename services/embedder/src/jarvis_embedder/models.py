"""The embedding models the sidecar may run, each pinned by SHA-256
(``infra/embedder/models.sha256``; fetched by ``infra/embedder/fetch-models.sh``).

Both are multilingual (D4: English, Hindi and Telugu, in their own scripts
or Latin letters), 384 dimensions, mean pooled, and small enough for the
laptop's CPU. The D4 eval (``evals/quality/memory/model_eval.py``) chose
:data:`DEFAULT`; the other stays pinned so the eval can be run again.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spec:
    """One model: where its files are, their pinned hashes, and how to call it.

    ``query_prefix`` and ``passage_prefix`` are put before the text, as the
    model was trained (e5 uses ``"query: "`` and ``"passage: "``).
    ``max_tokens`` truncates longer texts (the model's trained length).
    """

    name: str
    folder: str
    onnx: str
    pinned: dict[str, str]
    dims: int
    max_tokens: int
    query_prefix: str = ""
    passage_prefix: str = ""

    @property
    def model_id(self) -> str:
        """The id stored with every vector: name and weights hash, so a
        change of weights means a re-embed (ADR 0046)."""
        return f"{self.name}@{self.pinned[self.onnx][:12]}"


E5_SMALL = Spec(
    # intfloat/multilingual-e5-small @ 614241f622f53c4eeff9890bdc4f31cfecc418b3 (MIT)
    name="multilingual-e5-small",
    folder="e5-small",
    onnx="onnx/model_qint8_avx512_vnni.onnx",
    pinned={
        "onnx/model_qint8_avx512_vnni.onnx": (
            "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"
        ),
        "tokenizer.json": (
            "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"
        ),
        "1_Pooling/config.json": (
            "987f7a67a38fa564c849bb5d277c52ab9088a84368fc0be31a354125aebb12a0"
        ),
    },
    dims=384,
    max_tokens=512,
    query_prefix="query: ",
    passage_prefix="passage: ",
)

MINILM_L12 = Spec(
    # sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
    # @ e8f8c211226b894fcb81acc59f3b34ba3efd5f42 (Apache-2.0)
    name="paraphrase-multilingual-minilm-l12",
    folder="minilm-l12",
    onnx="onnx/model_quint8_avx2.onnx",
    pinned={
        "onnx/model_quint8_avx2.onnx": (
            "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f"
        ),
        "tokenizer.json": (
            "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8"
        ),
        "1_Pooling/config.json": (
            "4be450dde3b0273bb9787637cfbd28fe04a7ba6ab9d36ac48e92b11e350ffc23"
        ),
    },
    dims=384,
    max_tokens=128,
)

MODELS = {spec.name: spec for spec in (E5_SMALL, MINILM_L12)}
DEFAULT = E5_SMALL.name
