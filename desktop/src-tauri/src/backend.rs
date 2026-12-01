//! 后端进程管理：配置解析、端口探测、启动子进程、整棵树回收。
//!
//! 设计约束（见规划 §3 D3/D4）：
//!   - 端口/地址只在 desktop.config.json 里，编译期嵌入，运行时不会有「配置文件丢了」；
//!   - 已有后端在跑就复用，不重复拉起（避免两个进程写同一个 SIMPLE_HOME）；
//!   - 子进程挂进 Job Object（KILL_ON_JOB_CLOSE），壳退出/崩溃时整棵树一起结束，
//!     包括 Python 派生的 ffmpeg。

use serde::Deserialize;
use std::fs::File;
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};

const CONFIG_JSON: &str = include_str!("../../desktop.config.json");

/// 编译期嵌入，路径相对本文件（src/ -> src-tauri/ -> desktop/）。
#[derive(Debug, Deserialize)]
pub struct DesktopConfig {
    pub backend: Backend,
    #[serde(default)]
    pub window: WindowConfig,
    #[serde(default)]
    pub home: HomeConfig,
}

/// 数据根策略（详见 home.rs）。
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HomeConfig {
    /// 首次启动发现旧数据根时直接复用，而不是建一份空目录。
    #[serde(default = "default_true")]
    pub reuse_legacy: bool,
    /// 额外的旧数据根候选（绝对路径，支持 ~ 与 %VAR%）。
    #[serde(default)]
    pub legacy_candidates: Vec<String>,
}

impl Default for HomeConfig {
    fn default() -> Self {
        Self {
            reuse_legacy: true,
            legacy_candidates: Vec::new(),
        }
    }
}

/// 注意 rename_all：JSON 是 camelCase，结构体是 snake_case，缺了它配置会被静默忽略。
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Backend {
    pub host: String,
    pub port: u16,
    /// 配置端口被占用时向后顺延多少个号。固定窗口（而不是系统随机分配）是为了让
    /// 端口在重启、升级、开关机之后仍然停在同一个小范围里 —— MCP 客户端里写死的
    /// `http://127.0.0.1:<port>/api/mcp` 才不会下次就连不上。
    #[serde(default = "default_span")]
    pub port_span: u16,
    #[serde(default = "default_timeout")]
    pub ready_timeout_secs: u64,
    #[serde(default = "default_poll")]
    pub ready_poll_millis: u64,
    /// 关掉后壳只等现成后端，不自己拉起（调试用）。
    #[serde(default = "default_true")]
    pub auto_start: bool,
    /// 数据根覆盖：填绝对路径就用它代替 %LOCALAPPDATA%，用来拿真实工程数据做验证。
    #[serde(default)]
    pub home_override: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct WindowConfig {
    #[serde(default)]
    pub loading_timeout_hint_secs: u64,
}

fn default_timeout() -> u64 {
    40
}

/// 端口顺延窗口的默认宽度（0.1 版起 10 个号足够：一台机器正常只跑一个实例）。
fn default_span() -> u16 {
    10
}

fn default_poll() -> u64 {
    250
}

fn default_true() -> bool {
    true
}

impl DesktopConfig {
    pub fn load() -> Self {
        let cfg: Self = serde_json::from_str(CONFIG_JSON).expect("desktop.config.json 解析失败");
        eprintln!(
            "[desktop] 配置: {}:{} autoStart={} timeout={}s",
            cfg.backend.host, cfg.backend.port, cfg.backend.auto_start, cfg.backend.ready_timeout_secs
        );
        cfg
    }

    fn timeout(&self) -> Duration {
        Duration::from_secs(self.backend.ready_timeout_secs.max(1))
    }

    fn poll(&self) -> Duration {
        Duration::from_millis(self.backend.ready_poll_millis.max(50))
    }

    /// 地址解析优先级：环境变量 > desktop.config.json。
    fn addr(&self, port_override: Option<u16>) -> Result<SocketAddr, String> {
        if let Ok(url) = std::env::var("LIBTVS_BACKEND_URL") {
            let url = url.trim();
            if let Some(rest) = url.strip_prefix("http://") {
                // 只取 host:port 部分用于探测
                let hostport = rest.split('/').next().unwrap_or(rest);
                if let Ok(addr) = hostport.parse() {
                    return Ok(addr);
                }
            }
        }
        let host = std::env::var("LIBTVS_BACKEND_HOST").unwrap_or_else(|_| self.backend.host.clone());
        let port = port_override
            .or_else(|| std::env::var("LIBTVS_BACKEND_PORT").ok().and_then(|v| v.trim().parse().ok()))
            .unwrap_or(self.backend.port);
        format!("{host}:{port}")
            .parse()
            .map_err(|_| format!("后端地址无法解析：{host}:{port}，检查 desktop.config.json"))
    }

    fn url_for(&self, addr: SocketAddr) -> String {
        if let Ok(url) = std::env::var("LIBTVS_BACKEND_URL") {
            let url = url.trim();
            if !url.is_empty() {
                return url.trim_end_matches('/').to_string();
            }
        }
        format!("http://{}:{}", addr.ip(), addr.port())
    }

    pub fn hint_secs(&self) -> u64 {
        self.window.loading_timeout_hint_secs.max(1)
    }
}

/// 确保有一个可用的后端，返回要加载的 base URL。
///
/// 顺序：现成端口能连 → 直接复用；否则在 autoStart 打开时自己拉起。
/// `home` 由 home.rs 解析后传进来，这里只负责建目录、注入环境变量。
pub fn prepare(app: &AppHandle, cfg: &DesktopConfig, home: &Path) -> Result<String, String> {
    let configured = cfg.addr(None)?;
    if port_open(configured) {
        // 「端口能连」不等于「这是我的后端」。用户自己 `python run.py` 起的开发服务、
        // 另一个安装目录的实例、甚至任何占着 3200 的程序都会让这条成立。0.2.7 及更早
        // 只看端口，于是桌面版窗口加载的是别人的页面：数据目录、画布数、素材数全来自
        // 那个程序的数据根，用户看到的现象就是「换了安装目录，数据目录还是旧的」。
        match probe_instance(configured) {
            Some(inst) if inst.desktop && same_home(&inst.home, home) => {
                eprintln!(
                    "[desktop] 复用已在运行的后端: {configured}（数据根 {}）",
                    inst.home.display()
                );
                record_port(home, configured.port());
                return Ok(cfg.url_for(configured));
            }
            Some(inst) => eprintln!(
                "[desktop] {configured} 上的服务不是本实例（数据根 {}，desktop={}），不复用",
                inst.home.display(),
                inst.desktop
            ),
            None => eprintln!("[desktop] {configured} 被非本程序的进程占用（/api/home 探测失败），不复用"),
        }
    }

    if !cfg.backend.auto_start {
        return Err(format!(
            "{configured} 没有后端在监听，且 autoStart 已关闭（desktop.config.json）"
        ));
    }

    let port = pick_port(cfg, user_port(home))?;
    let addr: SocketAddr = format!("{}:{port}", cfg.backend.host)
        .parse()
        .map_err(|_| "端口拼装失败".to_string())?;

    let (program, mut args) = resolve_command(app, home)?;
    let home = home.to_path_buf();
    std::fs::create_dir_all(&home).map_err(|e| format!("创建数据目录失败: {e}"))?;
    let log_dir = home.join("logs");
    std::fs::create_dir_all(&log_dir).map_err(|e| format!("创建日志目录失败: {e}"))?;

    args.push("--no-browser".into());
    args.push("--port".into());
    args.push(port.to_string());

    let mut cmd = Command::new(&program);
    cmd.args(&args)
        .env("SIMPLE_PORT", port.to_string())
        .env("SIMPLE_HOME", &home)
        .env("LIBTVS_DESKTOP", "1")
        // 后端 stdout 直接重定向到日志文件，不指定编码时 Windows 会按本地代码页写，
        // 中文在日志里全是乱码。固定 UTF-8，排障时才能读。
        .env("PYTHONIOENCODING", "utf-8")
        .current_dir(work_dir(&program))
        .creation_flags_no_window();

    // 后端日志落盘，发布版没有控制台也能排查。
    match File::create(log_dir.join("desktop-backend.log")) {
        Ok(f) => {
            let f2 = f.try_clone().map_err(|e| format!("复制日志句柄失败: {e}"))?;
            cmd.stdout(Stdio::from(f)).stderr(Stdio::from(f2));
        }
        Err(err) => eprintln!("[desktop] 日志文件打不开，输出改为丢弃: {err}"),
    }

    eprintln!(
        "[desktop] 启动后端: {} {} (port={port}, home={})",
        program.display(),
        args.join(" "),
        home.display()
    );

    let child = cmd.spawn().map_err(|e| {
        format!(
            "启动后端失败: {e}\n  程序: {}\n  提示: 确认 .venv 与 run.py 存在，或设置 LIBTVS_BACKEND_EXE",
            program.display()
        )
    })?;
    let pid = child.id();
    assign_to_job(pid)?;
    // 句柄交给 Job Object 管，这里不再 join；子进程退出由系统回收。
    std::mem::forget(child);

    connect_ready(addr, cfg.timeout(), cfg.poll())?;
    record_port(&home, port);
    eprintln!("[desktop] 后端就绪（pid={pid}, port={port}）");
    Ok(cfg.url_for(addr))
}

/// 决定用哪个程序当后端：
///   1. `LIBTVS_BACKEND_EXE`（测试/自定义）
///   2. 数据根里的 `backend/…exe`（可替换：只换业务代码，不动安装包）
///   3. 打包后的 `resources/backend/…exe`（M3）
///   4. debug 构建回落到工程根的 `.venv/Scripts/python.exe run.py`
///
/// 数据根排在安装目录前面，是为了让「更新业务代码」不必重装：把新冻结的后端目录
/// 解到 `<数据根>/backend/` 就生效，安装包只在壳自身变化时才需要。该目录属于当前
/// 用户，权限与安装目录同级，不构成提权面。
fn resolve_command(app: &AppHandle, home: &Path) -> Result<(PathBuf, Vec<String>), String> {
    if let Ok(exe) = std::env::var("LIBTVS_BACKEND_EXE") {
        let path = PathBuf::from(exe);
        if path.exists() {
            return Ok((path, Vec::new()));
        }
        return Err(format!("LIBTVS_BACKEND_EXE 指向的文件不存在: {}", path.display()));
    }

    for rel in ["backend/yunhai-canvas-backend.exe", "backend/yunhai-canvas-backend/yunhai-canvas-backend.exe"] {
        let candidate = home.join(rel);
        if candidate.is_file() {
            return Ok((candidate, Vec::new()));
        }
    }

    if let Ok(resource_dir) = app.path().resource_dir() {
        // tauri.conf 里 resources 的映射方式不同，落地路径可能是这几种之一，
        // 全部试一遍比赌某一种更省事。
        for rel in [
            "backend/yunhai-canvas-backend.exe",
            "resources/backend/yunhai-canvas-backend.exe",
            "backend/yunhai-canvas-backend/yunhai-canvas-backend.exe",
        ] {
            let candidate = resource_dir.join(rel);
            if candidate.is_file() {
                return Ok((candidate, Vec::new()));
            }
        }
        eprintln!(
            "[desktop] resources 目录里没找到后端 exe（{}），继续找开发版回退",
            resource_dir.display()
        );
    }

    #[cfg(debug_assertions)]
    if let Some(found) = dev_launcher() {
        return Ok(found);
    }

    Err("找不到后端程序：发布版应带 resources/backend，开发版需要工程根的 .venv 与 run.py".into())
}

#[cfg(debug_assertions)]
fn dev_launcher() -> Option<(PathBuf, Vec<String>)> {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()?
        .parent()?
        .to_path_buf();
    let python = root.join(".venv").join("Scripts").join("python.exe");
    let script = root.join("run.py");
    if python.exists() && script.exists() {
        return Some((python, vec![script.to_string_lossy().into_owned()]));
    }
    None
}

/// Python 进程的工作目录应该是工程根，否则相对路径资源会找不到。
fn work_dir(program: &PathBuf) -> PathBuf {
    #[cfg(debug_assertions)]
    {
        if let Some(root) = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .and_then(|p| p.parent())
        {
            return root.to_path_buf();
        }
    }
    program
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."))
}

fn port_open(addr: SocketAddr) -> bool {
    TcpStream::connect_timeout(&addr, Duration::from_millis(400)).is_ok()
}

/// 正在监听的那个后端是谁：数据根 + 是不是冻结后端（`python run.py` 起的没有
/// `LIBTVS_DESKTOP=1`，`desktop` 会是 false）。
struct Instance {
    home: PathBuf,
    desktop: bool,
}

/// 用 `/api/home` 验身份。连不上、不是 HTTP、返回体里没有 `home` 字段 → `None`。
///
/// 手写 HTTP 而不是加依赖：只需要一个 GET，多加一个 HTTP 客户端 crate 只为这一处
/// 不划算（R5 的依赖白名单也一样适用在壳这一侧）。
fn probe_instance(addr: SocketAddr) -> Option<Instance> {
    use std::io::{Read, Write};

    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(400)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(800)));
    let request = format!(
        "GET /api/home HTTP/1.1\r\nHost: {addr}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).ok()?;

    // 响应体只有一两百字节；64 KiB 上限既够用，也防止对面不回 EOF 时一直读。
    let mut buf: Vec<u8> = Vec::new();
    let _ = stream.take(64 * 1024).read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf);
    let body = text.split_once("\r\n\r\n").map(|(_, b)| b).unwrap_or(&text);
    let start = body.find('{')?;

    // 只消费第一个 JSON 值：chunked 编码末尾的 `0\r\n\r\n` 不会被当成语法错误。
    let mut de = serde_json::Deserializer::from_str(&body[start..]);
    let value = serde_json::Value::deserialize(&mut de).ok()?;
    let home = value.get("home")?.as_str()?.trim();
    if home.is_empty() {
        return None;
    }
    let desktop = value
        .get("desktop")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    Some(Instance {
        home: PathBuf::from(home),
        desktop,
    })
}

/// Windows 路径比较：大小写不敏感、`/` 与 `\` 等价、尾斜杠无关。
fn normalize_path(path: &Path) -> String {
    let mut text = path.display().to_string().replace('/', "\\");
    while text.len() > 3 && text.ends_with('\\') {
        text.pop();
    }
    text.to_lowercase()
}

/// 两个数据根是不是同一个目录。能 canonicalize 就用真实路径（防 `~`、`..`、
/// 大小写差异），做不到（目录还没建）就按字符串规范化比。
fn same_home(a: &Path, b: &Path) -> bool {
    let canon = |p: &Path| {
        std::fs::canonicalize(p)
            .map(|real| normalize_path(&real))
            .unwrap_or_else(|_| normalize_path(p))
    };
    canon(a) == canon(b)
}

/// 让系统分配一个空闲端口：先 bind 0 拿到号再释放，交给后端去监听。
fn free_port(cfg: &DesktopConfig) -> Result<u16, String> {
    let bind_addr = format!("{}:0", cfg.backend.host);
    let listener = TcpListener::bind(&bind_addr).map_err(|e| format!("找不到空闲端口: {e}"))?;
    let port = listener.local_addr().map_err(|e| format!("读取端口失败: {e}"))?.port();
    drop(listener);
    Ok(port)
}

/// 选端口：**配置端口优先，占用则在固定窗口内顺延，全占才退回系统分配**。
///
/// 为什么不是直接 `bind(0)`：那样每次冷启动都是新号，用户配在 MCP 客户端里的
/// `http://127.0.0.1:<port>/api/mcp` 重启一次就失效 —— 而 MCP 地址是手工粘进
/// Claude / Cursor 配置的，没人会天天去改。顺延窗口保证了「同一台机器上端口
/// 只会在这 10 个号里挑一个」，且常态就是 3200。
fn pick_port(cfg: &DesktopConfig, base_override: Option<u16>) -> Result<u16, String> {
    let host = cfg.backend.host.as_str();
    let base = base_override.unwrap_or(cfg.backend.port);
    if base != cfg.backend.port {
        eprintln!("[desktop] 设置里保存的监听端口是 {base}（配置默认 {}），按它起", cfg.backend.port);
    }
    let span = cfg.backend.port_span.max(1);

    for offset in 0..span {
        let candidate = base.saturating_add(offset);
        if candidate == 0 {
            continue;
        }
        let addr = format!("{host}:{candidate}");
        // 端口空闲：bind 成功即视为可用，立刻释放交给后端。
        if let Ok(listener) = TcpListener::bind(&addr) {
            drop(listener);
            if offset > 0 {
                eprintln!("[desktop] {base} 被占用，顺延到 {candidate}（仍属固定窗口 {base}..={}）", base.saturating_add(span - 1));
            }
            return Ok(candidate);
        }
    }

    // 窗口内全占：系统分配能保证起得来，但端口会变，必须让人看见。
    let port = free_port(cfg)?;
    eprintln!(
        "[desktop] 警告：{base}..={} 全部被占用，改用系统分配端口 {port}；\
         MCP 配置里的地址需要同步改成 http://{}:{port}/api/mcp",
        base.saturating_add(span - 1),
        cfg.backend.host
    );
    Ok(port)
}

/// 读 `<home>/data/network.json` 里的 port：用户在「设置 → 常规 → 服务监听」里
/// 改的监听端口。
///
/// 为什么桌面壳也要读：`prepare()` 会给后端注入 `SIMPLE_PORT`（它自己挑的号），
/// 而环境变量与命令行 `--port` 都会盖掉后端读到的那份文件。所以壳必须先把用户的
/// 选择当成窗口起点，再顺延 —— 否则「设置里改端口」在桌面版永远不生效。
/// 文件不存在 / 坏 JSON / 端口非法时一律返回 None，退回 desktop.config.json。
fn user_port(home: &Path) -> Option<u16> {
    let raw = std::fs::read_to_string(home.join("data").join("network.json")).ok()?;
    let value: serde_json::Value = serde_json::from_str(&raw).ok()?;
    let port = value.get("port")?.as_u64()?;
    if (1..=u16::MAX as u64).contains(&port) {
        Some(port as u16)
    } else {
        None
    }
}

/// 把实际端口写到数据根，供排障和 MCP 配置核对（写不进去不影响启动）。
fn record_port(home: &Path, port: u16) {
    let dir = home.join("runtime");
    if std::fs::create_dir_all(&dir).is_err() {
        return;
    }
    let _ = std::fs::write(dir.join("port.txt"), format!("{port}\n"));
}

fn connect_ready(addr: SocketAddr, timeout: Duration, poll: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    loop {
        if port_open(addr) {
            return Ok(());
        }
        if Instant::now() >= deadline {
            return Err(format!("{addr} 在 {} 秒内未监听，后端可能启动失败", timeout.as_secs()));
        }
        std::thread::sleep(poll);
    }
}

trait SilentCommand {
    fn creation_flags_no_window(&mut self) -> &mut Self;
}

impl SilentCommand for Command {
    fn creation_flags_no_window(&mut self) -> &mut Self {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            // CREATE_NO_WINDOW：不给后端弹一个黑框控制台。
            self.creation_flags(0x0800_0000);
        }
        self
    }
}

/// 起一个「打开外部程序」的进程（资源管理器、默认浏览器），不等它退出。
/// 这类进程不属于后端进程树，故意不挂 Job Object：用户关掉壳之后
/// 已经打开的文件夹窗口不该跟着消失。
pub(crate) fn spawn_silent(cmd: &mut Command) -> Result<(), String> {
    cmd.creation_flags_no_window()
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("启动外部程序失败: {e}"))
}

/// 把子进程挂进 Job Object，并设置「Job 关闭即终止所有成员」。
/// 句柄故意泄漏：壳进程退出（含崩溃）时系统会关闭它，子进程树随之结束。
#[cfg(windows)]
fn assign_to_job(pid: u32) -> Result<(), String> {
    use std::mem::{size_of, zeroed};
    use windows::core::PCWSTR;
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    unsafe {
        let job = CreateJobObjectW(None, PCWSTR::null()).map_err(|e| format!("创建 Job 失败: {e}"))?;

        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const core::ffi::c_void,
            size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
        .map_err(|e| format!("配置 Job 失败: {e}"))?;

        let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, false, pid)
            .map_err(|e| format!("打开子进程失败: {e}"))?;
        let assigned = AssignProcessToJobObject(job, process);
        let _ = CloseHandle(process);
        assigned.map_err(|e| format!("子进程加入 Job 失败: {e}"))?;

        // HANDLE 没有 Drop 实现，这里只要不主动 CloseHandle 就会一直活到进程退出；
        // 系统在壳进程结束时关闭它，Job 里的子进程树随之终止。
        let _ = job;
        Ok(())
    }
}

#[cfg(not(windows))]
fn assign_to_job(_pid: u32) -> Result<(), String> {
    Ok(())
}
