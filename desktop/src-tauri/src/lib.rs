//! 桌面壳入口：只负责装配窗口与后端进程，不含任何业务逻辑。
//!
//! 加载策略（见规划 §3 D2）：
//!   1. 窗口先用内嵌的 loading 页打开（`build.frontendDist`）；
//!   2. 后台线程找后端：已在跑就复用，否则拉起子进程（挂 Job Object）；
//!   3. 端口通了再 `navigate` 到 `http://127.0.0.1:<port>`。
//! 之所以不用自定义协议加载前端，是因为后端 `app/main.py` 的 Host 闸只放行回环名，
//! `tauri://localhost` 会被判 421。
//!
//! 窗口在代码里创建（而不是 tauri.conf.json）是为了挂 `initialization_script`：
//! bridge 需要在每次页面加载前注入，配置声明式的窗口没有这个入口。

mod backend;
mod commands;
mod home;
mod path_policy;
mod shortcut;
mod window_size;
mod window_state;

use std::path::PathBuf;
use tauri::plugin::Builder as PluginBuilder;
use tauri::{LogicalSize, Manager, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use url::Url;

use path_policy::PathPolicy;

/// 注入到每个页面的桥接层（浏览器里自动退化为空操作）。
const BRIDGE_JS: &str = include_str!("../../bridge/desktop-bridge.js");

pub fn run() {
    tauri::Builder::default()
        // 单实例插件必须最先注册：第二次启动只聚焦已有窗口，不会拉起第二套后端。
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.unminimize();
                let _ = win.set_focus();
            }
        }))
        // 原生文件对话框：「另存为」「选文件」都走它。
        .plugin(tauri_plugin_dialog::init())
        // 自动更新：查版本、下载整包、交给 NSIS 安装器。签名校验由插件完成，
        // 公钥写死在 tauri.conf.json 的 plugins.updater.pubkey —— 换密钥必须发新版。
        .plugin(tauri_plugin_updater::Builder::new().build())
        // 壳自己的命令做成内联插件，才能在 capability 里用 `desktop:default` 授权
        // （Tauri 2 对远程来源强制校验 ACL，自定义命令不登记就一律拒绝）。
        .plugin(
            PluginBuilder::<tauri::Wry>::new("desktop")
                .invoke_handler(tauri::generate_handler![
                    commands::desktop_info,
                    commands::desktop_ping,
                    commands::desktop_set_home,
                    commands::desktop_restart,
                    commands::desktop_window_size,
                    commands::reveal_path,
                    commands::pick_files,
                    commands::save_text_as,
                    commands::open_external,
                    commands::check_update,
                    commands::install_update,
                ])
                .build(),
        )
        .manage(commands::Shell::default())
        .setup(|app| {
            // 新窗回调要一个能跨线程持有的句柄，先克隆出来再交给闭包。
            let new_window_app = app.handle().clone();
            let win = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("云海 · 画布")
                // 首窗默认 1280×800：1440×900 在 1080p 屏上占掉 94% 高，一开窗就贴边，
                // 用户第一反应是「太大了」。具体开多大由设置里的「应用窗口大小」决定，
                // 这里只是没选过时的地板。
                .inner_size(1280.0, 800.0)
                .min_inner_size(1024.0, 700.0)
                .center()
                // 拖文件进画布必须走 HTML5 拖放：Tauri 在 Windows 上默认接管 WebView2 的
                // 拖放处理器（用它自己的 DragDropEvent），接管期间页面收不到 dragover/drop，
                // 网页版能用的「拖素材进画布」在桌面版就完全没反应。壳自己不用 DragDropEvent，
                // 关掉即可把拖放还给页面。
                .disable_drag_drop_handler()
                // Windows/Linux 上 WebView2 默认拒绝 navigator.clipboard，前端 29 处「复制」
                // （提示词、路径、日志）会静默抛 NotAllowedError。桌面版加载的是本机
                // 127.0.0.1 页面，放行剪贴板不越权。
                .enable_clipboard_access()
                .initialization_script(BRIDGE_JS)
                .on_page_load(on_page_load_hook)
                // `target="_blank"` / `window.open` 必须在这里接住。wry 在没设
                // 处理器时对 WebView2 的 NewWindowRequested 直接 `SetHandled(true)`
                // ——请求被吞掉，既不弹窗也不转浏览器，「添加厂商 → 前往厂商控制台」
                // 就是这么变成点了没反应的（跟默认浏览器关联无关）。
                // 分两种：同源（页面自己的路由）在当前窗打开；外链交系统浏览器。
                .on_new_window(move |url, _features| {
                    route_new_window(&new_window_app, url);
                    tauri::webview::NewWindowResponse::Deny
                })
                .build()?;

            // 开窗顺序：用户显式选过大小 → 默认档（只生效一次）→ 上次关窗的样子
            // → 按屏幕收敛。
            // 选过的档位必须压过「上次拖拽」：用户明明点了「紧凑 1280×720」，
            // 下次打开却还是上次拖大的窗口，那设置就等于没保存。
            //
            // 中间那一步是给老用户的：0.2.30 之前没有这个设置，window-state.json
            // 里记着当时拖出来的大小（现场 2022×1319），只改 inner_size 根本看不到
            // 效果。第一次跑到本版本时按默认档开一次并写下标记，之后拖拽记忆照常。
            if let Some(prefs) = window_size::load(app.handle()) {
                let (w, h) = window_size::apply(&win, prefs.width, prefs.height);
                eprintln!(
                    "[desktop] 按设置开窗 {}×{}（偏好 {}×{} {}）",
                    w, h, prefs.width, prefs.height, prefs.ratio
                );
            } else if !window_size::default_applied(app.handle()) {
                let (w, h) = window_size::apply(
                    &win,
                    window_size::DEFAULT_W,
                    window_size::DEFAULT_H,
                );
                window_size::mark_default_applied(app.handle());
                eprintln!(
                    "[desktop] 首次按默认档开窗 {}×{}（旧的 window-state 不再沿用）",
                    w, h
                );
            } else if !window_state::restore(&win) {
                fit_to_monitor(&win);
            }

            // 安装器建桌面/开始菜单图标会被安全软件静默拦掉（详见 shortcut.rs）。
            // 放到独立线程：COM 调用与文件写入都不该挡住首屏。
            let sc = app.handle().clone();
            std::thread::spawn(move || shortcut::ensure_once(&sc));

            // 关窗前落盘，比监听 Destroyed 可靠（Destroyed 时已取不到窗口几何）。
            let closing = win.clone();
            win.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { .. } = event {
                    window_state::save(&closing);
                }
            });

            let handle = app.handle().clone();
            std::thread::spawn(move || {
                let cfg = backend::DesktopConfig::load();

                let home = match home::resolve(&handle, &cfg) {
                    Ok(home) => home,
                    Err(err) => {
                        eprintln!("[desktop] 数据根解析失败: {err}");
                        return;
                    }
                };
                eprintln!(
                    "[desktop] 数据根: {}（来源 {}）",
                    home.path.display(),
                    home.source
                );

                let base = match backend::prepare(&handle, &cfg, &home.path) {
                    Ok(url) => url,
                    Err(err) => {
                        eprintln!("[desktop] {err}");
                        eprintln!(
                            "[desktop] loading 页会保留，{} 秒后提示用户手动启动后端",
                            cfg.hint_secs()
                        );
                        return;
                    }
                };

                handle.state::<commands::Shell>().set(commands::Runtime {
                    backend_url: base.clone(),
                    home: home.path.clone(),
                    home_source: home.source.to_string(),
                    policy: PathPolicy::new(allowed_roots(&handle, &home.path)),
                });

                match Url::parse(&base) {
                    Ok(url) => {
                        if let Some(win) = handle.get_webview_window("main") {
                            // 导航失败时保留 loading 页，用户至少能看到提示，不会白屏。
                            if let Err(err) = win.navigate(url) {
                                eprintln!("[desktop] 导航到后端失败: {err}");
                            }
                        }
                    }
                    Err(err) => eprintln!("[desktop] 地址不合法: {err}"),
                }
            });
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("桌面壳启动失败");
}

/// 开发自检钩子：`LIBTVS_DESKTOP_SELFTEST=1` 时，画布页加载完就跑一次 revealPath，
/// 用来验证「远程源 → bridge → 插件命令 → 路径白名单 → 资源管理器」整条链路。
/// 发布版这里是空函数，不留任何测试路径。
fn on_page_load_hook(win: tauri::WebviewWindow, payload: tauri::webview::PageLoadPayload<'_>) {
    #[cfg(debug_assertions)]
    {
        use std::sync::atomic::{AtomicBool, Ordering};
        use tauri::Manager;

        static FIRED: AtomicBool = AtomicBool::new(false);

        if std::env::var("LIBTVS_DESKTOP_SELFTEST").is_err() {
            return;
        }
        if payload.event() != tauri::webview::PageLoadEvent::Finished {
            return;
        }
        // 加载页也会触发一次，那时 Runtime 还没填，跳过并允许下次重试。
        let Some(runtime) = win.app_handle().state::<commands::Shell>().snapshot() else {
            return;
        };
        if FIRED.swap(true, Ordering::SeqCst) {
            return;
        }

        let arg = serde_json::to_string(&runtime.home.display().to_string())
            .unwrap_or_else(|_| "\"\"".to_string());
        let js = format!(
            "window.__TINGYIN_CANVAS_DESKTOP__ && window.__TINGYIN_CANVAS_DESKTOP__.revealPath({arg}).catch(function(){{}});"
        );
        eprintln!("[desktop] 自检：通过 bridge 调用 revealPath");
        if let Err(err) = win.eval(&js) {
            eprintln!("[desktop] 自检 eval 失败: {err}");
        }
    }

    #[cfg(not(debug_assertions))]
    {
        let _ = (win, payload);
    }
}

/// 允许页面按路径操作的根目录：数据根、应用自己的配置目录，开发期再加工程根。
fn allowed_roots(handle: &tauri::AppHandle, home: &std::path::Path) -> Vec<PathBuf> {
    let mut roots = vec![home.to_path_buf()];
    if let Ok(dir) = handle.path().app_local_data_dir() {
        roots.push(dir);
    }
    if let Ok(dir) = handle.path().app_config_dir() {
        roots.push(dir);
    }
    #[cfg(debug_assertions)]
    if let Some(root) = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(|p| p.parent())
    {
        roots.push(root.to_path_buf());
    }
    roots
}

/// 首窗尺寸按显示器工作区收敛：竖屏、缩放 150%、小笔记本上不让窗口超出屏幕。
/// 只在高/宽超出时收缩，不主动放大，保留默认设计尺寸。
///
/// 收敛口径放在 `window_size::clamp`，与设置页选档位共用同一套余量——
/// 两处各写一遍的话，会出现「设置里 1280×720 开出来是 1280×720，默认开出来
/// 却是别的数」这种对不上的情况。
fn fit_to_monitor(win: &tauri::WebviewWindow) {
    let Some((cur_w, cur_h)) = window_size::current(win) else {
        return;
    };
    let (w, h) = window_size::clamp(win, cur_w as f64, cur_h as f64);
    if (w - cur_w as f64).abs() < 1.0 && (h - cur_h as f64).abs() < 1.0 {
        return;
    }
    if let Err(err) = win.set_size(LogicalSize::new(w, h)) {
        eprintln!("[desktop] 窗口尺寸收敛失败: {err}");
        return;
    }
    let _ = win.center();
    eprintln!(
        "[desktop] 窗口 {cur_w}×{cur_h} 超出屏幕，收缩到 {:.0}×{:.0}",
        w, h
    );
}

/// 新窗请求的路由：本产品是单窗（没有标签页），所以只做两件事。
///
/// - **同源**（`/model-providers`、`/asset-manager.html#asset=...` 这类页面自己的
///   路由）→ 当前窗打开。用户点的是「去某页」，不是「再开一个应用」。
/// - **外链**（厂商控制台、文档）→ 系统默认浏览器。webview 里直接跳会把应用窗口
///   顶掉，而且没有地址栏，用户回不来。
///
/// 之所以要在这里接：WebView2 的 NewWindowRequested 在没有处理器时被 wry 直接
/// `SetHandled(true)` 吞掉，页面写着 `target="_blank"` 的链接点了完全没有反应。
///
/// 另一个必须知道的限制：这个回调跑在 WebView2 的 NewWindowRequested 延迟里，
/// 直接 `navigate` 属于重入（WebView2 会卡在 deferral 上），所以同源那支排到
/// 主线程队列末尾再跳，等回调返回、deferral 完成后才执行。
fn route_new_window(app: &tauri::AppHandle, url: Url) {
    // `file:` / `javascript:` / `about:` 一律不开：壳不是浏览器，没有第二层防护。
    if !matches!(url.scheme(), "http" | "https") {
        eprintln!("[desktop] 忽略新窗请求（非 http/https）：{url}");
        return;
    }
    let Some(win) = app.get_webview_window("main") else {
        eprintln!("[desktop] 新窗请求到达时主窗已不在：{url}");
        return;
    };
    let internal = win
        .url()
        .map(|cur| same_origin(&cur, &url))
        .unwrap_or(false);
    if internal {
        eprintln!("[desktop] 同源新窗改为当前窗打开：{url}");
        let target = url.clone();
        let win2 = win.clone();
        if let Err(err) = win.run_on_main_thread(move || {
            if let Err(err) = win2.navigate(target) {
                eprintln!("[desktop] 同源跳转失败: {err}");
            }
        }) {
            eprintln!("[desktop] 同源跳转派发失败: {err}");
        }
        return;
    }
    eprintln!("[desktop] 外链交给系统浏览器：{url}");
    if let Err(err) = commands::open_external_url(url.as_str()) {
        eprintln!("[desktop] 打开外链失败: {err}");
    }
}

/// 只比「协议 + 主机 + 端口」。路径与查询不参与；端口不同就是另一个后端
/// （开发期 3200/3201 同时活着，不能被当成同一个站）。
fn same_origin(a: &Url, b: &Url) -> bool {
    a.scheme() == b.scheme()
        && a.host_str() == b.host_str()
        && a.port_or_known_default() == b.port_or_known_default()
}

#[cfg(test)]
mod tests {
    use super::same_origin;
    use url::Url;

    /// 同源判定是「在应用里打开」和「交给浏览器」唯一的分界线，判错了不是
    /// 把应用页甩进浏览器，就是把外链当内部路由——两边都得有反例兜着。
    #[test]
    fn same_origin_compares_scheme_host_port_only() {
        let app = Url::parse("http://127.0.0.1:3200/canvas").unwrap();
        let same = |s: &str| same_origin(&app, &Url::parse(s).unwrap());

        assert!(same("http://127.0.0.1:3200/settings"));
        assert!(same("http://127.0.0.1:3200/asset-manager.html#asset=abc"));
        // 端口不同就是另一个后端：开发期 3200 / 3201 会同时活着
        assert!(!same("http://127.0.0.1:3201/settings"));
        // 外链
        assert!(!same("https://api.example.com/"));
        // 同名主机但换了协议也不算同源
        assert!(!same("https://127.0.0.1:3200/"));
    }
}
