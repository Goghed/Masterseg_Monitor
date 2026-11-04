"""Registro de drivers e detecção automática."""
from .alfasense import Alfasense
from .commbox import CommboxMIO
from .dahua import DahuaCGI
from .generico import Generico
from .hikvision import HikvisionISAPI
from .mikrotik import MikroTik
from .olt_intelbras import IntelbrasOLT
from .sip import PabxSIP

DRIVERS = {d.nome: d for d in (HikvisionISAPI, DahuaCGI, MikroTik, PabxSIP, CommboxMIO, IntelbrasOLT, Alfasense, Generico)}

# Ordem da detecção automática por fabricante cadastrado.
ORDEM_DETECCAO = {
    "hikvision": [HikvisionISAPI, DahuaCGI],
    "dahua": [DahuaCGI, HikvisionISAPI],
    "intelbras": [DahuaCGI, HikvisionISAPI],
}
CATEGORIAS_SEM_API = {"gateway", "servidor", "outro", "automacao"}


def escolher_driver(equip):
    """Devolve a CLASSE do driver para o equipamento."""
    nome = equip.get("driver") or "auto"
    if nome in DRIVERS:
        return DRIVERS[nome]
    if MikroTik.reconhece(equip):
        return MikroTik  # MikroTik com usuário cadastrado: sempre pela API dele
    if equip.get("fabricante") == "alfasense" or equip.get("categoria") == "perimetro":
        return Alfasense
    if equip.get("fabricante") == "commbox":
        return CommboxMIO
    if equip.get("categoria") == "olt" and equip.get("fabricante") in ("intelbras", "outro", ""):
        return IntelbrasOLT  # CLI via Telnet
    if equip.get("categoria") == "pabx":
        return PabxSIP  # central telefônica: teste SIP, não precisa de usuário
    if equip.get("categoria") in CATEGORIAS_SEM_API or not equip.get("usuario"):
        return Generico
    for classe in ORDEM_DETECCAO.get(equip.get("fabricante"), [HikvisionISAPI, DahuaCGI]):
        if classe.reconhece(equip):
            return classe
    return Generico
