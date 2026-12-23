# Multi Search 0.4.5

## 更新内容

- Windows 首次创建统计数据库时采用不覆盖已有文件的原子重命名。各平台统计库的 SQLite 锁等待超时调整为 1 秒，减少并发写入时遗漏的调用和余额记录。
- 搜索等待提前返回时重新检查原定截止时间，避免过早丢弃仍在处理的结果。
- 不同 Python 版本对 IPv4 映射的 IPv6 地址使用相同的站点标识，便于 CLI 和桌面端共享抓取设置。
- 修复 Python 3.10 无法加载发布检查脚本的问题，改进 Windows 路径和错误脱敏测试。

## 下载与安装

| 平台 | 安装方式 |
| --- | --- |
| macOS（Apple Silicon） | 打开 `.dmg`，将 Multi Search 拖入 Applications。应用使用本地签名，未经过 Apple 公证。 |
| Windows（x64） | 运行 `x64-setup.exe` 安装程序。 |
| Linux（x86_64） | 使用 `.deb` 安装，或赋予 `.AppImage` 执行权限后运行。 |

各平台的 `SHA256SUMS` 文件可用于核对下载的安装包。

[查看自 v0.4.4 以来的全部改动](https://github.com/inorilzy/multi-search-skill/compare/v0.4.4...v0.4.5)
