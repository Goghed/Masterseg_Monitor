"""Contas (multiempresa).

Cada usuário pertence a uma conta (PerfilUsuario; sem perfil = conta principal) e só
enxerga os clientes dela. O dono da plataforma (logins em MONITOR_DONOS) vê o painel
de todas as contas e pode "entrar" em qualquer uma para conferir os cadastros: a
conta escolhida fica na sessão até ele voltar para a própria.
"""
from django.conf import settings
from django.http import Http404
from django.utils.functional import SimpleLazyObject

from .models import Conta, PerfilUsuario, conta_principal

SESSAO_CONTA = "conta_vista"


def e_dono(user):
    """Dono da plataforma: vê todas as contas, gera licenças e publica o agente."""
    return bool(user and user.is_authenticated and user.is_active
                and user.get_username() in settings.MONITOR["DONOS"])


def conta_do_usuario(user):
    if not user or not user.is_authenticated:
        return None
    perfil = PerfilUsuario.objects.select_related("conta").filter(usuario=user).first()
    return perfil.conta if perfil else conta_principal()


def conta_da_requisicao(request):
    user = getattr(request, "user", None)
    if e_dono(user):
        vista = request.session.get(SESSAO_CONTA)
        if vista:
            conta = Conta.objects.filter(pk=vista).first()
            if conta:
                return conta
            request.session.pop(SESSAO_CONTA, None)
    return conta_do_usuario(user)


def vendo_outra_conta(request):
    """True quando o dono está dentro da conta de um cliente dele."""
    return bool(request.session.get(SESSAO_CONTA)) and e_dono(request.user)


class ContaMiddleware:
    """Coloca request.conta (calculada só se alguém usar)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.conta = SimpleLazyObject(lambda: conta_da_requisicao(request))
        return self.get_response(request)


def conta(request):
    """A conta da requisição; 404 para usuário sem conta (não deveria acontecer)."""
    c = request.conta
    if not c:
        raise Http404
    return c
