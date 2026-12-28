@echo off
:: Gera o E-Monitor-Agente-Instalador.exe: instalador e agente num arquivo so.
:: Rode no seu PC (precisa de Python 3.10+). Depois publique o .exe em
:: Plataforma > Agente e atualizacoes: o link "Instalador" de cada agente passa a
:: baixar o .exe com a configuracao do cliente, e os agentes se atualizam sozinhos.
:: Ao mudar a versao do agente, atualize tambem windows\versao.txt.
:: O .exe sai assinado: so quem tem a chave de assinatura publica versoes novas.
setlocal
cd /d "%~dp0.."
python -m venv .build-venv || goto :erro
call .build-venv\Scripts\activate.bat
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt pyinstaller librouteros || goto :erro
pyinstaller --noconfirm --clean --onefile --console --uac-admin ^
  --name E-Monitor-Agente-Instalador --version-file windows\versao.txt ^
  --hidden-import librouteros --hidden-import agente --hidden-import receptor --hidden-import verificacoes --hidden-import fotos --hidden-import analise_rede ^
  --collect-submodules drivers instalador.py || goto :erro
copy /y dist\E-Monitor-Agente-Instalador.exe windows\E-Monitor-Agente-Instalador.exe >nul
:: Assina para a atualizacao automatica (chave em %USERPROFILE%\.masterseg\agente_assinatura.pem).
python ..\ferramentas\assinar_agente.py windows\E-Monitor-Agente-Instalador.exe || goto :erro
rmdir /s /q build dist .build-venv 2>nul
del /q E-Monitor-Agente-Instalador.spec 2>nul
echo.
echo Pronto: windows\E-Monitor-Agente-Instalador.exe
echo Publique na plataforma: Plataforma ^> Agente e atualizacoes ^> Publicar versao nova.
pause
exit /b 0
:erro
echo.
echo Falhou. Confira se o Python 3.10+ esta instalado e no PATH, e se a chave de
echo assinatura esta em %USERPROFILE%\.masterseg\agente_assinatura.pem.
pause
exit /b 1
