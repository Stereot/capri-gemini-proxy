"""Proxy local (127.0.0.1:8787) para a Capri falar com o Gemini.
- Remove presence_penalty/frequency_penalty (o Gemini 3 preview recusa).
- Pede pouco raciocinio (reasoning_effort) e garante espaco para a resposta (max_tokens).
- Se o modelo pedido falhar (429 cota, 503, 404, timeout), tenta outros modelos Flash que a propria
  chave consegue usar. Na primeira chamada, testa os candidatos em segundo plano com um pedido
  minimo (8 tokens) para saber quais respondem de verdade e quao rapido.
- Espera no maximo CHAT_TIMEOUT_S por resposta (antes eram 120 s e um modelo travado parava tudo).
- Nao guarda chave: apenas repassa os cabecalhos que a Capri envia.
- Anota cada chamada em calls.log e salva o ultimo pedido com ferramentas em last_main_request.json.
Para desligar o registro, ponha LOGGING = False."""
import json, os, re, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "https://generativelanguage.googleapis.com"
DROP = ("presence_penalty", "frequency_penalty")
PORT = 8787
LOGGING = False  # True grava calls.log e last_main_request.json (contem o texto das conversas)
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.log")
EFFORTS = ["minimal", "low", None]  # tenta nesta ordem; None = sem o parametro
MIN_MAX_TOKENS = 800
CHAT_TIMEOUT_S = 20
PROBE_TIMEOUT_S = 15
MAX_CANDIDATES = 3
STATIC_FALLBACK = ["gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest"]
BAD_WORDS = ("image", "audio", "tts", "live", "native", "embedding", "computer", "robotics", "antigravity", "research", "aqa", "gemma", "omni")
COOLDOWN_QUOTA_S = 90      # 429/503: pula o modelo por pouco tempo
COOLDOWN_BAD_S = 900       # timeout/erro: pula por 15 min
COOLDOWN_GONE_S = 86400    # 404: o modelo nao existe para esta conta
state = {"effort_idx": 0, "cool": {}, "found": None, "health": {}, "probing": False}
lock = threading.Lock()


def log(entry):
    if not LOGGING:
        return
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def send(path, body, hdr, method=None, timeout=CHAT_TIMEOUT_S):
    req = urllib.request.Request(UPSTREAM + path, data=body, headers=hdr, method=method or ("POST" if body is not None else "GET"))
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return r.status, r.read(), r.headers.get("Content-Type", "application/json")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "application/json")
    except Exception as e:
        return 502, json.dumps({"error": str(e)}).encode(), "application/json"


def version(s):
    mm = re.search(r"(\d+(?:\.\d+)?)", s)
    return -(float(mm.group(1)) if mm else 0.0)


def discover(path, hdr):
    """Modelos Flash de texto que esta chave enxerga (cache). Falha -> lista estatica."""
    with lock:
        if state["found"] is not None:
            return state["found"]
    base = path.split("/chat/completions")[0]
    code, data, _ = send(base + "/models", None, hdr, "GET", 20)
    ids = []
    if code == 200:
        try:
            j = json.loads(data)
            for m in (j.get("data") or j.get("models") or []):
                mid = str(m.get("id") or m.get("name") or "").replace("models/", "")
                if "flash" in mid and not any(w in mid for w in BAD_WORDS):
                    ids.append(mid)
        except Exception:
            pass
    ids.sort(key=lambda s: ("lite" in s, "preview" in s, "latest" in s, version(s), s))
    with lock:
        state["found"] = ids or list(STATIC_FALLBACK)
    log({"t": time.strftime("%H:%M:%S"), "descoberta_modelos": state["found"], "status": code})
    return state["found"]


def probe_one(path, hdr, model):
    base = path.split("/chat/completions")[0]
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 8, "reasoning_effort": "minimal"}).encode()
    t = time.time()
    code, data, _ = send(base + "/chat/completions", body, hdr, timeout=PROBE_TIMEOUT_S)
    if code == 400 and b"reasoning" in data.lower():
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 8}).encode()
        code, data, _ = send(base + "/chat/completions", body, hdr, timeout=PROBE_TIMEOUT_S)
    sec = round(time.time() - t, 1)
    with lock:
        state["health"][model] = {"code": code, "sec": sec}
        if code in (404,):
            state["cool"][model] = time.time() + COOLDOWN_GONE_S
        elif code == 429 or code == 503:
            state["cool"][model] = time.time() + COOLDOWN_QUOTA_S
        elif code != 200:
            state["cool"][model] = time.time() + COOLDOWN_BAD_S
    log({"t": time.strftime("%H:%M:%S"), "probe": model, "status": code, "sec": sec})


def probe_all(path, hdr, asked):
    try:
        models = [m for m in discover(path, hdr) if m != asked][:8]  # o modelo pedido nao e testado: usa a cota da conversa de verdade
        ths = [threading.Thread(target=probe_one, args=(path, hdr, m), daemon=True) for m in models]
        for th in ths:
            th.start()
        for th in ths:
            th.join(PROBE_TIMEOUT_S + 5)
    except Exception:
        pass


def ranked(path, hdr, asked):
    """Candidatos de reserva: so os que responderam bem no teste (ou ainda sem teste), melhores primeiro."""
    out = []
    for m in discover(path, hdr):
        if m == asked:
            continue
        h = state["health"].get(m)
        if h and h["code"] != 200:
            continue
        out.append(m)
    out.sort(key=lambda m: ("lite" in m, (state["health"].get(m) or {}).get("sec", 99), version(m)))
    return out


class H(BaseHTTPRequestHandler):
    def _try_model(self, d, model, hdr):
        idx = state["effort_idx"]
        code, data, ct = 400, b"", "application/json"
        while idx < len(EFFORTS):
            body = dict(d)
            body["model"] = model
            if EFFORTS[idx]:
                body["reasoning_effort"] = EFFORTS[idx]
            code, data, ct = send(self.path, json.dumps(body).encode(), hdr)
            if code == 400 and EFFORTS[idx] and any(w in data.decode("utf-8", "replace").lower() for w in ("reasoning", "thinking", "effort")):
                idx += 1
                state["effort_idx"] = idx
                continue
            break
        return code, data, ct, (EFFORTS[idx] if idx < len(EFFORTS) else None)

    def _fwd(self):
        t0 = time.time()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else None
        hdr = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type", "x-goog-api-key", "accept")}
        info = {}
        d = None
        if raw and self.command == "POST":
            try:
                d = json.loads(raw)
                for k in DROP:
                    d.pop(k, None)
                if isinstance(d.get("max_tokens"), int) and d["max_tokens"] < MIN_MAX_TOKENS:
                    d["max_tokens"] = MIN_MAX_TOKENS
                m = d.get("messages", [])
                lu = next((x for x in reversed(m) if x.get("role") == "user"), {})
                info = {
                    "model": d.get("model"),
                    "n_msgs": len(m),
                    "tools": len(d.get("tools") or []),
                    "sys_chars": sum(len(str(x.get("content"))) for x in m if x.get("role") == "system"),
                    "last_user": str(lu.get("content"))[:160],
                }
                if LOGGING and d.get("tools"):
                    with open(LOG.replace("calls.log", "last_main_request.json"), "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=1)
                if hdr.get("Authorization") or hdr.get("authorization") or hdr.get("x-goog-api-key"):
                    with lock:
                        start = not state["probing"]
                        state["probing"] = True
                    if start:
                        threading.Thread(target=probe_all, args=(self.path, hdr, d.get("model")), daemon=True).start()
            except Exception:
                d = None

        if d is not None and "reasoning_effort" not in d:
            asked = d.get("model")
            now = time.time()
            code, data, ct = 502, b"{}", "application/json"
            tried = []
            candidates = [asked]
            if state["cool"].get(asked, 0) > now:
                candidates = ranked(self.path, hdr, asked)[:MAX_CANDIDATES] or [asked]
            i = 0
            while i < len(candidates):
                model = candidates[i]
                i += 1
                if state["cool"].get(model, 0) > time.time() and len(candidates) > 1:
                    continue
                code, data, ct, eff = self._try_model(d, model, hdr)
                tried.append(model)
                info["effort"], info["model_used"] = eff, model
                if code == 200:
                    break
                if code in (404, 429, 503, 502):
                    wait = COOLDOWN_GONE_S if code == 404 else COOLDOWN_QUOTA_S if code in (429, 503) else COOLDOWN_BAD_S
                    state["cool"][model] = time.time() + wait
                    if len(candidates) == 1 or i == 1:
                        extra = [m for m in ranked(self.path, hdr, asked) if m not in candidates][:MAX_CANDIDATES]
                        candidates += extra
                    continue
                break
            if len(tried) > 1:
                info["tried"] = tried
        elif d is not None:
            code, data, ct = send(self.path, json.dumps(d).encode(), hdr)
        else:
            code, data, ct = send(self.path, raw, hdr)

        out = ""
        try:
            jj = json.loads(data)
            out = (jj["choices"][0]["message"].get("content") or "")[:200]
            u = jj.get("usage") or {}
            info["usage"] = u
            info["hidden_tokens"] = max(0, (u.get("total_tokens") or 0) - (u.get("prompt_tokens") or 0) - (u.get("completion_tokens") or 0))
        except Exception:
            out = data[:900 if code != 200 else 200].decode("utf-8", "replace")
        if self.command == "POST":
            log({"t": time.strftime("%H:%M:%S"), "path": self.path[-25:], "sec": round(time.time() - t0, 1), "status": code, **info, "reply": out})
        self.send_response(code)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _fwd

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
