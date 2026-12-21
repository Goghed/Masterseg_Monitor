"""Licenciamento: cada cliente monitorado precisa de uma licença.

Sem nenhuma licença vigente a plataforma roda em modo demonstração: 1 cliente e até
3 equipamentos. Com licença, o limite de clientes é a soma das licenças vigentes e o
número de equipamentos por cliente é livre.

A chave de licença é assinada (Ed25519) por quem vende, com a chave privada que fica
fora do repositório (ferramentas/gerar_licenca.py). A plataforma só confere a
assinatura com a chave pública abaixo, e a licença vale apenas para o código da
instalação para o qual foi emitida.
"""
import base64
import json
from datetime import date

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Cliente, Configuracao, Equipamento, Licenca

CHAVE_PUBLICA = "zuq5SAzP3j8fKcBBlyCxN-1XTxujM6699cyZtq8EUa4"
PREFIXO = "MSM1"
DEMO_CLIENTES = 1
DEMO_EQUIPAMENTOS = 3


class LicencaInvalida(Exception):
    pass


def _b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def ler_chave(texto, chave_publica=None):
    """Confere a assinatura e devolve os dados da licença."""
    texto = "".join((texto or "").split())
    partes = texto.split(".")
    if len(partes) != 3 or partes[0] != PREFIXO:
        raise LicencaInvalida("Isso não parece uma chave de licença do E-Monitor. "
                              "Cole a chave inteira, começando por MSM1.")
    try:
        corpo, assinatura = _b64(partes[1]), _b64(partes[2])
        Ed25519PublicKey.from_public_bytes(_b64(chave_publica or CHAVE_PUBLICA)).verify(assinatura, PREFIXO.encode() + b"." + corpo)
        dados = json.loads(corpo)
    except (InvalidSignature, ValueError):
        raise LicencaInvalida("Chave de licença inválida: ela foi alterada ou não foi emitida pela MasterSeg.")
    if not isinstance(dados.get("cli"), int) or dados["cli"] < 1 or not dados.get("id"):
        raise LicencaInvalida("Chave de licença com dados incompletos.")
    return dados


def ativar(texto, usuario=""):
    dados = ler_chave(texto)
    instalacao = Configuracao.atual().instalacao
    if dados.get("inst") != instalacao:
        raise LicencaInvalida(f"Esta licença foi emitida para a instalação {dados.get('inst')}, "
                              f"e o código desta instalação é {instalacao}.")
    validade = date.fromisoformat(dados["val"]) if dados.get("val") else None
    if validade and validade < timezone.localdate():
        raise LicencaInvalida(f"Esta licença venceu em {validade:%d/%m/%Y}.")
    if Licenca.objects.filter(codigo=dados["id"]).exists():
        raise LicencaInvalida(f"A licença {dados['id']} já está ativada nesta instalação.")
    return Licenca.objects.create(
        codigo=dados["id"], chave="".join(texto.split()), titular=str(dados.get("tit") or "")[:150],
        clientes=dados["cli"], validade=validade,
        emitida_em=date.fromisoformat(dados["emi"]) if dados.get("emi") else None,
        ativada_por=usuario[:150])


def vigentes():
    return Licenca.objects.filter(Q(validade__isnull=True) | Q(validade__gte=timezone.localdate()))


def situacao():
    liberados = vigentes().aggregate(n=Sum("clientes"))["n"] or 0
    demo = liberados == 0
    return {
        "demo": demo,
        "clientes_limite": DEMO_CLIENTES if demo else liberados,
        "clientes_usados": Cliente.objects.filter(ativo=True).count(),
        "equipamentos_limite": DEMO_EQUIPAMENTOS if demo else None,
        "equipamentos_usados": Equipamento.objects.filter(ativo=True, cliente__ativo=True).count(),
    }


def bloqueio_clientes(novos=1, s=None):
    """Mensagem de bloqueio, ou "" se pode ativar mais `novos` clientes."""
    s = s or situacao()
    if s["clientes_usados"] + novos <= s["clientes_limite"]:
        return ""
    if s["demo"]:
        return (f"A versão de demonstração monitora {DEMO_CLIENTES} cliente. "
                "Para cadastrar mais clientes, ative uma licença em Configurações.")
    return (f"Todas as {s['clientes_limite']} licenças de cliente estão em uso. "
            "Cada cliente novo precisa de uma licença: ative outra em Configurações.")


def bloqueio_equipamentos(novos=1, s=None):
    s = s or situacao()
    if s["equipamentos_limite"] is None or s["equipamentos_usados"] + novos <= s["equipamentos_limite"]:
        return ""
    livres = max(s["equipamentos_limite"] - s["equipamentos_usados"], 0)
    return (f"A versão de demonstração monitora até {DEMO_EQUIPAMENTOS} equipamentos "
            f"({'nenhum disponível' if not livres else f'{livres} disponível' + ('is' if livres > 1 else '')}). "
            "Ative uma licença em Configurações para cadastrar mais.")
