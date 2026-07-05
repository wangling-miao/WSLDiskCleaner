"""
WSL Disk Cleaner
A small Windows desktop helper for WSL/Docker disk cleanup.

Run on Windows. For VHDX compaction, run as Administrator.
"""
from __future__ import annotations

import ctypes
import os
import platform
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

try:
    import winreg  # type: ignore
except Exception:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore

APP_NAME = "WSL磁盘清理器"
APP_VERSION = "0.1.0"


@dataclass
class WslDistro:
    name: str
    base_path: str | None = None
    vhd_path: str | None = None
    size_gb: float | None = None


class CommandResult:
    def __init__(self, code: int, stdout: str, stderr: str):
        self.code = code
        self.stdout = stdout
        self.stderr = stderr

    @property
    def combined(self) -> str:
        parts = []
        if self.stdout:
            parts.append(self.stdout.rstrip())
        if self.stderr:
            parts.append("[stderr]\n" + self.stderr.rstrip())
        if not parts:
            return ""
        return "\n".join(parts)


def is_windows() -> bool:
    return platform.system().lower() == "windows"


def is_admin() -> bool:
    if not is_windows():
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    """Restart this program with UAC elevation. Returns True when a request was sent."""
    if not is_windows():
        return False
    try:
        if getattr(sys, "frozen", False):
            executable = sys.executable
            params = subprocess.list2cmdline(sys.argv[1:])
        else:
            executable = sys.executable
            script = os.path.abspath(sys.argv[0])
            params = subprocess.list2cmdline([script] + sys.argv[1:])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
        return int(rc) > 32
    except Exception:
        return False


def clean_wsl_output(raw: str) -> str:
    # wsl.exe sometimes emits UTF-16-ish text through console redirection, leaving NUL bytes.
    return raw.replace("\x00", "").replace("\r", "")


def run_command(
    args: list[str],
    timeout: int | None = None,
    cwd: str | None = None,
    shell: bool = False,
) -> CommandResult:
    try:
        cp = subprocess.run(
            args if not shell else " ".join(args),
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            shell=shell,
            encoding="utf-8",
        )
        return CommandResult(cp.returncode, clean_wsl_output(cp.stdout), clean_wsl_output(cp.stderr))
    except subprocess.TimeoutExpired as e:
        stdout = clean_wsl_output(e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))
        stderr = clean_wsl_output(e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or ""))
        return CommandResult(124, stdout, stderr + f"\nCommand timed out after {timeout}s")
    except FileNotFoundError as e:
        return CommandResult(127, "", str(e))
    except Exception as e:
        return CommandResult(1, "", repr(e))


def quote_bash(script: str) -> str:
    return script


def wsl_run(distro: str, script: str, timeout: int | None = None) -> CommandResult:
    return run_command(["wsl", "-d", distro, "-u", "root", "--", "bash", "-lc", quote_bash(script)], timeout=timeout)


def list_wsl_distros_from_cmd() -> list[str]:
    result = run_command(["wsl", "-l", "-q"], timeout=10)
    if result.code != 0:
        return []
    distros: list[str] = []
    for line in result.stdout.splitlines():
        name = line.strip().strip("\ufeff")
        if not name:
            continue
        # Filter occasional localized headers/errors.
        if "Windows" in name or "适用于" in name:
            continue
        distros.append(name)
    return distros


def read_wsl_registry() -> dict[str, tuple[str, str | None]]:
    mapping: dict[str, tuple[str, str | None]] = {}
    if not is_windows() or winreg is None:
        return mapping
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss") as root_key:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root_key, idx)
                    idx += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root_key, sub_name) as sub_key:
                        name = winreg.QueryValueEx(sub_key, "DistributionName")[0]
                        base_path = winreg.QueryValueEx(sub_key, "BasePath")[0]
                        vhd = os.path.join(base_path, "ext4.vhdx")
                        mapping[str(name)] = (str(base_path), vhd if os.path.exists(vhd) else None)
                except OSError:
                    continue
    except OSError:
        pass
    return mapping


def get_vhd_size_gb(path: str | None) -> float | None:
    if not path or not os.path.exists(path):
        return None
    return round(os.path.getsize(path) / (1024 ** 3), 2)


def discover_wsl_distros() -> list[WslDistro]:
    names = list_wsl_distros_from_cmd()
    reg = read_wsl_registry()
    for name in reg:
        if name not in names:
            names.append(name)
    distros: list[WslDistro] = []
    for name in names:
        base, vhd = reg.get(name, (None, None))  # type: ignore[assignment]
        distros.append(WslDistro(name=name, base_path=base, vhd_path=vhd, size_gb=get_vhd_size_gb(vhd)))
    return distros


class Worker:
    def __init__(self, out: queue.Queue[tuple[str, str]]):
        self.out = out

    def log(self, text: str) -> None:
        self.out.put(("log", text))

    def status(self, text: str) -> None:
        self.out.put(("status", text))

    def run(self, name: str, func: Callable[[], None]) -> None:
        def target() -> None:
            self.status(f"正在执行：{name}")
            self.log(f"\n===== {name} =====\n")
            started = time.time()
            try:
                func()
            except Exception as e:
                self.log(f"\n[ERROR] {e!r}\n")
            finally:
                self.log(f"\n===== 完成：{name}，耗时 {time.time() - started:.1f}s =====\n")
                self.status("空闲")
        threading.Thread(target=target, daemon=True).start()


class DiskCleanerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("1060x760")
        self.minsize(920, 620)

        self.queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.worker = Worker(self.queue)
        self.distros: list[WslDistro] = []
        self.selected_distro = tk.StringVar(value="")
        self.admin_var = tk.StringVar(value="管理员权限：是" if is_admin() else "管理员权限：否")
        self.status_var = tk.StringVar(value="空闲")
        self.vhd_info_var = tk.StringVar(value="未检测")

        self._build_ui()
        self.after(100, self._poll_queue)
        self.after(300, self.refresh_wsl)

    def _build_ui(self) -> None:
        top = ttk.Frame(self)
        top.pack(side=tk.TOP, fill=tk.X, padx=10, pady=8)
        ttk.Label(top, text=APP_NAME, font=("Microsoft YaHei UI", 15, "bold")).pack(side=tk.LEFT)
        if not is_admin():
            ttk.Button(top, text="以管理员重启", command=self.restart_admin).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Label(top, text=self.admin_var.get(), foreground=("green" if is_admin() else "red")).pack(side=tk.RIGHT)

        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

        self.local_tab = ttk.Frame(notebook)
        self.log_tab = ttk.Frame(notebook)
        notebook.add(self.local_tab, text="本机 Windows / WSL")
        notebook.add(self.log_tab, text="执行日志")

        self._build_local_tab()
        self._build_log_tab()

        bottom = ttk.Frame(self)
        bottom.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=(0, 8))
        ttk.Label(bottom, textvariable=self.status_var).pack(side=tk.LEFT)
        ttk.Button(bottom, text="清空日志", command=self.clear_log).pack(side=tk.RIGHT)

    def restart_admin(self) -> None:
        ok = relaunch_as_admin()
        if ok:
            self.destroy()
        else:
            messagebox.showerror(APP_NAME, "没有成功请求管理员权限。请右键程序，选择“以管理员身份运行”。")

    def _build_local_tab(self) -> None:
        frame = self.local_tab
        info = ttk.LabelFrame(frame, text="WSL 发行版与 VHDX")
        info.pack(fill=tk.X, padx=10, pady=10)

        row = ttk.Frame(info)
        row.pack(fill=tk.X, padx=8, pady=8)
        ttk.Label(row, text="发行版：").pack(side=tk.LEFT)
        self.distro_combo = ttk.Combobox(row, textvariable=self.selected_distro, state="readonly", width=26)
        self.distro_combo.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(row, text="刷新", command=self.refresh_wsl).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="打开 VHDX 所在目录", command=self.open_vhd_folder).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="查询 sparse 状态", command=self.query_sparse).pack(side=tk.LEFT, padx=4)
        ttk.Label(info, textvariable=self.vhd_info_var, foreground="#333333").pack(anchor="w", padx=8, pady=(0, 8))

        actions = ttk.LabelFrame(frame, text="常用操作")
        actions.pack(fill=tk.X, padx=10, pady=(0, 10))

        grid = ttk.Frame(actions)
        grid.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(grid, text="分析 WSL 占用", command=self.analyze_wsl).grid(row=0, column=0, sticky="ew", padx=4, pady=4)
        ttk.Button(grid, text="安全清理 WSL 缓存", command=self.safe_clean_wsl).grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(grid, text="一键压缩 VHDX（自动执行）", command=self.trim_and_compact).grid(row=0, column=2, sticky="ew", padx=4, pady=4)
        ttk.Button(grid, text="清理 Windows 临时文件", command=self.clean_windows_temp).grid(row=1, column=0, sticky="ew", padx=4, pady=4)
        ttk.Button(grid, text="打开存储设置", command=self.open_storage_settings).grid(row=1, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(grid, text="复制 DiskPart 手动脚本", command=self.generate_diskpart_script).grid(row=1, column=2, sticky="ew", padx=4, pady=4)
        for i in range(3):
            grid.columnconfigure(i, weight=1)

        tips = ttk.LabelFrame(frame, text="安全边界")
        tips.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        text = (
            "• 安全清理不会触碰 /opt/Projects。\n"
            "• 一键压缩会直接调用 diskpart /s 自动执行，不只是生成脚本。\n"
            "• 压缩 VHDX 会关闭所有 WSL 发行版，需要管理员权限。\n"
            "• 不会自动删除 Docker volume，不会删除数据库或对象存储类数据。\n"
            "• 如果你先在 WSL 里删除了大量文件，必须 fstrim + compact 后 Windows C 盘才会明显变大。\n"
        )
        ttk.Label(tips, text=text, justify=tk.LEFT).pack(anchor="w", padx=10, pady=10)

    def _build_log_tab(self) -> None:
        self.log_text = tk.Text(self.log_tab, wrap="none", font=("Consolas", 10))
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.log("WSL磁盘清理器已启动。\n")

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, text = self.queue.get_nowait()
                if kind == "log":
                    self.log(text)
                elif kind == "status":
                    self.status_var.set(text)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def log(self, text: str) -> None:
        self.log_text.insert(tk.END, text)
        self.log_text.see(tk.END)

    def clear_log(self) -> None:
        self.log_text.delete("1.0", tk.END)

    def selected(self) -> WslDistro | None:
        name = self.selected_distro.get().strip()
        for d in self.distros:
            if d.name == name:
                return d
        return None

    def refresh_wsl(self) -> None:
        self.distros = discover_wsl_distros()
        names = [d.name for d in self.distros]
        self.distro_combo["values"] = names
        if names and self.selected_distro.get() not in names:
            self.selected_distro.set(names[0])
        elif not names:
            self.selected_distro.set("")
        self.update_vhd_info()
        self.log("\n[刷新] WSL 发行版：" + (", ".join(names) if names else "未检测到") + "\n")

    def update_vhd_info(self) -> None:
        d = self.selected()
        if not d:
            self.vhd_info_var.set("未检测到 WSL 发行版")
            return
        size = get_vhd_size_gb(d.vhd_path)
        d.size_gb = size
        self.vhd_info_var.set(
            f"BasePath: {d.base_path or '未知'}\nVHDX: {d.vhd_path or '未找到'}\nSize: {size if size is not None else '未知'} GB"
        )

    def open_vhd_folder(self) -> None:
        d = self.selected()
        if not d or not d.vhd_path:
            messagebox.showwarning(APP_NAME, "没有找到 ext4.vhdx。")
            return
        try:
            subprocess.Popen(["explorer", "/select,", d.vhd_path])
        except Exception as e:
            messagebox.showerror(APP_NAME, repr(e))

    def query_sparse(self) -> None:
        d = self.selected()
        if not d or not d.vhd_path:
            messagebox.showwarning(APP_NAME, "没有找到 ext4.vhdx。")
            return

        def task() -> None:
            result = run_command(["fsutil", "sparse", "queryflag", d.vhd_path], timeout=15)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
        self.worker.run("查询 sparse 状态", task)

    def analyze_wsl(self) -> None:
        d = self.selected()
        if not d:
            messagebox.showwarning(APP_NAME, "请选择 WSL 发行版。")
            return
        script = r"""
set +e
echo "===== df -h / ====="
df -h /
echo
echo "===== top / ====="
du -xhd1 / 2>/dev/null | sort -h
echo
echo "===== /root ====="
du -xhd1 /root 2>/dev/null | sort -h
echo
echo "===== /var ====="
du -xhd1 /var 2>/dev/null | sort -h
echo
echo "===== /opt, excluding nothing, read-only report ====="
du -xhd1 /opt 2>/dev/null | sort -h
echo
echo "===== Docker df ====="
if command -v docker >/dev/null 2>&1; then docker system df -v; else echo "docker not found"; fi
"""

        def task() -> None:
            result = wsl_run(d.name, script, timeout=180)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
        self.worker.run(f"分析 WSL 占用：{d.name}", task)

    def safe_clean_wsl(self) -> None:
        d = self.selected()
        if not d:
            messagebox.showwarning(APP_NAME, "请选择 WSL 发行版。")
            return
        ok = messagebox.askyesno(
            APP_NAME,
            "将清理 WSL 内的开发缓存和临时文件。\n\n不会触碰 /opt/Projects，不会删除 Docker volume，不会删除数据库数据。\n\n继续吗？",
        )
        if not ok:
            return
        script = r"""
set +e
echo "===== before ====="
df -h /

echo "===== apt clean ====="
apt clean 2>/dev/null || true

echo "===== journal vacuum ====="
journalctl --vacuum-size=200M 2>/dev/null || true

echo "===== temp files ====="
rm -rf /tmp/* /var/tmp/* 2>/dev/null || true

echo "===== root caches ====="
rm -rf /root/.cache/uv /root/.cache/trivy /root/.cache/go-build /root/.cache/pip 2>/dev/null || true
rm -rf /root/.npm/_npx /root/.npminstall_tarball 2>/dev/null || true
npm cache clean --force 2>/dev/null || true

echo "===== language build caches ====="
go clean -cache -testcache -modcache 2>/dev/null || true
rm -rf /root/.gradle/caches /root/.gradle/daemon /root/.gradle/.tmp 2>/dev/null || true

echo "===== after ====="
df -h /
"""

        def task() -> None:
            result = wsl_run(d.name, script, timeout=300)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
        self.worker.run(f"安全清理 WSL 缓存：{d.name}", task)

    def trim_and_compact(self) -> None:
        d = self.selected()
        if not d or not d.vhd_path:
            messagebox.showwarning(APP_NAME, "没有找到 ext4.vhdx。")
            return
        if not is_admin():
            messagebox.showerror(APP_NAME, "压缩 VHDX 需要以管理员身份运行本程序。")
            return
        ok = messagebox.askyesno(
            APP_NAME,
            "将直接执行：\n1. 在 WSL 内 fstrim/sync\n2. wsl --shutdown 关闭所有 WSL\n3. 自动调用 diskpart /s 临时脚本压缩 VHDX\n\n压缩期间不要打开 WSL、Docker、VS Code Remote。继续吗？",
        )
        if not ok:
            return

        def task() -> None:
            self.worker.log(f"VHDX: {d.vhd_path}\n压缩前大小: {get_vhd_size_gb(d.vhd_path)} GB\n")
            self.worker.log("\n--- fstrim ---\n")
            result = wsl_run(d.name, "fstrim -av 2>/dev/null || true; sync", timeout=120)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
            self.worker.log("\n--- wsl --shutdown ---\n")
            result = run_command(["wsl", "--shutdown"], timeout=60)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
            time.sleep(3)
            diskpart_script = f'''select vdisk file="{d.vhd_path}"
attach vdisk readonly
compact vdisk
detach vdisk
exit
'''
            fd, script_path = tempfile.mkstemp(prefix="wsl_diskpart_", suffix=".txt")
            os.close(fd)
            Path(script_path).write_text(diskpart_script, encoding="utf-16")
            self.worker.log("\n--- diskpart /s 自动执行脚本 ---\n" + diskpart_script + "\n")
            result = run_command(["diskpart", "/s", script_path], timeout=1800)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
            if result.code != 0 or "另一个程序正在使用此文件" in result.combined or "being used by another process" in result.combined:
                self.worker.log("\n提示：如果看到 VHDX 被占用，请关闭 Docker Desktop、VS Code Remote、所有 WSL 终端，然后重新点击一键压缩。\n")
            try:
                os.remove(script_path)
            except OSError:
                pass
            self.worker.log(f"\n压缩后大小: {get_vhd_size_gb(d.vhd_path)} GB\n")
            self.after(0, self.refresh_wsl)
        self.worker.run(f"一键压缩 VHDX：{d.name}", task)

    def generate_diskpart_script(self) -> None:
        d = self.selected()
        if not d or not d.vhd_path:
            messagebox.showwarning(APP_NAME, "没有找到 ext4.vhdx。")
            return
        script = f'''wsl --shutdown

diskpart

select vdisk file="{d.vhd_path}"
attach vdisk readonly
compact vdisk
detach vdisk
exit
'''
        self.log("\n===== 手动 DiskPart 压缩脚本 =====\n" + script + "\n")
        self.clipboard_clear()
        self.clipboard_append(script)
        messagebox.showinfo(APP_NAME, "备用手动脚本已复制到剪贴板，也已写入日志页。")

    def clean_windows_temp(self) -> None:
        ok = messagebox.askyesno(APP_NAME, "将清理当前用户 Windows 临时目录，不会清理下载目录。继续吗？")
        if not ok:
            return

        def task() -> None:
            ps = r"Remove-Item -Path $env:TEMP\* -Recurse -Force -ErrorAction SilentlyContinue; Write-Host 'TEMP cleaned:' $env:TEMP"
            result = run_command(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], timeout=120)
            self.worker.log(result.combined + f"\nexit={result.code}\n")
        self.worker.run("清理 Windows 临时文件", task)

    def open_storage_settings(self) -> None:
        if not is_windows():
            return
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:storagesense"], shell=False)
        except Exception as e:
            messagebox.showerror(APP_NAME, repr(e))


def main() -> None:
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    app = DiskCleanerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
