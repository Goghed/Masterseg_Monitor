"""Defesa perimetral A\\SENSE (Fence Smart / Lite / Lite Max).

Disparos: chegam em tempo real pelo receptor do agente (receptor.py), que a
Alfasense chama em Configurações > Dispositivos Externos.
Ciclo: confere se o controlador responde.
Tela de Status (zona, fibra, laser, nível de sinal, potência do laser): a
consulta interna que a página usa ainda não é conhecida. O modo de descoberta
lista o que a página web consulta, para o driver passar a ler esses dados:
  python agente.py --testar IP --driver alfasense --usuario USUARIO --senha SENHA --descobrir
Só faz GET, e só em endereços que parecem de leitura (nada de salvar, calibrar,
reiniciar ou apagar).
"""
import re
from urllib.parse import urljoin

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from .base import Driver

INTERESSE = re.compile(r"api|status|zone|zona|signal|sinal|laser|fib|socket|ws|data|dado|info|state|"
                       r"estado|alarm|login|auth|sensor|realtime|tempo", re.I)
LEITURA = re.compile(r"status|zone|zona|signal|sinal|laser|fib|data|dado|info|state|estado|sensor|realtime", re.I)
PERIGOSO = re.compile(r"save|salv|set|update|write|grav|delete|remov|apag|reset|reboot|reinic|calib|"
                      r"logout|sair|upload|firmware|backup|restore|config", re.I)


class Alfasense(Driver):
    nome = "alfasense"
    portas_padrao = [80]

    def coletar(self):
        return {}

    def _autenticacoes(self):
        usuario, senha = self.eq.get("usuario") or "", self.eq.get("senha") or ""
        yield "sem autenticação", None
        if usuario:
            yield "Basic", HTTPBasicAuth(usuario, senha)
            yield "Digest", HTTPDigestAuth(usuario, senha)

    def descobrir(self):
        sessao = requests.Session()
        sessao.verify = False
        rel = {"base": self.base, "pagina_inicial": [], "scripts": [], "enderecos_citados": [], "testes_get": []}
        html, auth_ok = "", None
        for nome, auth in self._autenticacoes():
            try:
                r = sessao.get(self.base + "/", auth=auth, timeout=self.timeout)
            except requests.RequestException as exc:
                rel["pagina_inicial"].append({"auth": nome, "erro": exc.__class__.__name__})
                continue
            titulo = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)
            rel["pagina_inicial"].append({
                "auth": nome, "http": r.status_code, "tamanho": len(r.text),
                "servidor": r.headers.get("Server", ""), "titulo": titulo.group(1).strip()[:80] if titulo else "",
                "cookies": list(r.cookies.keys()), "pede_auth": r.headers.get("WWW-Authenticate", ""),
            })
            if r.status_code == 200 and not html:
                html, auth_ok = r.text, auth
        if not html:
            return rel

        rel["formularios"] = [
            {"acao": m.group(1), "campos": re.findall(r"<input[^>]+name=[\"']([^\"']+)", m.group(2), re.I)}
            for m in re.finditer(r"<form[^>]*action=[\"']?([^\"' >]*)[^>]*>(.*?)</form>", html, re.I | re.S)]
        citados = set(re.findall(r"[\"'`]((?:/|ws://|wss://)[^\"'`\s<>]{2,120})[\"'`]", html))
        for src in re.findall(r"<script[^>]+src=[\"']([^\"']+)", html, re.I)[:15]:
            url = urljoin(self.base + "/", src)
            try:
                js = sessao.get(url, auth=auth_ok, timeout=self.timeout).text[:3_000_000]
            except requests.RequestException as exc:
                rel["scripts"].append({"url": url, "erro": exc.__class__.__name__})
                continue
            rel["scripts"].append({"url": url, "tamanho": len(js)})
            citados |= set(re.findall(r"[\"'`]((?:/|ws://|wss://)[^\"'`\s<>]{2,120})[\"'`]", js))
            # Trechos com fetch/axios/$.get/WebSocket mostram como a página monta as consultas.
            for m in re.finditer(r"(fetch|axios\.\w+|\$\.(?:get|post|ajax|getJSON)|new WebSocket|io\()\s*\(?([^;]{0,160})",
                                 js):
                rel.setdefault("chamadas", []).append(f"{m.group(1)}{m.group(2)}"[:200])
        rel["chamadas"] = sorted(set(rel.get("chamadas", [])))[:80]
        rel["enderecos_citados"] = sorted(c for c in citados if INTERESSE.search(c)
                                          and not c.endswith((".css", ".png", ".svg", ".jpg", ".ico", ".woff", ".woff2")))[:150]

        for caminho in [c for c in rel["enderecos_citados"] if c.startswith("/") and LEITURA.search(c)
                        and not PERIGOSO.search(c)][:40]:
            try:
                r = sessao.get(self.base + caminho, auth=auth_ok, timeout=self.timeout)
            except requests.RequestException as exc:
                rel["testes_get"].append({"caminho": caminho, "erro": exc.__class__.__name__})
                continue
            rel["testes_get"].append({"caminho": caminho, "http": r.status_code,
                                      "tipo": r.headers.get("Content-Type", ""), "inicio": r.text[:600]})
        return rel
