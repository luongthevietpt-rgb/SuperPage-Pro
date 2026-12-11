; SuperPage Pro – bộ cài đặt (NSIS 3, Unicode).
; Build:  makensis -DVERSION=3.0.0 -DSRC=<thư mục chứa SuperPagePro.exe + HUONG_DAN.txt> -DOUT=<file setup.exe> -DICON=<icon.ico> SuperPagePro_Setup.nsi
; • Cài cho người dùng hiện tại, KHÔNG cần quyền Admin: %LOCALAPPDATA%\Programs\SuperPagePro
; • Dữ liệu (Page, token, lịch, key bản quyền) nằm riêng ở %LOCALAPPDATA%\SuperPage\data (dùng chung với SuperPage bản thường)
;   → cài bản mới / gỡ cài đặt KHÔNG mất dữ liệu (khi gỡ, người dùng tự chọn có xoá dữ liệu hay không).
; • Tự cập nhật: app chạy "Setup.exe /S /UPDATE" → cài im lặng: chờ app cũ thoát hẳn (tối đa ~60 giây), chép đè, mở lại app.
Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma

!ifndef VERSION
  !define VERSION "3.0.0"
!endif
!ifndef SRC
  !define SRC "..\release\app"
!endif
!ifndef OUT
  !define OUT "SuperPagePro_Setup_${VERSION}.exe"
!endif
!ifndef ICON
  !define ICON "..\static\icon.ico"
!endif

!define APP "SuperPage Pro"
!define EXE "SuperPagePro.exe"
!define PUBLISHER "SuperPage"
!define REGKEY "Software\SuperPagePro"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\SuperPagePro"

Name "${APP} ${VERSION}"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\SuperPagePro"
InstallDirRegKey HKCU "${REGKEY}" "InstallDir"
RequestExecutionLevel user
BrandingText "${APP} ${VERSION} – Quản trị dàn Fanpage"

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=0 "ProductName" "${APP}"
VIAddVersionKey /LANG=0 "FileDescription" "Cài đặt ${APP}"
VIAddVersionKey /LANG=0 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "CompanyName" "${PUBLISHER}"
VIAddVersionKey /LANG=0 "LegalCopyright" "© ${PUBLISHER}"

!include "MUI2.nsh"
!include "LogicLib.nsh"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Cài đặt ${APP} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "${APP} quản trị dàn Fanpage Facebook & Instagram qua API chính thức của Meta: đăng bài hàng loạt, hồ sơ Page, AI tạo ảnh, đo lường realtime, đăng an toàn chống spam.$\r$\n$\r$\nNếu đang mở SuperPage / SuperPage Pro, hãy tắt trước khi cài. Cài bản mới KHÔNG làm mất Page, lịch đăng và key bản quyền.$\r$\n$\r$\nBấm Tiếp để tiếp tục."
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Mở ${APP} ngay"
!define MUI_FINISHPAGE_SHOWREADME "$INSTDIR\HUONG_DAN.txt"
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Xem hướng dẫn sử dụng"
!define MUI_FINISHPAGE_SHOWREADME_NOTCHECKED

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Vietnamese"

; App đang chạy → file exe bị khoá.
;  • Cài thường: nhắc người dùng tắt app rồi bấm Thử lại.
;  • Cài im lặng (tự cập nhật): app đang tự thoát → chờ tối đa 60 giây, không hiện hộp thoại.
!macro WaitUnlocked FILE ID
  ${If} ${FileExists} "${FILE}"
    StrCpy $1 0
    retry_${ID}:
    ClearErrors
    FileOpen $0 "${FILE}" a
    ${If} ${Errors}
      ${If} ${Silent}
        IntOp $1 $1 + 1
        ${If} $1 < 60
          Sleep 1000
          Goto retry_${ID}
        ${EndIf}
        Abort
      ${EndIf}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "${APP} đang mở.$\r$\n$\r$\nHãy tắt cửa sổ ${APP} (nếu cần: chuột phải biểu tượng trên thanh tác vụ → Đóng cửa sổ) rồi bấm Thử lại." IDRETRY retry_${ID}
      Abort
    ${EndIf}
    FileClose $0
  ${EndIf}
!macroend

Section "${APP}" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  !insertmacro WaitUnlocked "$INSTDIR\${EXE}" inst
  File "${SRC}\${EXE}"
  File "${SRC}\HUONG_DAN.txt"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; lối tắt (cùng tên với lối tắt app tự tạo lần đầu → không bị trùng)
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0
  CreateDirectory "$SMPROGRAMS\${APP}"
  CreateShortcut "$SMPROGRAMS\${APP}\${APP}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0
  CreateShortcut "$SMPROGRAMS\${APP}\Hướng dẫn sử dụng.lnk" "$INSTDIR\HUONG_DAN.txt"
  CreateShortcut "$SMPROGRAMS\${APP}\Gỡ cài đặt ${APP}.lnk" "$INSTDIR\Uninstall.exe"

  ; mục "Gỡ cài đặt" trong Settings → Apps
  WriteRegStr HKCU "${REGKEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" 40000

  ; cài im lặng (tự cập nhật) → mở lại app
  ${If} ${Silent}
    Exec '"$INSTDIR\${EXE}"'
  ${EndIf}
SectionEnd

Section "Uninstall"
  !insertmacro WaitUnlocked "$INSTDIR\${EXE}" uninst
  Delete "$INSTDIR\${EXE}"
  Delete "$INSTDIR\HUONG_DAN.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$DESKTOP\${APP}.lnk"
  RMDir /r "$SMPROGRAMS\${APP}"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "${REGKEY}"
  IfSilent done
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Xoá luôn DỮ LIỆU (Page, token, lịch đăng, nhật ký, ảnh AI, key bản quyền)?$\r$\n$\r$\nLưu ý: dữ liệu này dùng chung với SuperPage bản thường (nếu có).$\r$\nChọn Không nếu bạn sẽ cài lại sau này." IDNO done
  RMDir /r "$LOCALAPPDATA\SuperPage"
  done:
SectionEnd
