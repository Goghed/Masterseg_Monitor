"""Licenciamento: cada cliente monitorado precisa de uma licença.

Vale por conta: sem nenhuma licença vigente a conta roda em modo demonstração: 1 cliente e até
3 equipamentos. Com licença, o limite de clientes é a soma das licenças vigentes e o
número de equipamentos por cliente é livre.

A chave de licença é assinada (Ed25519) por quem vende, com a chave privada que fica
fora do repositório (ferramentas/gerar_licenca.py). A plataforma só confere a
assinatura com a chave pública abaixo, e a licença vale apenas para o código da
conta para o qual foi emitida. O dono também pode liberar clientes direto na conta
(painel da plataforma), sem chave.
"""
import base64
import json
from datetime import date

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.db.models import Q, Sum
from django.utils import timezone

from .models import Cliente, Equipamento, Licenca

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


def ativar(texto, conta, usuario=""):
    """Ativa uma chave na conta. A chave vale só para o código da conta (a conta
    principal tem o código antigo da instalação, então as chaves já emitidas valem)."""
    dados = ler_chave(texto)
    if dados.get("inst") != conta.codigo:
        raise LicencaInvalida(f"Esta licença foi emitida para o código {dados.get('inst')}, "
                              f"e o código desta conta é {conta.codigo}.")
    validade = date.fromisoformat(dados["val"]) if dados.get("val") else None
    if validade and validade < timezone.localdate():
        raise LicencaInvalida(f"Esta licença venceu em {validade:%d/%m/%Y}.")
    if Licenca.objects.filter(codigo=dados["id"]).exists():
        raise LicencaInvalida(f"A licença {dados['id']} já foi ativada.")
    return Licenca.objects.create(
        conta=conta, codigo=dados["id"], chave="".join(texto.split()), titular=str(dados.get("tit") or "")[:150],
        clientes=dados["cli"], validade=validade,
        emitida_em=date.fromisoformat(dados["emi"]) if dados.get("emi") else None,
        ativada_por=usuario[:150])


def liberar(conta, clientes, validade=None, titular="", usuario=""):
    """O dono libera clientes direto na conta (sem chave para copiar e colar)."""
    import secrets
    if not clientes or clientes < 1:
        raise LicencaInvalida("Libere pelo menos 1 cliente.")
    if validade and validade < timezone.localdate():
        raise LicencaInvalida("A validade não pode estar no passado.")
    hoje = timezone.localdate()
    return Licenca.objects.create(
        conta=conta, codigo=f"D{hoje:%y%m}-{secrets.token_hex(3).upper()}", chave="",
        titular=(titular or conta.nome)[:150], clientes=int(clientes), validade=validade, emitida_em=hoje,
        ativada_por=usuario[:150])


def vigentes(conta):
    return Licenca.objects.filter(Q(validade__isnull=True) | Q(validade__gte=timezone.localdate()), conta=conta)


def situacao(conta):
    liberados = vigentes(conta).aggregate(n=Sum("clientes"))["n"] or 0
    demo = liberados == 0
    return {
        "demo": demo,
        "suspensa": conta.suspensa,
        "clientes_limite": DEMO_CLIENTES if demo else liberados,
        "clientes_liberados": liberados,
        "clientes_usados": Cliente.objects.filter(conta=conta, ativo=True).count(),
        "equipamentos_limite": DEMO_EQUIPAMENTOS if demo else None,
        "equipamentos_usados": Equipamento.objects.filter(cliente__conta=conta, ativo=True,
                                                          cliente__ativo=True).count(),
    }


MSG_SUSPENSA = "Esta conta está suspensa: cadastros novos ficam bloqueados. Fale com a E-Monitor."


def bloqueio_clientes(conta, novos=1, s=None):
    """Mensagem de bloqueio, ou "" se a conta pode ativar mais `novos` clientes."""
    s = s or situacao(conta)
    if s["suspensa"]:
        return MSG_SUSPENSA
    if s["clientes_usados"] + novos <= s["clientes_limite"]:
        return ""
    if s["demo"]:
        return (f"A versão de demonstração monitora {DEMO_CLIENTES} cliente. "
                "Para cadastrar mais clientes, ative uma licença em Configurações.")
    return (f"Todas as {s['clientes_limite']} licenças de cliente estão em uso. "
            "Cada cliente novo precisa de uma licença: ative outra em Configurações.")


def bloqueio_equipamentos(conta, novos=1, s=None):
    s = s or situacao(conta)
    if s["suspensa"]:
        return MSG_SUSPENSA
    if s["equipamentos_limite"] is None or s["equipamentos_usados"] + novos <= s["equipamentos_limite"]:
        return ""
    livres = max(s["equipamentos_limite"] - s["equipamentos_usados"], 0)
    return (f"A versão de demonstração monitora até {DEMO_EQUIPAMENTOS} equipamentos "
            f"({'nenhum disponível' if not livres else f'{livres} disponível' + ('is' if livres > 1 else '')}). "
            "Ative uma licença em Configurações para cadastrar mais.")


# ------------------------------------------------------------------ emissão (só quem vende)
def pode_emitir(user):
    """Gerador de licenças: só para o dono da plataforma."""
    from .contas import e_dono
    return e_dono(user)


def _chave_privada():
    from cryptography.hazmat.primitives import serialization
    from django.conf import settings
    caminho = settings.MONITOR["LICENCA_CHAVE_PRIVADA"]
    if not caminho.exists():
        raise LicencaInvalida(f"A chave privada de licenças não está neste servidor ({caminho}).")
    privada = serialization.load_pem_private_key(caminho.read_bytes(), password=None)
    publica = privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    if base64.urlsafe_b64encode(publica).decode().rstrip("=") != CHAVE_PUBLICA:
        raise LicencaInvalida("A chave privada deste servidor não é a par da chave pública do sistema.")
    return privada


def chave_privada_ok():
    try:
        _chave_privada()
        return ""
    except (LicencaInvalida, ValueError) as exc:
        return str(exc)


def emitir(instalacao, clientes, titular="", validade=None, usuario=""):
    """Gera e registra uma licença. Mesmo formato do ferramentas/gerar_licenca.py."""
    import re
    import secrets

    from .models import LicencaEmitida
    instalacao = (instalacao or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}", instalacao):
        raise LicencaInvalida("Código da conta inválido: use o formato XXXX-XXXX-XXXX.")
    if not clientes or clientes < 1:
        raise LicencaInvalida("A licença precisa liberar pelo menos 1 cliente.")
    privada = _chave_privada()
    hoje = timezone.localdate()
    dados = {"v": 1, "id": f"L{hoje:%y%m}-{secrets.token_hex(3).upper()}", "inst": instalacao,
             "cli": int(clientes), "tit": (titular or "").strip()[:150],
             "val": validade.isoformat() if validade else None, "emi": hoje.isoformat()}
    corpo = json.dumps(dados, ensure_ascii=False, separators=(",", ":")).encode()
    b = lambda x: base64.urlsafe_b64encode(x).decode().rstrip("=")
    chave = f"{PREFIXO}.{b(corpo)}.{b(privada.sign(PREFIXO.encode() + b'.' + corpo))}"
    return LicencaEmitida.objects.create(codigo=dados["id"], instalacao=instalacao, clientes=dados["cli"],
                                         titular=dados["tit"], validade=validade, chave=chave,
                                         emitida_por=usuario[:150])
