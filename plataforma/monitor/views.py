"""Telas e a API JSON consumida pelo front (atualização ao vivo por polling)."""
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Avg, Count, Max, Q, Sum
from django.db.models.functions import TruncDate
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from .contas import conta as conta_de
from .models import (GRAVIDADE_STATUS, Agente, Cliente, Configuracao, Equipamento, Evento, FotoCamera, Metrica,
                     MetricaLink, Status)
from .servicos import verificar_agentes
from .triagem import processar_pendentes_ia

TIPOS_PROBLEMA = [t for t in Evento.Tipo.values
                  if t not in Evento.TIPOS_RECUPERACAO | Evento.TIPOS_INFORMATIVOS]

# Ordem e rótulos das seções da tela do cliente (a "espinha" da topologia).
SECOES = [
    ("gateway", "Gateway", ["gateway"]),
    ("servidor", "Servidores", ["servidor"]),
    ("gravador", "Gravadores", ["gravador"]),
    ("switch", "Switches e OLTs", ["switch", "olt"]),
    ("camera", "Câmeras", ["camera"]),
    ("seguranca", "Alarme e acesso", ["perimetro", "alarme", "acesso", "facial"]),
    ("comunicacao", "Comunicação", ["pabx", "interfone", "audio"]),
    ("automacao", "Automação", ["automacao"]),
    ("outro", "Outros equipamentos", ["outro"]),
]


# ---------------------------------------------------------------- páginas
def dashboard(request):
    if not request.user.is_authenticated:
        from .site import inicio
        return inicio(request)  # visitante vê a página inicial do E-Monitor
    return render(request, "monitor/dashboard.html")


@login_required
def agentes(request):
    return render(request, "monitor/agentes.html")


@login_required
def cliente(request, chave):
    obj = get_object_or_404(Cliente, chave__iexact=chave, conta=conta_de(request))
    return render(request, "monitor/cliente.html", {"cliente": obj})


# ---------------------------------------------------------------- serialização
def _evento_json(e):
    return {
        "id": e.pk, "tipo": e.tipo, "tipo_label": e.get_tipo_display(),
        "severidade": e.severidade, "titulo": e.titulo, "detalhe": e.detalhe,
        "criado_em": e.criado_em.isoformat(),
        "ultima_ocorrencia": e.ultima_ocorrencia.isoformat(), "ocorrencias": e.ocorrencias,
        "resolvido": e.resolvido_em is not None,
        "resolvido_em": _iso(e.resolvido_em),
        "problema": e.e_problema,
        "decisao": e.decisao, "decisao_label": e.get_decisao_display(),
        "prioridade": e.prioridade, "justificativa": e.justificativa,
        "analisado_por": e.analisado_por, "aguarda_ia": e.aguarda_ia,
        "cliente": {"nome": e.cliente.nome, "chave": e.cliente.chave},
        "equipamento": e.equipamento.nome if e.equipamento_id else None,
    }


def _chave_evento(e):
    if e.equipamento_id:
        return ("equipamento", e.equipamento_id)
    if e.tipo in (Evento.Tipo.AGENTE_OFFLINE, Evento.Tipo.AGENTE_ONLINE):
        return ("agente",)
    return ("tipo", e.tipo, e.referencia)


def _eventos_unicos(eventos, limite=30):
    """Um item por equipamento no feed do cliente: o problema em aberto (ou o mais
    recente); "voltou" não aparece à parte, o próprio problema mostra que normalizou."""
    grupos = {}
    for e in eventos:
        grupos.setdefault(_chave_evento(e), []).append(e)
    escolhidos = []
    for lista in grupos.values():
        problemas = [e for e in lista if e.e_problema]
        abertos = [e for e in problemas if e.resolvido_em is None]
        escolhidos.append((abertos or problemas or lista)[0])
    escolhidos.sort(key=lambda e: e.ultima_ocorrencia, reverse=True)
    escolhidos.sort(key=lambda e: not (e.e_problema and e.resolvido_em is None))
    return escolhidos[:limite]


# Primeira versão do agente que obedece a comandos da plataforma.
VERSAO_CONTROLE = (1, 0, 3)


def _versao(texto):
    try:
        return tuple(int(p) for p in (texto or "").split("."))
    except ValueError:
        return ()


def _iso(dt):
    return dt.isoformat() if dt else None


# Primeira versão que se atualiza sozinha (comando "atualizar" e atualização automática).
VERSAO_AUTOATUALIZA = (1, 0, 16)


def _agente_json(a, versao_disponivel=""):
    return {
        "id": a.pk, "nome": a.nome, "online": a.online, "hostname": a.hostname, "versao": a.versao,
        "ip_local": a.ip_local, "ip_publico": a.ip_publico, "sistema": a.sistema,
        "ultimo_contato": _iso(a.ultimo_contato), "iniciado_em": _iso(a.iniciado_em),
        "intervalo_segundos": a.intervalo_segundos, "pausado": a.pausado,
        "aceita_comandos": _versao(a.versao) >= VERSAO_CONTROLE,
        "comando": a.comando, "comando_label": a.get_comando_display() if a.comando else "",
        "comando_pedido_em": _iso(a.comando_pedido_em), "comando_pedido_por": a.comando_pedido_por,
        "comando_entregue": a.comando_entregue,
        "comando_entregue_label": a.get_comando_entregue_display() if a.comando_entregue else "",
        "comando_entregue_em": _iso(a.comando_entregue_em),
        "cliente": {"nome": a.cliente.nome, "chave": a.cliente.chave},
        "versao_disponivel": versao_disponivel,
        "desatualizado": bool(versao_disponivel and a.versao and _versao(a.versao) < _versao(versao_disponivel)),
        "atualiza_sozinho": _versao(a.versao) >= VERSAO_AUTOATUALIZA,
    }


def _equipamentos_por_cliente(**filtro):
    """Resumo dos equipamentos de cada cliente. Uma conta só, usada na visão geral,
    na página de agentes e na tela do cliente, para todas dizerem a mesma coisa."""
    resumo = defaultdict(lambda: {"total": 0, "online": 0, "offline": 0, "degradado": 0,
                                  "desconhecido": 0, "nomes_offline": [], "nomes_degradado": [],
                                  "statuses": []})
    for cid, st, nome in (Equipamento.objects.filter(ativo=True, cliente__ativo=True, **filtro)
                          .order_by("ordem", "nome").values_list("cliente_id", "status", "nome")):
        r = resumo[cid]
        r["total"] += 1
        r[st] = r.get(st, 0) + 1
        r["statuses"].append(st)
        if st == Status.OFFLINE:
            r["nomes_offline"].append(nome)
        elif st == Status.DEGRADADO:
            r["nomes_degradado"].append(nome)
    return resumo


def _equip_json(r):
    return {k: v for k, v in r.items() if k != "statuses"}


def _urgencia(e):
    """Ordena incidentes abertos: chamar técnico primeiro, depois a prioridade."""
    return (e.decisao != Evento.Decisao.CHAMAR_TECNICO, e.prioridade or 9, -e.ultima_ocorrencia.timestamp())


def _pior(statuses):
    if not statuses:
        return Status.DESCONHECIDO
    return max(statuses, key=lambda s: GRAVIDADE_STATUS.get(s, 0))


# ---------------------------------------------------------------- API web
@login_required
def api_busca(request):
    q = request.GET.get("q", "").strip()
    if len(q) < 1:
        return JsonResponse({"resultados": []})
    qs = (Cliente.objects.filter(ativo=True, conta=conta_de(request))
          .filter(Q(nome__icontains=q) | Q(chave__icontains=q) | Q(cidade__icontains=q))
          .annotate(offline=Count("equipamentos", filter=Q(equipamentos__status=Status.OFFLINE)),
                    total=Count("equipamentos"))
          .order_by("nome")[:8])
    return JsonResponse({"resultados": [
        {"nome": c.nome, "chave": c.chave, "cidade": c.cidade,
         "offline": c.offline, "total": c.total} for c in qs
    ]})


@login_required
def api_dashboard(request):
    verificar_agentes()
    if settings.TRIAGEM["MODO"] != "thread":
        processar_pendentes_ia(limite=1)
    agora = timezone.now()
    inicio_30d = (timezone.localtime(agora) - timedelta(days=29)).replace(
        hour=0, minute=0, second=0, microsecond=0)

    conta = conta_de(request)
    # Mosaico: pior status de cada cliente.
    equip = _equipamentos_por_cliente(cliente__conta=conta)
    links_fora = defaultdict(list)
    for cid, det in Equipamento.objects.filter(ativo=True, categoria="gateway", cliente__conta=conta
                                               ).values_list("cliente_id", "detalhes"):
        for l in (det or {}).get("links") or []:
            if l.get("status") in ("offline", "sem_internet"):
                links_fora[cid].append(l.get("nome") or l.get("interface"))
    clientes = list(Cliente.objects.filter(ativo=True, conta=conta).prefetch_related("agentes"))
    problemas = Evento.objects.filter(tipo__in=TIPOS_PROBLEMA, cliente__conta=conta)
    abertos = problemas.filter(resolvido_em__isnull=True)
    tecnico = defaultdict(list)
    for ev in sorted(abertos.filter(decisao=Evento.Decisao.CHAMAR_TECNICO), key=_urgencia):
        tecnico[ev.cliente_id].append(ev.titulo)
    mosaico = []
    for c in clientes:
        eq = equip[c.pk]
        sts = eq["statuses"]
        agentes = [a for a in c.agentes.all() if a.ativo]
        sem_agente = bool(agentes) and not any(a.online for a in agentes)
        status = Status.OFFLINE if sem_agente else _pior(sts)
        if links_fora.get(c.pk) and GRAVIDADE_STATUS[status] < GRAVIDADE_STATUS[Status.DEGRADADO]:
            status = Status.DEGRADADO  # um link caiu, mesmo com o reserva segurando
        mosaico.append({
            "chave": c.chave, "nome": c.nome, "gold": c.gold,
            "status": status, "links_fora": links_fora.get(c.pk, []),
            "offline": eq["offline"], "total": eq["total"], "equipamentos": _equip_json(eq),
            "agente_offline": sem_agente,
            "agente": ("sem_contato" if sem_agente else "sem_agente" if not agentes
                       else "pausado" if all(a.pausado for a in agentes if a.online) else "comunicando"),
            "chamar_tecnico": tecnico.get(c.pk, []),
        })
    mosaico.sort(key=lambda m: (not m["chamar_tecnico"], -GRAVIDADE_STATUS.get(m["status"], 0), m["nome"]))

    contagem = Counter(st for r in equip.values() for st in r["statuses"])

    serie = (problemas.filter(criado_em__gte=inicio_30d)
             .annotate(dia=TruncDate("criado_em")).values("dia", "severidade")
             .annotate(n=Count("id")))
    dias = [(inicio_30d + timedelta(days=i)).date() for i in range(30)]
    por_dia = {d: {"critico": 0, "aviso": 0, "info": 0} for d in dias}
    for linha in serie:
        if linha["dia"] in por_dia:
            por_dia[linha["dia"]][linha["severidade"]] = linha["n"]

    rotulos_tipo = dict(Evento.Tipo.choices)
    tipos = (problemas.filter(criado_em__gte=inicio_30d).values("tipo")
             .annotate(n=Count("id")).order_by("-n")[:7])
    top_clientes = (problemas.filter(criado_em__gte=inicio_30d)
                    .values("cliente__nome", "cliente__chave")
                    .annotate(n=Count("id")).order_by("-n")[:6])
    ultimos = Evento.objects.filter(cliente__conta=conta).select_related("cliente", "equipamento")[:20]

    return JsonResponse({
        "agora": agora.isoformat(),
        "kpis": {
            "clientes": len(clientes),
            "equipamentos": sum(contagem.values()),
            "online": contagem.get(Status.ONLINE, 0),
            "degradado": contagem.get(Status.DEGRADADO, 0),
            "offline": contagem.get(Status.OFFLINE, 0),
            "sem_dados": contagem.get(Status.DESCONHECIDO, 0),
            "eventos_24h": problemas.filter(criado_em__gte=agora - timedelta(hours=24)).count(),
            "abertos": abertos.count(),
            "chamar_tecnico": abertos.filter(decisao=Evento.Decisao.CHAMAR_TECNICO).count(),
            "agentes_offline": sum(1 for m in mosaico if m["agente_offline"]),
        },
        "mosaico": mosaico,
        "serie": {
            "dias": [d.strftime("%d/%m") for d in dias],
            "critico": [por_dia[d]["critico"] for d in dias],
            "aviso": [por_dia[d]["aviso"] for d in dias],
            "info": [por_dia[d]["info"] for d in dias],
        },
        "tipos": [{"tipo": t["tipo"], "label": rotulos_tipo.get(t["tipo"], t["tipo"]),
                   "n": t["n"]} for t in tipos],
        "top_clientes": [{"nome": t["cliente__nome"], "chave": t["cliente__chave"], "n": t["n"]}
                         for t in top_clientes],
        "ultimos": [_evento_json(e) for e in ultimos],
    })


@login_required
def api_cliente(request, chave):
    if settings.TRIAGEM["MODO"] != "thread":
        processar_pendentes_ia(limite=1)
    try:
        cli = Cliente.objects.prefetch_related("agentes").get(chave__iexact=chave, conta=conta_de(request))
    except Cliente.DoesNotExist:
        raise Http404
    agora = timezone.now()
    eqs = list(Equipamento.objects.filter(cliente=cli, ativo=True).select_related("depende_de"))

    # Uma única consulta para as sparklines de todos os equipamentos (última hora).
    linhas = defaultdict(list)
    for eid, ts, on, lat in (Metrica.objects
                             .filter(equipamento__cliente=cli, ts__gte=agora - timedelta(hours=1))
                             .order_by("ts").values_list("equipamento_id", "ts", "online", "latencia_ms")):
        linhas[eid].append(lat if on else None)
    # Histórico dos links (tráfego e latência da última hora), também numa consulta só.
    hist_links = defaultdict(lambda: {"rx": [], "tx": [], "lat": [], "ok": []})
    for eid, iface, rx, tx, lat, st in (MetricaLink.objects
                                         .filter(equipamento__cliente=cli, ts__gte=agora - timedelta(hours=1))
                                         .order_by("ts").values_list("equipamento_id", "interface", "rx_bps",
                                                                     "tx_bps", "latencia_ms", "status")):
        h = hist_links[(eid, iface)]
        h["rx"].append(rx); h["tx"].append(tx); h["lat"].append(lat)
        h["ok"].append(st not in ("offline", "sem_internet"))
    disp_links = {
        (r["equipamento_id"], r["interface"]): r for r in MetricaLink.objects
        .filter(equipamento__cliente=cli, ts__gte=agora - timedelta(hours=24))
        .values("equipamento_id", "interface")
        .annotate(total=Count("id"), ok=Count("id", filter=~Q(status__in=["offline", "sem_internet"])))
    }

    disponib = {
        r["equipamento_id"]: r for r in Metrica.objects
        .filter(equipamento__cliente=cli, ts__gte=agora - timedelta(hours=24))
        .values("equipamento_id")
        .annotate(total=Count("id"), on=Count("id", filter=Q(online=True)),
                  lat_media=Avg("latencia_ms", filter=Q(online=True)),
                  lat_max=Max("latencia_ms", filter=Q(online=True)),
                  perda_media=Avg("perda_pct", filter=Q(online=True)))
    }
    quedas = dict(Evento.objects.filter(cliente=cli, tipo=Evento.Tipo.EQUIP_OFFLINE,
                                        ultima_ocorrencia__gte=agora - timedelta(hours=24))
                  .values("equipamento_id").annotate(n=Sum("ocorrencias")).values_list("equipamento_id", "n"))

    fotos = dict(FotoCamera.objects.filter(equipamento__cliente=cli).values_list("equipamento_id", "capturada_em"))

    def desempenho_json(e):
        """Resumo das últimas 24 h, para o rodapé do card do equipamento."""
        d = disponib.get(e.pk)
        if not d or not d["total"]:
            return None
        arred = lambda v: round(v, 1) if v is not None else None
        return {"disponibilidade": round(100 * d["on"] / d["total"], 1), "latencia_media": arred(d["lat_media"]),
                "latencia_max": arred(d["lat_max"]), "perda_media": arred(d["perda_media"]),
                "quedas": quedas.get(e.pk, 0)}

    def links_json(e):
        saida = []
        for l in (e.detalhes or {}).get("links") or []:
            h = hist_links.get((e.pk, l.get("interface")), {"rx": [], "tx": [], "lat": [], "ok": []})
            d = disp_links.get((e.pk, l.get("interface")))
            saida.append({**l, "historico": {k: v[-120:] for k, v in h.items()},
                          "disponibilidade_24h": round(100 * d["ok"] / d["total"], 1) if d and d["total"] else None})
        # Principal primeiro, depois pela distância da rota
        return sorted(saida, key=lambda l: (not l.get("principal"), l.get("distancia") or 99))

    incidentes = {}
    for ev in sorted(Evento.objects.filter(cliente=cli, equipamento__isnull=False, resolvido_em__isnull=True,
                                           tipo__in=TIPOS_PROBLEMA), key=_urgencia):
        incidentes.setdefault(ev.equipamento_id, ev)

    def incidente_json(ev):
        if not ev:
            return None
        return {"id": ev.pk, "titulo": ev.titulo, "detalhe": ev.detalhe,
                "decisao": ev.decisao, "decisao_label": ev.get_decisao_display(),
                "prioridade": ev.prioridade, "justificativa": ev.justificativa,
                "analisado_por": ev.analisado_por, "ocorrencias": ev.ocorrencias,
                "desde": ev.criado_em.isoformat(),
                "chamar_tecnico": ev.decisao == Evento.Decisao.CHAMAR_TECNICO}

    def eq_json(e):
        d = disponib.get(e.pk)
        detalhes = dict(e.detalhes or {})
        if detalhes.get("canais") and e.canais_em_uso is not None:
            detalhes["canais"] = detalhes["canais"][:e.canais_em_uso]
        if detalhes.get("links"):
            detalhes["links"] = links_json(e)
        return {
            "id": e.pk, "nome": e.nome, "categoria": e.categoria,
            "categoria_label": e.get_categoria_display(),
            "fabricante": e.get_fabricante_display(), "modelo": e.modelo,
            "ip": e.ip, "porta": e.porta_http, "status": e.status,
            "status_desde": e.status_desde.isoformat() if e.status_desde else None,
            "ultimo_check": e.ultimo_check.isoformat() if e.ultimo_check else None,
            "latencia_ms": e.latencia_ms, "perda_pct": e.perda_pct,
            "firmware": e.firmware, "serial": e.serial, "mac": e.mac,
            "critico": e.critico, "depende_de": e.depende_de.nome if e.depende_de else None,
            "canais_em_uso": e.canais_em_uso,
            "detalhes": detalhes,
            "incidente": incidente_json(incidentes.get(e.pk)),
            "sparkline": linhas.get(e.pk, [])[-60:],
            "disponibilidade_24h": round(100 * d["on"] / d["total"], 1) if d and d["total"] else None,
            "desempenho": desempenho_json(e),
            "foto_em": fotos[e.pk].isoformat() if e.pk in fotos else None,
        }

    secoes = []
    for chave_secao, titulo, cats in SECOES:
        itens = [eq_json(e) for e in eqs if e.categoria in cats]
        if not itens:
            continue
        secoes.append({
            "chave": chave_secao, "titulo": titulo, "itens": itens,
            "status": _pior([i["status"] for i in itens]),
            "online": sum(1 for i in itens if i["status"] == Status.ONLINE),
        })

    disponivel = Configuracao.atual().agente_versao
    agentes = [_agente_json(a, disponivel) for a in cli.agentes.all() if a.ativo]

    eventos = _eventos_unicos(Evento.objects.filter(cliente=cli).select_related("cliente", "equipamento")[:400])
    contagem = Counter(e.status for e in eqs)
    return JsonResponse({
        "agora": agora.isoformat(),
        "cliente": {
            "nome": cli.nome, "chave": cli.chave, "cidade": cli.cidade, "endereco": cli.endereco,
            "contato": cli.contato_nome, "telefone": cli.contato_telefone,
            "portaria_remota": cli.portaria_remota,
        },
        "agentes": agentes,
        "resumo": {s: contagem.get(s, 0) for s in Status.values} | {"total": len(eqs)},
        "secoes": secoes,
        "eventos": [_evento_json(e) for e in eventos],
    })


@login_required
def api_agentes(request):
    verificar_agentes()
    conta = conta_de(request)
    lista = Agente.objects.filter(ativo=True, cliente__ativo=True, cliente__conta=conta).select_related("cliente")
    equip = _equipamentos_por_cliente(cliente__conta=conta)
    disponivel = Configuracao.atual().agente_versao
    saida = []
    for a in lista:
        item = _agente_json(a, disponivel)
        item["equipamentos"] = _equip_json(equip[a.cliente_id])
        saida.append(item)
    # Sem contato primeiro: é o que precisa de atenção.
    saida.sort(key=lambda a: (a["online"], not a["pausado"], a["cliente"]["nome"]))
    return JsonResponse({"agora": timezone.now().isoformat(), "agentes": saida})


@require_POST
@user_passes_test(lambda u: u.is_active and u.is_staff)
def api_agente_comando(request, pk):
    agente = get_object_or_404(Agente, pk=pk, ativo=True, cliente__conta=conta_de(request))
    comando = request.POST.get("comando", "")
    if comando == "cancelar":
        Agente.objects.filter(pk=pk).update(comando="")
        return JsonResponse({"ok": True})
    if comando not in Agente.Comando.values:
        return JsonResponse({"erro": "Comando inválido"}, status=400)
    if _versao(agente.versao) < VERSAO_CONTROLE:
        return JsonResponse({"erro": f"O agente está na versão {agente.versao or '?'} e não recebe comandos. "
                                     "Atualize para a 1.0.3 ou mais nova."}, status=409)
    if comando in (Agente.Comando.ATUALIZAR, Agente.Comando.FOTOS) and _versao(agente.versao) < VERSAO_AUTOATUALIZA:
        return JsonResponse({"erro": f"O agente está na versão {agente.versao or '?'}: este comando precisa da "
                                     "1.0.16 ou mais nova. Instale o agente novo uma vez com o instalador."}, status=409)
    if comando == Agente.Comando.ATUALIZAR and not Configuracao.atual().agente_versao:
        return JsonResponse({"erro": "Nenhuma versão do agente foi publicada na plataforma ainda."}, status=409)
    Agente.objects.filter(pk=pk).update(comando=comando, comando_pedido_em=timezone.now(),
                                        comando_pedido_por=request.user.get_username())
    return JsonResponse({"ok": True})


@login_required
def foto_camera(request, pk):
    foto = get_object_or_404(FotoCamera, pk=pk, equipamento__cliente__conta=conta_de(request))
    resp = HttpResponse(bytes(foto.imagem), content_type="image/jpeg")
    resp["Cache-Control"] = "private, max-age=86400"  # a URL muda (?t=) quando chega foto nova
    return resp


# ---------------------------------------------------------------- analisar rede local
VERSAO_ANALISE = (1, 0, 19)
ESPERA_AGENTE = timedelta(minutes=4)    # pedida e o agente não começou
ESPERA_MEDICAO = timedelta(minutes=6)   # começou e não terminou


def _analise_json(a):
    if not a:
        return {"estado": "nenhuma"}
    agora = timezone.now()
    estado, erro = a.estado, a.erro
    if estado == a.Estado.PEDIDA and agora - a.pedida_em > ESPERA_AGENTE:
        estado, erro = "erro", "O agente não pegou o pedido. Confira se ele está comunicando e tente de novo."
    elif estado == a.Estado.ANDAMENTO and a.iniciada_em and agora - a.iniciada_em > ESPERA_MEDICAO:
        estado, erro = "erro", "O agente começou a medir mas não mandou o resultado. Tente de novo."
    return {"id": a.pk, "estado": estado, "erro": erro, "pedida_em": _iso(a.pedida_em), "pedida_por": a.pedida_por,
            "iniciada_em": _iso(a.iniciada_em), "concluida_em": _iso(a.concluida_em),
            "agente": a.agente.hostname or a.agente.nome if a.agente else "",
            "resultado": a.resultado if estado == a.Estado.PRONTA else None}


@login_required
def api_analise_rede(request, chave):
    """GET: a análise mais recente (e a última pronta). POST: pede uma nova ao agente."""
    from .models import AnaliseRede
    cli = get_object_or_404(Cliente, chave__iexact=chave, conta=conta_de(request))
    if request.method == "POST":
        # O cliente pode ter mais de um agente (ou um registro velho de uma instalação
        # anterior): usa o que está online e na versão mais nova, não o primeiro cadastrado.
        agentes = sorted(cli.agentes.filter(ativo=True),
                         key=lambda a: (a.online, _versao(a.versao), -a.pk), reverse=True)
        if not agentes:
            return JsonResponse({"erro": "Este cliente não tem agente."}, status=409)
        ag = agentes[0]
        if _versao(ag.versao) < VERSAO_ANALISE:
            lista = ", ".join(f"{a.hostname or a.nome} {a.versao or '?'}{'' if a.online else ' (sem contato)'}"
                              for a in agentes)
            return JsonResponse({"erro": f"Nenhum agente deste cliente está na 1.0.19 ou mais nova (agentes: {lista}). "
                                         "Atualize o agente em Agentes."}, status=409)
        if not ag.online:
            return JsonResponse({"erro": "O agente está sem contato: a análise roda no PC dele."}, status=409)
        if ag.comando and ag.comando != Agente.Comando.ANALISAR_REDE:
            return JsonResponse({"erro": f"O agente ainda vai receber outro comando ({ag.get_comando_display()}). "
                                         "Tente de novo em um minuto."}, status=409)
        aberta = AnaliseRede.objects.filter(cliente=cli, estado__in=[AnaliseRede.Estado.PEDIDA,
                                                                     AnaliseRede.Estado.ANDAMENTO]).first()
        if aberta and _analise_json(aberta)["estado"] != "erro":
            return JsonResponse({"ok": True, "analise": _analise_json(aberta)})
        if aberta:
            aberta.estado, aberta.erro = AnaliseRede.Estado.ERRO, _analise_json(aberta)["erro"]
            aberta.save(update_fields=["estado", "erro"])
        nova = AnaliseRede.objects.create(cliente=cli, agente=ag, pedida_por=request.user.get_username())
        Agente.objects.filter(pk=ag.pk).update(comando=Agente.Comando.ANALISAR_REDE, comando_pedido_em=timezone.now(),
                                               comando_pedido_por=request.user.get_username())
        return JsonResponse({"ok": True, "analise": _analise_json(nova)})
    atual = AnaliseRede.objects.filter(cliente=cli).select_related("agente").first()
    pronta = atual if atual and atual.estado == AnaliseRede.Estado.PRONTA else (
        AnaliseRede.objects.filter(cliente=cli, estado=AnaliseRede.Estado.PRONTA).select_related("agente").first())
    return JsonResponse({"atual": _analise_json(atual), "ultima_pronta": _analise_json(pronta) if pronta else None})


NOTAS_RELATORIO = {
    "ok": ("OK", "✓"), "atencao": ("Atenção", "!"), "ruim": ("Ruim", "✕"),
    "fora": ("Sem resposta", "–"), "info": ("Informação", "i"),
}


def _celulas(a):
    """Uma letra por rodada para o mapa: o (ok), p (pico), x (perda), f (não respondeu)."""
    if a["nota"] == "fora":
        return "f" * len(a["amostras"])
    picos = set(a.get("picos") or [])
    return "".join("x" if v is None else "p" if i in picos else "o" for i, v in enumerate(a["amostras"]))


@login_required
def relatorio_analise_rede(request, chave, pk):
    """Relatório da análise para imprimir / salvar em PDF e levar ao cliente."""
    from .models import AnaliseRede
    cli = get_object_or_404(Cliente, chave__iexact=chave, conta=conta_de(request))
    an = get_object_or_404(AnaliseRede.objects.select_related("agente"), pk=pk, cliente=cli,
                           estado=AnaliseRede.Estado.PRONTA)
    r = an.resultado or {}
    eqs = {e.pk: e for e in Equipamento.objects.filter(cliente=cli, pk__in=[a["id"] for a in r.get("aparelhos", [])
                                                                              if a.get("id")])}
    aparelhos = []
    for a in r.get("aparelhos", []):
        e = eqs.get(a.get("id"))
        aparelhos.append({**a, "rotulo": NOTAS_RELATORIO[a["nota"]], "celulas": _celulas(a),
                          "categoria_nome": e.get_categoria_display() if e else "",
                          "fabricante_nome": e.get_fabricante_display() if e and e.fabricante != "outro" else "",
                          "modelo": e.modelo if e else "", "serial": e.serial if e else ""})
    problemas = [a for a in aparelhos if a["nota"] != "ok"]
    # Mapa: só quem teve algum evento (e o roteador/internet como referência), no máximo 40 linhas.
    mapa = [a for a in aparelhos if a["extra"] or "x" in a["celulas"] or "p" in a["celulas"] or a["nota"] == "fora"][:40]
    conclusoes = [{**c, "rotulo": NOTAS_RELATORIO[c["gravidade"]]} for c in r.get("conclusoes", [])]
    orcamento = [c for c in conclusoes if c["gravidade"] in ("ruim", "atencao")]
    pior_perda = max((a["perda"] or 0 for a in aparelhos if a["nota"] != "fora"), default=0) or 1
    barras = [{**a, "largura": round(100 * a["perda"] / pior_perda)}
              for a in sorted(aparelhos, key=lambda a: -(a["perda"] or 0)) if a["nota"] != "fora" and a["perda"]][:12]
    conta = cli.conta
    return render(request, "monitor/relatorio_analise.html", {
        "cli": cli, "an": an, "r": r, "resumo": r.get("resumo", {}), "conclusoes": conclusoes,
        "orcamento": orcamento, "aparelhos": aparelhos, "problemas": problemas, "mapa": mapa, "barras": barras,
        "empresa": conta.nome if conta else "E-Monitor", "conta": conta,
        "agente": (an.agente.hostname or an.agente.nome) if an.agente else "",
        "rede": r.get("rede", {}), "pc": r.get("pc", {}), "imprimir": request.GET.get("imprimir") == "1",
        "gerado_em": timezone.now(), "gerado_por": request.user.get_full_name() or request.user.get_username(),
    })
