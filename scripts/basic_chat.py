"""Chat with a running instance from the terminal: type, read, Ctrl-C to quit.

Sends AMADEUS_TOKEN (from the environment or .env) when it is set, and
AMADEUS_URL picks the server (default http://127.0.0.2:8000).
"""

import os

import requests
from dotenv import load_dotenv

load_dotenv()
URL = (os.getenv("AMADEUS_URL") or "http://127.0.0.2:8000").rstrip("/")
TOKEN = (os.getenv("AMADEUS_TOKEN") or "").strip()
HEADERS = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}

try:
    while True:
        message = input("You: ")
        if not message.strip():
            continue
        r = requests.post(f"{URL}/chat", json={"message": message, "speak": False}, headers=HEADERS, timeout=600)
        if r.status_code != 200:
            print("Error:", r.status_code, r.text[:200])
            break
        data = r.json()
        print("Amadeus:", data.get("response", ""))
        for n, option in enumerate(data.get("options") or [], 1):
            print(f"  {n}. {option}")
except KeyboardInterrupt:
    print()
