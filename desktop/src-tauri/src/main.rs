// 阻止 Windows 额外弹出控制台窗口（release 构建生效）
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    campus_desktop_lib::run();
}
