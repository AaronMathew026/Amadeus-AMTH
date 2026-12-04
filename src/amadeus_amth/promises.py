"""Spotting a promise of later action in something the agent wrote.

Shared by the chat loop (agent.py), which sends an unbacked promise in a reply
back to be booked, and the heartbeat, which does the same for promises in the
messages a beat or routine sent.
"""

import re

# A reply that promises later action ("I'll keep an eye on it", "check-ins
# every five minutes") with no schedule call behind it in the same exchange.
# Words alone are forgotten: the next turn starts with no memory of them, so
# this is how "I'll watch it" became one look and then silence.
PROMISE = re.compile(
    r"\b(?:I['’]ll|I will|I['’]m going to|I am going to)\s+(?:\w+\s+){0,3}?"
    r"(?:keep (?:an )?eye|check (?:back|in|on|again)|follow up|remind|monitor|watch|ping you|"
    r"get back to you|let you know|circle back|report back|keep you posted|keep checking)"
    r"|\bevery (?:\d+|few|five|ten|fifteen|twenty|thirty) (?:min|mins|minutes|hours?)\b",
    re.IGNORECASE,
)
