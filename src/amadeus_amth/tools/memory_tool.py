"""Memory tools — let the model deliberately store and recall long-term memories.

Long-term memory is already injected into the context ahead of every turn (see
Amadeus.chat), but that is a passive, similarity-based lookup against whatever
the user just said. These tools give the model the active half: writing a fact
down because it decided it was worth keeping, and searching for something the
automatic lookup did not surface.

Unlike workspace_tool, the callables here are bound methods on a
LongTermMemory instance rather than module-level functions, so FUNCTIONS is
built by build_functions(lt_mem) instead of being a module constant.
"""

import functools

from ..memory.lt_memory import LongTermMemory, format_memories


def _tool(fn):
    """Same contract as workspace_tool._tool: the model always gets a string
    back, and an unexpected failure is reported rather than unwinding into the
    tool-call loop."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


def build_functions(lt_mem: LongTermMemory) -> dict:
    """Return the FUNCTIONS mapping for a specific LongTermMemory instance.

    The wrappers exist to translate the storage layer's return values — an id
    or None, a list of documents or None — into the plain text the tool-call
    loop feeds back to the model.
    """

    @_tool
    def save_memory(text: str) -> str:
        print(f"[memory] save_memory: {text!r}")
        saved = lt_mem.save_memory(text)
        if saved is None:
            return "Error: the memory could not be saved (embedding failed)."
        memory_id, replaced = saved
        if replaced:
            return f"Updated an existing memory that said nearly the same thing (id {memory_id})."
        return f"Saved to long-term memory (id {memory_id})."

    @_tool
    def retrieve_memory(query: str, top_k: int = 5) -> str:
        print(f"[memory] retrieve_memory: {query!r} (top_k={top_k})")
        memories = lt_mem.retrieve_memory(query, top_k=top_k)
        if memories is None:
            return "Error: the memory search failed (embedding failed)."
        if not memories:
            return "No relevant memories found."
        return format_memories(memories, ids=True)

    @_tool
    def forget_memory(memory_id: str) -> str:
        print(f"[memory] forget_memory: {memory_id!r}")
        forgotten = lt_mem.delete(memory_id)
        if forgotten is None:
            return (
                f"Error: no memory has the id '{memory_id}'. Find it with "
                "retrieve_memory; the id is in [brackets]."
            )
        return f"Forgotten: {forgotten.text!r}."

    return {
        "save_memory": save_memory,
        "retrieve_memory": retrieve_memory,
        "forget_memory": forget_memory,
    }


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": (
                "Stores a piece of information in long-term memory so it can be "
                "recalled in future conversations. Use it for durable facts, "
                "preferences and decisions worth remembering — not for details "
                "that only matter for the current exchange. A memory that says "
                "nearly the same as an existing one replaces it, so saving a "
                "corrected or updated fact is how to change an old one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": (
                            "The fact to remember, written as a single "
                            "self-contained sentence that will still make sense "
                            "without the surrounding conversation."
                        ),
                    }
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "retrieve_memory",
            "description": (
                "Searches long-term memory for entries similar in meaning to a "
                "query and returns the closest matches, each with its [id]. "
                "Relevant memories are already injected automatically each turn, "
                "so use this to look for something that was not surfaced, or to "
                "find the id of a memory to forget."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "What to search for, in natural language.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "The most memories to return; weak matches are dropped. Defaults to 5.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_memory",
            "description": (
                "Deletes a long-term memory that is wrong or no longer true. Get "
                "its id from retrieve_memory. To correct a fact, forget the wrong "
                "one and save the right one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_id": {
                        "type": "string",
                        "description": "The id shown in [brackets] by retrieve_memory.",
                    }
                },
                "required": ["memory_id"],
            },
        },
    },
]
