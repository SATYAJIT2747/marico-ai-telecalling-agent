"""Deterministic intent hints (regex, zero LLM cost, ~0 ms).

The latest retailer message is scanned for high-risk intents; matching hints are appended
to the system prompt for THIS turn only. The LLM still writes the reply, but it cannot
"miss" a complaint or a box-quantity just because the conversation was busy with an order.
Production: a small classifier (or the STT vendor's intent model) in place of the regexes.
"""
import re

INTENTS = [
    ("COMPLAINT", r"galat|kam aay|kam aaye|kam the|kam tha|damage|toota|tuta|expired|complain|shikayat|शिकायत|गलत|कम आ|टूट|wrong|missing|short",
     "The retailer is COMPLAINING about a past order/delivery. Apologise, ask the key details if "
     "missing, call escalate_to_human(category=COMPLAINT, details), tell them the team will follow "
     "up, THEN gently ask if they still want today's order."),
    ("BOX_UNIT", r"\b(box|boxes|carton|peti|case|dabba|dibba)\b|डिब्ब|पेटी|बॉक्स|कार्टन",
     "The retailer used a BOX/CARTON/PETI unit. There is NO known conversion: do not add anything, "
     "ask how many PIECES they want (unless they already gave the piece count in this message)."),
    ("DISCOUNT", r"discount|scheme|offer|chhoot|छूट|डिस्काउंट|skim|margin|credit|udhaar|उधार",
     "The retailer asks about discount/scheme/credit. Do NOT promise or invent any; say the sales "
     "representative will call about it and call escalate_to_human(category=DISCOUNT_REQUEST)."),
    ("HUMAN", r"insaan|human|representative|salesman|sales rep|manager|kisi se baat|असली|इंसान|आदमी से",
     "The retailer wants a HUMAN. Do not argue: escalate_to_human(category=HUMAN_REQUEST), tell them "
     "a sales representative will call back, end_call(ESCALATED)."),
    ("DNC", r"call mat|phone mat|dobara mat|don'?t call|do not call|number hata|कॉल मत|फोन मत|दोबारा मत",
     "The retailer does NOT want calls: mark_do_not_call, apologise, end_call(DO_NOT_CALL)."),
    ("BUSY", r"busy|baad me|baad mein|later|abhi nahi.*(call|baat)|बाद में|व्यस्त|बिज़ी",
     "The retailer may be BUSY: if they ask for a later call, schedule_callback(their time) and "
     "end_call(CALLBACK) without pushing an order."),
]


PACK_SIZES = {"100", "150", "200", "250", "340", "500"}  # catalogue pack sizes (ml / g)
RANGE_RX = (r"\b\d{1,3}\s*(-|–|to|se|से|ya|या|or)\s*\d{1,3}\b"            # "15-20", "15 se 20"
            r"|\b\d{3,4}\b(?!\s*(rs|rupe|rupa|₹|रुप|ml|g\b|gm|kg|litre|liter|लीटर|ग्राम))")  # "1520"


def detect(text: str) -> list[tuple[str, str]]:
    t = text.lower()
    hits = [(name, hint) for name, rx, hint in INTENTS if re.search(rx, t)]
    ranges = [m.group(0) for m in re.finditer(RANGE_RX, t)]
    if any(r.strip() not in PACK_SIZES for r in ranges):
        hits.append(("QTY_RANGE", "The quantity looks like a RANGE or two numbers merged by speech "
                     "recognition (e.g. '1520' is probably '15-20', not rupees). Do not pick one: ask "
                     "which exact number of pieces they want, e.g. '15 या 20 piece?'."))
    letters = [c for c in text if c.isalpha()]
    eng = set(re.findall(r"\b(please|can|could|what|which|yes|that's|thats|you|your|english|want|need|"
                         r"continue|also|add|how|much|send|the order|confirm|okay|thank)\b", t))
    if len(letters) >= 8 and sum(c.isascii() for c in letters) / len(letters) > 0.9 and len(eng) >= 2:
        hits.append(("ENGLISH", "The retailer is speaking ENGLISH: reply in English."))
    return hits


def mentions_box_without_pieces(text: str) -> bool:
    t = text.lower()
    box = re.search(INTENTS[1][1], t)
    pieces = re.search(r"piece|pcs|pc\b|पीस|nag|नग|units?|bottle", t)
    return bool(box) and not pieces
