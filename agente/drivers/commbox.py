"""Commbox MIO (MIO-100, MIO-400, MIO-800): módulos de automação IP com
entradas digitais e saídas a relé.

Leitura principal: HTTP `GET /getchannel?port=all`, o mesmo endereço que o driver
de I/O do Digifort usa para os MIO (entradas "ED<n>", saídas "SD<n>"; o Digifort
aciona saídas com /setchannel?channel=SD<n>&value=..., que este driver NÃO usa:
o monitoramento só lê).

Se o módulo não responder a esse endereço, cai para os eventos ONVIF (o mesmo
padrão de entradas de alarme e relés das câmeras):

1. GetCapabilities  -> endereço do serviço de eventos;
2. CreatePullPointSubscription -> assinatura que fica aberta no módulo;
3. PullMessages a cada ciclo: na primeira vem o estado atual de cada entrada
   (tns1:Device/Trigger/DigitalInput) e saída (tns1:Device/Trigger/Relay); depois,
   só o que mudou.

A assinatura e o último estado ficam guardados entre os ciclos (o driver é
recriado a cada ciclo). Para ver tudo o que o módulo responde:
`python agente.py --testar IP --driver commbox_mio --usuario U --senha S --descobrir`
"""
import base64
import datetime
import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import requests
from requests.auth import HTTPBasicAuth

from .base import Driver, ErroDriver, SenhaRecusada

CAMINHO_CANAIS = "/getchannel?port=all"  # mesmo endereço que o driver de I/O do Digifort consulta
NS_EVENTOS ="http://www.onvif.org/ver10/events/wsdl"
ACAO_PULL = "http://www.onvif.org/ver10/events/wsdl/PullPointSubscription/PullMessagesRequest"
ACAO_RENOVAR = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest"
ACAO_CANCELAR = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/UnsubscribeRequest"
DURACAO_ASSINATURA = "PT10M"
ESPERA_APOS_FALHA_S = 600  # módulo sem ONVIF de eventos: não insiste a cada ciclo
# Estado lógico ativo = contato fechado; inativo = aberto. O programa da Commbox
# mostra "Aberto" em verde e "Fechado" em vermelho.
ATIVO = {"true", "1", "active", "on", "closed", "high"}

# (ip, porta) -> {"assinatura", "renovar_em", "entradas", "saidas", "falhou_em", "erro"}
_ESTADO = {}


def _local(tag):
    return tag.rsplit("}", 1)[-1]


class CommboxMIO(Driver):
    nome = "commbox_mio"
    portas_padrao = [80]

    @classmethod
    def reconhece(cls, equip):
        try:
            return "commbox" in cls(equip, timeout=4).get("/").text.lower()
        except ErroDriver:
            return False

    # ------------------------------------------------------------ página web
    def _pagina(self):
        r = self.get("/")
        titulo = re.search(r"<title[^>]*>\s*(.*?)\s*</title>", r.text, re.I | re.S)
        return {"web": "respondendo", "titulo_web": titulo.group(1)[:80] if titulo else ""}

    def coletar(self):
        det = self._pagina()
        modelo = re.search(r"MIO[\s-]?\d{3}", det["titulo_web"], re.I)
        return {"modelo": modelo.group(0).upper().replace(" ", "-") if modelo else "", "detalhes": det}

    # ------------------------------------------------------------ HTTP (como o Digifort)
    def _get_auth(self, caminho):
        """GET com Digest (padrão do Driver); se o módulo pedir Basic, repete com Basic."""
        try:
            return self.get(caminho)
        except SenhaRecusada:
            if not self.eq.get("usuario") or self.sessao.auth.__class__ is HTTPBasicAuth:
                raise
            self.sessao.auth = HTTPBasicAuth(self.eq["usuario"], self.eq.get("senha") or "")
            return self.get(caminho)

    @staticmethod
    def interpretar_http(texto):
        """Resposta de /getchannel?port=all -> ({id: ativo} entradas, {id: ativo} saídas).

        O formato exato não é público; aceita as variações comuns:
        ED1=1&ED2=0 / ED1:1 / "ED1":"1" / <ED1>1</ED1> / ED=10110000 (um bit por porta).
        """
        portas = {"ED": {}, "SD": {}}
        for prefixo, destino in portas.items():
            mascara = re.search(rf'(?<![A-Za-z]){prefixo}"?\s*[=:]\s*"?([01]{{2,}})\b', texto)
            if mascara:
                for i, bit in enumerate(mascara.group(1), 1):
                    destino[str(i)] = bit == "1"
                continue
            for m in re.finditer(rf'(?<![A-Za-z]){prefixo}[\s_-]?0*(\d{{1,2}})"?\s*(?:[=:]|>)\s*"?([\w.-]+)',
                                 texto, re.I):
                destino[m.group(1)] = m.group(2).strip().lower() in ATIVO
        return portas["ED"], portas["SD"]

    def _ler_http(self):
        return self.interpretar_http(self._get_auth(CAMINHO_CANAIS).text)

    # ------------------------------------------------------------ ONVIF
    def _soap(self, url, corpo, acao=None):
        usuario, senha = self.eq.get("usuario") or "", self.eq.get("senha") or ""
        cabecalho = ""
        if acao:
            cabecalho += (f'<a:Action xmlns:a="http://www.w3.org/2005/08/addressing">{acao}</a:Action>'
                          f'<a:To xmlns:a="http://www.w3.org/2005/08/addressing">{escape(url)}</a:To>')
        if usuario:
            nonce = os.urandom(16)
            criado = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            digest = base64.b64encode(hashlib.sha1(nonce + criado.encode() + senha.encode()).digest()).decode()
            cabecalho += (
                '<Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
                'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>'
                f"<Username>{escape(usuario)}</Username>"
                '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0'
                f'#PasswordDigest">{digest}</Password>'
                '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-soap-message-security-1.0'
                f'#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
                '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
                f"{criado}</Created></UsernameToken></Security>")
        envelope = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
                    f"<s:Header>{cabecalho}</s:Header><s:Body>{corpo}</s:Body></s:Envelope>")
        try:
            r = self.sessao.post(url, data=envelope.encode(), timeout=self.timeout,
                                 headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        except requests.RequestException as exc:
            raise ErroDriver(f"ONVIF sem resposta ({exc.__class__.__name__})") from exc
        if r.status_code == 401 or "NotAuthorized" in r.text:
            raise SenhaRecusada("ONVIF recusou o usuário ou a senha")
        if r.status_code >= 400 or ":Fault" in r.text[:3000] or "<Fault" in r.text[:3000]:
            motivo = re.search(r"<[\w:]*Text[^>]*>(.*?)</", r.text, re.S)
            raise ErroDriver(f"ONVIF: {motivo.group(1).strip()[:120] if motivo else f'HTTP {r.status_code}'}")
        return r.text

    def _endereco_eventos(self):
        caps = self._soap(self.base + "/onvif/device_service",
                          '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                          "<Category>All</Category></GetCapabilities>")
        achado = re.search(r"<[\w:]*Events>\s*<[\w:]*XAddr>([^<]+)<", caps)
        return achado.group(1).strip() if achado else self.base + "/onvif/event_service"

    def _assinar(self):
        resp = self._soap(self._endereco_eventos(),
                          f'<CreatePullPointSubscription xmlns="{NS_EVENTOS}">'
                          f"<InitialTerminationTime>{DURACAO_ASSINATURA}</InitialTerminationTime>"
                          "</CreatePullPointSubscription>")
        achado = re.search(r"SubscriptionReference>.*?<[\w:]*Address>([^<]+)<", resp, re.S)
        if not achado:
            raise ErroDriver("o módulo não devolveu a assinatura de eventos ONVIF")
        endereco = achado.group(1).strip()
        # Alguns módulos devolvem o endereço com o IP interno ou sem a porta: usa o nosso.
        caminho = re.sub(r"^https?://[^/]+", "", endereco)
        return self.base + caminho

    def _puxar(self, assinatura):
        return self._soap(assinatura,
                          f'<PullMessages xmlns="{NS_EVENTOS}"><Timeout>PT1S</Timeout>'
                          "<MessageLimit>200</MessageLimit></PullMessages>", acao=ACAO_PULL)

    @staticmethod
    def interpretar(xml_texto):
        """Mensagens de evento -> [(tipo "entrada"/"saida", id, ativo, topico)]."""
        try:
            raiz = ET.fromstring(xml_texto.encode() if isinstance(xml_texto, str) else xml_texto)
        except ET.ParseError:
            return []
        achados = []
        for nota in raiz.iter():
            if _local(nota.tag) != "NotificationMessage":
                continue
            topico = "".join(next((e.itertext() for e in nota.iter() if _local(e.tag) == "Topic"), []))
            t = topico.lower()
            tipo = "entrada" if "digitalinput" in t or "input" in t.rsplit("/", 1)[-1] else (
                "saida" if "relay" in t or "output" in t else None)
            if not tipo:
                continue
            origem, dados = {}, {}
            for bloco in nota.iter():
                nome_bloco = _local(bloco.tag)
                if nome_bloco not in ("Source", "Data"):
                    continue
                destino = origem if nome_bloco == "Source" else dados
                for item in bloco.iter():
                    if _local(item.tag) == "SimpleItem":
                        destino[item.get("Name", "")] = item.get("Value", "")
            if not dados:
                continue
            ident = next(iter(origem.values()), "") if origem else ""
            estado = next((v for k, v in dados.items() if "state" in k.lower()), next(iter(dados.values())))
            num = re.search(r"(\d+)\s*$", ident)
            achados.append((tipo, num.group(1) if num else ident or "?", str(estado).strip().lower() in ATIVO, topico))
        return achados

    @staticmethod
    def _lista(d):
        return [{"id": k, "aberto": not v} for k, v in
                sorted(d.items(), key=lambda kv: (len(kv[0]), kv[0]))]

    def coleta_rapida(self):
        chave = (self.eq["ip"], self.eq.get("porta_http") or 80)
        est = _ESTADO.setdefault(chave, {"entradas": {}, "saidas": {}})
        agora = time.monotonic()
        if est.get("falhou_em") and agora - est["falhou_em"] < ESPERA_APOS_FALHA_S:
            return {"detalhes": {"io_erro": est.get("erro")}} if est.get("erro") else None
        if est.get("modo") != "onvif":
            try:
                entradas, saidas = self._ler_http()
            except SenhaRecusada:
                est.update(falhou_em=agora, erro="O módulo recusou o usuário ou a senha do cadastro")
                return {"detalhes": {"io_erro": est["erro"]}}
            except ErroDriver as exc:
                if not str(exc).startswith("HTTP "):  # sem resposta: tenta de novo no próximo ciclo
                    return {"detalhes": {"io_erro": f"Portas não lidas: {exc}"}}
                entradas = saidas = None  # o módulo não conhece o endereço
            if entradas or saidas:
                est.update(modo="http", falhou_em=None, erro=None)
                return {"detalhes": {"io": {"entradas": self._lista(entradas), "saidas": self._lista(saidas),
                                            "fonte": "http"}, "io_erro": None}}
            if est.get("modo") == "http":
                return {"detalhes": {"io_erro": "O módulo respondeu, mas sem o estado das portas."}}
            est["modo"] = "onvif"  # este firmware não tem /getchannel: usa os eventos ONVIF
        return self._rapida_onvif(est, agora)

    def _rapida_onvif(self, est, agora):
        try:
            if not est.get("assinatura") or agora >= est.get("renovar_em", 0):
                if est.get("assinatura"):
                    try:  # renova a mesma; se o módulo não deixar, cria outra
                        self._soap(est["assinatura"],
                                   '<Renew xmlns="http://docs.oasis-open.org/wsn/b-2">'
                                   f"<TerminationTime>{DURACAO_ASSINATURA}</TerminationTime></Renew>",
                                   acao=ACAO_RENOVAR)
                    except ErroDriver:
                        est["assinatura"] = None
                if not est.get("assinatura"):
                    est["assinatura"] = self._assinar()
                    est["entradas"], est["saidas"] = {}, {}
                est["renovar_em"] = agora + 420  # renova antes dos 10 min
            try:
                resposta = self._puxar(est["assinatura"])
            except SenhaRecusada:
                raise
            except ErroDriver:
                # Assinatura perdida (módulo reiniciou): começa de novo no próximo ciclo.
                est["assinatura"] = None
                est["renovar_em"] = 0
                resposta = self._puxar(self._assinar_de_novo(est))
            for tipo, ident, ativo, _ in self.interpretar(resposta):
                est["entradas" if tipo == "entrada" else "saidas"][ident] = ativo
        except SenhaRecusada:
            est.update(falhou_em=agora, erro="ONVIF recusou o usuário ou a senha do cadastro", assinatura=None)
            return {"detalhes": {"io_erro": est["erro"]}}
        except ErroDriver as exc:
            est.update(falhou_em=agora, erro=f"Portas não lidas: {exc}", assinatura=None)
            return {"detalhes": {"io_erro": est["erro"]}}
        est["falhou_em"] = est["erro"] = None
        if not est["entradas"] and not est["saidas"]:
            return {"detalhes": {"io_erro": "O módulo aceitou a assinatura, mas ainda não informou o estado das portas."}}
        return {"detalhes": {"io": {"entradas": self._lista(est["entradas"]), "saidas": self._lista(est["saidas"]),
                                    "fonte": "onvif"}, "io_erro": None}}

    def _assinar_de_novo(self, est):
        est["assinatura"] = self._assinar()
        est["entradas"], est["saidas"] = {}, {}
        est["renovar_em"] = time.monotonic() + 420
        return est["assinatura"]

    # ------------------------------------------------------------ bancada
    def descobrir(self):
        """Mostra as respostas cruas (HTTP e ONVIF) para ajustar o driver a um modelo novo."""
        saida = {}
        try:
            r = self._get_auth(CAMINHO_CANAIS)
            entradas, saidas = self.interpretar_http(r.text)
            saida["http_getchannel"] = {
                "status": r.status_code, "tipo": r.headers.get("Content-Type", ""),
                "autenticacao": self.sessao.auth.__class__.__name__ if self.sessao.auth else "nenhuma",
                "bruto": r.text[:4000],
                "entradas_entendidas": {k: ("fechado" if v else "aberto") for k, v in entradas.items()},
                "saidas_entendidas": {k: ("fechado" if v else "aberto") for k, v in saidas.items()},
            }
        except ErroDriver as exc:
            saida["http_getchannel"] = {"erro": str(exc)}
        try:
            saida["eventos"] = self._endereco_eventos()
            assinatura = self._assinar()
            saida["assinatura"] = assinatura
            bruto = self._puxar(assinatura)
            saida["pull_bruto"] = bruto[:6000]
            saida["portas_entendidas"] = [
                {"tipo": t, "id": i, "ativo": a, "topico": tp} for t, i, a, tp in self.interpretar(bruto)]
            try:
                self._soap(assinatura, '<Unsubscribe xmlns="http://docs.oasis-open.org/wsn/b-2"/>', acao=ACAO_CANCELAR)
            except ErroDriver:
                pass
        except ErroDriver as exc:
            saida["erro"] = str(exc)
        return saida
