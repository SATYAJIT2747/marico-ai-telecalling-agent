"""Output verifier: deterministic checks on what the LLM SAYS vs what the tools DID.

The LLM writes the words; these checks make sure the words match the database:
  * claims_unsaved()  - reply says an item is noted/added but it is not in the cart
  * first_question()  - a reply ends at its first question (one question per turn; also
                        stops the model from inventing the retailer's answer after it)
"""
import re
from functools import lru_cache

from .. import db

NOTED_RX = re.compile(r"नोट|\bnote|நோட்|నోట్|ನೋಟ್|નોંધ|নোট|നോട്ട്|add kar|added|जोड़ (दिया|दिए|लिया|लिए|रहा|रही)|जोड़ लिए|रख (दिया|दिए|लिए)", re.I)
TOTAL_RX = re.compile(r"total|टोटल|कुल", re.I)


BRAND_HI = {
    "parachute": ["पैराशूट", "पाराशूट", "पाराशुट", "पैराशुट", "पेराशूट", "पराशूट"],
    "saffola": ["सफोला", "सफ़ोला", "सफ़ोला", "सफोल", "सपोला", "साफोला"],
    "nihar": ["निहार"],
    "livon": ["लिवॉन", "लिवोन", "लिवान"],
    "set wet": ["सेट वेट", "सेटवेट", "सेट वैट"],
}

PACK_RX = re.compile(r"(\d+(?:\.\d+)?|एक|दो|पांच|पाँच|ek|do|paanch)\s*"
                     r"(ml|मिली|मि\.ली|g\b|gm|ग्राम|kg|किलो|l\b|ltr|litre|liter|लीटर|लिटर)", re.I)
_UNIT = {"ml": "ml", "मिली": "ml", "मि.ली": "ml", "g": "g", "gm": "g", "ग्राम": "g", "kg": "kg", "किलो": "kg",
         "l": "litre", "ltr": "litre", "litre": "litre", "liter": "litre", "लीटर": "litre", "लिटर": "litre"}
_NUM = {"एक": "1", "ek": "1", "दो": "2", "do": "2", "पांच": "5", "पाँच": "5", "paanch": "5"}


def pack_sizes(text: str) -> set[str]:
    """'500 ml वाला', 'एक लीटर वाला' -> {'500 ml', '1 litre'} (normalised like Pack_Size)."""
    out = set()
    for num, unit in PACK_RX.findall(text.lower()):
        num = _NUM.get(num, num)
        out.add(f"{num} {_UNIT.get(unit.lower().rstrip('.'), unit)}")
    return out


def norm_pack(pack: str) -> str:
    return " ".join(pack_sizes(pack)) or pack.lower()


@lru_cache(maxsize=1)
def _families() -> list[tuple[str, frozenset]]:
    """alias -> SKUs it can mean, e.g. 'hair gel' -> {P014}, 'nihar' -> {P017, P018}."""
    fam: dict[str, set] = {}
    for p in db.rows("SELECT SKU_ID, Product_Name FROM product_master"):
        name = p["Product_Name"].lower()
        words = name.replace("coconut oil", "").split()
        aliases = {name, " ".join(words)}
        if len(words) >= 3:          # 'set wet hair gel' -> 'hair gel'; 'saffola masala oats' -> 'masala oats'
            aliases.add(" ".join(words[-2:]))
        for a in aliases:
            if len(a) >= 5:
                fam.setdefault(a.strip(), set()).add(p["SKU_ID"])
    # Brand names as speech recognition writes them in Devanagari -> every SKU of that brand.
    for brand, spellings in BRAND_HI.items():
        skus = {p["SKU_ID"] for p in db.rows("SELECT SKU_ID, Product_Name FROM product_master")
                if p["Product_Name"].lower().startswith(brand)}
        for sp in spellings:
            fam.setdefault(sp, set()).update(skus)
    # longest alias first, so 'saffola masala oats' wins over 'saffola oats'
    return sorted(((a, frozenset(s)) for a, s in fam.items()), key=lambda x: -len(x[0]))


def mentioned_families(text: str) -> list[tuple[str, frozenset]]:
    t, out = text.lower(), []
    for alias, skus in _families():
        if alias in t:
            out.append((alias, skus))
            t = t.replace(alias, " ")  # don't double-count a shorter alias inside it
    return out


def claims_unsaved(reply: str, cart_skus: set) -> list[str]:
    """Products the reply claims as noted/added that are not in the cart."""
    if not NOTED_RX.search(reply):
        return []
    # only the sentence(s) carrying the claim; a suggestion question elsewhere is fine
    claims = [s for s in re.split(r"(?<=[।.!?])\s*", reply) if NOTED_RX.search(s)]
    return [alias for s in claims for alias, skus in mentioned_families(s) if not skus & cart_skus]


# Number words in the languages the retailers speak (speech-to-text often writes words, not digits).
_LANG_NUMS = {
    # Hindi / Marathi (Devanagari) + Hinglish
    "छह": 6, "सात": 7, "आठ": 8, "नौ": 9, "बारह": 12, "दोन": 2, "पाच": 5, "दहा": 10, "बारा": 12,
    "पंधरा": 15, "पन्नास": 50, "chhe": 6, "saat": 7, "aath": 8, "nau": 9, "barah": 12, "pandrah": 15,
    "pachchis": 25, "tees": 30, "chalis": 40,
    # Tamil
    "ஒன்று": 1, "இரண்டு": 2, "மூன்று": 3, "நான்கு": 4, "ஐந்து": 5, "ஆறு": 6, "ஏழு": 7, "எட்டு": 8,
    "ஒன்பது": 9, "பத்து": 10, "பன்னிரண்டு": 12, "பதினைந்து": 15, "இருபது": 20, "இருபத்தைந்து": 25,
    "முப்பது": 30, "ஐம்பது": 50,
    # Telugu
    "ఒకటి": 1, "రెండు": 2, "మూడు": 3, "నాలుగు": 4, "ఐదు": 5, "ఆరు": 6, "ఏడు": 7, "ఎనిమిది": 8,
    "తొమ్మిది": 9, "పది": 10, "పన్నెండు": 12, "పదిహేను": 15, "ఇరవై": 20, "ముప్పై": 30, "యాభై": 50,
    # Kannada
    "ಒಂದು": 1, "ಎರಡು": 2, "ಮೂರು": 3, "ನಾಲ್ಕು": 4, "ಐದು": 5, "ಹತ್ತು": 10, "ಹನ್ನೆರಡು": 12,
    "ಹದಿನೈದು": 15, "ಇಪ್ಪತ್ತು": 20, "ಮೂವತ್ತು": 30, "ಐವತ್ತು": 50,
    # Gujarati
    "એક": 1, "બે": 2, "ત્રણ": 3, "ચાર": 4, "પાંચ": 5, "દસ": 10, "બાર": 12, "પંદર": 15, "વીસ": 20,
    "ત્રીસ": 30, "પચાસ": 50,
    # Bengali
    "এক": 1, "দুই": 2, "তিন": 3, "চার": 4, "পাঁচ": 5, "দশ": 10, "বারো": 12, "পনেরো": 15, "কুড়ি": 20,
    "ত্রিশ": 30, "পঞ্চাশ": 50,
    # Malayalam
    "ഒന്ന്": 1, "രണ്ട്": 2, "മൂന്ന്": 3, "നാല്": 4, "അഞ്ച്": 5, "പത്ത്": 10, "പന്ത്രണ്ട്": 12,
    "പതിനഞ്ച്": 15, "ഇരുപത്": 20, "മുപ്പത്": 30, "അമ്പത്": 50,
}
PIECE_WORDS = r"piece|pieces|pis|पीस|pcs|packet|पैकेट|pack|sachet|bottle|बोतल|nag|नग|பீஸ்|పీస్|ಪೀಸ್|પીસ|পিস|പീസ്"

UNIT_AFTER = r"\s*(ml|मिली|g\b|gm|ग्राम|kg|किलो|l\b|ltr|litre|liter|लीटर|लिटर|%|rs|rupe|रुप|₹)"
WORD_NUM = {"ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "das": 10, "bees": 20, "pachas": 50,
            "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "दस": 10, "पंद्रह": 15, "बीस": 20,
            "पच्चीस": 25, "तीस": 30, "चालीस": 40, "पचास": 50, **_LANG_NUMS}


def order_quantities(text: str) -> int:
    """How many separate order quantities the retailer gave ('500 ml ka 20 aur 1 litre ka 30' -> 2).
    Pack sizes (500 ml, 1 litre), money and ranges ('20-50') are not counted."""
    t = text.lower()
    if re.search(r"\d+\s*(-|–|से|se|ya|या|or|to)\s*\d+", t):
        return 0  # a range: handled by the QTY_RANGE guard, not here
    n = 0
    for m in re.finditer(r"\d+", t):
        if not re.match(UNIT_AFTER, t[m.end():]):
            n += 1
    if n == 0:  # spoken number words, only when followed by piece
        n = sum(1 for tok, nxt in zip(_tokens(t), _tokens(t)[1:] + [""])
                if tok in WORD_NUM and re.fullmatch(PIECE_WORDS, nxt))
    return n


AFFIRM = re.compile(r"haan|han\b|ha\b|yes|ok\b|okay|theek|thik|wahi|same|sahi|chalega|jitna|utna|bhej do|confirm|कन्फर्म|ஆமாம்|சரி|கன்ஃபர்ம்|అవును|సరే|ಹೌದು|ಸರಿ|હા|બરાબર|হ্যাঁ|ঠিক|അതെ|ശരി|होय|"
                    r"kar do|हाँ|हां|ठीक|वही|सही|चलेगा|जितना|उतना|भेज दो|कर दो", re.I)
NEG_RX = re.compile(r"இல்லை|లేదు|ಇಲ್ಲ|ના\b|না\b|ഇല്ല|नाही|\bnahi|nahin|नहीं|\bno\b|mat\b|मत|ruko|रुको", re.I)
_AMBIG_WORDS = {"ek", "do", "एक", "दो"}   # also verbs/articles ("bhej do", "ek baat"): need a unit after
_QTY_UNIT = r"(" + PIECE_WORDS + r"|darjan|दर्जन|dozen)"


def _tokens(t: str) -> list[str]:
    # whitespace/punctuation split: works for every Indian script (vowel signs are not \w)
    return [x for x in re.split(r"[\s,.;:!?।()\[\]\-–]+", t) if x]


def spoken_quantities(text: str) -> set[int]:
    """Every quantity a speaker actually said: digits (not pack sizes or money), number words,
    and dozens ('do darjan' -> 24). Used to check that a saved qty came from the retailer."""
    t = text.lower()
    out = set()
    for m in re.finditer(r"\d+", t):
        if not re.match(UNIT_AFTER, t[m.end():]):
            out.add(int(m.group()))
    toks = _tokens(t)
    for tok, nxt in zip(toks, toks[1:] + [""]):
        if tok in WORD_NUM and (tok not in _AMBIG_WORDS or re.fullmatch(_QTY_UNIT, nxt)):
            out.add(WORD_NUM[tok])
    for m in re.finditer(r"(\d+|" + "|".join(WORD_NUM) + r")?\s*(darjan|dozen|दर्जन)", t):
        n = m.group(1)
        k = int(n) if n and n.isdigit() else WORD_NUM.get(n, 1) if n else 1
        out.add(12 * k)
    return out


def first_question(reply: str) -> str:
    """Cut everything after the first question mark (when more text follows)."""
    m = re.search(r"[?？]", reply)
    if m and len(reply[m.end():].strip()) > 3:
        return reply[:m.end()].strip()
    return reply
