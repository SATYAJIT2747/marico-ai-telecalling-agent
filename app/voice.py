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


WHISPER_LANG = {"Hindi": "hi", "Tamil": "ta", "Telugu": "te", "Gujarati": "gu", "Kannada": "kn",
                "Malayalam": "ml", "Marathi": "mr", "Bengali": "bn", "Assamese": "as", "Odia": None,
                "English": "en"}
_groq = None


def stt(audio: bytes, filename: str = "speech.webm", language: str | None = None) -> str:
    """Speech -> text with Groq Whisper (free tier, ~0.5 s). The retailer's language is a hint;
    a hint of None lets Whisper auto-detect (handles a mid-call switch to English)."""
    global _groq
    if _groq is None:
        from groq import Groq
        _groq = Groq()
    kw = {"language": WHISPER_LANG.get(language)} if WHISPER_LANG.get(language) else {}
    # Vocabulary hint ONLY (brand names). No example sentences or numbers: on silence Whisper
    # tends to "hallucinate" the prompt text back (it produced "10-20 piece." from nothing).
    r = _groq.audio.transcriptions.create(
        file=(filename, audio), model="whisper-large-v3-turbo", temperature=0,
        prompt="Parachute, Saffola, Livon, Set Wet, Nihar", **kw)
    return clean_transcript(r.text or "")


# Typical Whisper hallucinations on silence / noise.
HALLUCINATIONS = {"thank you", "thanks for watching", "धन्यवाद", "you", "bye", "subtitles by",
                  "parachute, saffola, livon, set wet, nihar"}


def clean_transcript(text: str) -> str:
    t = text.strip()
    core = re.sub(r"[\W_]+", " ", t).strip().lower()
    if len(core) < 2 or core in HALLUCINATIONS:
        return ""
    return t


async def _synth(text: str, voice: str, path):
    # Hard timeout: a late voice is worse than none (the browser then shows text only).
    tmp = path.with_suffix(".part")
    await asyncio.wait_for(edge_tts.Communicate(text, voice, rate="+18%").save(str(tmp)), timeout=6)
    tmp.replace(path)  # only complete files enter the cache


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
