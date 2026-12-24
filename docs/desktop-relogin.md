# Mac 自动唤起微信授权

服务器明确拒绝登录时，Mac 会打开独立 Chrome 窗口。点击「快捷登录」，在 Mac 微信确认授权即可。CLI 会自动同步到服务器的 `~/pintuanya-cli/.env`，独立进程回查通过后，沿用服务器的订单邮件和商品轮转规则。

## 启用和停用

先按 [快捷登录说明](../README.md#mac-微信快捷授权并同步服务器) 准备项目虚拟环境、Google Chrome 和 SSH 别名，并确认可以手动登录。在 Mac 项目目录运行以下命令，将 `my-server` 替换为实际别名。

```bash
.venv/bin/python relogin.py probe my-server
.venv/bin/python relogin.py install my-server
```

每个 Mac 用户安装一次。定时任务直接调用当前目录的代码和虚拟环境。移动项目、切换到缺少该功能的分支或更换服务器前，请先停用。

```bash
.venv/bin/python relogin.py uninstall
```

## 运行规则

- Mac 用户登录桌面后，由 LaunchAgent 启动检查，之后每 15 分钟通过 SSH 让服务器执行只读登录检查。Mac 睡眠、关机、退出桌面或离线时无法正常唤起授权。
- 仅在服务器明确返回登录失效标记且退出码为 2 时打开浏览器。网络故障、缺少配置、SSH 失败不会触发授权。
- 授权总超时为 360 秒。同一主机的自动检查互斥。取消或失败后，从上次唤起算起 1 小时内不再自动弹窗。其间检测到登录有效会清除等待状态。需要立即恢复时可直接使用第一阶段手动命令。
- 检查只读取服务器登录状态。Mac 本地只保留防重复标记，不记录登录凭据。服务器无需主动连接 Mac。

## 查看状态

```bash
launchctl print "gui/$(id -u)/com.pintuanya.cli.relogin" | grep -E 'state =|runs =|exit code|interval'
```

定时任务两次运行之间显示 `not running` 属正常现象。最近退出码 0 表示检查通过、已恢复或已有同主机检查在运行，1 表示检查未能确认状态，2 表示登录失效且尚未恢复。用 `probe` 可立即复查，不会打开浏览器。
