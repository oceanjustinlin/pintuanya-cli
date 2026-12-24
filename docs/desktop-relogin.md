# Mac 按需登录

云端 agent 在服务器的 `~/pintuanya-cli` 执行上货、查询等业务命令时，登录失效会唤起已连接的 Mac。点击独立 Chrome 窗口的「快捷登录」，在 Mac 微信确认即可。服务器收到新凭据并通过独立进程回查后，原命令会继续被中断的读取。已经发出的写请求不会自动重发。

换电脑时按[换机交接](#换机交接)操作。同一服务器工作目录只接受一台 Mac 监听。由 Mac 主动建立 SSH 长连接，无需开放 Mac 入站端口，也不会定时检查拼团呀登录态。

## 日常使用和旧版停用

先按 [快捷登录说明](../README.md#mac-微信快捷授权并同步服务器) 准备项目虚拟环境、Google Chrome 和 SSH 别名。在 Mac 项目目录运行以下命令，将 `my-server` 替换为实际别名。

```bash
.venv/bin/python relogin.py run my-server orders --limit 5
.venv/bin/python relogin.py run my-server --group '拼团名称' list --query '商品标题'
.venv/bin/python relogin.py run my-server catalog-plan --help
```

从 Mac 上货时，把原命令的 `python3 pintuanya.py` 换成 `.venv/bin/python relogin.py run my-server`。图片、计划和导出路径都在服务器上，相对路径从服务器的 `~/pintuanya-cli` 开始。

直接从云端上货时，服务器需有新版 `pintuanya.py` 和 `login_bridge.py`。在接收授权的 Mac 项目目录执行一次以下命令。曾装过旧版定时检查或要重新配置时先运行第一行。

```bash
.venv/bin/python relogin.py uninstall
.venv/bin/python relogin.py install my-server
```

等 SSH 连接建立后，按下方「查看状态」核对。云端 agent 继续使用原业务命令，例如在服务器的项目目录执行 `python3 pintuanya.py categories`。保留原计划预览、确认、执行和回查流程，给命令留出至少 7 分钟授权等待时间和业务执行时间。授权时不要结束命令或另起一份计划。

## 运行规则

- 监听随 Mac 用户登录桌面启动，SSH 中断后由系统重启监听。关机、休眠、离线或微信未登录时可能无法完成授权。Mac 空闲时不查询拼团呀。凌晨商品轮转仍独立运行，登录失效时保留待办，等下次正常登录后检查补跑。
- 只有使用服务器默认 `.env` 的业务命令收到登录拒绝才请求授权。网络故障、缺少配置、SSH 失败、`check`、`auth-status`、订单上报和后台轮转均不会主动唤起 Mac。
- 同时等待的命令共用一次授权。Mac 授权超时为 360 秒，云端最多等待 420 秒。取消、断连或超时后保留已有进度。每个业务进程最多请求一次授权。
- 授权后仅重试被拒绝的 GET 读取，包括商品写后回查。写请求本身被拒绝或结果不确定时停止，保留计划和进度。先回查结果，沿用原 `catalog-apply` 计划或其他命令的 `--resume` 流程，不重复创建。
- 正常授权成功后沿用服务器的订单邮件和商品轮转规则。已有有效登录时的查询不会触发首登邮件。当天没有重新登录，就不会因按需检查发送订单邮件。

## 查看状态

在 Mac 运行以下命令。第一行核对本机监听，第二行核对服务器监听进程和套接字，均不请求微信授权。服务器显示「Mac 授权监听已连接」时，云端可以发起请求。若未连接，先检查 SSH 别名、项目路径和旧机监听。

```bash
launchctl print "gui/$(id -u)/com.pintuanya.cli.bridge" | grep -E 'state =|last exit code'
ssh my-server 'cd ~/pintuanya-cli && python3 login_bridge.py status'
```

如需检查拼团呀登录态，单独运行以下命令。

```bash
.venv/bin/python relogin.py probe my-server
```

`probe` 只检查一次，不打开浏览器。退出码 0 表示登录有效，1 表示无法确认状态，2 表示服务器拒绝登录。

## 换机交接

服务器保留拼团呀登录态、QQ SMTP 配置、每日发送记录和商品轮转状态。新 Mac 需要安装授权监听。监听依赖当前项目路径及其虚拟环境，移动目录前先卸载。不要复制旧机的 `.env`、SSH 私钥、Chrome 用户目录、虚拟环境或 LaunchAgent 文件。以下命令中的 `my-server` 均替换为自己的 SSH 别名。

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

在新 Mac 拉取最新 `main`，然后准备独立虚拟环境。如果已有仓库，在原目录更新即可，跳过克隆。

```bash
git clone https://github.com/oceanjustinlin/pintuanya-cli.git ~/pintuanya-cli
cd ~/pintuanya-cli
python3 -m venv .venv
.venv/bin/python -m pip install playwright
.venv/bin/python relogin.py probe my-server
```

看到「无法确认登录状态」时，先解决 SSH、网络或配置问题。看到「登录被拒绝」时，下一步的业务命令会自动唤起授权。需要单独验收微信授权时，以下命令会更新服务器凭据，但跳过本次订单邮件和轮转，不适用于日常登录。

```bash
.venv/bin/python pintuanya.py --no-env-file auth-login --wechat-desktop --remote my-server --timeout 360 --no-hooks
```

### 3. 新机验收和旧机停用

1. 在旧机原项目目录运行 `.venv/bin/python relogin.py uninstall`，再确认服务器显示「Mac 授权监听未连接」。旧机已归还时，撤销旧机独有的 SSH 公钥，并让服务器管理员关闭旧机仍存活的监听连接。保留其他设备的公钥和连接。
2. 在新机运行 `.venv/bin/python relogin.py install my-server`。按「查看状态」核对本机与服务器，再在服务器项目目录运行 `python3 pintuanya.py categories`。登录有效时应直接返回分类，失效时应在新机弹出微信授权，确认后原命令继续。无需为了验收主动退出登录。
3. 新机暂时不可用时，可先卸载新机监听，再在旧机重新安装监听，或从可用的 Mac 直接发起快捷授权。新机验收通过后，归还旧机前撤销旧机独有的 SSH 公钥。
4. 当天首次正常登录后，核对服务器 `data/procurement-reconciliation/order-report.log` 的成功记录和收件箱。不要用手动发信命令测试每日去重。
