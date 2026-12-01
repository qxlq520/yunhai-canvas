; NSIS installer hook
;
; 1) Install the VC++ 2015-2022 runtime when missing.
;
; Why: build_backend.py strips VCRUNTIME140.dll out of resources/ (keeping it makes
; the copy step fail with "os error 5"), so the app loads it from the system dir at
; runtime. On a machine without the VC++ redist the app then fails to start.
;
; Strategy: install only when %SYSDIR%\vcruntime140.dll is absent; never reboot.
; The installer itself does not link against VCRUNTIME, so POSTINSTALL is safe.
;
; 2) Data directory: let the user choose where canvases / assets live (added 2026-11-22).
;
; Why: the app used to keep everything under %LOCALAPPDATA%. Users with a full system
; drive (or who keep media on another disk) had no way to move it, and re-installing
; silently kept the old hard-coded place. The chosen path is written to
; %APPDATA%\com.yunhai.canvas\data-dir.txt, which the shell reads on start
; (home.rs, see POINTER_FILE there).
;
; Encoding of that file: **UTF-16LE with BOM**, exactly what FileWriteUTF16LE emits and
; what home.rs::write_pointer writes. Mixing UTF-8 here would make a re-install read the
; shell-written path as mojibake and silently reset the choice to the default.
;
; Priority (0.2.8):
;   1. existing pointer -> an upgrade; the field is pre-filled with it, so "next" keeps
;      the previous choice. It is NOT hidden: the page also edits the install folder,
;      and the user asked to see both in one place instead of a pop-up.
;      **0.2.8**: a pointer whose folder holds neither canvases nor assets is treated as
;      absent — that is a leftover from a test install (seen: C:\tyctest027\data with
;      only runtime/port.txt), and pre-filling it made the wizard look like it was
;      still pointing at the old place.
;   2. no pointer, but canvases already sit in a default location -> pre-fill that.
;   3. fresh machine -> $INSTDIR\YunHaiCanvasData, i.e. one level below the install
;      folder. Editing the install folder carries the data folder along until the user
;      types something else in it.
; Silent installs never show the page and resolve to the same value.
;
; Why the data now lives inside the install directory: the installer already asks where
; to put the program. Putting the data in that same tree means one folder to move, one
; folder to back up, and "where did my media go" has the same answer as "where is the
; program". The uninstaller only RMDir's $INSTDIR non-recursively, so this subtree
; survives an uninstall by default (and is removed only when the user ticks
; "delete app data", see NSIS_HOOK_PREUNINSTALL below).
;
; ★ NO POP-UP (0.2.7). 0.2.5/0.2.6 asked for the data folder with
; a `SelectFolderDialog` pop-up fired from the install section. Two problems: it
; appeared *after* the user pressed 安装 (so it read as an error prompt), and it could
; not show the install folder at the same time. It is now a real wizard page
; ("选择安装位置") defined by `Page custom TauriLocPageCreate/TauriLocPageLeave` in
; nsis/installer.nsi — that template replaces upstream's MUI_PAGE_DIRECTORY. Keep the
; template diff to that one block when bumping Tauri: everything else lives here.
;
; 3) Fallback creation of the desktop / start-menu shortcuts (added 2026-11-22).
;
; Why: Tauri's NSIS template turns the desktop shortcut into a finish-page checkbox
; that is UNCHECKED by default (MUI_FINISHPAGE_SHOWREADME -> CreateOrUpdateDesktopShortcut),
; and the install section only calls it automatically in passive/silent mode. Worse,
; that function returns immediately when $UpdateMode = 1, so an in-place upgrade can
; never create a desktop icon. Measured: after installing 0.2.2 there was neither a
; desktop nor a start-menu shortcut.
;
; Strategy: idempotent top-up at the end of the install section; skip when a shortcut
; already exists (including the template-named YunHaiCanvas.lnk) so the user is not
; given two icons, and so a shortcut the user deliberately deleted stays deleted.
;
; NOTE: this file is saved as UTF-8 **with BOM** on purpose. NSIS decides whether a
; script is Unicode from the BOM; without it, non-ASCII bytes are decoded with the
; ANSI code page (GBK here) and the Chinese name becomes mojibake. Verified with a probe
; installer. DetailPrint lines stay ASCII so install logs never depend on that.
;
; NOTE: messages are ASCII on purpose - NSIS may read this file as ANSI, and any
; non-ASCII detail line would come out as mojibake in the install log.

; ★ included AFTER the template's !defines on purpose (see the include site at the end
; of the define block in nsis/installer.nsi). Everything below is compiled where it
; stands, so `${PRODUCTNAME}` / `${MAINBINARYNAME}` only expand if they are already
; defined. When this file was included at the top, makensis silently kept the raw text:
; version 0.2.9 offered `%LOCALAPPDATA%\${PRODUCTNAME}` as the default install folder.
; A missing define is not an error and not a warning - so guard it explicitly, or the
; same bug comes back the next time the include is moved.
!ifndef PRODUCTNAME
  !error "installer-hooks.nsh must be included after PRODUCTNAME is defined (move the !include to the end of the define block in nsis/installer.nsi)"
!endif

; Declared here (include happens at top level) because the macros below run inside a
; section and NSIS refuses Var declarations there.
Var TYC_DATA_DIR
Var TYC_HAS_POINTER
; 1 = TYC_DATA_DIR 已经是最终值（页面或静默路径算过）
Var TYC_RESOLVED
Var TauriInstallEdit
Var TauriDataEdit
Var TauriLocPage
; 上一次的安装目录，用来判断数据目录是否还在「跟着走」
Var TauriPrevInstall

; ---------------------------------------------------------------- 数据目录解析
; 结果放 $TYC_DATA_DIR / $TYC_HAS_POINTER。页面与静默安装共用一份逻辑 —— 两条路径
; 各写一遍默认值，早晚会不一致。
Function TauriResolveDataDir
  StrCpy $TYC_HAS_POINTER "0"
  StrCpy $TYC_RESOLVED "1"
  StrCpy $TYC_DATA_DIR "$PROFILE\YunHaiCanvasData"
  StrCmp "$INSTDIR" "" tyc_rd_default_done
    StrCpy $TYC_DATA_DIR "$INSTDIR\YunHaiCanvasData"
  tyc_rd_default_done:

  ; (a) 已有指针 = 升级。预填它，用户直接「下一步」就是沿用原配置。
  ; 不再隐藏这一项：这一页同时改安装目录，两个路径都要看得见。
  ;
  ; 0.2.8 起多一道判断：指针指向的目录里既没有画布也没有素材，就当它不存在 ——
  ; 那是上一次测试安装留下的空白目录（现场有 C:\tyctest027\data 这种，只有
  ; runtime/port.txt），预填进来会让人以为「数据还在旧地方」。有数据一律照旧沿用。
  IfFileExists "$APPDATA\com.yunhai.canvas\data-dir.txt" 0 tyc_rd_no_pointer
    ClearErrors
    FileOpen $0 "$APPDATA\com.yunhai.canvas\data-dir.txt" r
    IfErrors tyc_rd_no_pointer
      FileReadUTF16LE $0 $1
      FileClose $0
      StrCmp $1 "" tyc_rd_no_pointer
      StrCpy $TYC_DATA_DIR "$1"
      StrCpy $TYC_HAS_POINTER "1"
      IfFileExists "$1\data\canvases\*.json" tyc_rd_no_pointer 0
      IfFileExists "$1\assets\*.*" tyc_rd_no_pointer 0
      DetailPrint "Previous data dir is empty, using the clean default"
      StrCpy $TYC_DATA_DIR "$INSTDIR\YunHaiCanvasData"
      StrCpy $TYC_HAS_POINTER "0"
  tyc_rd_no_pointer:

  ; (b) 无指针：老默认位置（0.2.5 之前）有画布就沿用，别把用户带到空目录。
  ; **不再认 %LOCALAPPDATA%\com.yunhai.canvas** —— 那是早期 bundleid 目录，向导里
  ; 显示成 `C:\Users\<name>\AppData\Local\com.yunhai.canvas`，用户读不出这是什么
  ; （现场就是被这一条预填的，反馈「不要随机目录」）。
  StrCmp $TYC_HAS_POINTER "1" tyc_rd_done
  IfFileExists "$PROFILE\YunHaiCanvasData\data\canvases\*.json" 0 tyc_rd_done
    StrCpy $TYC_DATA_DIR "$PROFILE\YunHaiCanvasData"
  tyc_rd_done:
FunctionEnd

; ---------------------------------------------------------------- 第 5 页：安装位置
; 替代上游的 MUI_PAGE_DIRECTORY（见 nsis/installer.nsi 的第 5 页）。两个目录并排改，
; 数据目录默认跟着安装目录走 —— 换盘符时不用再手打一遍路径。
Function TauriLocPageCreate
  ; silent 安装不会调用 custom page；passive（/P）会，要自己跳过。
  ; 用命令行判断而不是模板里的 $PassiveMode —— 那个 Var 在本文件被 include 之后
  ; 才声明，这里引用会被当成常量 0（makensis warning 6000，实测）。
  ${GetOptions} $CMDLINE "/P" $0
  ${IfNot} ${Errors}
    Abort
  ${EndIf}

  ; 安装目录：**已装过就沿用注册表里的位置**，覆盖在原处，不再产生第二个目录。
  ; 卸载项的 InstallLocation 是「现在是否装着」的权威标记 —— 卸载会把整个 UNINSTKEY
  ; 删掉，所以「装过又卸了」留下的路径不会把人带回 C:\tyctest027 那类旧目录。
  ; 模板的 RestorePreviousInstallLocation 读的是 MANUPRODUCTKEY，卸载时不删，会带出
  ; 那个值，所以这里必须显式覆盖它。
  ; Tauri 写 InstallLocation 时带引号（"C:\..."），先剥首尾引号再比较。
  ; /UPDATE（应用内更新）不碰 —— $INSTDIR 由更新流程带进来。
  ;
  ; ★ 这里必须用命令行判断而不是 `$UpdateMode`：那个 Var 在模板第 75 行才声明，本文件
  ; 第 77 行就被 include，函数体在 include 时立即编译 → 引用变成常量 0，`!= 1` 恒真
  ; （makensis warning 6000，0.2.9 第一次构建就踩了）。宏（如 PREUNINSTALL）没这问题，
  ; 它们的宏体是在插入点展开的，那时 Var 已声明。
  ${GetOptions} $CMDLINE "/UPDATE" $0
  ${If} ${Errors}
    StrCpy $1 ""
    ReadRegStr $1 HKCU "${UNINSTKEY}" "InstallLocation"
    ${If} $1 == ""
      ReadRegStr $1 HKLM "${UNINSTKEY}" "InstallLocation"
    ${EndIf}
    StrCpy $2 $1 1
    ${If} $2 == '"'
      StrCpy $1 $1 -1 1
      StrCpy $2 $1 1 -1
      ${If} $2 == '"'
        StrCpy $1 $1 -1
      ${EndIf}
    ${EndIf}
    ${If} $1 != ""
    ${AndIf} ${FileExists} "$1\${MAINBINARYNAME}.exe"
      StrCpy $INSTDIR "$1"
    ${Else}
      StrCpy $INSTDIR "$LOCALAPPDATA\${PRODUCTNAME}"
    ${EndIf}
  ${EndIf}

  ${If} $TYC_RESOLVED != "1"
    Call TauriResolveDataDir
  ${EndIf}

  ${If} $TYC_HAS_POINTER == "1"
    !insertmacro MUI_HEADER_TEXT "选择安装位置" "已沿用上次的数据位置，要换可以直接改。"
  ${Else}
    !insertmacro MUI_HEADER_TEXT "选择安装位置" "程序本体与画布数据放在哪里，两个框都可以改。"
  ${EndIf}

  nsDialogs::Create 1018
  Pop $TauriLocPage
  ${If} $TauriLocPage == error
    Abort
  ${EndIf}

  ; 输入框 + 自己画的「浏览…」按钮。不用 NSD_CreateDirRequest：那个宏把浏览按钮
  ; 放在控件内部，实测在这个页面宽度下按钮根本不渲染（截图为证），只剩一个光秃秃的
  ; 输入框 —— 用户没法点，只能手打整条路径。
  ${NSD_CreateLabel} 0 0 100% 10u "安装目录（程序本体）："
  Pop $0
  ${NSD_CreateText} 0 12u -32u 12u "$INSTDIR"
  Pop $TauriInstallEdit
  ${NSD_CreateButton} -30u 12u 30u 12u "浏览"
  Pop $0
  ${NSD_OnClick} $0 TauriBrowseInstall

  ${NSD_CreateLabel} 0 30u 100% 10u "数据目录（画布、素材、素材库索引）："
  Pop $0
  ${NSD_CreateText} 0 42u -32u 12u "$TYC_DATA_DIR"
  Pop $TauriDataEdit
  ${NSD_CreateButton} -30u 42u 30u 12u "浏览"
  Pop $0
  ${NSD_OnClick} $0 TauriBrowseData

  ${NSD_CreateLabel} 0 62u 100% 12u "数据目录默认在安装目录下的 YunHaiCanvasData。"
  Pop $0
  ${NSD_CreateLabel} 0 74u 100% 12u "升级沿用上次的位置；卸载默认保留数据。"
  Pop $0

  StrCpy $TauriPrevInstall "$INSTDIR"
  ${NSD_OnChange} $TauriInstallEdit TauriInstallChanged
  nsDialogs::Show
FunctionEnd

Function TauriBrowseInstall
  ${NSD_GetText} $TauriInstallEdit $0
  nsDialogs::SelectFolderDialog "选择安装目录" "$0"
  Pop $0
  ${If} $0 == "error"
    Return
  ${EndIf}
  ${If} $0 == ""
    Return
  ${EndIf}
  ${NSD_SetText} $TauriInstallEdit "$0"
  Call TauriInstallChanged
FunctionEnd

Function TauriBrowseData
  ${NSD_GetText} $TauriDataEdit $0
  nsDialogs::SelectFolderDialog "选择数据目录（画布与素材）" "$0"
  Pop $0
  ${If} $0 == "error"
    Return
  ${EndIf}
  ${If} $0 == ""
    Return
  ${EndIf}
  ${NSD_SetText} $TauriDataEdit "$0"
FunctionEnd

; 安装目录改动 → 数据目录若还等于「旧安装目录\YunHaiCanvasData」就跟着走。
; 用户自己填过数据目录（或它是指针里的旧位置）时不跟随 —— 那是他的选择。
Function TauriInstallChanged
  ${NSD_GetText} $TauriInstallEdit $0
  ${NSD_GetText} $TauriDataEdit $1
  StrCmp $1 "" 0 tyc_lc_compare
    StrCpy $1 "$TauriPrevInstall\YunHaiCanvasData"
  tyc_lc_compare:
  StrCmp $1 "$TauriPrevInstall\YunHaiCanvasData" 0 tyc_lc_done
    ${NSD_SetText} $TauriDataEdit "$0\YunHaiCanvasData"
  tyc_lc_done:
  StrCpy $TauriPrevInstall "$0"
FunctionEnd

Function TauriLocPageLeave
  ${NSD_GetText} $TauriInstallEdit $0
  ${NSD_GetText} $TauriDataEdit $1
  ${If} $0 == ""
    StrCpy $0 "$INSTDIR"
  ${EndIf}
  ${If} $1 == ""
    StrCpy $1 "$0\YunHaiCanvasData"
  ${EndIf}
  ; 兜底联动：用户改过安装目录，但数据目录还停在「进入页面时的安装目录\YunHaiCanvasData」
  ; —— 说明他没有单独指定过数据位置，那就跟着安装目录走。OnChange 在真实键盘输入时
  ; 会实时更新，这条覆盖通知没到的情况（程序化改文本不触发 EN_CHANGE，实测复现）。
  StrCmp $1 "$TauriPrevInstall\YunHaiCanvasData" 0 tyc_ll_no_follow
    StrCpy $1 "$0\YunHaiCanvasData"
  tyc_ll_no_follow:
  ; 盘符检查：相对路径能过这一页，却会在文件复制那一步才失败，那时候提示离原因太远。
  StrCpy $2 "$0" 1
  StrCpy $3 "$0" 1 1
  ${If} $2 == ""
  ${OrIf} $3 != ":"
    MessageBox MB_ICONEXCLAMATION "安装目录要选完整路径，例如 D:\YunHaiCanvas。"
    Abort
  ${EndIf}
  StrCpy $2 "$1" 1
  StrCpy $3 "$1" 1 1
  ${If} $2 == ""
  ${OrIf} $3 != ":"
    MessageBox MB_ICONEXCLAMATION "数据目录要选完整路径，例如 D:\YunHaiCanvasData。"
    Abort
  ${EndIf}
  StrCpy $INSTDIR "$0"
  StrCpy $TYC_DATA_DIR "$1"
  StrCpy $TYC_RESOLVED "1"
FunctionEnd

!macro NSIS_HOOK_PREINSTALL
  ; 页面已经收过用户的选择；静默安装（不显示页面）在这里算一次。
  ${If} $TYC_RESOLVED != "1"
    Call TauriResolveDataDir
  ${EndIf}

  ; 建不出来就退回默认位置，**不弹框**：这一步只是「先把空目录摆好」，真正的可写性
  ; 校验在壳里（desktop_set_home 会真写一个探针文件），壳启动时也会 create_dir_all。
  ; 用 MessageBox 更糟 —— 静默安装会卡在一个看不见的确认框上（实测过）。
  ClearErrors
  CreateDirectory "$TYC_DATA_DIR"
  ${If} ${Errors}
    StrCpy $TYC_DATA_DIR "$PROFILE\YunHaiCanvasData"
    CreateDirectory "$TYC_DATA_DIR"
  ${EndIf}

  CreateDirectory "$APPDATA\com.yunhai.canvas"
  ClearErrors
  FileOpen $0 "$APPDATA\com.yunhai.canvas\data-dir.txt" w
  ${IfNot} ${Errors}
    FileWriteUTF16LE /BOM $0 "$TYC_DATA_DIR"
    FileClose $0
  ${EndIf}
  DetailPrint "Data directory: $TYC_DATA_DIR"
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ; ---- VC++ 2015-2022 runtime ----
  IfFileExists "$SYSDIR\vcruntime140.dll" vcrt_present
  IfFileExists "$INSTDIR\resources\redist\vc_redist.x64.exe" 0 vcrt_missing
    DetailPrint "Installing Microsoft Visual C++ 2015-2022 Redistributable..."
    ExecWait '"$INSTDIR\resources\redist\vc_redist.x64.exe" /install /quiet /norestart' $R9
    DetailPrint "vc_redist exit code: $R9 (0 ok, 3010 reboot required, 1638 newer present)"
    Goto vcrt_present
  vcrt_missing:
    DetailPrint "vc_redist.x64.exe not bundled, skipping runtime install"
  vcrt_present:

  ; ---- desktop / start menu shortcut fallback ----
  ; 主程序没落盘时（杀软吃掉 / 复制中断）不建指向空气的图标。
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" 0 tyc_sc_done

  ; 0.2.5 实测：装了 360 的机器上，桌面与开始菜单的 lnk 都建不出来（安装目录里的探针
  ; 却成功），变量与路径全部正确 —— 是安全软件在拦「程序往桌面放图标」，CreateShortcut
  ; 失败还不报错。壳在启动时补建一次（见 src/shortcut.rs），这条只是安装期的最好努力。
  SetShellVarContext current
  StrCpy $R5 "$DESKTOP"
  StrCmp $R5 "" 0 +2
    StrCpy $R5 "$PROFILE\Desktop"
  StrCpy $R7 "$SMPROGRAMS"
  StrCmp $R7 "" 0 +2
    StrCpy $R7 "$APPDATA\Microsoft\Windows\Start Menu\Programs"

  ; 模板（CreateOrUpdateDesktopShortcut / ...StartMenuShortcut）建的是英文名
  ; ${PRODUCTNAME}.lnk，本文件的兜底建的是中文名 —— 两份指向同一个 exe，桌面上就是
  ; 两个同图标的快捷方式（0.2.7 实测：云海画布 + TingyinCa...）。
  ; 保留模板那份（它带 AppUserModelId，任务栏分组才对），覆盖成中文名。
  IfFileExists "$R5\${PRODUCTNAME}.lnk" 0 tyc_sc_desk_merge_done
    Delete "$R5\云海画布.lnk"
    Rename "$R5\${PRODUCTNAME}.lnk" "$R5\云海画布.lnk"
  tyc_sc_desk_merge_done:

  IfFileExists "$R7\${PRODUCTNAME}.lnk" 0 tyc_sc_sm_merge_done
    Delete "$R7\云海画布.lnk"
    Rename "$R7\${PRODUCTNAME}.lnk" "$R7\云海画布.lnk"
  tyc_sc_sm_merge_done:

  IfFileExists "$R5\云海画布.lnk" tyc_sc_sm 0
    DetailPrint "Creating desktop shortcut..."
    CreateShortcut "$R5\云海画布.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
  tyc_sc_sm:
  IfFileExists "$R7\云海画布.lnk" tyc_sc_done 0
    DetailPrint "Creating start menu shortcut..."
    CreateShortcut "$R7\云海画布.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
  tyc_sc_done:

  DetailPrint "Data directory: $TYC_DATA_DIR"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ; ---- data directory ----
  ; The default data root sits inside $INSTDIR and the template only RMDir's $INSTDIR
  ; without /r, so it survives an uninstall on its own - that is what we want: an
  ; uninstall followed by a reinstall picks the canvases straight back up.
  ;
  ; The one case it must NOT survive: the user ticked "delete app data". Leaving a few
  ; hundred MB of canvases inside the install directory after that would be a lie, and
  ; the template only clears %APPDATA%\<bundleid> / %LOCALAPPDATA%\<bundleid>.
  ; Only our own subfolder is touched. A data root the user moved elsewhere is out of
  ; scope on purpose - this script has no business RMDir'ing a path it never chose.
  ; $DeleteAppDataCheckboxState is empty on a silent uninstall, which keeps the
  ; conservative behaviour (data kept).
  StrCmp $DeleteAppDataCheckboxState "1" 0 tyc_un_done
  StrCmp $UpdateMode "1" tyc_un_done
  StrCmp "$INSTDIR" "" tyc_un_done
    DetailPrint "Removing data directory $INSTDIR\YunHaiCanvasData"
    RMDir /r "$INSTDIR\YunHaiCanvasData"
  tyc_un_done:

  ; ---- 快捷方式 ----
  ; 模板只删英文名 ${PRODUCTNAME}.lnk，中文名是本文件与壳建的，得自己清。升级
  ; （$UpdateMode=1）时不动，否则升级完桌面图标会凭空消失。
  StrCmp $UpdateMode "1" tyc_un_lnk_done
  SetShellVarContext current
  Delete "$DESKTOP\云海画布.lnk"
  Delete "$SMPROGRAMS\云海画布.lnk"
  tyc_un_lnk_done:
!macroend
