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


def first_question(reply: str) -> str:
    """Cut everything after the first question mark (when more text follows)."""
    m = re.search(r"[?？]", reply)
    if m and len(reply[m.end():].strip()) > 3:
        return reply[:m.end()].strip()
    return reply
