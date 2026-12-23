"""Avisos da plataforma no Telegram.

Cada conta configura o próprio bot em Configurações > Telegram:
1. cria o bot no @BotFather e cola o token;
2. manda uma mensagem para o bot (ou adiciona o bot num grupo) e clica em
   "Procurar conversas": a plataforma acha o chat sozinha;
3. "Enviar teste".

Quando avisa:
- problema novo, depois da triagem (só os que pedem ação, ou todos, conforme a conta);
- o mesmo problema de novo se a decisão subir para "chamar técnico" (ex.: virou intermitente);
- quando o problema avisado se resolve (opcional).

O PythonAnywhere gratuito libera api.telegram.org na lista de sites permitidos;
o requests usa o proxy dele sozinho.
"""
import html
import logging
import re
import threading
import time
from datetime import timedelta

import requests
from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from .models import Evento

log = logging.getLogger("monitor")

API = "https://api.telegram.org/bot{token}/{metodo}"
TIMEOUT = 8
RE_TOKEN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
D = Evento.Decisao
DECISOES_ACAO = {D.CHAMAR_TECNICO, D.AVISAR_CLIENTE, D.ACIONAR_OPERADORA, D.ACAO_REMOTA}
TIPOS_DISPARO = {Evento.Tipo.ALARME_DISPARO, Evento.Tipo.PERIMETRO_INTRUSAO}
# "Só quedas": o que parou de vez e pede técnico. Degradação, serviço parado, link
# instável ou saturado e sinal fraco ficam só no painel.
TIPOS_QUEDA = {Evento.Tipo.EQUIP_OFFLINE, Evento.Tipo.AGENTE_OFFLINE, Evento.Tipo.FALHA_GERAL,
               Evento.Tipo.LINK_OFFLINE, Evento.Tipo.PON_QUEDA, Evento.Tipo.ONU_OFFLINE,
               Evento.Tipo.CANAL_OFFLINE, Evento.Tipo.HDD_ERRO, Evento.Tipo.PERIMETRO_FIBRA}
# Problema e a recuperação que o encerra.
PROBLEMA_DA_RECUPERACAO = {
    Evento.Tipo.EQUIP_ONLINE: Evento.FALHAS_EQUIPAMENTO,
    Evento.Tipo.AGENTE_ONLINE: (Evento.Tipo.AGENTE_OFFLINE,),
    Evento.Tipo.LINK_ONLINE: (Evento.Tipo.LINK_OFFLINE,),
    Evento.Tipo.FAILOVER_RETORNO: (Evento.Tipo.FAILOVER, Evento.Tipo.LINK_OFFLINE),
}


class ErroTelegram(Exception):
    pass


# ---------------------------------------------------------------- API do Telegram

def _chamar(token, metodo, arquivos=None, **dados):
    if not RE_TOKEN.match(token or ""):
        raise ErroTelegram("Token inválido. Copie o token inteiro que o @BotFather mandou (números:letras).")
    resp = None
    for tentativa in range(2):
        try:
            if arquivos:  # foto: multipart, os outros campos vão como formulário
                resp = requests.post(API.format(token=token, metodo=metodo), data=dados, files=arquivos,
                                     timeout=TIMEOUT * 2)
            else:
                resp = requests.post(API.format(token=token, metodo=metodo), json=dados, timeout=TIMEOUT)
            break
        except (requests.ConnectionError, requests.Timeout) as exc:
            # O proxy do PythonAnywhere gratuito às vezes falha na primeira: tenta mais uma vez.
            if tentativa == 0:
                time.sleep(1.5)
                continue
            raise ErroTelegram(_explicar_falha(exc)) from exc
        except requests.RequestException as exc:
            raise ErroTelegram(_explicar_falha(exc)) from exc
    try:
        corpo = resp.json()
    except ValueError:
        corpo = {}
    if corpo.get("ok"):
        return corpo.get("result")
    descricao = corpo.get("description") or f"HTTP {resp.status_code}"
    if resp.status_code == 401:
        raise ErroTelegram("O Telegram recusou o token. Confira se copiou o token certo do @BotFather.")
    if resp.status_code == 403:
        raise ErroTelegram("O bot foi bloqueado ou removido da conversa. Desbloqueie ou adicione o bot de novo.")
    if "chat not found" in descricao.lower():
        raise ErroTelegram("Conversa não encontrada. Mande uma mensagem para o bot e procure as conversas de novo.")
    erro = ErroTelegram(f"O Telegram respondeu: {descricao}")
    erro.migrou_para = (corpo.get("parameters") or {}).get("migrate_to_chat_id")
    raise erro


def _explicar_falha(exc):
    texto = str(exc)
    detalhe = next((c for c in ("403", "503", "502", "407") if c in texto), "")
    if isinstance(exc, requests.exceptions.ProxyError):
        if detalhe == "403":
            return ("O servidor bloqueou o acesso ao Telegram (proxy 403): o site api.telegram.org não está "
                    "liberado nesta hospedagem.")
        return (f"O proxy da hospedagem não conseguiu chegar ao Telegram (ProxyError {detalhe}). Costuma ser "
                "instabilidade do PythonAnywhere gratuito: tente de novo em alguns minutos.").replace(" )", ")")
    if isinstance(exc, requests.Timeout):
        return "O Telegram demorou demais para responder. Tente de novo."
    return f"Não foi possível falar com o Telegram ({exc.__class__.__name__} {detalhe}).".replace(" )", ")")


def conferir_token(token):
    """Devolve o @usuario do bot ou levanta ErroTelegram."""
    bot = _chamar(token, "getMe")
    return bot.get("username") or bot.get("first_name") or "bot"


def procurar_conversas(token):
    """Conversas que já falaram com o bot: [{"id", "nome", "tipo"}], a mais recente primeiro."""
    atualizacoes = _chamar(token, "getUpdates", limit=100, allowed_updates=[
        "message", "channel_post", "my_chat_member"]) or []
    vistos = {}
    for u in reversed(atualizacoes):
        for chave in ("message", "channel_post", "my_chat_member", "edited_message"):
            chat = (u.get(chave) or {}).get("chat")
            if not chat or chat.get("id") in vistos:
                continue
            nome = chat.get("title") or " ".join(
                p for p in (chat.get("first_name"), chat.get("last_name")) if p) or chat.get("username") or "?"
            tipo = {"private": "conversa direta", "group": "grupo", "supergroup": "grupo",
                    "channel": "canal"}.get(chat.get("type"), chat.get("type") or "")
            vistos[chat["id"]] = {"id": str(chat["id"]), "nome": nome, "tipo": tipo}
    return list(vistos.values())


def enviar(conta, texto):
    """Envia uma mensagem para a conversa configurada da conta. Levanta ErroTelegram."""
    try:
        _chamar(conta.telegram_token, "sendMessage", chat_id=conta.telegram_chat_id, text=texto,
                parse_mode="HTML", disable_web_page_preview=True)
    except ErroTelegram as exc:
        novo = getattr(exc, "migrou_para", None)
        if not novo:
            raise
        # Grupo virou supergrupo: o Telegram troca o id; ajusta e tenta de novo.
        conta.telegram_chat_id = str(novo)
        conta.save(update_fields=["telegram_chat_id"])
        _chamar(conta.telegram_token, "sendMessage", chat_id=conta.telegram_chat_id, text=texto,
                parse_mode="HTML", disable_web_page_preview=True)


LIMITE_LEGENDA = 1024  # o Telegram corta a legenda da foto em 1024 caracteres


def enviar_foto(conta, jpeg, legenda):
    """Foto com a mensagem na legenda. Mensagem longa: a foto vai com o título e o
    texto inteiro logo depois."""
    curta = legenda if len(legenda) <= LIMITE_LEGENDA else legenda.split("\n\n", 1)[0][:LIMITE_LEGENDA]
    _chamar(conta.telegram_token, "sendPhoto", arquivos={"photo": ("camera.jpg", bytes(jpeg), "image/jpeg")},
            chat_id=conta.telegram_chat_id, caption=curta, parse_mode="HTML")
    if curta != legenda:
        enviar(conta, legenda)


# ---------------------------------------------------------------- mensagens

def _e(texto):
    return html.escape(str(texto or ""), quote=False)


def _link_cliente(conta, cliente):
    if not conta.telegram_site:
        return ""
    return f'\n<a href="{_e(conta.telegram_site.rstrip("/"))}/cliente/{_e(cliente.chave)}/">Abrir na plataforma</a>'


def _icone(evento):
    if evento.tipo in TIPOS_DISPARO or evento.tipo == Evento.Tipo.PERIMETRO_FIBRA:
        return "🚨"
    if evento.decisao == D.CHAMAR_TECNICO:
        return "🔴"
    if evento.decisao in DECISOES_ACAO:
        return "🟠"
    return "🟡"


def mensagem_problema(evento, atualizacao=False):
    cli, eq = evento.cliente, evento.equipamento
    linhas = [f"{_icone(evento)} <b>{_e(evento.get_decisao_display())}</b>"
              + (f" · prioridade {evento.prioridade}" if evento.prioridade else "")
              + (" (atualização)" if atualizacao else "")]
    linhas.append(f"<b>{_e(cli.nome)}</b> · {_e(cli.chave)}" + (" · portaria remota" if cli.portaria_remota else ""))
    if eq:
        linhas.append(f"Equipamento: {_e(eq.nome)}" + (f" ({_e(eq.ip)})" if eq.ip else ""))
    linhas.append("")
    linhas.append(f"<b>{_e(evento.titulo)}</b>")
    if evento.detalhe:
        linhas.append(_e(evento.detalhe[:600]))
    if evento.justificativa:
        linhas.append("")
        linhas.append(f"<i>{_e(evento.justificativa[:600])}</i>")
    linhas.append("")
    linhas.append(f"Desde {timezone.localtime(evento.criado_em):%d/%m às %H:%M}")
    return "\n".join(linhas) + _link_cliente(cli.conta, cli)


def mensagem_normalizou(recuperacao, problema):
    cli = recuperacao.cliente
    duracao = recuperacao.criado_em - problema.criado_em
    minutos = max(1, int(duracao.total_seconds() // 60))
    tempo = f"{minutos} min" if minutos < 60 else f"{minutos // 60} h {minutos % 60:02d} min"
    return (f"✅ <b>Normalizado</b> · {_e(cli.nome)}\n"
            f"{_e(recuperacao.titulo)}\n"
            f"Ficou {tempo} com problema: {_e(problema.titulo)}") + _link_cliente(cli.conta, cli)


# ---------------------------------------------------------------- quando avisar

def _camera_fora(evento):
    eq = evento.equipamento
    return bool(eq and eq.categoria == "camera" and evento.tipo == Evento.Tipo.EQUIP_OFFLINE)


def deve_avisar(conta, evento):
    if not conta.telegram_pronto or not evento.e_problema or evento.resolvido_em:
        return False
    if evento.decisao == D.PENDENTE:
        return False
    if evento.tipo in TIPOS_DISPARO:
        return True  # disparo sempre avisa
    if evento.prioridade == 5:
        return False  # consequência de outra queda que já foi avisada
    if conta.telegram_cameras and _camera_fora(evento):
        return True
    if conta.telegram_avisos == conta.AvisosTelegram.QUEDAS:
        return evento.tipo in TIPOS_QUEDA
    if conta.telegram_avisos == conta.AvisosTelegram.TODOS:
        return True
    return evento.decisao in DECISOES_ACAO


def _rodar(func, *args):
    """Em servidor próprio vai numa thread (não atrasa o agente); no PythonAnywhere,
    que não executa threads, vai na hora, com tempo limite curto."""
    if settings.TRIAGEM["MODO"] == "thread":
        def alvo():
            close_old_connections()
            try:
                func(*args)
            finally:
                close_old_connections()
        threading.Thread(target=alvo, daemon=True).start()
    else:
        func(*args)


def avisar_problema(evento):
    """Chamado ao fim de cada triagem."""
    try:
        conta = evento.cliente.conta
        if not deve_avisar(conta, evento):
            return
        if evento.notificado_em:
            # Já avisado: só avisa de novo se agora precisa de técnico.
            if evento.decisao != D.CHAMAR_TECNICO or evento.notificado_decisao == D.CHAMAR_TECNICO:
                return
            atualizacao = True
        else:
            atualizacao = False
        # Marca antes de enviar: duas triagens simultâneas não mandam duas vezes.
        filtro = Evento.objects.filter(pk=evento.pk, notificado_decisao=evento.notificado_decisao)
        if not filtro.update(notificado_em=timezone.now(), notificado_decisao=evento.decisao):
            return
        _rodar(_enviar_problema, conta, evento.pk, atualizacao)
    except Exception:  # noqa: BLE001 — aviso nunca pode derrubar a triagem
        log.exception("Falha ao preparar o aviso do evento %s", evento.pk)


def _enviar_problema(conta, evento_id, atualizacao):
    evento = Evento.objects.select_related("cliente", "cliente__conta", "equipamento").get(pk=evento_id)
    texto = mensagem_problema(evento, atualizacao)
    foto = _foto_da_camera(evento)
    try:
        if foto:
            try:
                enviar_foto(conta, foto.imagem, texto + f"\n📷 Foto de {timezone.localtime(foto.capturada_em):%d/%m às %H:%M}")
                return
            except ErroTelegram as exc:
                log.warning("Telegram: foto do evento %s não foi (%s); mandando só o texto", evento_id, exc)
        enviar(conta, texto)
    except ErroTelegram as exc:
        log.warning("Telegram: aviso do evento %s não foi enviado (%s)", evento_id, exc)


def _foto_da_camera(evento):
    """Última foto da câmera, para quem for ao local saber qual é."""
    from .models import FotoCamera
    eq = evento.equipamento
    if not eq or eq.categoria != "camera":
        return None
    return FotoCamera.objects.filter(equipamento=eq).first()


def avisar_normalizou(recuperacao):
    """Chamado quando nasce um evento de recuperação (equipamento, link ou agente voltou)."""
    try:
        conta = recuperacao.cliente.conta
        tipos = PROBLEMA_DA_RECUPERACAO.get(recuperacao.tipo)
        if not tipos or not conta.telegram_pronto or not conta.telegram_normalizou:
            return
        problema = (Evento.objects.filter(
            cliente_id=recuperacao.cliente_id, equipamento_id=recuperacao.equipamento_id, tipo__in=tipos,
            notificado_em__isnull=False, resolvido_em__gte=recuperacao.criado_em - timedelta(minutes=10))
            .exclude(notificado_decisao="resolvido").order_by("-criado_em").first())
        if recuperacao.referencia and problema and problema.referencia not in ("", recuperacao.referencia):
            problema = None
        if not problema:
            return  # o problema não tinha sido avisado: o "voltou" também não vai
        Evento.objects.filter(pk=problema.pk).update(notificado_decisao="resolvido")
        texto = mensagem_normalizou(recuperacao, problema)
        _rodar(_enviar_texto, conta, texto)
    except Exception:  # noqa: BLE001
        log.exception("Falha ao preparar o aviso de normalização %s", recuperacao.pk)


def _enviar_texto(conta, texto):
    try:
        enviar(conta, texto)
    except ErroTelegram as exc:
        log.warning("Telegram: mensagem não enviada (%s)", exc)
