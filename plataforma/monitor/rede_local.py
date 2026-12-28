"""Conclusões da "Analisar rede local".

O agente mediu todos os aparelhos ao mesmo tempo, em rodadas de 1 s (uma sonda por
aparelho por rodada). Daqui saem:

- o estado de cada aparelho (perda, latência, variação/jitter, picos), comparado
  com o normal DELE nos últimos 7 dias (não com um limite igual para todos);
- grupos de aparelhos que falham NAS MESMAS rodadas: eles dividem um trecho da rede
  (switch, cabo, fonte), mesmo que o switch não seja gerenciável;
- o "Depende de" do cadastro para dar nome ao trecho suspeito;
- o caso "tudo falha junto, inclusive o roteador": o problema está perto do PC do agente;
- internet x rede local, aparelhos que não responderam, IP com MAC diferente do
  cadastrado (possível conflito) e aparelhos da rede que não estão cadastrados.

Funções puras: recebem dicionários e devolvem dicionários (testáveis sem agente).
"""
from statistics import median

GRAVIDADE = {"ok": 0, "info": 0, "atencao": 1, "ruim": 2, "fora": 3}
NOMES_EXTRAS = {"gateway_pc": "Roteador (gateway do PC do agente)", "internet": "Internet (8.8.8.8)"}

# Prefixo do MAC -> fabricante (só os comuns em CFTV/rede; o resto fica em branco).
FABRICANTES = {
    "MikroTik": ["D4:01:C3", "48:8F:5A", "2C:C8:1B", "4C:5E:0C", "6C:3B:6B", "B8:69:F4", "CC:2D:E0", "E4:8D:8C",
                 "74:4D:28", "DC:2C:6E", "C4:AD:34", "08:55:31", "18:FD:74", "64:D1:54", "D4:CA:6D"],
    "Hikvision": ["44:19:B6", "BC:AD:28", "C0:56:E3", "4C:BD:8F", "28:57:BE", "54:C4:15", "A4:14:37", "C4:2F:90",
                  "18:68:CB", "E0:CA:3C", "8C:E7:48", "BC:BA:C2", "24:28:FD", "58:03:FB", "10:12:FB"],
    "Dahua/Intelbras": ["3C:EF:8C", "90:02:A9", "4C:11:BF", "E0:50:8B", "A0:BD:1D", "14:A7:8B", "38:AF:29",
                        "9C:14:63", "BC:32:5F", "6C:1C:71", "08:ED:ED"],
    "Ubiquiti": ["24:A4:3C", "44:D9:E7", "68:72:51", "78:8A:20", "80:2A:A8", "B4:FB:E4", "DC:9F:DB", "F0:9F:C2",
                 "FC:EC:DA", "74:83:C2", "E0:63:DA", "18:E8:29", "04:18:D6"],
}
_OUI = {p: f for f, prefixos in FABRICANTES.items() for p in prefixos}


def fabricante(mac):
    return _OUI.get((mac or "").upper()[:8], "")


def _mac(m):
    return (m or "").upper().replace("-", ":").strip()


# ------------------------------------------------------------------ números de um aparelho
def estatisticas(amostras):
    enviados = len(amostras)
    rec = [v for v in amostras if v is not None]
    perdas = [i for i, v in enumerate(amostras) if v is None]
    st = {"enviados": enviados, "recebidos": len(rec),
          "perda": round(100 * len(perdas) / enviados, 1) if enviados else None,
          "media": None, "min": None, "max": None, "p95": None, "jitter": None, "picos": [], "perdas": perdas}
    if not rec:
        return st
    ordem = sorted(rec)
    med = median(rec)
    desvio = median(abs(v - med) for v in rec)
    limite_pico = med + max(20.0, 4 * desvio)
    st.update(
        media=round(sum(rec) / len(rec), 2), min=round(ordem[0], 2), max=round(ordem[-1], 2),
        p95=round(ordem[round(0.95 * (len(ordem) - 1))], 2),
        jitter=round(sum(abs(b - a) for a, b in zip(rec, rec[1:])) / (len(rec) - 1), 2) if len(rec) > 1 else 0.0,
        picos=[i for i, v in enumerate(amostras) if v is not None and v > limite_pico],
    )
    return st


def avaliar(st, base_lat=None):
    """-> (nota, motivos). nota: ok / atencao / ruim / fora."""
    if not st["recebidos"]:
        return "fora", ["não respondeu durante a medição"]
    nivel, motivos = 0, []

    def marcar(n, texto):
        nonlocal nivel
        nivel = max(nivel, n)
        motivos.append(texto)

    if st["perda"] >= 20:
        marcar(2, f"perde {st['perda']:g}% dos pacotes")
    elif st["perda"] >= 3:
        marcar(1, f"perde {st['perda']:g}% dos pacotes")
    if st["jitter"] >= 30:
        marcar(2, f"latência muito instável (variação de {st['jitter']:g} ms)")
    elif st["jitter"] >= 10:
        marcar(1, f"latência instável (variação de {st['jitter']:g} ms)")
    media = st["media"]
    if base_lat and base_lat > 0:
        vezes = media / base_lat
        if vezes >= 6 and media - base_lat >= 30:
            marcar(2, f"latência {vezes:.0f}× acima do normal dele ({media:g} ms; o normal é {base_lat:.1f} ms)")
        elif vezes >= 3 and media - base_lat >= 8:
            marcar(1, f"latência {vezes:.0f}× acima do normal dele ({media:g} ms; o normal é {base_lat:.1f} ms)")
    elif media >= 150:
        marcar(2, f"latência alta ({media:g} ms)")
    elif media >= 60:
        marcar(1, f"latência alta ({media:g} ms)")
    if len(st["picos"]) >= max(3, st["enviados"] // 6):
        marcar(1, f"{len(st['picos'])} picos de latência em {st['enviados']} medidas")
    return ("ok", "atencao", "ruim")[nivel], motivos


# ------------------------------------------------------------------ quem falha junto
def _grupos(aparelhos):
    """Junta aparelhos cujas falhas (perdas e picos) caem nas mesmas rodadas."""
    candidatos = [a for a in aparelhos if a["nota"] != "fora" and len(a["eventos"]) >= 2]
    pai = {id(a): id(a) for a in candidatos}

    def raiz(x):
        while pai[x] != x:
            pai[x] = pai[pai[x]]
            x = pai[x]
        return x

    for i, a in enumerate(candidatos):
        for b in candidatos[i + 1:]:
            ea, eb = set(a["eventos"]), set(b["eventos"])
            juntos = len(ea & eb)
            if juntos >= 2 and juntos / len(ea | eb) >= 0.5:
                pai[raiz(id(a))] = raiz(id(b))
    grupos = {}
    for a in candidatos:
        grupos.setdefault(raiz(id(a)), []).append(a)
    return [g for g in grupos.values() if len(g) >= 2]


def _nomes(lista):
    return [a["nome"] for a in lista]


def _pior(lista):
    return max((a["nota"] for a in lista), key=lambda n: GRAVIDADE[n], default="ok")


# ------------------------------------------------------------------ tudo junto
def diagnosticar(dados, equipamentos, bases):
    """dados: o que o agente mandou. equipamentos: {id: {"nome", "ip", "categoria",
    "depende_de_id", "mac"}}. bases: {id: latência média normal (7 dias)}."""
    aparelhos = []
    for item in dados.get("itens") or []:
        amostras = [v if isinstance(v, (int, float)) else None for v in item.get("amostras") or []]
        st = estatisticas(amostras)
        if item.get("extra"):
            info = {"nome": NOMES_EXTRAS.get(item["extra"], item["extra"]), "ip": item.get("ip", ""),
                    "categoria": item["extra"], "depende_de_id": None, "mac": ""}
            eid = None
        else:
            eid = item.get("id")
            info = equipamentos.get(eid)
            if not info:
                continue  # descadastrado no meio da análise
        base = bases.get(eid) if eid else None
        nota, motivos = avaliar(st, base)
        aparelhos.append({
            "id": eid, "extra": item.get("extra"), "nome": info["nome"], "ip": info["ip"],
            "categoria": info["categoria"], "depende_de_id": info.get("depende_de_id"), "mac": info.get("mac", ""),
            "metodo": item.get("metodo"), "porta": item.get("porta"), "nota": nota, "motivos": motivos,
            "base_lat": round(base, 2) if base else None, "amostras": amostras,
            "eventos": sorted(set(st["perdas"]) | set(st["picos"])), "grupo": None,
            **{k: st[k] for k in ("enviados", "recebidos", "perda", "media", "min", "max", "p95", "jitter")},
            "picos": st["picos"],
        })

    gateway = next((a for a in aparelhos if a["extra"] == "gateway_pc"), None)
    internet = next((a for a in aparelhos if a["extra"] == "internet"), None)
    locais = [a for a in aparelhos if a["id"]]
    medidos = [a for a in locais if a["nota"] != "fora"]
    conclusoes, explicados = [], set()

    def concluir(gravidade, titulo, texto, lista=(), acao="", suspeito=""):
        # suspeito: o equipamento (ou trecho) a conferir/trocar; vai para o orçamento do relatório.
        conclusoes.append({"gravidade": gravidade, "titulo": titulo, "texto": texto,
                           "aparelhos": _nomes(lista), "acao": acao, "suspeito": suspeito})
        explicados.update(id(a) for a in lista)

    pc = dados.get("pc") or {}
    avisos_pc = _avisos_pc(pc)

    # 1) Quase tudo falha junto (inclusive o roteador): o problema está perto do PC do agente.
    grupos = _grupos(aparelhos)
    for n, g in enumerate(sorted(grupos, key=len, reverse=True), 1):
        for a in g:
            a["grupo"] = n
    geral = next((g for g in grupos if medidos and sum(1 for a in g if a["id"]) >= max(3, 0.7 * len(medidos))), None)
    if geral:
        concluir("ruim", "Quase toda a rede falha nos mesmos instantes",
                 "Os aparelhos perdem pacotes juntos" + (", inclusive o roteador. " if gateway in geral else ". ") +
                 "Quando tudo falha ao mesmo tempo, o problema está no trecho que todos dividem com o PC do agente: "
                 "a placa de rede ou o cabo do PC, a porta do switch onde ele está ligado, ou o switch principal.",
                 geral, acao="Confira o cabo e a porta do PC do agente e o switch principal (fonte, aquecimento, "
                             "luzes de link). " + " ".join(avisos_pc),
                 suspeito="Cabo/porta do PC do agente ou switch principal")

    # 2) Grupos menores: aparelhos que dividem um trecho.
    for g in grupos:
        if g is geral:
            continue
        ids = {a["id"] for a in g if a["id"]}
        # O "pai" comum: o Depende de que os outros membros têm (o próprio pai pode estar no grupo).
        pais = {a["depende_de_id"] for a in g if a["id"] and a["depende_de_id"] not in ids} - {None}
        pid = next(iter(pais)) if len(pais) == 1 else None
        if pid is None:  # todos dependem de um membro do grupo?
            internos = {a["depende_de_id"] for a in g if a["id"]} & ids
            pid = next(iter(internos)) if len(internos) == 1 else None
        pai_nome = equipamentos.get(pid, {}).get("nome") if pid else None
        if pai_nome and pid in ids:
            texto = (f"{pai_nome} e os aparelhos ligados nele perdem pacotes nos mesmos instantes: o problema está "
                     f"antes de {pai_nome} (cabo de subida, porta do switch acima dele ou a fonte de {pai_nome}).")
            titulo = f"Falha no trecho que alimenta {pai_nome}"
        elif pai_nome:
            texto = (f"Os aparelhos ligados em {pai_nome} perdem pacotes nos mesmos instantes, e os outros não: "
                     f"o problema provável é {pai_nome} (porta, fonte, aquecimento) ou o cabo de subida dele.")
            titulo = f"Problema provável em {pai_nome}"
        else:
            texto = ("Estes aparelhos perdem pacotes nos mesmos instantes, e o resto da rede não: provavelmente "
                     "passam pelo mesmo switch, cabo ou fonte. Confira o que eles têm em comum. "
                     "Dica: cadastre o \"Depende de\" de cada um para a análise dar o nome do trecho.")
            titulo = f"{len(g)} aparelhos falham juntos"
        if pai_nome and pid in ids:
            suspeito = f"Cabo de subida / switch acima de {pai_nome}"
        else:
            suspeito = pai_nome or "Switch, cabo ou fonte em comum (" + ", ".join(_nomes(g)[:4]) + ")"
        concluir(_pior(g) if _pior(g) != "ok" else "atencao", titulo, texto, g,
                 acao=f"Confira {pai_nome}: porta, fonte, aquecimento e o cabo de subida." if pai_nome and pid not in ids
                 else "", suspeito=suspeito)

    # 3) Vários filhos do mesmo equipamento com problema (mesmo sem falhar nas mesmas rodadas).
    filhos = {}
    for a in medidos:
        if a["depende_de_id"]:
            filhos.setdefault(a["depende_de_id"], []).append(a)
    for pid, lista in filhos.items():
        ruins = [a for a in lista if a["nota"] in ("atencao", "ruim") and id(a) not in explicados]
        if len(lista) >= 2 and len(ruins) >= 2 and len(ruins) >= 0.6 * len(lista):
            nome = equipamentos.get(pid, {}).get("nome", "o equipamento acima deles")
            concluir(_pior(ruins), f"Vários aparelhos ligados em {nome} com problema",
                     f"{len(ruins)} de {len(lista)} aparelhos que dependem de {nome} estão instáveis. "
                     f"Confira {nome} e o cabo de subida dele.", ruins, suspeito=nome)

    # 4) Internet x rede local.
    if internet and internet["nota"] in ("atencao", "ruim", "fora"):
        if gateway and gateway["nota"] == "ok":
            concluir(internet["nota"] if internet["nota"] != "fora" else "ruim", "Internet instável",
                     f"O roteador responde bem, mas a internet {'não respondeu' if internet['nota'] == 'fora' else 'está ruim'}"
                     f" ({'; '.join(internet['motivos'])}). O problema está no link da operadora, não na rede local.",
                     [internet], acao="Verifique o link no roteador e, se seguir, abra chamado na operadora.",
                     suspeito="Link da operadora")
        elif id(internet) not in explicados:
            concluir(internet["nota"] if internet["nota"] != "fora" else "ruim", "Internet instável",
                     "A internet está ruim; " + "; ".join(internet["motivos"]) + ".", [internet])
    if gateway and gateway["nota"] in ("atencao", "ruim") and id(gateway) not in explicados:
        concluir(gateway["nota"], "Roteador instável",
                 f"O roteador (gateway do PC) {'; '.join(gateway['motivos'])}. Ele é o caminho de toda a rede: "
                 "confira CPU e temperatura dele e o cabo até o switch principal.", [gateway],
                 suspeito="Roteador")

    # 5) Problemas isolados: só aquele aparelho.
    isolados = sorted((a for a in medidos if a["nota"] in ("atencao", "ruim") and id(a) not in explicados),
                      key=lambda a: (-GRAVIDADE[a["nota"]], -(a["perda"] or 0)))
    for a in isolados[:8]:
        concluir(a["nota"], f"Problema isolado em {a['nome']}",
                 f"{a['nome']} {'; '.join(a['motivos'])}. Como a rede em volta está bem, o problema é do próprio "
                 "aparelho, do cabo dele ou da porta dele no switch.", [a],
                 acao="Troque o cabo/porta do switch ou reinicie o aparelho; confira a fonte (PoE).",
                 suspeito=a["nome"])
    if len(isolados) > 8:
        resto = isolados[8:]
        concluir(_pior(resto), f"Mais {len(resto)} aparelhos instáveis",
                 "Também com problema isolado: " + ", ".join(_nomes(resto)) + ".", resto)

    # 6) Quem não respondeu.
    arp = {a.get("ip"): _mac(a.get("mac")) for a in (dados.get("rede") or {}).get("aparelhos") or []}
    fora = [a for a in locais if a["nota"] == "fora"]
    travados = [a for a in fora if arp.get(a["ip"])]
    sumidos = [a for a in fora if not arp.get(a["ip"])]
    if travados:
        concluir("ruim", "Aparelhos na rede, mas sem responder",
                 "Estes aparelhos aparecem na rede (responderam ao ARP), mas não respondem a ping nem às portas: "
                 "estão travados ou com o serviço parado. A rede até eles está funcionando.", travados,
                 acao="Reinicie o aparelho (ou a porta PoE dele).", suspeito=", ".join(_nomes(travados)))
    if sumidos:
        concluir("ruim", "Aparelhos que não responderam",
                 "Não responderam e não aparecem na rede: desligados, sem cabo, sem energia (PoE) ou com o IP "
                 "do cadastro errado.", sumidos,
                 acao="Confira energia/PoE, o cabo e o IP do cadastro; se o aparelho estiver ligado e sem link, "
                      "ele ou a porta dele estão com defeito.", suspeito=", ".join(_nomes(sumidos)))

    # 7) IP com outro MAC: conflito de IP ou aparelho trocado.
    trocados = [a for a in locais if a["mac"] and arp.get(a["ip"]) and _mac(a["mac"]) != arp[a["ip"]]]
    if trocados:
        concluir("atencao", "IP com outro aparelho",
                 "O IP destes cadastros está respondendo com um MAC diferente do que o equipamento informou: "
                 "pode ser conflito de IP (dois aparelhos com o mesmo endereço) ou o aparelho foi trocado. "
                 + "; ".join(f"{a['nome']}: esperado {_mac(a['mac'])}, na rede {arp[a['ip']]}" for a in trocados) + ".",
                 trocados)

    # 8) Placa do PC do agente (vale mesmo sem grupo geral).
    if avisos_pc and not geral:
        concluir("info", "Sobre o PC do agente", " ".join(avisos_pc))

    rede = _rede(dados.get("rede") or {}, equipamentos)
    if rede.get("nao_cadastrados"):
        n = len(rede["nao_cadastrados"])
        conclusoes.append({"gravidade": "info", "titulo": f"{n} aparelho{'s' if n > 1 else ''} na rede sem cadastro",
                           "texto": "Responderam na rede mas não estão cadastrados (lista abaixo). Cadastre os "
                                    "importantes para entrarem no monitoramento e nas próximas análises.",
                           "aparelhos": [], "acao": ""})

    problemas = [c for c in conclusoes if c["gravidade"] in ("atencao", "ruim")]
    if not problemas:
        conclusoes.insert(0, {"gravidade": "ok", "titulo": "Rede saudável durante a medição",
                              "texto": f"Nenhum dos {len(medidos)} aparelhos teve perda, variação ou latência fora do "
                                       "normal. Se o problema é intermitente, rode a análise de novo quando ele "
                                       "estiver acontecendo.", "aparelhos": [], "acao": ""})
    conclusoes.sort(key=lambda c: -GRAVIDADE[c["gravidade"]] if c["gravidade"] != "info" else 1)

    contagem = {n: sum(1 for a in locais if a["nota"] == n) for n in ("ok", "atencao", "ruim", "fora")}
    # Roteador e internet primeiro (referência), depois do pior para o melhor.
    aparelhos.sort(key=lambda a: (a["extra"] is None, -GRAVIDADE[a["nota"]], -(a["perda"] or 0), a["grupo"] or 0, a["nome"]))
    for a in aparelhos:
        a.pop("depende_de_id", None)
        a.pop("mac", None)
    return {
        "rodadas": dados.get("rodadas"), "intervalo_s": dados.get("intervalo_s"), "duracao_s": dados.get("duracao_s"),
        "resumo": {**contagem, "medidos": len(locais), "grupos": len(grupos)},
        "conclusoes": conclusoes, "aparelhos": aparelhos, "rede": rede,
        "pc": {"placas": pc.get("placas") or [], "avisos": avisos_pc, "gateway": dados.get("gateway_pc"),
               "ip": dados.get("ip_agente")},
    }


def _avisos_pc(pc):
    avisos = []
    for p in pc.get("placas") or []:
        desc = f"{p.get('descricao') or ''} {p.get('nome') or ''}".lower()
        if "wi-fi" in desc or "wireless" in desc or "wlan" in desc:
            avisos.append(f"O PC do agente está no Wi-Fi ({p.get('nome')}): oscilações do Wi-Fi aparecem como "
                          "problema em todos os aparelhos. Ligue o PC no cabo para uma medida confiável.")
        vel = str(p.get("velocidade") or "")
        if vel.startswith(("10 Mbps", "100 Mbps")):
            avisos.append(f"A placa {p.get('nome')} negociou só {vel}: cabo ou porta ruim (o normal é 1 Gbps).")
        if p.get("full_duplex") is False and "wi-fi" not in desc and "wireless" not in desc:
            avisos.append(f"A placa {p.get('nome')} está em half-duplex: costuma ser cabo ruim ou porta com defeito.")
        erros = sum(int(p.get(k) or 0) for k in ("erros_rx", "erros_tx"))
        if erros:
            avisos.append(f"A placa {p.get('nome')} acumulou {erros} erros de pacote: cabo, conector ou porta ruim.")
    return avisos


def _rede(rede, equipamentos):
    if rede.get("erro"):
        return {"erro": rede["erro"], "faixas": [], "total": 0, "nao_cadastrados": []}
    cadastrados = {e["ip"] for e in equipamentos.values()}
    achados = rede.get("aparelhos") or []
    novos = [{"ip": a.get("ip"), "mac": _mac(a.get("mac")), "fabricante": fabricante(_mac(a.get("mac"))),
              "ping_ms": a.get("ping_ms")} for a in achados if a.get("ip") not in cadastrados]
    return {"faixas": rede.get("faixas") or [], "total": len(achados), "nao_cadastrados": novos[:300]}


# ------------------------------------------------------------------ banco de dados
def processar(analise):
    """Calcula e grava o resultado de uma análise que o agente acabou de enviar."""
    from datetime import timedelta

    from django.db.models import Avg, Q
    from django.utils import timezone

    from .models import Equipamento, Metrica
    eqs = Equipamento.objects.filter(cliente=analise.cliente)
    equipamentos = {e.pk: {"nome": e.nome, "ip": e.ip, "categoria": e.categoria,
                           "depende_de_id": e.depende_de_id, "mac": e.mac} for e in eqs}
    desde = timezone.now() - timedelta(days=7)
    bases = dict(Metrica.objects.filter(equipamento__cliente=analise.cliente, ts__gte=desde, online=True,
                                        latencia_ms__isnull=False)
                 .values("equipamento_id").annotate(m=Avg("latencia_ms", filter=Q(online=True)))
                 .values_list("equipamento_id", "m"))
    analise.resultado = diagnosticar(analise.dados, equipamentos, bases)
    return analise.resultado
