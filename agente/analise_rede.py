"""Análise da rede local, pedida pela plataforma ("Analisar rede local").

O agente mede todos os aparelhos cadastrados AO MESMO TEMPO, em rodadas de 1 s:
em cada rodada manda um eco (ICMP, ou conexão TCP para quem bloqueia ping) para
cada aparelho. Aparelhos que perdem pacotes nas mesmas rodadas estão no mesmo
trecho da rede (switch, cabo, fonte), mesmo com switches não gerenciáveis; a
plataforma é quem cruza isso e tira as conclusões.

Também varre as faixas /24 da rede (ping + tabela ARP) para achar aparelhos
não cadastrados e lê o estado da placa de rede do próprio PC.

Só leitura: nada é alterado em nenhum aparelho.
"""
import ipaddress
import json
import platform
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

WINDOWS = platform.system().lower() == "windows"
SEM_JANELA = 0x08000000 if WINDOWS else 0
RODADAS = 30
INTERVALO_S = 1.0
ALVO_INTERNET = "8.8.8.8"
MAX_FAIXAS = 4

# ------------------------------------------------------------------ eco ICMP
if WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _OpcoesIP(ctypes.Structure):
        _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                    ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]

    class _RespostaEco(ctypes.Structure):
        _fields_ = [("Address", ctypes.c_ulong), ("Status", ctypes.c_ulong),
                    ("RoundTripTime", ctypes.c_ulong), ("DataSize", ctypes.c_ushort),
                    ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p), ("Options", _OpcoesIP)]

    _icmp = ctypes.WinDLL("iphlpapi.dll")
    _icmp.IcmpCreateFile.restype = wintypes.HANDLE
    _icmp.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
    _icmp.IcmpSendEcho.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ushort,
                                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
    _icmp.IcmpSendEcho.restype = ctypes.c_ulong
    _DADOS = b"E-Monitor-analise-rede-32-bytes!"

    def eco(ip, timeout_ms=1000):
        """Um ping pela API do Windows (sem abrir processo, sem precisar de admin).
        Devolve o tempo em ms (com fração) ou None."""
        try:
            destino = int.from_bytes(socket.inet_aton(ip), "little")
        except OSError:
            return None
        h = _icmp.IcmpCreateFile()
        if not h or h == wintypes.HANDLE(-1).value:
            return None
        buf = ctypes.create_string_buffer(ctypes.sizeof(_RespostaEco) + len(_DADOS) + 64)
        try:
            inicio = time.perf_counter()
            n = _icmp.IcmpSendEcho(h, destino, _DADOS, len(_DADOS), None, buf, len(buf), timeout_ms)
            gasto = (time.perf_counter() - inicio) * 1000
            if not n:
                return None
            resp = _RespostaEco.from_buffer(buf)
            # Status 0 = resposta do próprio aparelho ("destino inacessível" vem do roteador).
            if resp.Status != 0 or resp.Address != destino:
                return None
            return round(min(gasto, max(resp.RoundTripTime, 0) + 1.0), 2)
        finally:
            _icmp.IcmpCloseHandle(h)
else:
    def eco(ip, timeout_ms=1000):
        try:
            saida = subprocess.run(["ping", "-n", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), ip],
                                   capture_output=True, text=True, timeout=timeout_ms / 1000 + 2).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        m = re.search(r"time[=<]([\d.]+)", saida)
        return float(m.group(1)) if m else None


def eco_tcp(ip, porta, timeout_ms=1000):
    inicio = time.perf_counter()
    try:
        with socket.create_connection((ip, porta), timeout=timeout_ms / 1000):
            return round((time.perf_counter() - inicio) * 1000, 2)
    except OSError:
        return None


# ------------------------------------------------------------------ alvos
def _resolver(host):
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


def _metodo(alvo):
    """Decide como medir: ICMP se responder; senão TCP numa porta que abra."""
    ip = alvo["ip"]
    if any(eco(ip, 800) is not None for _ in range(3)):
        return "icmp", None
    for porta in alvo.get("portas") or []:
        if eco_tcp(ip, porta, 800) is not None:
            return "tcp", porta
    return "nenhum", None


def gateway_do_pc():
    try:
        if WINDOWS:
            saida = subprocess.run(["route", "print", "-4", "0.0.0.0"], capture_output=True, text=True,
                                   timeout=10, creationflags=SEM_JANELA, errors="ignore").stdout
            m = re.search(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)", saida, re.M)
        else:
            saida = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True,
                                   timeout=10).stdout
            m = re.search(r"via (\d+\.\d+\.\d+\.\d+)", saida)
        return m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


# ------------------------------------------------------------------ medição
def medir(alvos, rodadas=RODADAS, intervalo_s=INTERVALO_S, parar=None):
    """Mede todos os alvos em paralelo, uma sonda por alvo a cada rodada.
    alvos: [{"chave", "ip", "portas"}] -> {chave: {"metodo", "porta", "amostras": [ms|None]}}"""
    for a in alvos:
        a["ip_real"] = _resolver(a["ip"])
    with ThreadPoolExecutor(max_workers=min(64, max(4, len(alvos)))) as pool:
        metodos = dict(zip([a["chave"] for a in alvos],
                           pool.map(lambda a: _metodo({**a, "ip": a["ip_real"]}) if a["ip_real"] else ("nenhum", None),
                                    alvos)))
        saida = {a["chave"]: {"metodo": metodos[a["chave"]][0], "porta": metodos[a["chave"]][1], "amostras": []}
                 for a in alvos}

        def sonda(a):
            m = saida[a["chave"]]
            if m["metodo"] == "icmp":
                return eco(a["ip_real"], 1000)
            if m["metodo"] == "tcp":
                return eco_tcp(a["ip_real"], m["porta"], 1000)
            return None

        for _ in range(rodadas):
            if parar is not None and parar.is_set():
                break
            inicio = time.monotonic()
            for a, rtt in zip(alvos, pool.map(sonda, alvos)):
                saida[a["chave"]]["amostras"].append(rtt)
            time.sleep(max(0.0, intervalo_s - (time.monotonic() - inicio)))
    return saida


# ------------------------------------------------------------------ varredura
def _faixas(ips, sempre=()):
    """Faixas /24 a varrer: a do PC do agente e a do gateway sempre (há redes em faixas
    "públicas" como 172.10.x); as dos aparelhos cadastrados, se forem privadas."""
    faixas = []
    for ip in [*sempre, *ips]:
        try:
            end = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            continue
        if end.version != 4 or end.is_loopback or (ip not in sempre and not end.is_private):
            continue
        rede = ipaddress.ip_network(f"{ip}/24", strict=False)
        if rede not in faixas:
            faixas.append(rede)
    return faixas[:MAX_FAIXAS]


def tabela_arp():
    try:
        if WINDOWS:
            saida = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10,
                                   creationflags=SEM_JANELA, errors="ignore").stdout
        else:
            with open("/proc/net/arp") as f:
                saida = f.read()
    except (OSError, subprocess.SubprocessError):
        return {}
    arp = {}
    for ip, mac in re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+.*?([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})", saida):
        mac = mac.replace("-", ":").upper()
        if mac.startswith(("FF:FF:FF", "01:00:5E", "33:33")) or mac == "00:00:00:00:00:00":
            continue
        arp[ip] = mac
    return arp


def varrer(ips_conhecidos, sempre=()):
    """Ping em todos os endereços das faixas /24 da rede e leitura da tabela ARP."""
    faixas = _faixas(ips_conhecidos, [ip for ip in sempre if ip])
    enderecos = [str(h) for rede in faixas for h in rede.hosts()]
    with ThreadPoolExecutor(max_workers=64) as pool:
        respostas = dict(zip(enderecos, pool.map(lambda ip: eco(ip, 400), enderecos)))
    arp = tabela_arp()
    achados = []
    for ip in sorted(set([ip for ip, r in respostas.items() if r is not None]) |
                     {ip for ip in arp if any(ipaddress.ip_address(ip) in f for f in faixas)},
                     key=lambda s: tuple(int(p) for p in s.split("."))):
        achados.append({"ip": ip, "mac": arp.get(ip, ""), "ping_ms": respostas.get(ip)})
    return {"faixas": [str(f) for f in faixas], "aparelhos": achados}


# ------------------------------------------------------------------ placa do PC
def placa_do_pc():
    if not WINDOWS:
        return {}
    script = ("$a = Get-NetAdapter -Physical | Where-Object Status -eq 'Up' | "
              "Select-Object Name,InterfaceDescription,LinkSpeed,FullDuplex,MediaType; "
              "$s = Get-NetAdapterStatistics | Select-Object Name,ReceivedPacketErrors,OutboundPacketErrors,"
              "ReceivedDiscardedPackets,OutboundDiscardedPackets,ReceivedUnicastPackets,SentUnicastPackets; "
              "@{adaptadores=@($a); estatisticas=@($s)} | ConvertTo-Json -Depth 3 -Compress")
    try:
        saida = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                               capture_output=True, text=True, timeout=25, creationflags=SEM_JANELA,
                               errors="ignore").stdout
        dados = json.loads(saida or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    stats = {s.get("Name"): s for s in dados.get("estatisticas") or [] if isinstance(s, dict)}
    placas = []
    for a in dados.get("adaptadores") or []:
        if not isinstance(a, dict):
            continue
        s = stats.get(a.get("Name"), {})
        placas.append({
            "nome": a.get("Name"), "descricao": a.get("InterfaceDescription"), "velocidade": a.get("LinkSpeed"),
            "full_duplex": a.get("FullDuplex"), "erros_rx": s.get("ReceivedPacketErrors"),
            "erros_tx": s.get("OutboundPacketErrors"), "descartes_rx": s.get("ReceivedDiscardedPackets"),
            "descartes_tx": s.get("OutboundDiscardedPackets"), "pacotes_rx": s.get("ReceivedUnicastPackets"),
            "pacotes_tx": s.get("SentUnicastPackets"),
        })
    return {"placas": placas}


# ------------------------------------------------------------------ tudo junto
def analisar(equipamentos, ip_agente=None, parar=None, rodadas=RODADAS):
    inicio = time.time()
    alvos = [{"chave": f"e{e['id']}", "ip": e["ip"],
              "portas": list(dict.fromkeys([e.get("porta_http") or 80, *(e.get("portas") or [])]))}
             for e in equipamentos]
    gw = gateway_do_pc()
    if gw:
        alvos.append({"chave": "gateway_pc", "ip": gw, "portas": [80, 443, 8291]})
    alvos.append({"chave": "internet", "ip": ALVO_INTERNET, "portas": [53, 443]})
    medidas = medir(alvos, rodadas=rodadas, parar=parar)
    itens = []
    for a in alvos:
        m = medidas[a["chave"]]
        item = {"metodo": m["metodo"], "porta": m["porta"], "amostras": m["amostras"]}
        if a["chave"].startswith("e"):
            item["id"] = int(a["chave"][1:])
        else:
            item["extra"] = a["chave"]
            item["ip"] = a["ip"]
        itens.append(item)
    try:
        rede = varrer([e["ip"] for e in equipamentos], sempre=(ip_agente, gw))
    except Exception as exc:  # noqa: BLE001  (a medição principal vale mesmo sem a varredura)
        rede = {"erro": str(exc)[:200]}
    return {
        "versao": 1, "rodadas": rodadas, "intervalo_s": INTERVALO_S, "ip_agente": ip_agente,
        "gateway_pc": gw, "itens": itens, "rede": rede, "pc": placa_do_pc(),
        "duracao_s": round(time.time() - inicio, 1),
    }

