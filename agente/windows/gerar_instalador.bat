@echo off
:: Gera o E-Monitor-Agente-Instalador.exe: instalador e agente num arquivo so.
:: Rode no seu PC (precisa de Python 3.10+). Depois envie o .exe em
:: Configuracoes > Instalador do agente, na plataforma: o link "Instalador" de cada
:: agente passa a baixar o .exe ja com a configuracao daquele cliente.
:: Ao mudar a versao do agente, atualize tambem windows\versao.txt.
setlocal
cd /d "%~dp0.."
python -m venv .build-venv || goto :erro
call .build-venv\Scripts\activate.bat
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt pyinstaller librouteros || goto :erro
pyinstaller --noconfirm --clean --onefile --console --uac-admin ^
  --name E-Monitor-Agente-Instalador --version-file windows\versao.txt ^
  --hidden-import librouteros --hidden-import agente --hidden-import receptor --hidden-import verificacoes ^
  --collect-submodules drivers instalador.py || goto :erro
copy /y dist\E-Monitor-Agente-Instalador.exe windows\E-Monitor-Agente-Instalador.exe >nul
rmdir /s /q build dist .build-venv 2>nul
del /q E-Monitor-Agente-Instalador.spec 2>nul
echo.
echo Pronto: windows\E-Monitor-Agente-Instalador.exe
echo Envie este arquivo na plataforma: Configuracoes ^> Instalador do agente.
pause
exit /b 0
:erro
echo.
echo Falhou. Confira se o Python 3.10+ esta instalado e no PATH.
pause
exit /b 1
