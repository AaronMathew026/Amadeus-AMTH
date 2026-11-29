"""Small pure pieces: the clock, the persona name, the spoken version of a reply."""

from datetime import datetime

from amadeus_amth import clock, persona, speech
from amadeus_amth.heartbeat import Routine


# ---- quiet hours ----

def at(hour, minute=0):
    return datetime(2026, 11, 29, hour, minute)


def test_quiet_hours_across_midnight():
    assert clock.quiet_now(at(23), "23-7")
    assert clock.quiet_now(at(3), "23-7")
    assert not clock.quiet_now(at(7), "23-7")
    assert not clock.quiet_now(at(22, 59), "23-7")


def test_quiet_hours_same_day_and_off():
    assert clock.quiet_now(at(13), "12-14")
    assert not clock.quiet_now(at(14), "12-14")
    assert not clock.quiet_now(at(3), "")
    assert not clock.quiet_now(at(3), "nonsense")


def test_quiet_ends_at():
    assert clock.quiet_ends_at(at(23, 30), "23-7") == datetime(2026, 11, 30, 7)
    assert clock.quiet_ends_at(at(3), "23-7") == datetime(2026, 11, 29, 7)
    assert clock.quiet_ends_at(at(12), "23-7") == at(12)


# ---- routines ----

def test_routine_runs_today_then_tomorrow():
    brief = Routine("morning_brief", "Morning brief", "07:30", None, "morning-brief")
    assert brief.next_run(at(6), None) == at(7, 30)
    assert brief.next_run(at(8), None) == at(7, 30)  # inside the grace window: due now
    assert brief.next_run(at(8), "2026-11-29") == datetime(2026, 11, 30, 7, 30)
    assert brief.next_run(at(11), None) == datetime(2026, 11, 30, 7, 30)  # grace window over


def test_weekly_routine_finds_its_day():
    digest = Routine("weekly_digest", "Weekly digest", "18:00", 6, "weekly-digest")
    # 2026-11-29 is a Sunday.
    assert digest.next_run(at(12), None) == at(18)
    assert digest.next_run(at(12), "2026-11-29") == datetime(2026, 12, 6, 18)


# ---- the persona's name ----

def test_parse_name_strips_markup_emoji_and_asides():
    identity = "# IDENTITY.md\n\n- **Name:** Aemeath ✨ (formerly Fleet Snowfluff, campus idol)\n- **Vibe:** bubbly"
    assert persona.parse_name(identity) == "Aemeath"


def test_parse_name_variants():
    assert persona.parse_name("Name: Ada Lovelace") == "Ada Lovelace"
    assert persona.parse_name("**Name**: Kurisu — the assistant") == "Kurisu"
    assert persona.parse_name("no name line here") is None


def test_persona_name_falls_back(workspace):
    assert persona.persona_name() == persona.DEFAULT_NAME
    (workspace / "IDENTITY.md").write_text("- **Name:** Nova ✨", encoding="utf-8")
    assert persona.persona_name() == "Nova"


# ---- speech ----

def test_speakable_drops_code_math_tables_and_markup():
    reply = (
        "**Merge sort** is $O(n \\log n)$. Here's why ✨\n\n"
        "```python\ndef f():\n    pass\n```\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "- see [the docs](https://example.com)\n"
    )
    spoken = speech.speakable(reply)
    assert "```" not in spoken and "def f" not in spoken
    assert "|" not in spoken and "**" not in spoken and "$" not in spoken
    assert "✨" not in spoken and "https" not in spoken
    assert "Merge sort" in spoken and "log" in spoken
    assert "code is on screen" in spoken and "table on screen" in spoken
    assert "the docs" in spoken


def test_speakable_cuts_long_replies_at_a_paragraph():
    reply = "\n\n".join(f"Paragraph {n}. " + "word " * 40 for n in range(10))
    spoken = speech.speakable(reply, limit=600)
    assert len(spoken) < 700
    assert spoken.startswith("Paragraph 0.")
    assert spoken.endswith(speech.ON_SCREEN)


def test_speakable_short_reply_unchanged():
    assert speech.speakable("Morning! Nothing on fire.") == "Morning! Nothing on fire."
    assert speech.speakable("```\nonly code\n```") == "(The code is on screen.)"
