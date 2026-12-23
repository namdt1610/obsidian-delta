"""Gemini File Search store operations: create/find store, list docs, upload, delete."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from google import genai
from google.genai import types

log = logging.getLogger(__name__)

CHUNK_MAX_TOKENS = 400
CHUNK_OVERLAP_TOKENS = 80
EMBEDDING_MODEL = "gemini-embedding-001"
DEFAULT_MODEL = "gemini-2.5-flash"


class GeminiStore:
    def __init__(self, api_key: str, store_name: str | None = None, client: genai.Client | None = None):
        self.client = client or genai.Client(api_key=api_key)
        self.store_name = store_name or ""

    # ---- store management -------------------------------------------------
    def ensure_store(self, display_name: str = "optisigns-support-docs") -> str:
        if self.store_name:
            return self.store_name
        for store in self.client.file_search_stores.list():
            if store.display_name == display_name:
                self.store_name = store.name
                return self.store_name
        store = self.client.file_search_stores.create(
            config=types.CreateFileSearchStoreConfig(
                display_name=display_name,
                embedding_model=EMBEDDING_MODEL,
            )
        )
        self.store_name = store.name
        log.info("Created file search store %s", self.store_name)
        return self.store_name

    # ---- documents --------------------------------------------------------
    def list_documents(self) -> list[dict]:
        docs: list[dict] = []
        for doc in self.client.file_search_stores.documents.list(parent=self.store_name):
            docs.append(
                {
                    "name": doc.name,
                    "display_name": doc.display_name or "",
                    "size_bytes": doc.size_bytes or 0,
                    "state": str(doc.state) if doc.state else "",
                    "custom_metadata": [
                        {"key": m.key, "string_value": m.string_value}
                        for m in (doc.custom_metadata or [])
                        if m.key
                    ],
                }
            )
        return docs

    def delete_document(self, document_name: str) -> None:
        self.client.file_search_stores.documents.delete(
            name=document_name, config=types.DeleteDocumentConfig(force=True)
        )

    def upload_markdown(self, path: Path, metadata: dict[str, str], timeout: float = 120.0) -> dict:
        """Upload one Markdown file with custom metadata and wait for indexing."""
        config = types.UploadToFileSearchStoreConfig(
            display_name=metadata.get("slug", path.stem),
            mime_type="text/markdown",
            custom_metadata=[
                types.CustomMetadata(key=k, string_value=v) for k, v in metadata.items() if v is not None
            ],
            chunking_config=types.ChunkingConfig(
                white_space_config=types.WhiteSpaceConfig(
                    max_tokens_per_chunk=CHUNK_MAX_TOKENS,
                    max_overlap_tokens=CHUNK_OVERLAP_TOKENS,
                )
            ),
        )
        operation = self.client.file_search_stores.upload_to_file_search_store(
            file_search_store_name=self.store_name,
            file=str(path),
            config=config,
        )
        operation = self._wait(operation, timeout)
        if operation.error:
            raise RuntimeError(f"Upload failed for {path.name}: {operation.error}")
        response = operation.response
        return {
            "document_name": getattr(response, "document_name", None) if response else None,
            "size_bytes": path.stat().st_size,
        }

    def _wait(self, operation, timeout: float):
        deadline = time.time() + timeout
        while not operation.done:
            if time.time() > deadline:
                raise TimeoutError(f"Upload operation {operation.name} did not finish in {timeout}s")
            time.sleep(2)
            operation = self.client.operations.get(operation)
        return operation

    def count_chunks(self, document_name: str) -> int:
        """Best-effort chunk count for a document by re-reading its indexed state."""
        try:
            doc = self.client.file_search_stores.documents.get(name=document_name)
            # state + size only; chunk count is not exposed directly by the REST API
            return int(getattr(doc, "chunk_count", 0) or 0)
        except Exception:  # pragma: no cover - diagnostics only
            return 0

    def ask(self, question: str, model: str = DEFAULT_MODEL, system_instruction: str | None = None):
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[
                types.Tool(
                    file_search=types.FileSearch(
                        file_search_store_names=[self.store_name],
                        top_k=8,
                    )
                )
            ],
            temperature=0.2,
        )
        return self.client.models.generate_content(model=model, contents=question, config=config)
