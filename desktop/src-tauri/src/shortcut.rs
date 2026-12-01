//! 安装器没能建出来的快捷方式，壳自己补一次。
//!
//! 为什么需要：NSIS 的 `NSIS_HOOK_POSTINSTALL` 用 `CreateShortcut` 建桌面与开始菜单
//! 图标，在干净机器上没问题（0.2.3 起验证过），但在装了 360 这类安全软件的机器上会被
//! 「桌面图标保护」拦掉。0.2.5 实测证据：同一次静默安装里，安装目录下的探针
//! `tyc-probe.lnk` 建成了，桌面与开始菜单的同名文件都没出现，而 `$DESKTOP` /
//! `$SMPROGRAMS` / `$INSTDIR` 全部解析正确（见安装目录的 `tyc-install-debug.txt`）。
//! `CreateShortcut` 失败不返回错误，用户看到的就是「装完了桌面上没有图标」。
//!
//! 壳自己建的意义在于**上下文不同**：这里是用户主动双击程序启动之后，安全软件对已经
//! 放行的进程创建图标通常放行，或者至少会弹一个用户看得见的确认框，而不是静默丢弃。
//! 失败也无所谓 —— 只试一次，绝不因为图标影响启动。

use std::path::{Path, PathBuf};

use tauri::{AppHandle, Manager};

/// 快捷方式名。与 `installer-hooks.nsh` 里的 `云海画布.lnk` 必须一致。
const LNK_NAME: &str = "云海画布.lnk";

/// Tauri 上游 NSIS 模板自己建的那份，名字是 `productName`（`YunHaiCanvas.lnk`）。
/// 它和 `LNK_NAME` 指向同一个 exe，两份同时在桌面上就是两个同图标的快捷方式
/// （0.2.7 实测）。安装器的 POSTINSTALL 已经负责改名合并，这里兜住「装完干净、
/// 后来才补建」的那条时间线。
const LEGACY_LNK_NAME: &str = "YunHaiCanvas.lnk";

/// 标记文件：记「给哪个 exe 建过图标」。同一个 exe 只试一次 —— 用户主动删掉的图标
/// 不该在下次启动时又长出来；但重装到别的目录（exe 路径变了）算新装，再试一次。
const MARKER: &str = "shortcut-tried.txt";

/// 在后台线程调用：没有快捷方式就建，建完写标记。
pub fn ensure_once(app: &AppHandle) {
    let Ok(exe) = std::env::current_exe() else {
        return;
    };
    let Some(marker) = app.path().app_config_dir().ok().map(|d| d.join(MARKER)) else {
        return;
    };

    // 合并英文名那份：不受 MARKER 限制，每次启动都跑（只看两个文件在不在，幂等）。
    // 0.2.7 的现场就是这样长出来的 —— 模板建了 YunHaiCanvas.lnk，壳启动时看到
    // 「云海画布.lnk 不存在」又补了一个，桌面上从此两个。
    absorb_legacy(app);

    // 已经为这个 exe 试过了：不再打扰用户（删图标是用户的选择）。
    if std::fs::read_to_string(&marker)
        .map(|s| s.trim() == exe.display().to_string())
        .unwrap_or(false)
    {
        return;
    }

    let mut created = Vec::new();
    if let Some(dir) = app.path().desktop_dir().ok() {
        if create_if_missing(&dir, &exe) {
            created.push(dir.join(LNK_NAME));
        }
    }
    if let Some(dir) = start_menu_dir() {
        if create_if_missing(&dir, &exe) {
            created.push(dir.join(LNK_NAME));
        }
    }

    if !created.is_empty() {
        eprintln!(
            "[desktop] 安装器没建出快捷方式，启动时补建了 {} 个",
            created.len()
        );
    }
    // 无论成败都写标记：失败多半是被安全软件拦着，每次启动重试只会反复弹确认框。
    if let Some(parent) = marker.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = std::fs::write(&marker, exe.display().to_string());
}

/// 把安装器模板建的英文名快捷方式并入中文名：**保留模板那份**（它带
/// AppUserModelId，任务栏分组与通知归属才对），覆盖掉壳补建的同名文件。
/// 只有英文名存在时才动手 —— 模板没建出来的时候（安全软件拦了）什么也不做，
/// 用户主动删掉的图标不该因为这段清理又长回来。
fn absorb_legacy(app: &AppHandle) {
    let mut dirs: Vec<PathBuf> = Vec::new();
    if let Ok(dir) = app.path().desktop_dir() {
        dirs.push(dir);
    }
    if let Some(dir) = start_menu_dir() {
        dirs.push(dir);
    }

    for dir in dirs {
        let legacy = dir.join(LEGACY_LNK_NAME);
        let target = dir.join(LNK_NAME);
        if legacy.is_file() {
            // 先删再改名：Windows 上 `rename` 虽然能覆盖，但目标被占用时宁可留下
            // 英文名那份也不要两个都消失。
            if target.is_file() {
                let _ = std::fs::remove_file(&target);
            }
            match std::fs::rename(&legacy, &target) {
                Ok(()) => eprintln!(
                    "[desktop] 快捷方式改名为 {}",
                    target.file_name().unwrap_or_default().to_string_lossy()
                ),
                Err(err) => eprintln!("[desktop] 合并快捷方式失败 {}: {err}", legacy.display()),
            }
        }

        // 历史拼写：`听 音画布.lnk`（0.2.6 那版开始菜单里就留着一个带空格的）。
        // 只认「去掉空白与大小写后与规范名相同」的文件，别的一概不碰。
        for stale in stale_variants(&dir) {
            if std::fs::remove_file(&stale).is_ok() {
                eprintln!("[desktop] 删掉旧拼写的快捷方式 {}", stale.display());
            }
        }
    }
}

/// 同一目录里那些「长得一样但拼写不同」的快捷方式（空格、大小写）。
fn stale_variants(dir: &Path) -> Vec<PathBuf> {
    let wanted = squash(LNK_NAME);
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    entries
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.extension()
                .map(|ext| ext.eq_ignore_ascii_case("lnk"))
                .unwrap_or(false)
        })
        .filter(|path| {
            let name = path
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            name != LNK_NAME && squash(&name) == wanted
        })
        .collect()
}

/// 去掉空白、统一小写，用来做「拼写近似」比较。
fn squash(text: &str) -> String {
    text.chars()
        .filter(|c| !c.is_whitespace())
        .flat_map(char::to_lowercase)
        .collect()
}

/// 目标目录里没有同名 lnk 就建一个；建完真的检查一遍（`CreateShortcut` 被拦时不报错）。
fn create_if_missing(dir: &Path, exe: &Path) -> bool {
    let lnk = dir.join(LNK_NAME);
    if lnk.exists() {
        return false;
    }
    match write_lnk(&lnk, exe) {
        Ok(()) => lnk.exists(),
        Err(err) => {
            eprintln!("[desktop] 建快捷方式失败 {}: {err}", lnk.display());
            false
        }
    }
}

/// `%APPDATA%\Microsoft\Windows\Start Menu\Programs`（当前用户）。
fn start_menu_dir() -> Option<PathBuf> {
    let appdata = std::env::var_os("APPDATA")?;
    Some(
        PathBuf::from(appdata)
            .join("Microsoft")
            .join("Windows")
            .join("Start Menu")
            .join("Programs"),
    )
}

#[cfg(windows)]
fn write_lnk(lnk: &Path, target: &Path) -> windows::core::Result<()> {
    use windows::core::{Interface, HSTRING};
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, IPersistFile, CLSCTX_INPROC_SERVER,
        COINIT_APARTMENTTHREADED,
    };
    use windows::Win32::UI::Shell::{IShellLinkW, ShellLink};

    let lnk_w = HSTRING::from(lnk.as_os_str());
    let exe_w = HSTRING::from(target.as_os_str());
    // SAFETY: 只在本线程内使用这些 COM 接口，且都在调用后立刻释放（作用域结束）。
    unsafe {
        // WebView2 已经把主线程初始化成 STA；重复调用只会返回 S_FALSE，无副作用。
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let link: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER)?;
        link.SetPath(&exe_w)?;
        let file: IPersistFile = link.cast()?;
        file.Save(&lnk_w, true)?;
    }
    Ok(())
}

#[cfg(not(windows))]
fn write_lnk(_lnk: &Path, _target: &Path) -> Result<(), String> {
    Err("只有 Windows 需要快捷方式".into())
}
