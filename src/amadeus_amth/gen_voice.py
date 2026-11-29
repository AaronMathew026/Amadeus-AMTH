from dotenv import load_dotenv
from elevenlabs import ElevenLabs
import asyncio
import hashlib
import os
import shutil
from pathlib import Path
import ollama

from .speech import speakable


load_dotenv()

ollama = ollama.Client()


elevenlabs = ElevenLabs(api_key=os.getenv("ELEVEN_LABS_API_KEY"))
# Both live in .env and nowhere else: VOICE_ID is the ElevenLabs voice replies
# are spoken in, TAGGING_PROMPT the system prompt for the beam call below.
VOICE_ID = (os.getenv("VOICE_ID") or "").strip()
TAGGING_PROMPT = (os.getenv("TAGGING_PROMPT") or "").strip()


def auto_tag(text):
    # Without a prompt beam has no instructions to tag by; speak the text as is.
    if not TAGGING_PROMPT:
        print("[voice] TAGGING_PROMPT is not set in .env; speaking the reply untagged.")
        return text
    # beam reasons at length before it tags anything. Over the same replies its
    # default effort averaged 8.8 s (worst 16.7 s, up to 30 s in other runs);
    # "low" averaged 5.5 s (worst 8.6 s) with every expansion still right. The
    # cost: on "low" it now and then uses a tag that is not on the prompt's list
    # ([warmly] and [fast] in testing).
    response = ollama.chat(
        model="beam:cloud",
        think="low",
        messages = [
            {"role": "system", "content": TAGGING_PROMPT},
            {"role": "user", "content": text},
        ]
    )
    tagged_text = response.message.content.strip()
    print(f"Auto-tagged text: {tagged_text}")
    return tagged_text or text



VOICE_DIR = Path(__file__).resolve().parents[2] / "voice"
# Replies whose audio is kept for replay; older ones are deleted.
KEEP_REPLAYS = 5


def voice_id_for(text):
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]


def replay_path(clip_id):
    return VOICE_DIR / f"{clip_id}.mp3"


def _prune():
    clips = sorted(VOICE_DIR.glob("????????????????.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in clips[KEEP_REPLAYS:]:
        old.unlink(missing_ok=True)


def gen_voice(text):
    """Speak `text`, keep the clip for replay, and return its id."""
    if not VOICE_ID:
        raise RuntimeError("VOICE_ID is not set in .env; no voice to speak in.")
    text_id = voice_id_for(text)
    # The clip is keyed by the reply as shown, but what is spoken is the
    # voice-friendly version: no code, LaTeX or tables read out, and only the
    # opening of a long reply (speech.py).
    spoken = auto_tag(speakable(text))
    audio = elevenlabs.text_to_speech.convert(
        text=spoken,
        voice_id = VOICE_ID,
        model_id = "eleven_v4_turbo",
        output_format = "mp3_44100_128"
    )

    VOICE_DIR.mkdir(exist_ok=True)
    clip = replay_path(text_id)
    # Written under a temporary name and renamed into place, so a clip on disk
    # is always a whole one: a stream that dies halfway leaves no truncated
    # clip behind to be served and replayed as if it were finished.
    part = clip.with_name(clip.name + ".part")
    try:
        with part.open("wb") as f:
            for chunk in audio:
                f.write(chunk)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, clip)
    shutil.copyfile(clip, VOICE_DIR / "output.mp3")
    _prune()
    return text_id


# Clips still being generated, by id. A reply's text goes out as soon as it is
# written and its voice follows; whoever asks for the clip in between waits on
# the generation here instead of finding nothing.
_generating = {}


def speak(text):
    """Start voicing `text` in the background and return its clip id at once.

    A clip already on disk, or already on its way, is not generated twice.
    Called from the event loop.
    """
    clip_id = voice_id_for(text)
    if clip_id not in _generating and not replay_path(clip_id).is_file():
        _generating[clip_id] = asyncio.create_task(_generate(clip_id, text))
    return clip_id


async def _generate(clip_id, text):
    try:
        await asyncio.to_thread(gen_voice, text)
        print(f"Generated voice for reply: {text}")
    except Exception as e:
        print(f"[voice] Generation failed: {e!r}")
    finally:
        _generating.pop(clip_id, None)


def has_clip(clip_id):
    """True once a clip exists or is being generated."""
    return clip_id in _generating or replay_path(clip_id).is_file()


async def clip_path(clip_id):
    """The clip's file, once it is ready — or None if it never will be.

    The wait is shielded: a listener giving up on it must not cancel the
    generation for everyone else.
    """
    task = _generating.get(clip_id)
    if task is not None:
        await asyncio.shield(task)
    path = replay_path(clip_id)
    return path if path.is_file() else None


if __name__ == "__main__":
    text = """Hey twin, how are you doing?"""
    gen_voice(text)


