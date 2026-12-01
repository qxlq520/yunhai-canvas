// 发布构建走 Windows 子系统，不弹控制台窗口；debug 保留控制台方便看后端日志。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    yunhai_canvas_desktop_lib::run();
}
