"""Assistente Agenda Edu: recebe notificações do celular, usa Claude para
identificar as que exigem ação e envia lembretes pelo Telegram."""
import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import anthropic

TOKEN = os.environ["WEBHOOK_TOKEN"]
TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHAT_ID"]
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
TZ = ZoneInfo(os.environ.get("TZ_NAME", "America/Sao_Paulo"))
DB_PATH = os.environ.get("DB_PATH", "agenda.db")
PORT = int(os.environ.get("PORT", "8080"))
REMIND_HOUR = int(os.environ.get("REMIND_HOUR", "7"))  # hora do lembrete no dia

client = anthropic.Anthropic()
db_lock = threading.Lock()
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.execute("""CREATE TABLE IF NOT EXISTS msgs(
  hash TEXT PRIMARY KEY, received TEXT, body TEXT)""")
db.execute("""CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, due TEXT,
  done INTEGER DEFAULT 0, last_reminded TEXT)""")
db.commit()

PROMPT = """Você analisa mensagens do app escolar Agenda Edu recebidas por uma mãe/pai.
Hoje é {today} ({weekday}). Decida se a mensagem exige uma AÇÃO do responsável
(comprar/levar material, assinar ou devolver documento, pagar algo, enviar
autorização, preparar fantasia/trabalho, comparecer a reunião, etc.).
Avisos puramente informativos (cardápio, fotos, "tarefa feita") NÃO exigem ação.

Responda APENAS com JSON:
{{"action_required": bool, "task": "o que fazer, curto e direto",
 "due": "YYYY-MM-DD ou null", "urgency": "alta|media|baixa"}}
Se a data não estiver explícita, deduza pela referência (ex.: "sexta") ou use null.

Mensagem:
\"\"\"{text}\"\"\""""


def telegram(text):
    data = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text}).encode()
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    urllib.request.urlopen(url, data, timeout=15).read()


def classify(text):
    now = datetime.now(TZ)
    resp = client.messages.create(
        model=MODEL,
        max_tokens=300,
        messages=[{"role": "user", "content": PROMPT.format(
            today=now.strftime("%Y-%m-%d"),
            weekday=now.strftime("%A"), text=text)}],
    )
    raw = resp.content[0].text
    return json.loads(raw[raw.index("{"):raw.rindex("}") + 1])


def handle(title, text):
    body = f"{title}\n{text}".strip()
    h = hashlib.sha256(body.encode()).hexdigest()
    with db_lock:
        if db.execute("SELECT 1 FROM msgs WHERE hash=?", (h,)).fetchone():
            return {"status": "duplicate"}
        db.execute("INSERT INTO msgs VALUES(?,?,?)",
                   (h, datetime.now(TZ).isoformat(), body))
        db.commit()
    result = classify(body)
    if not result.get("action_required"):
        return {"status": "no_action"}
    due = result.get("due")
    with db_lock:
        cur = db.execute("INSERT INTO tasks(task,due) VALUES(?,?)",
                         (result["task"], due))
        db.commit()
        tid = cur.lastrowid
    prazo = f"\n📅 Prazo: {datetime.strptime(due, '%Y-%m-%d'):%d/%m}" if due else ""
    telegram(f"📌 Agenda Edu — ação necessária ({result.get('urgency', '?')})\n"
             f"{result['task']}{prazo}\n\n"
             f"Para marcar como feito, responda: /feito {tid}\n\n"
             f"Mensagem original:\n{body[:500]}")
    return {"status": "task_created", "id": tid}


def reminder_loop():
    """Lembra de tarefas pendentes: na manhã do prazo e na véspera;
    sem prazo, 1x por dia."""
    while True:
        now = datetime.now(TZ)
        if now.hour >= REMIND_HOUR:
            today = now.date()
            with db_lock:
                rows = db.execute(
                    "SELECT id,task,due,last_reminded FROM tasks WHERE done=0"
                ).fetchall()
            for tid, task, due, last in rows:
                if last == today.isoformat():
                    continue
                if due:
                    d = datetime.strptime(due, "%Y-%m-%d").date()
                    if d - today > timedelta(days=1):
                        continue
                    when = ("⚠️ ATRASADO" if d < today
                            else "HOJE" if d == today else "amanhã")
                    msg = f"⏰ Lembrete ({when}): {task}"
                else:
                    msg = f"⏰ Pendente: {task}"
                telegram(f"{msg}\n/feito {tid}")
                with db_lock:
                    db.execute("UPDATE tasks SET last_reminded=? WHERE id=?",
                               (today.isoformat(), tid))
                    db.commit()
        time.sleep(600)


def telegram_poll_loop():
    """Escuta '/feito N' e '/pendentes' no chat do bot."""
    offset = 0
    while True:
        try:
            url = (f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates"
                   f"?timeout=30&offset={offset}")
            updates = json.load(urllib.request.urlopen(url, timeout=45))["result"]
            for u in updates:
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                if str(m.get("chat", {}).get("id")) != str(TG_CHAT):
                    continue
                t = (m.get("text") or "").strip()
                if t.startswith("/feito"):
                    parts = t.split()
                    if len(parts) > 1 and parts[1].isdigit():
                        with db_lock:
                            db.execute("UPDATE tasks SET done=1 WHERE id=?",
                                       (int(parts[1]),))
                            db.commit()
                        telegram(f"✅ Tarefa {parts[1]} concluída.")
                elif t.startswith("/pendentes"):
                    with db_lock:
                        rows = db.execute(
                            "SELECT id,task,due FROM tasks WHERE done=0").fetchall()
                    telegram("\n".join(
                        f"#{i} {t_}" + (f" (até {d})" if d else "")
                        for i, t_, d in rows) or "Nada pendente 🎉")
        except Exception as e:
            print("poll error:", e)
            time.sleep(5)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/notif" or self.headers.get("X-Token") != TOKEN:
            self.send_response(403); self.end_headers(); return
        try:
            n = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(n) or b"{}")
            out = handle(data.get("title", ""), data.get("text", ""))
            code = 200
        except Exception as e:
            print("error:", e)
            out, code = {"error": str(e)}, 500
        payload = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")


if __name__ == "__main__":
    threading.Thread(target=reminder_loop, daemon=True).start()
    threading.Thread(target=telegram_poll_loop, daemon=True).start()
    print(f"Ouvindo na porta {PORT}")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
