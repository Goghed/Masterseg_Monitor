"""OLT EPON Intelbras (OLT 4840 E e família 48xx), pela CLI via Telnet.

Comandos usados (manual da OLT 4840 E), todos só de leitura:
  show version / show system / show cpu-utilization / show memory   identificação e saúde
  show onu-status                     ONUs: MAC, distância (RTT), registro, modelo, Up/Down
  show pon                            descrição de cada ONU
  interface pon S/P -> show opm diagnosis     óptica da porta PON (TX, RX, temperatura)
  onu S/P/N -> show onu-opm-diagnosis         óptica de cada ONU online (RX/TX em dBm)
A paginação (25 linhas) é atendida respondendo ao "More" com espaço, sem
mudar a configuração da OLT. Ler a óptica de cada ONU leva alguns segundos por
dezena de ONUs, por isso tudo fica na coleta lenta (a cada 5 min).
Valide num equipamento real com `python agente.py --testar IP --driver intelbras_olt --usuario admin --senha SENHA`.
"""
import re
import socket
import time

from .base import Driver, ErroDriver, SenhaRecusada

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
PROMPT = re.compile(rb"[\w.\-()/]+[>#]\s*$")
MAIS = re.compile(rb"-+\s*more\s*-+|press any key|<--- more --->", re.I)
# Sinal óptico recebido pela ONU (EPON 1G): abaixo disso já há risco de quedas.
RX_FRACO_DBM = -27.0


class Telnet:
    """Cliente Telnet mínimo: recusa todas as opções e lê até o prompt."""

    def __init__(self, host, porta=23, timeout=8):
        self.timeout = timeout
        try:
            self.s = socket.create_connection((host, porta), timeout=timeout)
        except OSError as exc:
            raise ErroDriver(f"Telnet na porta {porta} não respondeu: {exc.__class__.__name__}") from exc
        self.buf = b""

    def _receber(self):
        dados = self.s.recv(4096)
        if not dados:
            raise ErroDriver("a OLT fechou a conexão Telnet")
        saida, i = bytearray(), 0
        while i < len(dados):
            b = dados[i]
            if b == IAC and i + 1 < len(dados):
                cmd = dados[i + 1]
                if cmd in (DO, DONT, WILL, WONT) and i + 2 < len(dados):
                    opcao = dados[i + 2]
                    self.s.sendall(bytes([IAC, WONT if cmd in (DO, DONT) else DONT, opcao]))
                    i += 3
                    continue
                if cmd == SB:
                    fim = dados.find(bytes([IAC, SE]), i)
                    i = len(dados) if fim < 0 else fim + 2
                    continue
                i += 2
                continue
            saida.append(b)
            i += 1
        return bytes(saida)

    def ler_ate(self, padrao, timeout=None):
        limite = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < limite:
            if MAIS.search(self.buf[-80:]):
                self.buf = MAIS.sub(b"", self.buf)
                self.s.sendall(b" ")
            m = padrao.search(self.buf)
            if m:
                texto, self.buf = self.buf[:m.end()], self.buf[m.end():]
                return texto.decode("utf-8", "ignore")
            try:
                self.buf += self._receber()
            except socket.timeout:
                break
        raise ErroDriver(f"a OLT não respondeu como esperado (aguardava {padrao.pattern!r})")

    def enviar(self, linha):
        self.s.sendall(linha.encode() + b"\r\n")

    def comando(self, linha, timeout=None):
        self.enviar(linha)
        texto = self.ler_ate(PROMPT, timeout)
        linhas = texto.replace("\r", "").split("\n")
        return "\n".join(linhas[1:-1])  # sem o eco do comando e sem o prompt

    def fechar(self):
        try:
            self.enviar("exit")
            self.s.close()
        except OSError:
            pass


def _pares(texto):
    """Linhas `Chave : valor` -> dict (chave em minúsculas)."""
    return {m.group(1).strip().lower(): m.group(2).strip()
            for m in re.finditer(r"^\s*([^:\n]{2,40}?)\s*:\s*(.+?)\s*$", texto, re.M)}


def _dbm(texto, rotulo):
    m = re.search(rotulo + r"[^\n]*?(-?\d+(?:\.\d+)?)\s*dBm", texto, re.I)
    return float(m.group(1)) if m else None


def _numero(texto, rotulo):
    m = re.search(rotulo + r"\s*:?\s*(-?\d+(?:\.\s?\d+)?)", texto, re.I)
    return float(m.group(1).replace(" ", "")) if m else None


def ler_onu_status(texto):
    """Tabela do `show onu-status`:
    ONU Mac Address Rtt RegisterTime Type Software State
    0/1/1 00:0a:5a:00:01:01 14 16/11/09 09:56:15 2400 B01D004P2 Up
    0/1/2 00:0a:5a:ff:ff:69 - - - - Down"""
    onus = []
    for linha in texto.splitlines():
        t = linha.split()
        if len(t) < 4 or not re.fullmatch(r"\d+/\d+/\d+", t[0]) or t[-1].lower() not in ("up", "down"):
            continue
        meio = t[3:-1]
        registro = f"{meio[0]} {meio[1]}" if len(meio) >= 4 else ""
        onus.append({
            "id": t[0], "mac": t[1], "rtt": None if t[2] == "-" else t[2],
            "registro": registro,
            "tipo": meio[-2] if len(meio) >= 4 else "",
            "software": meio[-1] if len(meio) >= 4 else "",
            "online": t[-1].lower() == "up",
        })
    return onus


def ler_descricoes(texto):
    """`show pon`: ONU Mac LLID RTT REG-TYPE ONU-TYPE Description (descrição pode faltar)."""
    nomes = {}
    for linha in texto.splitlines():
        t = linha.split()
        if len(t) >= 7 and re.fullmatch(r"\d+/\d+/\d+", t[0]):
            nomes[t[0]] = " ".join(t[6:])
    return nomes


class IntelbrasOLT(Driver):
    nome = "intelbras_olt"
    portas_padrao = [23]

    def _porta_telnet(self):
        return next((int(p) for p in self.eq.get("portas") or [] if int(p) in (23, 2323)), 23)

    def _sessao(self):
        tn = Telnet(self.eq["ip"], self._porta_telnet(), timeout=self.timeout + 4)
        tn.ler_ate(re.compile(rb"(user ?name|login)\s*:\s*$", re.I))
        tn.enviar(self.eq.get("usuario") or "admin")
        tn.ler_ate(re.compile(rb"password\s*:\s*$", re.I))
        tn.enviar(self.eq.get("senha") or "")
        texto = tn.ler_ate(re.compile(rb"([>#]\s*$)|(user ?name\s*:\s*$)|(fail|error|incorrect)", re.I))
        if re.search(r"user ?name|fail|error|incorrect", texto, re.I):
            tn.fechar()
            raise SenhaRecusada("usuário ou senha recusados pela OLT")
        if texto.rstrip().endswith(">"):
            tn.enviar("enable")
            texto = tn.ler_ate(re.compile(rb"([>#]\s*$)|(password\s*:\s*$)", re.I))
            if "assword" in texto:
                tn.enviar(self.eq.get("senha") or "")
                texto = tn.ler_ate(PROMPT)
            if not texto.rstrip().endswith("#"):
                tn.fechar()
                raise ErroDriver("o usuário não tem acesso ao modo privilegiado (enable) da OLT")
        tn.comando("configure terminal")
        return tn

    @classmethod
    def reconhece(cls, equip):
        return False  # só pelo driver escolhido no cadastro

    def coletar(self):
        tn = self._sessao()
        try:
            return self._coletar(tn)
        finally:
            tn.fechar()

    def _coletar(self, tn):
        versao = tn.comando("show version")
        sistema = tn.comando("show system")
        info = {**_pares(sistema), **_pares(versao)}
        det = {}
        cpu = re.search(r"(\d+(?:\.\d+)?)\s*%", tn.comando("show cpu-utilization"))
        if cpu:
            det["cpu_pct"] = round(float(cpu.group(1)))
        mem = re.search(r"(\d+(?:\.\d+)?)\s*%", tn.comando("show memory"))
        if mem:
            det["memoria_pct"] = round(float(mem.group(1)))
        uptime = next((v for k, v in info.items() if "uptime" in k or "up time" in k or "run time" in k), "")
        if uptime:
            det["uptime"] = uptime

        onus = ler_onu_status(tn.comando("show onu-status", timeout=30))
        nomes = ler_descricoes(tn.comando("show pon", timeout=30))
        for onu in onus:
            onu["descricao"] = nomes.get(onu["id"], "")
            if not onu["online"]:
                continue
            tn.comando(f"onu {onu['id']}")
            optica = tn.comando("show onu-opm-diagnosis")
            tn.comando("exit")
            onu["rx_dbm"] = _dbm(optica, r"RX Power")
            onu["tx_dbm"] = _dbm(optica, r"TX Power")
            onu["temperatura_c"] = _numero(optica, r"Work Temperature")
            if onu["rx_dbm"] is not None:
                onu["sinal_fraco"] = onu["rx_dbm"] < RX_FRACO_DBM

        pons = []
        for porta in sorted({o["id"].rsplit("/", 1)[0] for o in onus}, key=lambda p: [int(x) for x in p.split("/")]):
            daporta = [o for o in onus if o["id"].rsplit("/", 1)[0] == porta]
            pon = {"porta": porta, "onus": len(daporta), "online": sum(o["online"] for o in daporta)}
            tn.comando(f"interface pon {porta}")
            optica = tn.comando("show opm diagnosis")
            tn.comando("exit")
            pon["tx_dbm"] = _dbm(optica, r"TX Power")
            pon["temperatura_c"] = _numero(optica, r"Temperature")
            pons.append(pon)

        det["olt"] = {"pons": pons, "onus": onus, "total_onus": len(onus),
                      "onus_online": sum(o["online"] for o in onus),
                      "sinal_fraco": sum(1 for o in onus if o.get("sinal_fraco"))}
        modelo = next((v for k, v in info.items() if k in ("device type", "model", "product name", "device model")), "")
        firmware = next((v for k, v in info.items() if "software version" in k or k == "version"), "")
        serial = next((v for k, v in info.items() if "serial" in k), "")
        mac = next((v for k, v in info.items() if "mac" in k), "")
        return {"modelo": modelo or "OLT 4840 E", "firmware": firmware, "serial": serial, "mac": mac,
                "detalhes": det}
