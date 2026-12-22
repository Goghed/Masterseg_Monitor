"""Atualização automática do agente.

O dono gera o instalador no PC dele (agente/windows/gerar_instalador.bat), que assina
o .exe com a chave de assinatura do agente (fica só no PC do dono, nunca no servidor)
e cola a assinatura no fim do arquivo. Ao enviar o .exe aqui, a plataforma confere a
assinatura, guarda o .exe sem ela e passa a oferecer a versão nova aos agentes.

O agente confere a mesma assinatura antes de se trocar: quem invadir o servidor não
consegue empurrar um programa falso para os computadores dos clientes.
"""
import base64
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.utils import timezone

from .models import Configuracao

# Par da chave ~/.masterseg/agente_assinatura.pem (no PC do dono). Igual em agente/agente.py.
CHAVE_AGENTE_PUBLICA = "Qp2WSzGl7s3COaEYuwJTEJhf3mOj-yWEpMED5UMGO-I"
MARCADOR_ASSINATURA = b"\n#EMONITOR-ASSINATURA" + b"-1#\n"
# Primeira versão do agente que sabe se atualizar sozinha.
VERSAO_AUTOATUALIZA = (1, 0, 16)


class AssinaturaInvalida(Exception):
    pass


def _b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def versao_tupla(texto):
    try:
        return tuple(int(p) for p in (texto or "").split("."))
    except ValueError:
        return ()


def mensagem(versao, sha256):
    return f"EMONITOR-AGENTE|{versao}|{sha256}".encode()


def conferir(versao, sha256, assinatura, chave_publica=None):
    try:
        Ed25519PublicKey.from_public_bytes(_b64(chave_publica or CHAVE_AGENTE_PUBLICA)).verify(
            _b64(assinatura), mensagem(versao, sha256))
    except (InvalidSignature, ValueError) as exc:
        raise AssinaturaInvalida("A assinatura do instalador não confere: ele foi alterado ou não foi "
                                 "gerado pelo gerar_instalador.bat com a chave do dono.") from exc


def separar(dados):
    """(exe sem a assinatura, dados da assinatura) de um instalador enviado."""
    i = dados.rfind(MARCADOR_ASSINATURA)
    if i < 0:
        raise AssinaturaInvalida("Este instalador não está assinado. Gere de novo com o "
                                 "agente\\windows\\gerar_instalador.bat (ele assina no final).")
    exe = dados[:i]
    try:
        info = json.loads(dados[i + len(MARCADOR_ASSINATURA):].decode("utf-8"))
        versao, sha, assinatura = info["versao"], info["sha256"], info["assinatura"]
    except (ValueError, KeyError, UnicodeDecodeError) as exc:
        raise AssinaturaInvalida("A assinatura no fim do instalador está incompleta.") from exc
    if hashlib.sha256(exe).hexdigest() != sha:
        raise AssinaturaInvalida("O instalador foi alterado depois de assinado.")
    if not versao_tupla(versao):
        raise AssinaturaInvalida(f"Versão inválida na assinatura: {versao!r}.")
    conferir(versao, sha, assinatura)
    return exe, {"versao": versao, "sha256": sha, "assinatura": assinatura}


def publicar(exe, info, destino):
    """Grava o .exe (sem assinatura) e passa a oferecer a versão aos agentes."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    temp = destino.with_suffix(".tmp")
    temp.write_bytes(exe)
    temp.replace(destino)
    config = Configuracao.atual()
    Configuracao.objects.filter(pk=config.pk).update(
        agente_versao=info["versao"], agente_sha256=info["sha256"], agente_assinatura=info["assinatura"],
        agente_enviado_em=timezone.now())


def oferta(versao_agente, config=None):
    """O que dizer ao agente sobre a versão publicada (vai na resposta do relatório)."""
    config = config or Configuracao.atual()
    if not config.agente_versao or not config.agente_assinatura:
        return None
    atual = versao_tupla(versao_agente)
    if not atual or atual < VERSAO_AUTOATUALIZA or atual >= versao_tupla(config.agente_versao):
        return None
    return {"versao": config.agente_versao, "automatica": config.atualizacao_automatica}
