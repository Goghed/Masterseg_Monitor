"""Interface comum dos drivers.

Um driver fala um PROTOCOLO (ISAPI, CGI Dahua...). Diferenças entre modelos da
mesma família ficam em `PERFIS`, sem precisar de um driver novo por modelo.
"""
import re
import warnings
import xml.etree.ElementTree as ET

import requests
from requests.auth import HTTPDigestAuth

warnings.filterwarnings("ignore", message="Unverified HTTPS request")


class ErroDriver(Exception):
    pass


class SenhaRecusada(ErroDriver):
    """401: insistir com a mesma senha faz o equipamento bloquear o usuário."""


class Driver:
    nome = "base"
    # Portas testadas no ciclo rápido, além das cadastradas.
    portas_padrao = [80]
    # Perfis por modelo: prefixo do modelo -> ajustes. O primeiro que casar vence.
    PERFIS = {}

    def __init__(self, equip, timeout=5):
        self.eq = equip
        self.timeout = timeout
        esquema = "https" if equip.get("https") else "http"
        porta = equip.get("porta_http") or (443 if esquema == "https" else 80)
        padrao = (esquema == "http" and porta == 80) or (esquema == "https" and porta == 443)
        self.base = f"{esquema}://{equip['ip']}" + ("" if padrao else f":{porta}")
        self.sessao = requests.Session()
        self.sessao.verify = False  # equipamentos usam certificado autoassinado
        if equip.get("usuario"):
            self.sessao.auth = HTTPDigestAuth(equip["usuario"], equip.get("senha") or "")
        self.perfil = {}

    # ------------------------------------------------------------ HTTP
    def get(self, caminho, **kw):
        try:
            r = self.sessao.get(self.base + caminho, timeout=self.timeout, **kw)
        except requests.RequestException as exc:
            raise ErroDriver(f"sem resposta HTTP: {exc.__class__.__name__}") from exc
        if r.status_code == 401:
            raise SenhaRecusada(motivo_401(r.text))
        if r.status_code >= 400:
            raise ErroDriver(f"HTTP {r.status_code} em {caminho}")
        return r

    def aplicar_perfil(self, modelo):
        for prefixo, ajustes in self.PERFIS.items():
            if modelo and modelo.upper().startswith(prefixo.upper()):
                self.perfil = ajustes
                return

    def portas(self):
        cadastradas = [self.eq.get("porta_http") or 80] + list(self.eq.get("portas") or [])
        return list(dict.fromkeys(cadastradas + self.portas_padrao))

    # ------------------------------------------------------------ contrato
    @classmethod
    def reconhece(cls, equip):
        """True se o equipamento fala este protocolo (usado no modo auto)."""
        return False

    def coletar(self):
        """Coleta lenta (a cada poucos minutos). Retorna dict com chaves opcionais:
        modelo, firmware, serial, mac e `detalhes` (canais, hdds, ...)."""
        return {}

    def coleta_rapida(self):
        """Coleta feita a cada ciclo, junto com o ping (ex.: tráfego dos links).
        Retorna None quando o driver não tem nada rápido para ler."""
        return None

    # Foto da câmera para o card (ajuda o técnico a achar o local). JPEG pequeno.
    FOTO_MAX = 600 * 1024

    def foto(self):
        """Bytes de um JPEG da imagem atual, ou None se o driver não tira foto."""
        return None

    def _primeiro_jpeg(self, caminhos):
        ultimo = None
        for caminho in caminhos:
            try:
                r = self.get(caminho)
            except SenhaRecusada:
                raise
            except ErroDriver as exc:
                ultimo = exc
                continue
            if r.content[:2] == b"\xff\xd8" and len(r.content) <= self.FOTO_MAX:
                return r.content
        if ultimo:
            raise ultimo
        return None

    def reiniciar(self):
        raise ErroDriver("reinício remoto não suportado por este driver")


# ---------------------------------------------------------------- utilidades
def motivo_401(texto):
    """A Hikvision diz no corpo do 401 se o usuário está bloqueado (e por quanto
    tempo) ou quantas tentativas restam. Sem essas tags, mensagem genérica."""
    texto = texto or ""
    if re.search(r"<lockStatus>\s*lock\s*<", texto):
        seg = re.search(r"<unlockTime>\s*(\d+)", texto)
        resto = f", libera em {int(seg.group(1)) // 60 + 1} min" if seg else ""
        return f"usuário bloqueado pelo equipamento por tentativas erradas{resto} (401)"
    tentativas = re.search(r"<retryLoginTime>\s*(\d+)", texto)
    if tentativas:
        return (f"usuário ou senha recusados (401), restam {tentativas.group(1)} "
                "tentativas antes do bloqueio")
    return "usuário ou senha recusados (401)"


def xml_raiz(texto):
    """Faz o parse ignorando namespaces (a ISAPI usa vários)."""
    raiz = ET.fromstring(texto)
    for el in raiz.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return raiz


def xml_texto(el, caminho, padrao=None):
    achado = el.find(caminho)
    return achado.text.strip() if achado is not None and achado.text else padrao


def chave_valor(texto):
    """Parse da resposta CGI Dahua: linhas `chave=valor`."""
    dados = {}
    for linha in texto.splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            dados[k.strip()] = v.strip()
    return dados


def agrupar_indices(dados, prefixo):
    """`states[0].channel=1` -> {0: {"channel": "1"}}."""
    padrao = re.compile(re.escape(prefixo) + r"\[(\d+)\]\.(.+)")
    grupos = {}
    for k, v in dados.items():
        m = padrao.match(k)
        if m:
            grupos.setdefault(int(m.group(1)), {})[m.group(2)] = v
    return dict(sorted(grupos.items()))
