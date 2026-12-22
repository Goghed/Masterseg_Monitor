"""Variáveis disponíveis em todos os templates."""
from pathlib import Path

_PASTA = Path(__file__).parent / "static" / "monitor"
# Muda quando um deploy altera CSS/JS: o navegador baixa o arquivo novo em vez de usar o do cache.
VERSAO_ESTATICOS = str(int(max((p.stat().st_mtime for p in _PASTA.glob("*.*")), default=0)))


def _aviso(conta):
    """Faixa no topo para a conta de um cliente do dono: suspensa ou mensalidade."""
    if not conta or conta.principal:
        return None
    if conta.suspensa:
        return {"nivel": "critico", "texto": "Conta suspensa: o monitoramento continua, mas cadastros novos "
                                             "estão bloqueados. Fale com a E-Monitor para regularizar."}
    situacao, texto = conta.pagamento
    if situacao == "atrasada":
        return {"nivel": "critico", "texto": f"Mensalidade: {texto.lower()}. Regularize para não ter a conta suspensa."}
    if situacao == "vence_logo":
        return {"nivel": "aviso", "texto": f"Mensalidade: {texto.lower()}."}
    return None


def estaticos(request):
    from .contas import e_dono, vendo_outra_conta
    user = getattr(request, "user", None)
    dados = {"v": VERSAO_ESTATICOS}
    if not user or not user.is_authenticated:
        return dados
    conta = getattr(request, "conta", None)
    dono = e_dono(user)
    dados.update({
        "e_dono": dono, "pode_emitir_licenca": dono, "conta_atual": conta,
        "vendo_outra_conta": vendo_outra_conta(request),
        "aviso_conta": _aviso(conta) if conta else None,
    })
    return dados
