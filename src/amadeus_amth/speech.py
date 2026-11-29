"""What a reply sounds like when it is read aloud.

A reply is written for a screen: code blocks, LaTeX, tables, bullet markers,
links, emoji. Sent to the voice as-is, ElevenLabs reads out backslashes and
pipe characters, and a long answer becomes a two-minute monologue nobody
asked for. speakable() turns a reply into something worth hearing:

  * code, display math and tables are replaced by a short "on screen" pointer;
  * inline math, Markdown markup, links and emoji are reduced to their words;
  * past SPOKEN_LIMIT characters only the opening is spoken, which is where
    the conversation style puts the answer anyway, and the listener is told
    the rest is on screen.

Pure text in, text out, so it is tested on its own (tests/test_speech.py).
"""

import re

SPOKEN_LIMIT = 600
ON_SCREEN = "The rest is on screen."

_FENCE = re.compile(r"^ {0,3}(```|~~~).*?^ {0,3}\1[^\n]*$", re.MULTILINE | re.DOTALL)
_DISPLAY_MATH = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]", re.DOTALL)
_INLINE_MATH = re.compile(r"(?<![\\$\w])\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)|\\\((.+?)\\\)")
_TABLE_LINE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s*", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+", re.MULTILINE)
_QUOTE = re.compile(r"^ {0,3}>\s?", re.MULTILINE)
_HR = re.compile(r"^ {0,3}([-*_])(?:\s*\1){2,}\s*$", re.MULTILINE)
_EMPHASIS = re.compile(r"(\*\*\*|\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1")
_CODE_SPAN = re.compile(r"`([^`]+)`")
# Pictographs, dingbats, flags, variation selectors and joiners.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\U00002B00-\U00002BFF\U0000FE0F\U0000200D\U000020E3\U00002190-\U000021FF]"
)
_TEX_COMMAND = re.compile(r"\\([a-zA-Z]+)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _tex_words(tex: str) -> str:
    tex = _TEX_COMMAND.sub(r" \1 ", tex)
    return re.sub(r"[{}^_]", " ", tex)


def _clean(text: str) -> str:
    text = _FENCE.sub("\n(The code is on screen.)\n", text)
    text = _DISPLAY_MATH.sub(" (the formula is on screen) ", text)
    text = _INLINE_MATH.sub(lambda m: _tex_words(m[1] or m[2]), text)
    if _TABLE_LINE.search(text):
        lines = text.splitlines()
        out, in_table = [], False
        for line in lines:
            if _TABLE_LINE.match(line):
                if not in_table:
                    out.append("(There's a table on screen.)")
                in_table = True
            else:
                in_table = False
                out.append(line)
        text = "\n".join(out)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("the link", text)
    text = _HR.sub("", text)
    text = _HEADING.sub("", text)
    text = _QUOTE.sub("", text)
    text = _BULLET.sub("", text)
    for _ in range(2):  # nested emphasis
        text = _EMPHASIS.sub(r"\2", text)
    text = _CODE_SPAN.sub(r"\1", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def speakable(text: str, limit: int = SPOKEN_LIMIT) -> str:
    """The part of `text` worth reading aloud, cleaned for a voice."""
    clean = _clean(text)
    if len(clean) <= limit:
        return clean or "It's on screen."

    spoken = ""
    for paragraph in clean.split("\n\n"):
        candidate = f"{spoken}\n\n{paragraph}".strip()
        if len(candidate) > limit:
            break
        spoken = candidate
    if not spoken:
        # The first paragraph alone is too long: stop at a sentence that fits.
        for sentence in _SENTENCE_END.split(clean):
            candidate = f"{spoken} {sentence}".strip()
            if len(candidate) > limit:
                break
            spoken = candidate
    if not spoken:
        spoken = clean[:limit].rsplit(" ", 1)[0] + "…"
    return f"{spoken}\n\n{ON_SCREEN}"
