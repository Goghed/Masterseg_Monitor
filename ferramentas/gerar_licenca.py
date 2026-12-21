"""Emite licenças do E-Monitor. Roda só no computador de quem vende as licenças.

A chave privada fica FORA do repositório (padrão: pasta .masterseg na pasta do usuário).
Quem tiver essa chave consegue emitir licenças: guarde uma cópia segura dela e não a
envie a ninguém. Se ela se perder, não dá para emitir novas licenças com o mesmo par.

  1) Uma vez só, criar o par de chaves:
       python ferramentas/gerar_licenca.py chaves
     e colar a chave pública que ele mostrar em plataforma/monitor/licenca.py (CHAVE_PUBLICA).

  2) Para cada venda, emitir a licença para o código da instalação do comprador
     (Configurações > Licença, na plataforma dele):
       python ferramentas/gerar_licenca.py emitir --instalacao ABCD-EFGH-JKLM --clientes 1 --titular "Empresa X"
     Opcional: --validade 2027-12-31 (sem validade, a licença não expira).
"""
import argparse
import base64
import json
import secrets
import sys
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PADRAO = Path.home() / ".masterseg" / "licenca_privada.pem"
PREFIXO = "MSM1"


def b64(dados):
    return base64.urlsafe_b64encode(dados).decode().rstrip("=")


def criar_chaves(caminho):
    if caminho.exists():
        sys.exit(f"Já existe uma chave privada em {caminho}. Não vou sobrescrever.")
    privada = Ed25519PrivateKey.generate()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(privada.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
    try:
        caminho.chmod(0o600)
    except OSError:
        pass
    publica = privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print(f"Chave privada salva em {caminho} (faça uma cópia segura).")
    print(f'Chave pública, para CHAVE_PUBLICA em plataforma/monitor/licenca.py:\n{b64(publica)}')


def emitir(caminho, instalacao, clientes, titular, validade):
    if not caminho.exists():
        sys.exit(f"Chave privada não encontrada em {caminho}. Rode primeiro: gerar_licenca.py chaves")
    privada = serialization.load_pem_private_key(caminho.read_bytes(), password=None)
    if validade:
        date.fromisoformat(validade)
    hoje = date.today().isoformat()
    dados = {"v": 1, "id": f"L{date.today():%y%m}-{secrets.token_hex(3).upper()}",
             "inst": instalacao.strip().upper(), "cli": clientes, "tit": titular, "val": validade or None,
             "emi": hoje}
    corpo = json.dumps(dados, ensure_ascii=False, separators=(",", ":")).encode()
    assinatura = privada.sign(PREFIXO.encode() + b"." + corpo)
    print(f"Licença {dados['id']}: {clientes} cliente(s) para a instalação {dados['inst']}"
          f"{f', válida até {validade}' if validade else ', sem validade'}.\n")
    print(f"{PREFIXO}.{b64(corpo)}.{b64(assinatura)}")


def main():
    p = argparse.ArgumentParser(description="Emite licenças do E-Monitor.")
    p.add_argument("--chave-privada", type=Path, default=PADRAO)
    sub = p.add_subparsers(dest="acao", required=True)
    sub.add_parser("chaves", help="Cria o par de chaves (uma vez só)")
    e = sub.add_parser("emitir", help="Emite uma licença")
    e.add_argument("--instalacao", required=True, help="Código da instalação (Configurações > Licença)")
    e.add_argument("--clientes", type=int, required=True, help="Quantos clientes a licença libera")
    e.add_argument("--titular", default="", help="Nome de quem comprou")
    e.add_argument("--validade", help="AAAA-MM-DD (opcional)")
    a = p.parse_args()
    if a.acao == "chaves":
        criar_chaves(a.chave_privada)
    else:
        if a.clientes < 1:
            sys.exit("--clientes precisa ser 1 ou mais.")
        emitir(a.chave_privada, a.instalacao, a.clientes, a.titular, a.validade)


if __name__ == "__main__":
    main()
