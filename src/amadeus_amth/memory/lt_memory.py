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


def format_memories(memories: list[Memory]) -> str:
    """Memories as the bullet list the model reads, each with its date."""
    return "\n".join(f"- {m.text} (saved {m.saved[:10]})" for m in memories)


class LongTermMemory:
    def __init__(self):
        self.client = ollama.Client(host="http://localhost:11434")
        self.chroma_client = chromadb.PersistentClient(path=os.path.dirname(os.path.abspath(__file__)) + "/semantic_memory")
        self.collection = self.chroma_client.get_or_create_collection("amadeus_memory")

    def embed(self, text):
        """Return the embedding vector for a single piece of text, or None on failure."""
        try:
            # keep_alive stops Ollama unloading bge-m3 after the default 5
            # minutes, which made the first message after a pause pay a model load.
            embed_response = self.client.embed(
                model=EMBEDDING_MODEL, input=[text], keep_alive="1h"
            )
            return embed_response.embeddings[0]
        except Exception as e:
            print(f"Error during embedding: {e}")
            return None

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
