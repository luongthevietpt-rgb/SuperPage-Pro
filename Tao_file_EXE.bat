@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Dong goi SuperPage Pro
echo ============================================================
echo   DONG GOI SUPERPAGE PRO: SuperPagePro.exe + bo cai dat Setup
echo   Lan dau mat 3-6 phut. Khong tat cua so nay.
echo ============================================================
set LOG=%~dp0loi_dong_goi.txt
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Chua co Python. Dang cai Python 3.12 qua winget...
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  echo Cai xong Python. Hay DONG cua so nay va bam dup Tao_file_EXE.bat lan nua.
  pause
  exit /b
)
if not exist ".venv\Scripts\python.exe" (
  echo [1/6] Tao moi truong Python...
  %PY% -m venv .venv 2> "%LOG%" || goto fail
)
set VPY=.venv\Scripts\python.exe
set PYTHONIOENCODING=utf-8
echo [2/6] Cai thu vien...
%VPY% -m pip install --upgrade pip >nul 2>>"%LOG%"
%VPY% -m pip install -r requirements.txt pyinstaller >>"%LOG%" 2>&1 || goto fail
set "VER="
for /f "usebackq delims=" %%v in (`%VPY% installer\ver.py`) do set "VER=%%v"
echo [3/6] Dong goi SuperPagePro.exe v%VER% (1-3 phut)...
%VPY% -m PyInstaller --noconfirm --clean --onefile --windowed --name SuperPagePro ^
  --icon "static\icon.ico" --add-data "templates;templates" --add-data "static;static" ^
  --hidden-import webview --hidden-import clr --hidden-import socks --hidden-import openpyxl ^
  --hidden-import PIL --hidden-import PIL.Image --hidden-import PIL.ImageOps ^
  --hidden-import core.secure --hidden-import core.instance --hidden-import core.bulk --hidden-import core.stats ^
  --hidden-import core.caption --hidden-import core.proxy --hidden-import core.excel --hidden-import core.license ^
  --hidden-import core.ed25519_pure --hidden-import core.recaption --hidden-import core.accounts --hidden-import core.diag ^
  --hidden-import core.version --hidden-import core.purge --hidden-import core.imgprep --hidden-import core.profile ^
  --hidden-import core.imagegen --hidden-import core.realtime --hidden-import core.safety --hidden-import core.updater --hidden-import core.videoclean ^
  --collect-all webview app.py >>"%LOG%" 2>&1 || goto fail
if exist "release" rmdir /S /Q "release"
mkdir "release\app"
copy /Y "dist\SuperPagePro.exe" "release\app\SuperPagePro.exe" >nul || goto fail
echo [4/6] Kiem tra file exe khong chua du lieu ca nhan...
%VPY% kiem_tra_ban_gui_khach.py "release\app\SuperPagePro.exe" || (rmdir /S /Q "release" & echo [X] Da xoa ban dong goi vi co du lieu ca nhan. & goto fail)
%VPY% scripts\guide_to_txt.py "release\app\HUONG_DAN.txt" >>"%LOG%" 2>&1 || goto fail
echo [5/6] Tao bo cai dat SuperPagePro_Setup_%VER%.exe ...
set "MN="
where makensis >nul 2>nul && set "MN=makensis"
if not defined MN if exist "%ProgramFiles(x86)%\NSIS\makensis.exe" set "MN=%ProgramFiles(x86)%\NSIS\makensis.exe"
if not defined MN if exist "%ProgramFiles%\NSIS\makensis.exe" set "MN=%ProgramFiles%\NSIS\makensis.exe"
if not defined MN (
  echo [!] Chua cai NSIS - dang cai qua winget...
  winget install -e --id NSIS.NSIS --accept-package-agreements --accept-source-agreements >>"%LOG%" 2>&1
  if exist "%ProgramFiles(x86)%\NSIS\makensis.exe" set "MN=%ProgramFiles(x86)%\NSIS\makensis.exe"
)
if not defined MN (echo [X] Khong tim thay NSIS. Cai tai nsis.sourceforge.io roi chay lai. & goto fail)
"%MN%" /V2 /DVERSION=%VER% "/DSRC=%~dp0release\app" "/DOUT=%~dp0release\SuperPagePro_Setup_%VER%.exe" "/DICON=%~dp0static\icon.ico" "%~dp0installer\SuperPagePro_Setup.nsi" >>"%LOG%" 2>&1 || goto fail
echo [6/6] Tao SHA256SUMS.txt (bat buoc cho tinh nang tu cap nhat)...
%VPY% -c "import hashlib,sys;p=sys.argv[1];n=sys.argv[2];h=hashlib.sha256(open(p,'rb').read()).hexdigest();open(sys.argv[3],'w',newline='\n').write(h+'  '+n+'\n');print(h)" "release\SuperPagePro_Setup_%VER%.exe" "SuperPagePro_Setup_%VER%.exe" "release\SHA256SUMS.txt" || goto fail
echo.
echo ============================================================
echo  XONG!
echo  - Bo cai dat:  release\SuperPagePro_Setup_%VER%.exe
echo  - Checksum:    release\SHA256SUMS.txt
echo  - Phat hanh ban cap nhat: tao Release tag v%VER% tren GitHub, dinh kem
echo    2 file tren. App cua khach se tu thay ban moi trong vong 6 gio.
echo ============================================================
if not defined SP_CI explorer "%~dp0release"
if not defined SP_CI pause
exit /b
:fail
echo.
echo [X] Dong goi bi loi. Chi tiet trong file loi_dong_goi.txt
if not defined SP_CI pause
exit /b 1
