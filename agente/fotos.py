"""Foto da câmera para o card da plataforma (ajuda o técnico a achar a câmera).

Não depende do driver escolhido: tenta os endereços de foto da Intelbras/Dahua e da
Hikvision (o do fabricante cadastrado primeiro), com autenticação Digest ou Basic,
conforme a câmera pedir, e por último o ONVIF (GetSnapshotUri), que quase toda câmera
IP tem. Senha recusada para na hora: insistir faz a câmera bloquear o usuário.
"""
import base64
import datetime
import hashlib
import os
import re
from xml.sax.saxutils import escape

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from drivers.base import ErroDriver, SenhaRecusada, motivo_401

FOTO_MAX = 1024 * 1024
TIMEOUT = 15

DAHUA = ["/cgi-bin/snapshot.cgi?channel=1&subtype=1", "/cgi-bin/snapshot.cgi?channel=1", "/cgi-bin/snapshot.cgi"]
HIKVISION = ["/ISAPI/Streaming/channels/102/picture", "/ISAPI/Streaming/channels/101/picture",
             "/Streaming/channels/1/picture"]


def caminhos(eq, driver_nome=""):
    if driver_nome == "hikvision_isapi" or eq.get("fabricante") == "hikvision":
        return HIKVISION + DAHUA
    return DAHUA + HIKVISION


class Fotografo:
    def __init__(self, eq, timeout=TIMEOUT):
        esquema = "https" if eq.get("https") else "http"
        porta = eq.get("porta_http") or (443 if esquema == "https" else 80)
        padrao = (esquema, porta) in (("http", 80), ("https", 443))
        self.base = f"{esquema}://{eq['ip']}" + ("" if padrao else f":{porta}")
        self.usuario, self.senha = eq.get("usuario") or "", eq.get("senha") or ""
        self.timeout = timeout
        self.sessao = requests.Session()
        self.sessao.verify = False
        self.auth = None
        self.erros = []

    # ------------------------------------------------------------ HTTP
    def _get(self, url):
        r = self.sessao.get(url, timeout=self.timeout, auth=self.auth)
        if r.status_code == 401 and self.auth is None:
            if not self.usuario:
                raise SenhaRecusada("a câmera pede usuário e senha: informe no cadastro")
            desafio = r.headers.get("WWW-Authenticate", "").lower()
            self.auth = (HTTPDigestAuth if "digest" in desafio else HTTPBasicAuth)(self.usuario, self.senha)
            r = self.sessao.get(url, timeout=self.timeout, auth=self.auth)
        if r.status_code == 401:
            raise SenhaRecusada(f"{motivo_401(r.text)} (ou o usuário não tem permissão de tirar foto)")
        return r

    def _jpeg(self, url, rotulo):
        try:
            r = self._get(url)
        except requests.RequestException as exc:
            self.erros.append(f"{rotulo}: sem resposta ({exc.__class__.__name__})")
            return None
        if r.status_code >= 400:
            self.erros.append(f"{rotulo}: HTTP {r.status_code}")
            return None
        if r.content[:2] != b"\xff\xd8":
            self.erros.append(f"{rotulo}: não devolveu imagem JPEG")
            return None
        if len(r.content) > FOTO_MAX:
            self.erros.append(f"{rotulo}: foto grande demais ({len(r.content) // 1024} KB)")
            return None
        return r.content

    # ------------------------------------------------------------ ONVIF
    def _soap(self, url, corpo):
        nonce = os.urandom(16)
        criado = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        digest = base64.b64encode(hashlib.sha1(nonce + criado.encode() + self.senha.encode()).digest()).decode()
        seguranca = "" if not self.usuario else (
            '<Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>'
            f"<Username>{escape(self.usuario)}</Username>"
            '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0'
            f'#PasswordDigest">{digest}</Password>'
            '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-soap-message-security-1.0'
            f'#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
            '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
            f"{criado}</Created></UsernameToken></Security>")
        envelope = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
                    f"<s:Header>{seguranca}</s:Header><s:Body>{corpo}</s:Body></s:Envelope>")
        r = self.sessao.post(url, data=envelope.encode(), timeout=self.timeout,
                             headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        if r.status_code >= 400 or "Fault" in r.text[:2000]:
            motivo = "senha recusada" if "NotAuthorized" in r.text or r.status_code == 401 else f"HTTP {r.status_code}"
            raise ErroDriver(motivo)
        return r.text

    def onvif(self):
        try:
            caps = self._soap(self.base + "/onvif/device_service",
                              '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                              "<Category>Media</Category></GetCapabilities>")
            achado = re.search(r"<[\w:]*Media\b[^>]*>.*?<[\w:]*XAddr>\s*([^<\s]+)", caps, re.S)
            media = achado.group(1) if achado else self.base + "/onvif/media_service"
            perfis = self._soap(media, '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>')
            tokens = re.findall(r'<[\w:]*Profiles\b[^>]*\btoken="([^"]+)"', perfis)
            if not tokens:
                raise ErroDriver("nenhum perfil de vídeo")
            # O último perfil costuma ser o de menor resolução (foto menor).
            for token in reversed(tokens[:3]):
                resp = self._soap(media, '<GetSnapshotUri xmlns="http://www.onvif.org/ver10/media/wsdl">'
                                         f"<ProfileToken>{escape(token)}</ProfileToken></GetSnapshotUri>")
                uri = re.search(r"<[\w:]*Uri>\s*([^<\s]+)", resp)
                if uri:
                    jpeg = self._jpeg(uri.group(1).replace("&amp;", "&"), "ONVIF")
                    if jpeg:
                        return jpeg
            return None
        except SenhaRecusada:
            raise
        except requests.RequestException as exc:
            self.erros.append(f"ONVIF: sem resposta ({exc.__class__.__name__})")
        except ErroDriver as exc:
            self.erros.append(f"ONVIF: {exc}")
        return None

    # ------------------------------------------------------------ entrada
    def tirar(self, lista):
        for caminho in lista:
            jpeg = self._jpeg(self.base + caminho, caminho.split("?")[0])
            if jpeg:
                return jpeg
        return self.onvif()


def tirar_foto(eq, driver_nome=""):
    """Bytes do JPEG. Levanta SenhaRecusada (não insistir) ou ErroDriver com o motivo."""
    f = Fotografo(eq)
    jpeg = f.tirar(caminhos(eq, driver_nome))
    if jpeg:
        return jpeg
    vistos = list(dict.fromkeys(f.erros))
    raise ErroDriver("nenhum endereço de foto funcionou (" + "; ".join(vistos[:5]) + ")")
