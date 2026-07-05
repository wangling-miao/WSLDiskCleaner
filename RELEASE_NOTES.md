# WSL磁盘清理器 v0.1.0

首个公开版本，面向 Windows + WSL 用户，提供图形化 WSL 磁盘分析、缓存清理和 VHDX 压缩流程。

## 新增功能

- 检测 WSL 发行版、`ext4.vhdx` 路径和大小。
- 分析 WSL 内部磁盘占用。
- 安全清理 WSL 常见开发缓存。
- 一键执行 `fstrim + wsl --shutdown + diskpart /s compact vdisk`。
- 自动请求管理员权限。
- 清理 Windows 当前用户临时文件。
- 打开 Windows 存储设置。
- 提供备用 DiskPart 手动脚本复制功能。

## 安全策略

- 不删除 `/opt/Projects`。
- 不删除 Docker volume。
- 不删除数据库或对象存储数据。
- 不强制开启 sparse VHD unsafe 模式。
- 不清理 Windows 下载目录。

## 使用建议

压缩 VHDX 前请关闭 Docker Desktop、VS Code Remote、所有 WSL 终端。若遇到 VHDX 被占用，请重启 Windows 后第一时间以管理员身份运行工具再压缩。
