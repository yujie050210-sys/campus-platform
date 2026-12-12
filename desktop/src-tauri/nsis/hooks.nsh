; M4-A 卸载凭据清理钩子（P1-08 / P2-11）
; 仅在卸载前调用本应用内部 CLI 清理 com.yujie.campus.desktop 下已记录的 known_origins 凭据条目，
; 绝不触碰其他软件凭据，绝不删除 %APPDATA%\com.yujie.campus 下的业务目录与旧数据。
!macro NSIS_HOOK_PREUNINSTALL
  nsExec::ExecToLog '"$INSTDIR\campus-desktop.exe" --cleanup-credentials'
!macroend
