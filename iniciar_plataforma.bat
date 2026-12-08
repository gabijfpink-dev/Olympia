@echo off
REM Liga a plataforma Olympia Social. Deixe esta janela aberta enquanto usa.
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python -m plataforma %*
pause
