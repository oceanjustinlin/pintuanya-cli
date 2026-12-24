# Mac 自动唤起微信授权

服务器明确拒绝登录时，Mac 会打开独立 Chrome 窗口。点击「快捷登录」，在 Mac 微信确认授权即可。CLI 会自动同步到服务器的 `~/pintuanya-cli/.env`，独立进程回查通过后，沿用服务器的订单邮件和商品轮转规则。

换电脑时按[换机交接](#换机交接)操作，避免两台 Mac 同时弹窗。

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

## 换机交接

服务器保留拼团呀登录态、QQ SMTP 配置、每日发送记录和商品轮转状态。新 Mac 只接手定时检查和微信授权。不要复制旧机的 `.env`、SSH 私钥、Chrome 用户目录、虚拟环境或 LaunchAgent 文件。以下命令中的 `my-server` 均替换为自己的 SSH 别名。

### 1. 旧机归还前，先打通新机的 SSH

在新 Mac 安装 Python 3.12、Google Chrome 和微信，登录 Mac 微信。已有可免交互连接服务器的独立 SSH 密钥时可直接检查连接。否则在新机生成专用密钥，已有同名文件时不要覆盖。

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/pintuanya_login -C pintuanya-new-mac
ssh-add --apple-use-keychain ~/.ssh/pintuanya_login
```

将新机的 `~/.ssh/pintuanya_login.pub` 公钥加到原服务器同一用户的 `~/.ssh/authorized_keys`，保留旧机公钥直至交接完成。可在仍能连接的旧机上执行以下命令，文件路径换成传过来的新机公钥路径。

```bash
ssh my-server 'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys' < ~/Downloads/pintuanya_login.pub
```

在新机的 `~/.ssh/config` 配置对应别名，主机、端口和用户名沿用原服务器。以下为示例。

```sshconfig
Host my-server
    HostName server.example.com
    User ubuntu
    IdentityFile ~/.ssh/pintuanya_login
    IdentitiesOnly yes
    AddKeysToAgent yes
    UseKeychain yes
```

首次连接前，通过原有可信连接或云控制台核对服务器主机密钥指纹。再检查后台能否免交互连接。

```bash
ssh my-server 'cd ~/pintuanya-cli && python3 pintuanya.py auth-status'
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes my-server 'cd ~/pintuanya-cli && test -f pintuanya.py && test -f .env && echo OK'
```

### 2. 新机先验证，再切换

把含有 `relogin.py` 的源码包解压到 `~/pintuanya-cli`，或检出包含该文件的 Git 分支。选择固定路径，避免放在后台任务无权访问的目录。进入项目根目录执行以下命令。

```bash
cd ~/pintuanya-cli
python3 -m venv .venv
.venv/bin/python -m pip install playwright
.venv/bin/python relogin.py probe my-server
```

看到「无法确认登录状态」时，先解决 SSH、网络或配置问题。看到「登录被拒绝」时，用 [Mac 快捷授权](../README.md#mac-微信快捷授权并同步服务器)恢复。已有有效登录可直接切换。需要单独验收微信授权时，以下命令会更新服务器凭据，但跳过本次订单邮件和轮转，不适用于日常登录。

```bash
.venv/bin/python pintuanya.py --no-env-file auth-login --wechat-desktop --remote my-server --timeout 360 --no-hooks
```

### 3. 停旧机、启新机、验收

1. 在旧机原项目目录运行 `.venv/bin/python relogin.py uninstall`。若旧机已经归还，先通过服务器管理入口撤销旧机独有的 SSH 公钥。
2. 在新机项目目录运行 `.venv/bin/python relogin.py install my-server`。按上方「查看状态」确认至少运行一次、最近退出码为 0，再用 `probe` 确认「登录有效」。首次安装会立即检查。
3. 新机失败且旧机仍可用时，先停用新机任务，再在旧机重新运行安装命令。新机验收通过后，归还旧机前撤销旧机独有的 SSH 公钥，保留其他设备使用的公钥。
4. 下次真实失效时确认新机弹出微信授权，授权后服务器恢复登录。当天首次正常登录后，核对服务器 `data/procurement-reconciliation/order-report.log` 的成功记录和收件箱。只读检查不会触发邮件，不要用手动发信命令测试每日去重。
