"""API usada pelo agente instalado no cliente.

Autenticação: cabeçalho `Authorization: Token <token do agente>`.
A conexão é sempre do agente para a plataforma (nenhuma porta aberta no cliente).
"""
import json
import logging
from functools import wraps

from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import atualizacao
from .models import Agente, Configuracao, Equipamento, FotoCamera
from .servicos import processar_relatorio, registrar_evento_dispositivo

log = logging.getLogger("monitor")
MAX_CORPO = 2 * 1024 * 1024


def _ip_origem(request):
    encaminhado = request.META.get("HTTP_X_FORWARDED_FOR")
    if encaminhado:
        return encaminhado.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def autenticar_agente(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        cab = request.META.get("HTTP_AUTHORIZATION", "")
        if not cab.startswith("Token "):
            return JsonResponse({"erro": "Token ausente"}, status=401)
        try:
            agente = Agente.objects.select_related("cliente").get(token=cab[6:].strip(), ativo=True)
        except Agente.DoesNotExist:
            return JsonResponse({"erro": "Token inválido ou agente desativado"}, status=401)
        request.agente = agente
        return view(request, *args, **kwargs)
    return wrapper


def _corpo_json(request):
    if len(request.body) > MAX_CORPO:
        raise ValueError("Corpo maior que 2 MB")
    return json.loads(request.body or b"{}")


@csrf_exempt
@require_GET
@autenticar_agente
def config(request):
    agente = request.agente
    Agente.objects.filter(pk=agente.pk).update(ultimo_contato=timezone.now())
    qs = Equipamento.objects.filter(cliente=agente.cliente, ativo=True)
    # Equipamentos sem agente definido ficam com o primeiro agente do cliente.
    primeiro = agente.cliente.agentes.filter(ativo=True).order_by("pk").first()
    if primeiro and primeiro.pk == agente.pk:
        qs = qs.filter(agente__in=[agente]) | qs.filter(agente__isnull=True)
    else:
        qs = qs.filter(agente=agente)

    return JsonResponse({
        "agente": {
            "id": agente.pk, "cliente": agente.cliente.nome,
            "intervalo_segundos": agente.intervalo_segundos,
            "falhas_para_offline": agente.falhas_para_offline,
            "pausado": agente.pausado,
        },
        "equipamentos": [{
            "id": e.pk, "nome": e.nome, "categoria": e.categoria, "fabricante": e.fabricante,
            "driver": e.driver, "ip": e.ip, "porta_http": e.porta_http, "https": e.usar_https,
            "portas": e.lista_portas(), "usuario": e.usuario, "senha": e.senha,
            "links": [{"interface": l.interface, "nome": l.nome, "alvo_ping": l.alvo_ping,
                       "tabela_roteamento": l.tabela_roteamento} for l in e.links.all()],
        } for e in qs.distinct().prefetch_related("links")],
        "gerado_em": timezone.now().isoformat(),
    })


@csrf_exempt
@require_POST
@autenticar_agente
def relatorio(request):
    try:
        dados = _corpo_json(request)
    except ValueError as exc:
        return JsonResponse({"erro": f"JSON inválido: {exc}"}, status=400)
    n = processar_relatorio(request.agente, dados, _ip_origem(request))
    return JsonResponse({"ok": True, "processados": n, "comando": _entregar_comando(request.agente),
                         "atualizacao": atualizacao.oferta(str(dados.get("versao") or ""))})


def _entregar_comando(agente):
    """Entrega o comando pendente uma única vez (o update condicional evita
    entregar duas vezes se dois relatórios chegarem juntos)."""
    comando = Agente.objects.filter(pk=agente.pk).values_list("comando", flat=True).first()
    if not comando:
        return None
    entregue = Agente.objects.filter(pk=agente.pk, comando=comando).update(
        comando="", comando_entregue=comando, comando_entregue_em=timezone.now())
    if entregue:
        log.info("Comando %s entregue ao agente %s", comando, agente)
        return comando
    return None


@csrf_exempt
@require_POST
@autenticar_agente
def eventos(request):
    """Eventos empurrados pelos equipamentos e repassados pelo agente."""
    try:
        dados = _corpo_json(request)
    except ValueError as exc:
        return JsonResponse({"erro": f"JSON inválido: {exc}"}, status=400)
    eqs = {e.pk: e for e in Equipamento.objects.select_related("cliente")
           .filter(cliente=request.agente.cliente)}
    n = 0
    for ev in dados.get("eventos", []):
        eq = eqs.get(ev.get("equipamento_id"))
        if eq:
            registrar_evento_dispositivo(eq, ev)
            n += 1
    return JsonResponse({"ok": True, "registrados": n})


FOTO_MAX = 1024 * 1024


@csrf_exempt
@require_POST
@autenticar_agente
def foto(request, pk):
    """Foto atual da câmera (JPEG no corpo). Guarda só a última de cada câmera."""
    eq = Equipamento.objects.filter(pk=pk, cliente=request.agente.cliente).first()
    if not eq:
        return JsonResponse({"erro": "Equipamento não encontrado"}, status=404)
    if len(request.body) > FOTO_MAX:
        return JsonResponse({"erro": "Foto maior que 1 MB"}, status=413)
    if request.body[:2] != b"\xff\xd8":
        return JsonResponse({"erro": "A foto precisa ser JPEG"}, status=400)
    FotoCamera.objects.update_or_create(equipamento=eq, defaults={
        "imagem": request.body, "capturada_em": timezone.now()})
    return JsonResponse({"ok": True})


# ---------------------------------------------------------------- atualização do agente
@csrf_exempt
@require_GET
@autenticar_agente
def versao_disponivel(request):
    """Versão publicada pelo dono, com a assinatura que o agente confere antes de trocar."""
    from .cadastros import caminho_instalador_exe
    config = Configuracao.atual()
    exe = caminho_instalador_exe()
    if not config.agente_versao or not config.agente_assinatura or not exe.exists():
        return JsonResponse({"erro": "Nenhuma versão publicada"}, status=404)
    return JsonResponse({"versao": config.agente_versao, "sha256": config.agente_sha256,
                         "assinatura": config.agente_assinatura, "tamanho": exe.stat().st_size,
                         "url": "/api/agente/atualizacao/baixar/"})


@csrf_exempt
@require_GET
@autenticar_agente
def baixar_atualizacao(request):
    from .cadastros import caminho_instalador_exe
    exe = caminho_instalador_exe()
    if not exe.exists():
        return JsonResponse({"erro": "Nenhuma versão publicada"}, status=404)
    log.info("Agente %s (%s) baixando a atualização", request.agente, request.agente.versao)
    resp = FileResponse(open(exe, "rb"), content_type="application/octet-stream")
    resp["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- análise da rede local
MAX_ANALISES = 10  # guardadas por cliente


@csrf_exempt
@require_POST
@autenticar_agente
def analise_rede(request):
    """O agente avisa que começou ("andamento") e depois manda as medidas ("pronta")."""
    from . import rede_local
    from .models import AnaliseRede
    try:
        dados = _corpo_json(request)
    except ValueError as exc:
        return JsonResponse({"erro": f"JSON inválido: {exc}"}, status=400)
    estado = dados.get("estado")
    if estado not in (AnaliseRede.Estado.ANDAMENTO, AnaliseRede.Estado.PRONTA, AnaliseRede.Estado.ERRO):
        return JsonResponse({"erro": "estado inválido"}, status=400)
    cli = request.agente.cliente
    analise = (AnaliseRede.objects.filter(cliente=cli, estado__in=[AnaliseRede.Estado.PEDIDA,
                                                                   AnaliseRede.Estado.ANDAMENTO]).first()
               or AnaliseRede(cliente=cli, pedida_por="agente"))
    analise.agente = request.agente
    agora = timezone.now()
    analise.estado = estado
    if estado == AnaliseRede.Estado.ANDAMENTO:
        analise.iniciada_em = agora
    elif estado == AnaliseRede.Estado.ERRO:
        analise.erro = str(dados.get("erro") or "erro no agente")[:300]
        analise.concluida_em = agora
    else:
        analise.dados = dados.get("dados") or {}
        analise.iniciada_em = analise.iniciada_em or agora
        analise.concluida_em = agora
        try:
            rede_local.processar(analise)
        except Exception as exc:  # noqa: BLE001  (guarda as medidas mesmo se a conclusão falhar)
            log.exception("Falha ao concluir a análise da rede de %s", cli)
            analise.estado = AnaliseRede.Estado.ERRO
            analise.erro = f"Falha ao calcular a análise: {exc}"[:300]
    analise.save()
    antigas = AnaliseRede.objects.filter(cliente=cli).values_list("pk", flat=True)[MAX_ANALISES:]
    AnaliseRede.objects.filter(pk__in=list(antigas)).delete()
    return JsonResponse({"ok": True})
