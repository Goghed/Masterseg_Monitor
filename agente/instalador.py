"""E-Monitor Agente: instalador e agente num arquivo só (E-Monitor-Agente-XXXX.exe).

- Duplo clique: instala tudo (pasta C:\\MasterSeg\\Agente, agente.ini, firewall, tarefa
  agendada como SYSTEM), testa contra a plataforma e já deixa o agente rodando.
  Não precisa de Python no computador.
- A plataforma gera o .exe de cada cliente colando o agente.ini dele no fim do arquivo
  (depois do marcador MARCADOR): nada para digitar na instalação.
- Com argumentos do agente (--supervisionado, --uma-vez, --testar...): é o próprio agente.
- --desinstalar: remove tarefa, regra do firewall e a pasta.
- --aplicar-atualizacao: usado pelo próprio agente ao se atualizar (ele baixa o .exe
  novo, confere a assinatura e chama este modo, que troca o arquivo depois que o
  agente antigo sai e religa a tarefa agendada).
"""
import configparser
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time

DESTINO = r"C:\MasterSeg\Agente"
EXE = os.path.join(DESTINO, "masterseg-agente.exe")
INI = os.path.join(DESTINO, "agente.ini")
LOG = os.path.join(DESTINO, "agente.log")
TAREFA = "MasterSeg Agente"
REGRA_FIREWALL = "MasterSeg Agente - receptor"
# Montado em partes para o marcador não aparecer no próprio código compilado.
MARCADOR = b"\n#MASTERSEG" + b"-CONFIG-1#\n"
ARGS_AGENTE = {"--supervisionado", "--uma-vez", "--config", "--log", "--testar", "--driver", "-v", "--verbose",
               "--descobrir", "--help", "-h", "--versao"}


# ------------------------------------------------------------------ utilidades
def tela(texto="", cor=None):
    cores = {"verde": "92", "vermelho": "91", "amarelo": "93", "azul": "96"}
    print(f"\033[{cores[cor]}m{texto}\033[0m" if cor else texto, flush=True)


def passo(texto):
    tela(f"\n==> {texto}", "azul")


def rodar(*cmd, mostrar=False):
    r = subprocess.run(list(cmd), capture_output=not mostrar, text=True, errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if not mostrar else 0)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def sair(codigo):
    try:
        input("\nPressione Enter para fechar.")
    except EOFError:
        pass
    sys.exit(codigo)


def falha(texto):
    tela(f"\nERRO: {texto}", "vermelho")
    sair(1)


def eh_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def pedir_admin():
    """Relança pedindo permissão de administrador (o manifesto do .exe já pede; isto é reserva)."""
    params = subprocess.list2cmdline(sys.argv[1:])
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
    sys.exit(0 if r > 32 else 1)


def ler_proprio_exe():
    with open(sys.executable, "rb") as f:
        dados = f.read()
    i = dados.rfind(MARCADOR)
    if i < 0:
        return dados, None
    return dados[:i], dados[i + len(MARCADOR):].decode("utf-8", "replace")


def parar_agente():
    rodar("schtasks", "/End", "/TN", TAREFA)
    # Versão nova ou antiga (Python em venv) rodando de dentro de C:\MasterSeg\Agente.
    rodar("powershell", "-NoProfile", "-Command",
          "Get-Process | Where-Object { $_.Path -like '" + DESTINO + "\\*' -and $_.Id -ne " + str(os.getpid())
          + " } | Stop-Process -Force -ErrorAction SilentlyContinue")
    time.sleep(1)


def tarefa_xml():
    args = f'--supervisionado --config "{INI}" --log "{LOG}"'
    inicio = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 60))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>E-Monitor: monitoramento de equipamentos</Description></RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>{inicio}</StartBoundary><Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId><LogonType>ServiceAccount</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{EXE}</Command><Arguments>{args.replace('"', "&quot;")}</Arguments>
      <WorkingDirectory>{DESTINO}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""


def gravar_ini(config_embutida):
    """Grava o agente.ini: [plataforma] do pacote; o resto (ajustes manuais) é mantido."""
    cfg = configparser.ConfigParser()
    if os.path.exists(INI):
        cfg.read(INI, encoding="utf-8-sig")
    novo = configparser.ConfigParser()
    if config_embutida:
        novo.read_string(config_embutida)
    elif cfg.get("plataforma", "token", fallback=""):
        novo.read_dict({"plataforma": dict(cfg["plataforma"])})  # reinstalação: mantém a atual
    else:
        tela("Este instalador não veio com a configuração do cliente.", "amarelo")
        url = input("URL da plataforma (ex.: https://monitor.seudominio.com.br): ").strip().rstrip("/")
        token = input("Token do agente (Cadastros > Agentes > abra o agente): ").strip()
        if not url or not token:
            falha("URL e token são obrigatórios.")
        novo.read_dict({"plataforma": {"url": url, "token": token,
                                       "verificar_tls": "nao" if url.startswith("http://") else "sim"}})
    if not novo.has_section("plataforma") or not novo.get("plataforma", "token", fallback=""):
        falha("A configuração embutida no instalador está incompleta. Baixe o instalador de novo na plataforma.")
    cfg["plataforma"] = dict(novo["plataforma"])
    if not cfg.has_section("agente"):
        cfg["agente"] = {"coleta_detalhes_segundos": "300", "recarregar_config_segundos": "300"}
    with open(INI, "w", encoding="utf-8") as f:
        cfg.write(f)
    # Só administradores e o SYSTEM leem o token.
    rodar("icacls", INI, "/inheritance:r", "/grant:r", "*S-1-5-32-544:F", "*S-1-5-18:F")
    return cfg.get("plataforma", "url")


# ------------------------------------------------------------------ instalar
def instalar():
    from agente import VERSAO
    tela(f"E-Monitor Agente {VERSAO} - instalação", "verde")
    if not eh_admin():
        pedir_admin()

    binario, config = ler_proprio_exe()
    proprio = os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(EXE)

    if not proprio:
        passo("Parando a versão instalada (se houver)")
        parar_agente()

    passo(f"Copiando o agente para {DESTINO}")
    os.makedirs(DESTINO, exist_ok=True)
    if not proprio:
        temp = EXE + ".novo"
        with open(temp, "wb") as f:
            f.write(binario)  # sem a configuração no fim: o token fica só no agente.ini protegido
        for tentativa in range(10):
            try:
                os.replace(temp, EXE)
                break
            except PermissionError:
                time.sleep(1)
        else:
            falha(f"Não consegui substituir {EXE}: ele ainda está em uso. Reinicie o computador e rode de novo.")

    passo("Gravando a configuração (agente.ini)")
    url = gravar_ini(config)
    tela(f"Plataforma: {url}")

    passo("Liberando a porta 8780 no firewall (receptor de eventos)")
    rodar("netsh", "advfirewall", "firewall", "delete", "rule", f"name={REGRA_FIREWALL}")
    codigo, saida = rodar("netsh", "advfirewall", "firewall", "add", "rule", f"name={REGRA_FIREWALL}",
                          "dir=in", "action=allow", "protocol=TCP", "localport=8780", "profile=any")
    if codigo:
        tela(f"Não consegui criar a regra do firewall: {saida.strip()}", "amarelo")

    passo("Testando: um ciclo completo contra a plataforma")
    codigo, _ = rodar(EXE, "--config", INI, "--uma-vez", mostrar=True)
    if codigo:
        tela("\nO teste falhou. Confira se este computador tem internet e chega na plataforma.", "amarelo")
        if input("Instalar mesmo assim? (s/N) ").strip().lower() != "s":
            falha("Instalação interrompida no teste.")

    passo(f"Registrando a tarefa agendada '{TAREFA}' (inicia com o Windows)")
    xml = os.path.join(tempfile.gettempdir(), "masterseg-tarefa.xml")
    with open(xml, "w", encoding="utf-16") as f:
        f.write(tarefa_xml())
    codigo, saida = rodar("schtasks", "/Create", "/TN", TAREFA, "/XML", xml, "/F")
    os.remove(xml)
    if codigo:
        falha(f"Não consegui registrar a tarefa: {saida.strip()}")
    rodar("schtasks", "/Run", "/TN", TAREFA)

    desinstalar_bat = os.path.join(DESTINO, "desinstalar.bat")
    with open(desinstalar_bat, "w", encoding="ascii") as f:
        f.write(f'@echo off\r\n"{EXE}" --desinstalar\r\n')

    time.sleep(3)
    _, estado = rodar("schtasks", "/Query", "/TN", TAREFA, "/FO", "LIST")
    rodando = "Em execu" in estado or "Running" in estado
    tela("\nInstalação concluída." + (" O agente está rodando." if rodando else ""), "verde")
    tela(f"Pasta:        {DESTINO}")
    tela(f"Log:          {LOG}")
    tela(f"Desinstalar:  {desinstalar_bat}")
    tela("Na plataforma, o agente aparece como 'Comunicando' em até 1 minuto.")
    sair(0)


def desinstalar():
    if not eh_admin():
        pedir_admin()
    tela("Removendo o E-Monitor Agente...", "amarelo")
    rodar("schtasks", "/End", "/TN", TAREFA)
    rodar("schtasks", "/Delete", "/TN", TAREFA, "/F")
    rodar("netsh", "advfirewall", "firewall", "delete", "rule", f"name={REGRA_FIREWALL}")
    parar_agente()
    if os.path.normcase(os.path.dirname(os.path.abspath(sys.executable))) == os.path.normcase(DESTINO):
        # O próprio .exe está na pasta: apaga depois de sair.
        subprocess.Popen(f'cmd /c timeout /t 3 >nul & rmdir /s /q "{DESTINO}"', shell=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        shutil.rmtree(DESTINO, ignore_errors=True)
    tela("Agente removido.", "verde")
    sair(0)


# ------------------------------------------------------------------ atualizar
def _esperar_processo(pid, segundos):
    """Espera o processo sair. True se saiu (ou já não existia)."""
    SYNCHRONIZE = 0x00100000
    k = ctypes.windll.kernel32
    h = k.OpenProcess(SYNCHRONIZE, False, pid)
    if not h:
        return True
    try:
        return k.WaitForSingleObject(h, int(segundos * 1000)) == 0
    finally:
        k.CloseHandle(h)


def aplicar_atualizacao():
    """Roda a partir do masterseg-agente.novo.exe que o agente baixou e conferiu."""
    def valor(nome):
        i = sys.argv.index(nome)
        return sys.argv[i + 1]

    pid, destino = int(valor("--pid")), valor("--destino")
    pasta = os.path.dirname(destino)
    anterior = os.path.join(pasta, "masterseg-agente.anterior.exe")

    def registrar(texto):
        with open(os.path.join(pasta, "atualizacao.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + texto + "\n")

    registrar(f"Trocando {destino} (processo {pid}) por {sys.executable}")
    # Sem isto a tarefa (que repete a cada minuto) poderia subir o .exe antigo no meio da troca.
    rodar("schtasks", "/Change", "/TN", TAREFA, "/DISABLE")
    try:
        if not _esperar_processo(pid, 60):
            registrar("O agente antigo não saiu em 60 s; encerrando à força")
        for tentativa in range(40):
            try:
                if os.path.exists(anterior):
                    try:
                        os.remove(anterior)
                    except OSError:
                        anterior = os.path.join(pasta, f"masterseg-agente.anterior-{int(time.time())}.exe")
                os.replace(destino, anterior)  # o Windows deixa renomear um .exe em uso
                break
            except FileNotFoundError:
                break
            except OSError:
                if tentativa in (5, 20):
                    rodar("powershell", "-NoProfile", "-Command",
                          f"Get-Process | Where-Object {{ $_.Path -eq '{destino}' }} | Stop-Process -Force")
                time.sleep(1)
        else:
            raise RuntimeError("o arquivo do agente antigo continuou travado")
        shutil.copyfile(sys.executable, destino)
        registrar("Atualização aplicada")
    except Exception as exc:  # noqa: BLE001 — nunca deixa a máquina sem agente
        registrar(f"Falhou: {exc.__class__.__name__}: {exc}")
        if not os.path.exists(destino) and os.path.exists(anterior):
            os.replace(anterior, destino)
            registrar("Versão anterior restaurada")
    finally:
        rodar("schtasks", "/Change", "/TN", TAREFA, "/ENABLE")
        rodar("schtasks", "/Run", "/TN", TAREFA)


def main():
    os.system("")  # liga as cores ANSI no console do Windows
    argumentos = set(a.split("=")[0] for a in sys.argv[1:])
    if "--aplicar-atualizacao" in argumentos:
        return aplicar_atualizacao()
    if "--desinstalar" in argumentos:
        return desinstalar()
    if argumentos & ARGS_AGENTE:
        import agente
        return agente.main()
    try:
        instalar()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        falha(f"{exc.__class__.__name__}: {exc}")


if __name__ == "__main__":
    main()
