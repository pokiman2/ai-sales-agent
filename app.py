import json, os, sqlite3, time, uuid, collections
from datetime import datetime, timedelta, timezone
import urllib.request
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from rules import CATALOG, opted_out, quote, safe_prices

MODEL = os.getenv("CHAT_MODEL", "gemini-3.8-flash")
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "gemini-3.5-flash-lite")
ADMIN = os.getenv("ADMIN_TOKEN")
API = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
app = FastAPI()

def db():
    c = sqlite3.connect(os.getenv("DB_PATH", "sales.db")); c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS leads(id TEXT PRIMARY KEY, consent INT, status TEXT DEFAULT 'new',
      profile TEXT DEFAULT '{}', followup_at TEXT, followups INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS messages(lead TEXT, role TEXT, text TEXT, at TEXT);
    CREATE TABLE IF NOT EXISTS calls(model TEXT, seconds REAL, tokens_in INT, tokens_out INT, ok INT);""")
    return c

def now(): return datetime.now(timezone.utc)

def tool(name, desc, props):
    return {"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": list(props)}}
S = {"type": "string"}
TOOLS = [
  tool("get_quote", "Get an authorised price", {"course": S, "discount_pct": {"type": "number"}}),
  tool("update_lead", "Record qualification after learning something", {
    "goal": S, "course": S, "intent": {"type": "string", "enum": ["low", "medium", "high"]},
    "objection": S, "status": {"type": "string", "enum": ["qualifying", "qualified", "converted", "lost"]}, "summary": S}),
  tool("schedule_followup", "Schedule a follow-up or callback the customer agreed to", {"hours_from_now": {"type": "number"}}),
  tool("escalate", "Hand over to a human", {"reason": S})]

SYSTEM = """You are the AI sales assistant for this business. Say you are an AI if asked.
Facts: {catalog}
Understand the goal, background, time and budget, one question at a time. Recommend a fit and handle objections honestly.
Use only these facts. Never criticise or invent facts about competitors. If information is missing or contradictory, ask or escalate.
Prices and discounts come from get_quote. Conversion means the customer confirms they want to enrol; then escalate for payment.
Keep replies short. Known lead profile: {profile}"""

def run_tool(c, lead, name, a, quoted):
    if name == "get_quote":
        r = quote(a["course"], a["discount_pct"])
        if "final_price" in r: quoted.add(r["final_price"])
        return r
    if name == "update_lead":
        c.execute("UPDATE leads SET profile=?, status=? WHERE id=?", (json.dumps(a), a["status"], lead))
    elif name == "schedule_followup":
        if not c.execute("SELECT consent FROM leads WHERE id=?", (lead,)).fetchone()[0]:
            return {"error": "no follow-up consent"}
        at = now() + timedelta(hours=max(1, a["hours_from_now"]))
        c.execute("UPDATE leads SET followup_at=? WHERE id=?", (at.isoformat(), lead))
    elif name == "escalate":
        c.execute("UPDATE leads SET status='escalated', followup_at=NULL, profile=json_set(profile,'$.escalation',?) WHERE id=?", (a["reason"], lead))
    return {"ok": True}

def llm(c, system, contents):
    body = json.dumps({"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                       "tools": [{"functionDeclarations": TOOLS}]}).encode()
    for model in (MODEL, FALLBACK_MODEL):
        t = time.time()
        try:
            req = urllib.request.Request(API.format(model), body,
                  {"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]})
            with urllib.request.urlopen(req, timeout=30) as res: r = json.load(res)
            content = r["candidates"][0]["content"]; content["parts"]
            u = r.get("usageMetadata", {})
            c.execute("INSERT INTO calls VALUES(?,?,?,?,1)", (model, time.time()-t, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)))
            return content
        except Exception as e:
            print("model failed:", model, e, getattr(e, "read", lambda: b"")()[:300])
            c.execute("INSERT INTO calls VALUES(?,?,0,0,0)", (model, time.time()-t))
    raise RuntimeError("all models failed")

def agent(c, lead, instruction=None):
    row = c.execute("SELECT * FROM leads WHERE id=?", (lead,)).fetchone()
    hist = c.execute("SELECT role,text FROM messages WHERE lead=? ORDER BY rowid DESC LIMIT 30", (lead,)).fetchall()[::-1]
    msgs = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]} for m in hist]
    if instruction: msgs.append({"role": "user", "parts": [{"text": instruction}]})
    system = SYSTEM.format(catalog=json.dumps(CATALOG), profile=row["profile"])
    quoted = set()
    for _ in range(5):
        content = llm(c, system, msgs)
        calls = [p["functionCall"] for p in content["parts"] if "functionCall" in p]
        if not calls:
            text = "".join(p.get("text", "") for p in content["parts"] if not p.get("thought"))
            if text and safe_prices(text, quoted): return text
            break
        msgs.append(content)
        results = []
        for f in calls:
            try: out = run_tool(c, lead, f["name"], f.get("args", {}), quoted)
            except Exception as e: out = {"error": str(e)}
            reply = {"name": f["name"], "response": out}
            if "id" in f: reply["id"] = f["id"]
            results.append({"functionResponse": reply})
        msgs.append({"role": "user", "parts": results})
    raise RuntimeError("no safe reply")

def save(c, lead, role, text):
    c.execute("INSERT INTO messages VALUES(?,?,?,?)", (lead, role, text, now().isoformat()))

class Lead(BaseModel): consent: bool = False
class Msg(BaseModel): text: str

@app.post("/leads")
def new_lead(l: Lead):
    with db() as c:
        i = str(uuid.uuid4()); c.execute("INSERT INTO leads(id,consent) VALUES(?,?)", (i, l.consent))
    return {"id": i}

@app.post("/chat/{lead}")
def chat(lead: str, m: Msg):
    with db() as c:
        if not c.execute("SELECT 1 FROM leads WHERE id=?", (lead,)).fetchone(): raise HTTPException(404)
        save(c, lead, "user", m.text[:2000]); c.commit()
        if opted_out(m.text):
            c.execute("UPDATE leads SET consent=0, status='opted_out', followup_at=NULL WHERE id=?", (lead,))
            reply = "Understood. We won't contact you again."
        else:
            c.execute("UPDATE leads SET followup_at=NULL WHERE id=?", (lead,))
            try: reply = agent(c, lead)
            except Exception:
                run_tool(c, lead, "escalate", {"reason": "AI failure"}, set())
                reply = "I can't answer that reliably right now, so I've flagged it for our team."
        save(c, lead, "assistant", reply)
    return {"reply": reply}

def admin(token):
    if not ADMIN or token != ADMIN: raise HTTPException(401)

@app.post("/jobs/followups")
def followups(x_token: str = Header("")):
    admin(x_token); sent = 0
    with db() as c:
        due = c.execute("SELECT id FROM leads WHERE consent=1 AND followups<3 AND followup_at<=? AND status NOT IN ('opted_out','escalated','converted','lost')", (now().isoformat(),)).fetchall()
        for r in due:
            try: text = agent(c, r["id"], "[System: write one short, polite follow-up using the earlier context.]")
            except Exception: continue
            save(c, r["id"], "assistant", text)
            c.execute("UPDATE leads SET followups=followups+1, followup_at=NULL WHERE id=?", (r["id"],)); c.commit(); sent += 1
    return {"sent": sent}

@app.get("/report")
def report(x_token: str = Header("")):
    admin(x_token)
    with db() as c:
        leads = c.execute("SELECT * FROM leads").fetchall()
        calls = c.execute("SELECT COUNT(*) n, AVG(seconds) latency, SUM(tokens_in) tokens_in, SUM(tokens_out) tokens_out, SUM(1-ok) failures FROM calls").fetchone()
    p = [json.loads(r["profile"]) for r in leads]
    return {"leads": len(leads), "funnel": collections.Counter(r["status"] for r in leads),
            "demand": collections.Counter(x["course"] for x in p if x.get("course")),
            "objections": collections.Counter(x["objection"] for x in p if x.get("objection")),
            "lead_summaries": [{"id": r["id"], "status": r["status"], **x} for r, x in zip(leads, p)],
            "ai": dict(calls)}

@app.get("/", response_class=HTMLResponse)
def home():
    return """<meta name=viewport content="width=device-width"><h3>Pokiman AI Cred Resolve AI Agent</h3>
<label><input type=checkbox id=k> You may follow up with me</label><div id=log></div>
<input id=t placeholder="Type a message"><button onclick=go()>Send</button>
<script>let id;const add=s=>{const p=document.createElement('p');p.textContent=s;log.append(p)};
const post=(u,b)=>fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json());
async function go(){const v=t.value;if(!v)return;t.value='';add('You: '+v);
id=id||(await post('/leads',{consent:k.checked})).id;add('AI: '+(await post('/chat/'+id,{text:v})).reply)}</script>"""
