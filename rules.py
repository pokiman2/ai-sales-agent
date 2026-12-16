"""Business rules enforced in code, never left to the model."""
import json, re, pathlib
CATALOG = json.loads(pathlib.Path(__file__).with_name("catalog.json").read_text())
OPT_OUT = re.compile(r"^\s*stop\W*$|unsubscribe|(do not|don'?t|stop) (contact|messag|call|email|text)(ing)?( me)?|not to be contacted", re.I)

def opted_out(text): return bool(OPT_OUT.search(text.replace("’", "'")))

def quote(course, discount_pct=0):
    if course not in CATALOG["courses"]: return {"error": "unknown course"}
    if not 0 <= discount_pct <= CATALOG["max_discount_pct"]:
        return {"error": "discount not authorised", "max_pct": CATALOG["max_discount_pct"], "action": "escalate"}
    price = CATALOG["courses"][course]["price"]
    return {"course": course, "list_price": price, "final_price": round(price * (100 - discount_pct) / 100)}

def safe_prices(reply, quoted=()):
    """Reject rupee amounts that are neither list prices nor quoted by the tool."""
    allowed = {c["price"] for c in CATALOG["courses"].values()} | set(quoted)
    found = re.findall(r"(?:₹|Rs\.?|INR)\s*([\d,]+)", reply, re.I)
    return all(int(n.replace(",", "") or 0) in allowed for n in found)
