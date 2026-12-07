"""Output verifier: deterministic checks on what the LLM SAYS vs what the tools DID.

The LLM writes the words; these checks make sure the words match the database:
  * claims_unsaved()  - reply says an item is noted/added but it is not in the cart
  * first_question()  - a reply ends at its first question (one question per turn; also
                        stops the model from inventing the retailer's answer after it)
"""
import re
from functools import lru_cache

from .. import db

NOTED_RX = re.compile(r"नोट|noted|note kar|add kar|added|जोड़ (दिया|दिए|लिया|लिए|रहा|रही)|जोड़ लिए|रख (दिया|दिए|लिए)", re.I)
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


UNIT_AFTER = r"\s*(ml|मिली|g\b|gm|ग्राम|kg|किलो|l\b|ltr|litre|liter|लीटर|लिटर|%|rs|rupe|रुप|₹)"
WORD_NUM = {"ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "das": 10, "bees": 20, "pachas": 50,
            "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "दस": 10, "पंद्रह": 15, "बीस": 20,
            "पच्चीस": 25, "तीस": 30, "चालीस": 40, "पचास": 50}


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
        n = len(re.findall(r"(" + "|".join(WORD_NUM) + r")\s*(piece|पीस|pcs|पैकेट|packet)", t))
    return n


def first_question(reply: str) -> str:
    """Cut everything after the first question mark (when more text follows)."""
    m = re.search(r"[?？]", reply)
    if m and len(reply[m.end():].strip()) > 3:
        return reply[:m.end()].strip()
    return reply
