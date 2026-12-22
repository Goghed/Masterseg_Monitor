"""Assina o instalador do agente para a atualização automática.

Uso (o agente/windows/gerar_instalador.bat já chama sozinho):
    python ferramentas/assinar_agente.py agente/windows/E-Monitor-Agente-Instalador.exe

A chave privada fica em ~/.masterseg/agente_assinatura.pem, no PC de quem gera o
instalador, e NUNCA vai para o servidor nem para o repositório. A plataforma e os
agentes só conhecem a chave pública: quem invadir o servidor não consegue assinar
um agente falso. Guarde uma cópia da chave num lugar seguro; sem ela não dá para
publicar versões novas (os agentes instalados só aceitam esta chave).
"""
import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization

RAIZ = Path(__file__).resolve().parent.parent
MARCADOR = b"\n#EMONITOR-ASSINATURA" + b"-1#\n"
MARCADOR_CONFIG = b"\n#MASTERSEG" + b"-CONFIG-1#\n"


def b64(dados):
    return base64.urlsafe_b64encode(dados).decode().rstrip("=")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("exe", type=Path)
    p.add_argument("--chave", type=Path, default=Path.home() / ".masterseg" / "agente_assinatura.pem")
    args = p.parse_args()

    codigo = (RAIZ / "agente" / "agente.py").read_text(encoding="utf-8")
    versao = re.search(r'^VERSAO = "([\d.]+)"', codigo, re.M).group(1)
    publica_agente = re.search(r'^CHAVE_ATUALIZACAO = "([^"]+)"', codigo, re.M).group(1)
    versao_txt = (RAIZ / "agente" / "windows" / "versao.txt").read_text(encoding="utf-8")
    if f"'FileVersion', '{versao}'" not in versao_txt:
        print(f"AVISO: agente/windows/versao.txt não está na versão {versao} (só afeta as propriedades do arquivo).")

    if not args.chave.exists():
        sys.exit(f"Chave de assinatura não encontrada: {args.chave}")
    privada = serialization.load_pem_private_key(args.chave.read_bytes(), password=None)
    publica = b64(privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    if publica != publica_agente:
        sys.exit("Esta chave não é a par da CHAVE_ATUALIZACAO do agente.py: os agentes recusariam a versão.")

    dados = args.exe.read_bytes()
    if MARCADOR_CONFIG in dados:
        sys.exit("Este .exe já tem a configuração de um cliente: assine o instalador puro, gerado pelo .bat.")
    i = dados.rfind(MARCADOR)
    exe = dados[:i] if i >= 0 else dados  # assinar de novo troca a assinatura antiga
    if exe[:2] != b"MZ":
        sys.exit("Isto não é um executável do Windows.")
    sha = hashlib.sha256(exe).hexdigest()
    assinatura = b64(privada.sign(f"EMONITOR-AGENTE|{versao}|{sha}".encode()))
    args.exe.write_bytes(exe + MARCADOR + json.dumps({"versao": versao, "sha256": sha,
                                                      "assinatura": assinatura}).encode())
    print(f"Assinado: {args.exe.name}, versão {versao}, sha256 {sha[:16]}...")


if __name__ == "__main__":
    main()
