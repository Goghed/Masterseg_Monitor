"""Receptor de eventos: equipamentos que avisam por HTTP (ex.: Alfasense, em
"Dispositivos Externos") chamam o agente na rede local e o evento segue na
hora para a plataforma.

  GET/POST http://IP-DO-AGENTE:8780/evento?alarme=intrusion&zona=01&mensagem=...

Parâmetros aceitos (qualquer um dos nomes): alarme|tipo|event, zona|zone,
mensagem|message, nome|zona_nome. Aceita também a URL no formato do Digifort
(.../TriggerGlobalEvent?Event=ALARME-ZONA5&Message=...): o caminho é ignorado e a
zona sai do nome do evento. Usuário e senha que vierem na URL (AuthUser/AuthPass)
são descartados: não vão para a plataforma nem para o log. O equipamento é reconhecido pelo IP de
origem; só equipamentos cadastrados neste agente são aceitos. Se a plataforma
estiver fora, os eventos ficam numa fila e são reenviados.
"""
import json
import logging
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("agente")

PORTA_PADRAO = 8780
FILA_MAX = 2000
NOMES = {
    "alarme": ("alarme", "tipo", "event", "alarm", "evento"),
    "zona": ("zona", "zone"),
    "mensagem": ("mensagem", "message", "msg"),
    "nome": ("nome", "zona_nome", "name"),
}


def _sem_senha(params):
    return {k: v for k, v in params.items() if not any(s in k.lower() for s in ("auth", "pass", "senha", "token"))}


def _primeiro(params, chaves):
    for k in chaves:
        for chave, valor in params.items():
            if chave.lower() == k and valor:
                return str(valor[0] if isinstance(valor, list) else valor).strip()
    return ""


class Receptor:
    def __init__(self, agente, porta=PORTA_PADRAO):
        self.agente = agente
        self.porta = porta
        self.fila = queue.Queue(maxsize=FILA_MAX)
        self.servidor = None

    def iniciar(self):
        receptor = self

        class Handler(BaseHTTPRequestHandler):
            def _tratar(self):
                params = parse_qs(urlparse(self.path).query)
                tamanho = int(self.headers.get("Content-Length") or 0)
                if tamanho:
                    corpo = self.rfile.read(min(tamanho, 65536)).decode("utf-8", "ignore")
                    try:
                        params.update({k: [v] for k, v in json.loads(corpo).items()})
                    except (ValueError, AttributeError):
                        params.update(parse_qs(corpo))
                codigo, texto = receptor.receber(self.client_address[0], params)
                self.send_response(codigo)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(texto.encode())

            do_GET = do_POST = _tratar

            def log_message(self, *args):  # o log do agente já registra cada evento
                pass

        try:
            self.servidor = ThreadingHTTPServer(("0.0.0.0", self.porta), Handler)
        except OSError as exc:
            log.error("Receptor de eventos não abriu a porta %s: %s", self.porta, exc)
            return False
        threading.Thread(target=self.servidor.serve_forever, daemon=True, name="receptor").start()
        threading.Thread(target=self._enviar_fila, daemon=True, name="receptor-envio").start()
        log.info("Receptor de eventos ouvindo na porta %s", self.porta)
        return True

    def receber(self, ip, params):
        eq = next((e for e in self.agente.equipamentos if e.get("ip") == ip), None)
        if not eq:
            log.warning("Evento recusado de %s: IP não cadastrado neste agente (%s)", ip, _sem_senha(params))
            return 403, "equipamento nao cadastrado na plataforma"
        ev = {
            "equipamento_id": eq["id"], "tipo": "perimetro" if eq.get("categoria") == "perimetro" else "externo",
            "alarme": _primeiro(params, NOMES["alarme"]), "zona": _primeiro(params, NOMES["zona"]),
            "mensagem": _primeiro(params, NOMES["mensagem"]), "nome_zona": _primeiro(params, NOMES["nome"]),
            "recebido_em": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        log.warning("Evento de %s (%s): alarme=%s zona=%s", eq["nome"], ip, ev["alarme"], ev["zona"])
        try:
            self.fila.put_nowait(ev)
        except queue.Full:
            return 503, "fila cheia"
        return 200, "OK"

    def _enviar_fila(self):
        pendentes = []
        while not self.agente.parar.is_set():
            try:
                pendentes.append(self.fila.get(timeout=1))
                while len(pendentes) < 100:
                    pendentes.append(self.fila.get_nowait())
            except queue.Empty:
                pass
            if not pendentes:
                continue
            try:
                r = self.agente.http.post(f"{self.agente.url}/api/agente/eventos/",
                                          json={"eventos": pendentes}, timeout=15)
                r.raise_for_status()
                pendentes = []
            except Exception as exc:  # noqa: BLE001 — plataforma fora: tenta de novo
                log.warning("Eventos não entregues (%d na fila), nova tentativa em 5 s: %s", len(pendentes), exc)
                pendentes = pendentes[-FILA_MAX:]
                self.agente.parar.wait(5)

    def parar(self):
        if self.servidor:
            self.servidor.shutdown()
