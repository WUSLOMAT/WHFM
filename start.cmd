@echo off
chcp 65001 >nul
setlocal
set "ERRORLEVEL="
cd /d "%~dp0"
if not exist "whfm\__main__.py" goto failed
rem The standalone Windows download already includes Python and Pillow.
if exist "runtime\python.exe" (
    "runtime\python.exe" -B -m whfm %*
    goto result
)
rem Use a private environment in the extracted folder.
if exist ".venv\Scripts\python.exe" goto ready
py -3.12 -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>nul
if errorlevel 1 goto otherpython
py -3.12 -m venv .venv
goto check
:otherpython
py -3 -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>nul
if errorlevel 1 goto pathpython
py -3 -m venv .venv
goto check
:pathpython
python -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>nul
if errorlevel 1 goto missing
python -m venv .venv
:check
if not exist ".venv\Scripts\python.exe" goto failed
:ready
fc /b requirements.txt ".venv\whfm-requirements.txt" >nul 2>nul
if errorlevel 1 (
    rem [start_installing]
    echo WHFM is installing Pillow. Please wait.
    echo WHFM installiert Pillow. Bitte warten.
    echo WHFM está instalando Pillow. Espera un momento.
    echo WHFM installe Pillow. Patientez un instant.
    echo WHFM sta installando Pillow. Attendi.
    echo WHFM installerer Pillow. Vent litt.
    echo WHFM instaluje Pillow. Poczekaj chwilę.
    echo O WHFM está instalando o Pillow. Aguarde.
    echo WHFM устанавливает Pillow. Подождите немного.
    rem [/start_installing]
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto failed
    copy /y requirements.txt ".venv\whfm-requirements.txt" >nul
)
".venv\Scripts\python.exe" -m whfm %*
:result
set "whfm_exit=%errorlevel%"
if not "%whfm_exit%"=="0" pause
exit /b %whfm_exit%
:missing
rem [start_no_python]
echo WHFM needs Python 3.12 or newer.
echo Download and install Python for Windows, then double-click start.cmd again.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM braucht Python 3.12 oder neuer.
echo Lade Python für Windows herunter und installiere es.
echo Klicke dann noch einmal doppelt auf start.cmd.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM necesita Python 3.12 o posterior.
echo Descarga e instala Python para Windows y abre de nuevo start.cmd.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM a besoin de Python 3.12 ou plus récent.
echo Téléchargez et installez Python pour Windows,
echo puis double-cliquez à nouveau sur start.cmd.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM richiede Python 3.12 o successivo.
echo Scarica e installa Python per Windows.
echo Poi fai di nuovo doppio clic su start.cmd.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM trenger Python 3.12 eller nyere.
echo Last ned og installer Python for Windows.
echo Dobbeltklikk deretter på start.cmd igjen.
echo https://www.python.org/downloads/windows/
echo.
echo WHFM wymaga Pythona 3.12 lub nowszego.
echo Pobierz i zainstaluj Pythona dla Windows,
echo a potem ponownie kliknij dwukrotnie start.cmd.
echo https://www.python.org/downloads/windows/
echo.
echo O WHFM precisa do Python 3.12 ou mais recente.
echo Baixe e instale o Python para Windows e abra start.cmd de novo.
echo https://www.python.org/downloads/windows/
echo.
echo Для WHFM нужен Python 3.12 или новее.
echo Скачайте и установите Python для Windows.
echo Затем снова дважды щёлкните по start.cmd.
echo https://www.python.org/downloads/windows/
rem [/start_no_python]
pause
exit /b 1
:failed
rem [start_failed]
echo Extract the entire ZIP and check your internet connection.
echo Then run start.cmd again.
echo.
echo Bitte das ZIP ganz entpacken und die Internetverbindung prüfen.
echo Bitte danach start.cmd noch einmal starten.
echo.
echo Extrae todo el ZIP, revisa la conexión a Internet y abre de nuevo start.cmd.
echo.
echo Décompressez tout le fichier ZIP et vérifiez votre connexion Internet.
echo Relancez ensuite start.cmd.
echo.
echo Estrai tutto lo ZIP e controlla la connessione a Internet.
echo Poi riavvia start.cmd.
echo.
echo Pakk ut hele ZIP-filen og sjekk internettforbindelsen.
echo Kjør deretter start.cmd på nytt.
echo.
echo Wyodrębnij cały plik ZIP i sprawdź połączenie z internetem.
echo Potem uruchom start.cmd jeszcze raz.
echo.
echo Extraia o ZIP inteiro, verifique a conexão com a internet
echo e abra start.cmd de novo.
echo.
echo Распакуйте ZIP целиком и проверьте подключение к интернету.
echo Затем снова запустите start.cmd.
rem [/start_failed]
pause
exit /b 1
