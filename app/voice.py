"""Voice layer (TTS). Free neural voices via edge-tts; the voice is picked from the SCRIPT of
the text, so a mid-call language switch also switches the voice automatically.

STT runs in the browser (Web Speech API, hi-IN / en-IN / ta-IN ...). Production: streaming
STT (e.g. Whisper / an Indic ASR) on the telephony audio, with streaming TTS.
"""
import asyncio
import hashlib
import re

import edge_tts

from .config import ROOT

CACHE = ROOT / "outputs" / "tts"

# Unicode block -> Indian neural voice
SCRIPT_VOICES = [
    (r"[ऀ-ॿ]", "hi-IN-MadhurNeural"),     # Devanagari (Hindi / Marathi)
    (r"[஀-௿]", "ta-IN-ValluvarNeural"),   # Tamil
    (r"[ఀ-౿]", "te-IN-MohanNeural"),      # Telugu
    (r"[઀-૿]", "gu-IN-NiranjanNeural"),   # Gujarati
    (r"[ಀ-೿]", "kn-IN-GaganNeural"),      # Kannada
    (r"[ഀ-ൿ]", "ml-IN-MidhunNeural"),     # Malayalam
    (r"[ঀ-৿]", "bn-IN-BashkarNeural"),    # Bengali
]
DEFAULT_VOICE = "en-IN-PrabhatNeural"
# No free neural voice for Odia (and Assamese is read by the Bengali voice): roadmap item,
# an Indic TTS such as AI4Bharat IndicTTS covers them.


def voice_for(text: str, language: str | None = None) -> str:
    counts = [(len(re.findall(rx, text)), v) for rx, v in SCRIPT_VOICES]
    n, v = max(counts)
    if not n:
        return DEFAULT_VOICE
    if v.startswith("hi-") and language == "Marathi":  # same script, different language
        return "mr-IN-ManoharNeural"
    return v


async def _synth(text: str, voice: str, path):
    await edge_tts.Communicate(text, voice, rate="+8%").save(str(path))


def tts(text: str, language: str | None = None) -> bytes:
    """mp3 bytes for `text`; cached on disk (fillers and greetings repeat a lot)."""
    voice = voice_for(text, language)
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (hashlib.sha1(f"{voice}|{text}".encode()).hexdigest()[:16] + ".mp3")
    if not path.exists():
        try:
            asyncio.run(_synth(text, voice, path))
        except Exception:
            if voice == DEFAULT_VOICE:
                raise
            asyncio.run(_synth(text, "hi-IN-MadhurNeural", path))  # e.g. voice unavailable
    return path.read_bytes()
