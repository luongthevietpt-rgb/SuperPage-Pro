@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SuperPage Pro
rem Chay SuperPage Pro tu ma nguon (danh cho nguoi phat trien). Nguoi dung nen cai bang SuperPagePro_Setup_x.y.z.exe.
set LOG=%~dp0loi.txt
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Chua co Python. Dang cai Python 3.12 qua winget...
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  echo Cai xong Python. Hay DONG cua so nay va bam dup SuperPagePro.bat lan nua.
  pause
  exit /b
)
if not exist ".venv\Scripts\python.exe" (
  echo === Lan dau chay: dang tao moi truong va cai thu vien, vui long doi 1-3 phut ===
  %PY% -m venv .venv 2> "%LOG%" || goto fail
)
set VPY=.venv\Scripts\python.exe
%VPY% -c "import flask,requests,webview,openpyxl,socks,PIL" >nul 2>nul || (
  %VPY% -m pip install --upgrade pip >nul 2>>"%LOG%"
  %VPY% -m pip install -r requirements.txt 2>>"%LOG%" || goto fail
)
echo ===== SuperPage Pro dang chay. DONG cua so SuperPage Pro de tat =====
start "" ".venv\Scripts\pythonw.exe" app.py
exit /b
:fail
echo [X] Cai dat bi loi. Chi tiet trong file loi.txt
type "%LOG%" | more
pause
