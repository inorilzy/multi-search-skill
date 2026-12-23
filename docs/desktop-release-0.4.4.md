# Multi Search 0.4.4

## 更新内容

- 更新 Skill 时保留用户自定义文件。Linux 上安装、检查和更新 Skill 使用相同的 CLI 选择规则。
- 修复 X、Jina 和 Firecrawl 切换凭据后可能读到旧缓存的问题。桌面端会提示 X 登录后仍在生效的 Cookie 来源。
- Brave 和 Exa 支持单独退出本地 Web 会话。CLI 与桌面端同时修改账号时会协调写入，降低凭据丢失风险。
- 首次导入 Cookie 时保留已有设置。数据库提交失败时尝试恢复原文件，恢复失败时提示备份位置。
- 桌面测试搜索会为重排和正文抓取预留时间，恢复结果摘要显示。修复站点置顶、IPv6 站点管理和调用次数统计。
- 改进错误日志脱敏、登录后的余额刷新和超时进程清理。

## 升级提示

- 直接指定的 Cookie 文件须为不超过 64 KiB 的普通文件。使用符号链接的用户请改为指向实际文件。
- Jina 耗尽标记命令不再接受明文密钥参数。请使用 `--stdin`、`--fingerprint` 或 `--key-id`。

## 下载与安装

| 平台 | 安装方式 |
| --- | --- |
| macOS（Apple Silicon） | 打开 `.dmg`，将 Multi Search 拖入 Applications。应用使用本地签名，未经过 Apple 公证。 |
| Windows（x64） | 运行 `x64-setup.exe` 安装程序。 |
| Linux（x86_64） | 使用 `.deb` 安装，或赋予 `.AppImage` 执行权限后运行。 |

各平台的 `SHA256SUMS` 文件可用于核对下载的安装包。

[查看自 v0.4.3 以来的全部改动](https://github.com/inorilzy/multi-search-skill/compare/v0.4.3...v0.4.4)
