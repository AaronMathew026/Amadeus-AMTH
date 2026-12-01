'''
Long-term memory: durable facts in a local ChromaDB store, embedded with bge-m3.

Relevant memories are injected into the model's context ahead of every turn
(Amadeus.chat), and the agent can save and search deliberately through
tools/memory_tool.py.

Two rules keep the store useful as it grows:
  * a new memory that says almost exactly what an old one says replaces it
    rather than piling up beside it, and the newer wording wins, so a changed
    date or a corrected fact updates in place;
  * a search only returns matches that are actually about the query.
'''
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import chromadb
import ollama


EMBEDDING_MODEL = "bge-m3"
# How long Ollama keeps bge-m3 loaded after a call (see embed()). Anything
# Ollama accepts: -1 forever, "30m", 0 to unload at once.
_keep_alive = (os.getenv("EMBED_KEEP_ALIVE") or "-1").strip()
EMBED_KEEP_ALIVE = int(_keep_alive) if _keep_alive.lstrip("-").isdigit() else _keep_alive

# bge-m3 vectors come back from Ollama unit-length, and the collection uses
# Chroma's default squared-L2 distance, so similarity = 1 - distance / 2 is
# the cosine similarity. Measured on the live store: a reworded fact scores
# ~0.97, matches that are really about the query ~0.6-0.65, unrelated text ~0.4.
DUPLICATE_SIMILARITY = 0.93
RELEVANT_SIMILARITY = 0.5


@dataclass
class Memory:
    id: str
    text: str
    saved: str          # ISO timestamp of the first save
    similarity: float   # to the query that found it; 1.0 is identical
    updated: str = ""   # ISO timestamp of the last rewrite, if any


# How much of an id the model and the dashboard are shown; enough to be unique
# in a personal store, short enough not to clutter the context.
SHORT_ID = 8


def format_memories(memories: list[Memory], ids: bool = False) -> str:
    """Memories as the bullet list the model reads, each with its date (and,
    for the retrieve tool, the id forget_memory takes)."""
    return "\n".join(
        f"- {f'[{m.id[:SHORT_ID]}] ' if ids else ''}{m.text} (saved {m.saved[:10]})"
        for m in memories
    )


# The store lives next to this file unless AMADEUS_MEMORY_DIR moves it (a
# Docker volume, or a scratch directory for the tests).
DEFAULT_PATH = os.getenv("AMADEUS_MEMORY_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "semantic_memory"
)


class LongTermMemory:
    def __init__(self, path: str | None = None, embed_fn=None):
        # No host argument: ollama.Client reads OLLAMA_HOST like every other
        # client in the app, so the embeddings follow the chat model into a
        # container instead of always knocking on localhost.
        self.client = ollama.Client()
        self.chroma_client = chromadb.PersistentClient(path=path or DEFAULT_PATH)
        self.collection = self.chroma_client.get_or_create_collection("amadeus_memory")
        # Tests swap the embedding model for a deterministic function.
        self._embed_fn = embed_fn

    def embed(self, text):
        """Return the embedding vector for a single piece of text, or None on failure."""
        if self._embed_fn is not None:
            return self._embed_fn(text)
        try:
            # Every message is embedded for the memory lookup before the model
            # is called, so a bge-m3 that Ollama has unloaded holds the reply
            # up by its load time (~1.3 s from a warm disk cache, longer cold).
            # The old 1h keep_alive still meant the first message after an
            # hour away paid it; -1 keeps the model resident (~1.2 GB RAM).
            embed_response = self.client.embed(
                model=EMBEDDING_MODEL, input=[text], keep_alive=EMBED_KEEP_ALIVE
            )
            return embed_response.embeddings[0]
        except Exception as e:
            print(f"Error during embedding: {e}")
            return None

    def warm(self):
        """Load the embedding model now (at startup), so the first message
        after a restart doesn't wait for it."""
        if self._embed_fn is None and self.embed("warm-up") is not None:
            print(f"[memory] {EMBEDDING_MODEL} loaded.")

    def count(self) -> int:
        return self.collection.count()

    def _nearest(self, vector, top_k) -> list[Memory]:
        if self.count() == 0:
            return []
        results = self.collection.query(
            query_embeddings=[vector],
            n_results=min(top_k, self.count()),
            include=["documents", "metadatas", "distances"],
        )
        return [
            Memory(
                id=memory_id,
                text=text,
                saved=(metadata or {}).get("created_at", ""),
                similarity=1 - distance / 2,
            )
            for memory_id, text, metadata, distance in zip(
                results["ids"][0], results["documents"][0],
                results["metadatas"][0], results["distances"][0],
            )
        ]

    def save_memory(self, text) -> tuple[str, bool] | None:
        """Store `text`. Returns (id, replaced): replaced is True when it
        overwrote a near-identical memory instead of adding a new one.
        None when the embedding or the write failed."""
        vector = self.embed(text)
        if vector is None:
            return None
        now = datetime.now(timezone.utc).isoformat()

        try:
            twin = next(
                (m for m in self._nearest(vector, 1) if m.similarity >= DUPLICATE_SIMILARITY),
                None,
            )
            if twin is not None:
                self.collection.update(
                    ids=[twin.id],
                    embeddings=[vector],
                    documents=[text],
                    metadatas=[{"created_at": twin.saved or now, "updated_at": now}],
                )
                print(f"Memory updated in place ({twin.similarity:.2f} similar to {twin.id}).")
                return twin.id, True

            memory_id = str(uuid.uuid4())
            self.collection.add(
                ids=[memory_id],
                embeddings=[vector],
                documents=[text],
                metadatas=[{"created_at": now}],
            )
            print("Memory saved successfully.")
            return memory_id, False
        except Exception as e:
            print(f"Error during memory saving: {e}")
            return None

    def retrieve_memory(self, query, top_k=5) -> list[Memory] | None:
        """Up to `top_k` memories relevant to `query`, closest first. An empty
        list means nothing relevant; None means the search itself failed."""
        query_vector = self.embed(query)
        if query_vector is None:
            return None
        try:
            return [m for m in self._nearest(query_vector, top_k) if m.similarity >= RELEVANT_SIMILARITY]
        except Exception as e:
            print(f"Error during memory retrieval: {e}")
            return None

    # ---- browsing and correcting (the dashboard and forget_memory) ----

    def list_all(self) -> list[Memory]:
        """Every memory, newest first."""
        if self.count() == 0:
            return []
        results = self.collection.get(include=["documents", "metadatas"])
        memories = [
            Memory(
                id=memory_id, text=text,
                saved=(metadata or {}).get("created_at", ""),
                updated=(metadata or {}).get("updated_at", ""),
                similarity=1.0,
            )
            for memory_id, text, metadata in zip(results["ids"], results["documents"], results["metadatas"])
        ]
        return sorted(memories, key=lambda m: m.updated or m.saved, reverse=True)

    def resolve(self, memory_id: str) -> str | None:
        """The full id for an id or a unique prefix of one."""
        memory_id = memory_id.strip().strip("[]")
        if not memory_id:
            return None
        ids = self.collection.get(include=[])["ids"]
        if memory_id in ids:
            return memory_id
        matches = [i for i in ids if i.startswith(memory_id)]
        return matches[0] if len(matches) == 1 else None

    def get(self, memory_id: str) -> Memory | None:
        full = self.resolve(memory_id)
        if full is None:
            return None
        result = self.collection.get(ids=[full], include=["documents", "metadatas"])
        metadata = (result["metadatas"] or [{}])[0] or {}
        return Memory(full, result["documents"][0], metadata.get("created_at", ""), 1.0, metadata.get("updated_at", ""))

    def delete(self, memory_id: str) -> Memory | None:
        """Forget a memory; returns what it said, or None if there's no such id."""
        memory = self.get(memory_id)
        if memory is None:
            return None
        self.collection.delete(ids=[memory.id])
        print(f"Memory deleted: {memory.id}")
        return memory

    def update(self, memory_id: str, text: str) -> Memory | None:
        """Rewrite a memory in place (re-embedded). None if there's no such id
        or the embedding failed."""
        memory = self.get(memory_id)
        text = text.strip()
        if memory is None or not text:
            return None
        vector = self.embed(text)
        if vector is None:
            return None
        now = datetime.now(timezone.utc).isoformat()
        self.collection.update(
            ids=[memory.id], embeddings=[vector], documents=[text],
            metadatas=[{"created_at": memory.saved or now, "updated_at": now}],
        )
        return Memory(memory.id, text, memory.saved, 1.0, now)
