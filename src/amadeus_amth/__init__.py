"""Amadeus — a personal AI assistant served over a small FastAPI app."""

import uvicorn

# An open chat tab holds GET /events open for as long as it is open, so
# without a limit uvicorn's graceful shutdown waited on it forever: Ctrl-C
# printed "Waiting for connections to close" and only a second Ctrl-C (and a
# screen of tracebacks) stopped the server. Past this many seconds the
# remaining connections are closed; the page reconnects to the new process.
GRACEFUL_SHUTDOWN_SECONDS = 3


def main() -> None:
    uvicorn.run(
        "amadeus_amth.app:app", host="127.0.0.2", port=8000, reload=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
