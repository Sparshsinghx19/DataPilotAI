"""Milestone 5: evidence-driven pipeline validation and the execution readiness gate.

Pure, deterministic and bounded (docs/validation.md). Layers: requirement coverage
(``extract`` + ``coverage``), enterprise policy compliance (``policy``), semantic analysis
(``semantic``), synthetic execution with an independent oracle (``synthetic``, ``oracle``),
impact analysis (``impact``) and the readiness gate (``engine``). No model calls: the
LLM proposes plans; this package only checks them.
"""

VALIDATOR_VERSION = "1.4.0"
