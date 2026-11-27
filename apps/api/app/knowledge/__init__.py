"""Enterprise Knowledge Assistant (Milestone 2): ingestion, indexing, retrieval, generation.

Module map (each file has a single owner/responsibility):

- ``types``       frozen contracts shared by every module (dataclasses, protocols, errors)
- ``storage``     safe streaming file storage for uploaded documents
- ``extraction``  PDF / Markdown / TXT text extraction into page/section-aware blocks
- ``chunking``    token-aware, structure-preserving chunking
- ``embeddings``  Sentence Transformers embedding provider (lazy, thread-safe)
- ``vector_store`` persistent ChromaDB adapter
- ``ingestion``   lifecycle orchestration (upload → indexed / failed) and reconciliation
- ``retrieval``   query → validated, relevance-filtered sources (reusable by Milestone 3)
- ``llm``         OpenAI-compatible chat provider
- ``prompts`` / ``generation``  grounded answer generation and citation validation
"""
