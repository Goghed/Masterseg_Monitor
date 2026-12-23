"""Commbox MIO (MIO-100, MIO-400, MIO-800): módulos de automação IP com
entradas digitais e saídas a relé.

Cadastro com porta 4091 (ou outra que não seja 80/443): protocolo TCP binário do
programa da Commbox, o mesmo que o Sigma usa (decodificado de uma captura de rede).
O comando 3 devolve 2 palavras de 32 bits: entradas e saídas, um bit por porta.
O módulo é endereçado pelos 4 últimos bytes do MAC, tirados da tabela ARP.

Cadastro na porta 80: HTTP `GET /getchannel?port=all`, o mesmo endereço que o driver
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
import socket
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import requests
from requests.auth import HTTPBasicAuth

from .base import Driver, ErroDriver, SenhaRecusada

PORTA_TCP = 4091           # protocolo binário do programa da Commbox / Sigma
MAGICO = 0xAA55AA55
ORIGEM_HOST = 1            # o Sigma se identifica como 1
CMD_LER_PORTAS = 3         # resposta vem com 0x80000000 | 3
PORTAS_POR_TIPO = 8        # MIO-800: 8 entradas e 8 saídas
CAMINHO_CANAIS ="/getchannel?port=all"  # mesmo endereço que o driver de I/O do Digifort consulta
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

    def _usa_tcp(self):
        return (self.eq.get("porta_http") or 80) not in (80, 443)

    def coletar(self):
        if self._usa_tcp():  # porta 4091 não tem página web
            return {"detalhes": {"protocolo": f"Commbox TCP {self.eq.get('porta_http')}"}}
        det = self._pagina()
        modelo = re.search(r"MIO[\s-]?\d{3}", det["titulo_web"], re.I)
        return {"modelo": modelo.group(0).upper().replace(" ", "-") if modelo else "", "detalhes": det}

    # ------------------------------------------------------------ TCP binário (porta 4091)
    @staticmethod
    def montar_quadro(origem, destino, comando, dados=b""):
        """Quadro do protocolo Commbox: palavras de 32 bits big-endian.
        [AA55AA55][versão 1][tamanho dos dados][origem][destino][0][soma][comando][dados...]
        A soma (posição 24) é a soma de todos os outros bytes do quadro."""
        quadro = bytearray(struct.pack(">8I", MAGICO, 1, len(dados), origem, destino, 0, 0, comando) + dados)
        struct.pack_into(">I", quadro, 24, sum(quadro) & 0xFFFFFFFF)
        return bytes(quadro)

    @staticmethod
    def ler_quadro(bruto):
        """Confere e abre um quadro: devolve (origem, destino, comando, dados)."""
        if len(bruto) < 32 or struct.unpack_from(">I", bruto)[0] != MAGICO:
            raise ErroDriver("resposta fora do protocolo Commbox")
        _, _, tamanho, origem, destino, _, soma, comando = struct.unpack_from(">8I", bruto)
        if len(bruto) < 32 + tamanho:
            raise ErroDriver("resposta Commbox incompleta")
        bruto = bruto[:32 + tamanho]
        if (sum(bruto) - sum(bruto[24:28])) & 0xFFFFFFFF != soma:
            raise ErroDriver("resposta Commbox com soma de verificação errada")
        return origem, destino, comando, bruto[32:]

    def _id_modulo(self):
        """O módulo é endereçado pelos 4 últimos bytes do MAC (tabela ARP desta máquina)."""
        ip = self.eq["ip"]
        try:
            if os.name == "nt":
                saida = subprocess.run(["arp", "-a", ip], capture_output=True, text=True, timeout=5,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            else:
                with open("/proc/net/arp") as f:
                    saida = f.read()
        except (OSError, subprocess.SubprocessError):
            return None
        for linha in saida.splitlines():
            partes = linha.split()
            if ip in partes:
                mac = next((p for p in partes if re.fullmatch(r"([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", p)), None)
                if mac:
                    return int(re.sub(r"[:-]", "", mac)[-8:], 16)
        return None

    def _trocar(self, sock, quadro):
        sock.sendall(quadro)
        bruto = b""
        while len(bruto) < 32 or len(bruto) < 32 + struct.unpack_from(">I", bruto, 8)[0]:
            pedaco = sock.recv(512)
            if not pedaco:
                raise ErroDriver("o módulo fechou a conexão")
            bruto += pedaco
            if len(bruto) > 4096:
                raise ErroDriver("resposta Commbox grande demais")
        return bruto

    def _ler_tcp(self, est):
        """Comando 3 (estado das portas). Resposta: dados = [entradas][saídas], um bit por porta."""
        porta = self.eq.get("porta_http") or PORTA_TCP
        try:
            sock = socket.create_connection((self.eq["ip"], porta), timeout=self.timeout)
        except OSError as exc:
            raise ErroDriver(f"porta {porta} sem resposta ({exc.__class__.__name__})") from exc
        try:
            sock.settimeout(self.timeout)
            ident = est.get("id_modulo") or self._id_modulo()
            if ident is None:
                raise ErroDriver("não achei o MAC do módulo na tabela ARP (o agente precisa estar na mesma rede)")
            bruto = self._trocar(sock, self.montar_quadro(ORIGEM_HOST, ident, CMD_LER_PORTAS))
        except socket.timeout as exc:
            raise ErroDriver(f"porta {porta} não respondeu ao pedido Commbox") from exc
        except OSError as exc:
            raise ErroDriver(f"porta {porta}: {exc.__class__.__name__}") from exc
        finally:
            sock.close()
        _, _, comando, dados = self.ler_quadro(bruto)
        if comando != CMD_LER_PORTAS | 0x80000000 or len(dados) < 8:
            raise ErroDriver(f"resposta Commbox inesperada (comando {comando:#x})")
        est["id_modulo"] = ident
        mascara_e, mascara_s = struct.unpack_from(">II", dados)
        # bit 0 = porta 1; bit ligado = contato fechado (a confirmar com a tela do Sigma/Commbox)
        entradas = {str(i + 1): bool(mascara_e >> i & 1) for i in range(PORTAS_POR_TIPO)}
        saidas = {str(i + 1): bool(mascara_s >> i & 1) for i in range(PORTAS_POR_TIPO)}
        return entradas, saidas, bruto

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
        if self._usa_tcp():
            try:
                entradas, saidas, _ = self._ler_tcp(est)
            except ErroDriver as exc:
                return {"detalhes": {"io_erro": f"Portas não lidas: {exc}"}}
            return {"detalhes": {"io": {"entradas": self._lista(entradas), "saidas": self._lista(saidas),
                                        "fonte": "tcp"}, "io_erro": None}}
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
        if self._usa_tcp():
            est = {}
            try:
                entradas, saidas, bruto = self._ler_tcp(est)
                saida["tcp"] = {
                    "id_modulo": f"{est['id_modulo']:08x}", "resposta_hex": bruto.hex(),
                    "entradas_entendidas": {k: ("fechado" if v else "aberto") for k, v in entradas.items()},
                    "saidas_entendidas": {k: ("fechado" if v else "aberto") for k, v in saidas.items()},
                }
            except ErroDriver as exc:
                saida["tcp"] = {"erro": str(exc)}
            return saida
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
