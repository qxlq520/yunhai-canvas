//! 数据根解析：决定后端进程的 `SIMPLE_HOME` 指向哪个目录。
//!
//! 优先级（命中即停）：
//!   1. 环境变量 `LIBTVS_HOME`（调试 / 自动化测试）
//!   2. **指针文件** `<配置目录>/data-dir.txt`：安装向导选的数据目录，或设置页改的
//!   3. `backend.homeOverride`（编译期配置，保留给调试）
//!   4. 应用数据目录里已经有画布 → 继续用它
//!   5. 默认根里已经有画布 → 继续用它（见下，0.2.6 起是**安装目录的一层**）
//!   6. 首次启动且找到旧数据根 → **直接复用旧数据根，不复制**
//!   7. 否则用默认根
//!
//! 默认根：`<主程序所在目录>\YunHaiCanvasData` —— 与安装器的默认值逐字一致，也就是
//! 用户在第 5 页选的安装目录下面的第一层子目录。安装器会写指针，这条主要给「免安装
//! 直接跑 exe」和「指针丢了」两种场景兜底。装在 Program Files（写不进去）或 debug
//! 构建（exe 在 target/debug，数据写那里纯属噪音）时退到 `%USERPROFILE%\<同名>`。
//!
//! 第 2 条为什么用纯文本文件而不是 JSON：写它的人不一定是本程序——NSIS 安装器
//! 也要写同一份。纯文本一行路径，两种语言都不需要解析器，出错时用户能直接打开看。
//! 编码两套都认：安装器写 UTF-16LE（NSIS 的 `FileWriteUTF16LE`，中文路径才不会
//! 变成 GBK 乱码），壳自己写 UTF-8。
//!
//! 第 6 条为什么不复制：画布 JSON 只存相对路径，媒体文件在 `assets/` 下，
//! 拷 JSON 不拷素材会得到一堆裂图；全量复制又可能几个 GB 且两份数据会各自
//! 演化。复用同一个根目录零拷贝、可回滚（改配置即可），代价是桌面版与
//! `python run.py` 共用一份数据——对「从旧用法迁移过来」的场景恰恰是想要的。

use std::path::{Path, PathBuf};
use tauri::{AppHandle, Manager};

use crate::backend::DesktopConfig;

/// 指针文件名，安装器与壳必须一致（NSIS 侧见 installer-hooks.nsh）。
pub const POINTER_FILE: &str = "data-dir.txt";

/// 全新数据根的目录名，必须与 `installer-hooks.nsh` 的默认值逐字一致
/// （`tests/test_core.py::DesktopHomeDefaultTests` 会校对两边）。
pub const DATA_DIR_NAME: &str = "YunHaiCanvasData";
#[derive(Debug, Clone)]
pub struct Home {
    pub path: PathBuf,
    /// 来源标记，只用于日志，方便排查「数据到底写到哪了」。
    pub source: &'static str,
}

pub fn resolve(app: &AppHandle, cfg: &DesktopConfig) -> Result<Home, String> {
    // 1) 环境变量：测试与「临时指到某处跑一次」用，优先级最高。
    if let Ok(dir) = std::env::var("LIBTVS_HOME") {
        let dir = dir.trim();
        if !dir.is_empty() {
            return Ok(Home {
                path: PathBuf::from(dir),
                source: "env.LIBTVS_HOME",
            });
        }
    }

    // 2) 指针文件：安装向导 / 设置页写的。建不出来就往下退，不能因为盘符拔了
    //    就整个起不来——但要在日志里说清楚，否则用户只会看到「数据空了」。
    if let Some(dir) = read_pointer(app) {
        match std::fs::create_dir_all(&dir) {
            Ok(()) => {
                return Ok(Home {
                    path: dir,
                    source: "pointer",
                })
            }
            Err(err) => eprintln!(
                "[desktop] 数据根指针指向 {} 但无法创建（{err}），改回默认目录",
                dir.display()
            ),
        }
    }

    if let Some(dir) = cfg
        .backend
        .home_override
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        return Ok(Home {
            path: PathBuf::from(dir),
            source: "config.homeOverride",
        });
    }


    let app_home = app
        .path()
        .app_local_data_dir()
        .map_err(|e| format!("取应用数据目录失败: {e}"))?;

    if has_canvases(&app_home) {
        return Ok(Home {
            path: app_home,
            source: "existing",
        });
    }

    // 默认根（0.2.6 起）：安装目录下的一层，见 default_root()。已有画布也要认，
    // 否则「安装版 → 免安装版」切换会看着像数据丢了。
    let fresh = default_root(app);

    if has_canvases(&fresh) {
        return Ok(Home {
            path: fresh,
            source: "existing",
        });
    }

    if cfg.home.reuse_legacy {
        for candidate in legacy_candidates(cfg) {
            if has_canvases(&candidate) {
                return Ok(Home {
                    path: candidate,
                    source: "legacy",
                });
            }
        }
    }

    Ok(Home {
        path: fresh,
        source: "fresh",
    })
}

/// 默认数据根：`<主程序所在目录>\YunHaiCanvasData` —— 安装目录下面的一层子目录，
/// 与安装器默认值（`installer-hooks.nsh` 的 `$INSTDIR\YunHaiCanvasData`）一致。
///
/// 两种情况下退回 `%USERPROFILE%\YunHaiCanvasData`：
///   - debug 构建：exe 在 `desktop/src-tauri/target/debug`，往那儿写数据只会让人以为
///     「画布丢了」，开发时自己也找不到；
///   - exe 所在目录写不进去：装到了 Program Files、或 exe 被放进只读介质。
fn default_root(app: &AppHandle) -> PathBuf {
    #[cfg(not(debug_assertions))]
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let candidate = dir.join(DATA_DIR_NAME);
            if writable(&candidate) {
                return candidate;
            }
            eprintln!(
                "[desktop] 默认数据根 {} 写不进去，改用用户目录",
                candidate.display()
            );
        }
    }
    app.path()
        .home_dir()
        .map(|dir| dir.join(DATA_DIR_NAME))
        .unwrap_or_else(|_| PathBuf::from(DATA_DIR_NAME))
}

/// 能不能在这个目录里干活。要真写一个探针 —— 只看 `create_dir_all` 不够：
/// Program Files 下普通权限能建目录，写文件却被 ACL 拒。
/// debug 构建走不到（不做 exe 同目录解析），加 allow 免得每次编译一条警告。
#[cfg_attr(debug_assertions, allow(dead_code))]
fn writable(dir: &Path) -> bool {
    if std::fs::create_dir_all(dir).is_err() {
        return false;
    }
    let probe = dir.join(".tyc-write-probe");
    match std::fs::write(&probe, b"1") {
        Ok(()) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

/// 旧数据根候选：环境变量优先，其次配置里的列表，最后是开发期的工程根。
fn legacy_candidates(cfg: &DesktopConfig) -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();

    if let Ok(dir) = std::env::var("LIBTVS_LEGACY_HOME") {
        let dir = dir.trim();
        if !dir.is_empty() {
            out.push(PathBuf::from(dir));
        }
    }

    for raw in &cfg.home.legacy_candidates {
        let raw = raw.trim();
        if !raw.is_empty() {
            out.push(expand(raw));
        }
    }

    // 开发版：工程根就是老用法的 SIMPLE_HOME（data/ 与 assets/ 都在它下面）。
    #[cfg(debug_assertions)]
    if let Some(root) = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent() // desktop/
        .and_then(|p| p.parent()) // 工程根
    {
        out.push(root.to_path_buf());
    }

    out
}

/// 支持 `~` 与 `%VAR%` 两种写法，避免配置里出现只能在一台机器上用的死路径。
fn expand(raw: &str) -> PathBuf {
    let mut text = raw.to_string();
    if let Some(rest) = text.strip_prefix("~/").or_else(|| text.strip_prefix("~\\")) {
        if let Ok(home) = std::env::var("USERPROFILE") {
            text = format!("{home}\\{rest}");
        }
    }
    for (key, value) in std::env::vars() {
        if text.contains(&format!("%{key}%")) {
            text = text.replace(&format!("%{key}%"), &value);
        }
    }
    PathBuf::from(text)
}

/// 数据根下有没有画布：看 `data/canvases/*.json`（目录里还有个带下划线的 _backups，忽略）。
fn has_canvases(home: &Path) -> bool {
    let dir = home.join("data").join("canvases");
    let Ok(entries) = std::fs::read_dir(dir) else {
        return false;
    };
    entries
        .flatten()
        .any(|e| e.file_type().map(|t| t.is_file()).unwrap_or(false)
            && e.file_name().to_string_lossy().ends_with(".json"))
}

// ---------------------------------------------------------------- 数据根指针

/// 指针文件的绝对路径（`%APPDATA%\<identifier>\data-dir.txt`）。
pub fn pointer_path(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join(POINTER_FILE))
}

/// 读指针。文件不存在、读不出来、内容是空 → `None`（当作「没设置过」）。
pub fn read_pointer(app: &AppHandle) -> Option<PathBuf> {
    let path = pointer_path(app)?;
    let bytes = std::fs::read(&path).ok()?;
    let text = decode_text(&bytes)?;
    // 安装器写完可能留一个 CRLF；有的编辑器会存成带引号的路径。
    let text = text.trim().trim_matches('"').trim();
    if text.is_empty() {
        return None;
    }
    Some(PathBuf::from(text))
}

/// 写指针。**UTF-16LE 带 BOM**：安装器（NSIS `FileWriteUTF16LE`）与壳必须写同一种
/// 编码，否则重装时安装器会把壳写的 UTF-8 读成乱码，把默认值当用户选择。
/// 先写临时文件再 rename：中途断电/被杀不会留下半行路径 —— 那会让下次启动拿到
/// 一个错误目录。
pub fn write_pointer(app: &AppHandle, dir: &Path) -> Result<PathBuf, String> {
    let path = pointer_path(app).ok_or_else(|| "取配置目录失败".to_string())?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建配置目录失败: {e}"))?;
    }
    let mut bytes: Vec<u8> = vec![0xFF, 0xFE];
    for unit in dir.display().to_string().encode_utf16() {
        bytes.extend_from_slice(&unit.to_le_bytes());
    }
    let tmp = path.with_extension("txt.tmp");
    std::fs::write(&tmp, &bytes).map_err(|e| format!("写指针失败: {e}"))?;
    std::fs::rename(&tmp, &path).map_err(|e| {
        let _ = std::fs::remove_file(&tmp);
        format!("替换指针文件失败: {e}")
    })?;
    Ok(path)
}

/// 同时认 UTF-16LE（NSIS `FileWriteUTF16LE`，带 BOM）与 UTF-8（壳自己写的）。
/// 都认不出来时按 UTF-8 有损解码 —— 宁可得到一个带 � 的路径让人看见，
/// 也不要静默退化成「没设置过」。
fn decode_text(bytes: &[u8]) -> Option<String> {
    if bytes.starts_with(&[0xFF, 0xFE]) {
        let body = &bytes[2..];
        let units: Vec<u16> = body
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        return Some(String::from_utf16_lossy(&units));
    }
    if bytes.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return Some(String::from_utf8_lossy(&bytes[3..]).into_owned());
    }
    if bytes.is_empty() {
        return None;
    }
    Some(String::from_utf8_lossy(bytes).into_owned())
}

