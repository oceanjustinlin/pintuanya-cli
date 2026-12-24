# Mac 按需登录

在 Mac 发起服务器业务命令时，CLI 先检查服务器登录态。登录有效就直接执行，明确失效才打开独立 Chrome 窗口。点击「快捷登录」，在 Mac 微信确认后，CLI 会自动同步到服务器的 `~/pintuanya-cli/.env`，独立进程回查通过后继续执行原命令。

换电脑时按[换机交接](#换机交接)操作。新机不需要安装定时任务。

## 日常使用和旧版停用

先按 [快捷登录说明](../README.md#mac-微信快捷授权并同步服务器) 准备项目虚拟环境、Google Chrome 和 SSH 别名。在 Mac 项目目录运行以下命令，将 `my-server` 替换为实际别名。

```bash
.venv/bin/python relogin.py run my-server orders --limit 5
.venv/bin/python relogin.py run my-server --group '拼团名称' list --query '商品标题'
.venv/bin/python relogin.py run my-server catalog-plan --help
```

上货时把原命令的 `python3 pintuanya.py` 换成 `.venv/bin/python relogin.py run my-server`，沿用原计划预览、确认、执行和回查流程。图片、计划和导出路径都在服务器上，相对路径从服务器的 `~/pintuanya-cli` 开始。直接运行服务器上的 `pintuanya.py` 不会唤起 Mac。

装过旧版定时检查的 Mac 在原项目目录执行一次以下命令，移除旧任务。不要再运行 `install`。

```bash
.venv/bin/python relogin.py uninstall
```

## 运行规则

- Mac 空闲时不轮询，开机不检查。服务器凌晨的商品轮转仍独立运行，登录失效时保留待办，等下次正常登录后检查补跑。
- 网络故障、缺少配置、SSH 失败均不会触发授权。授权超时为 360 秒，取消、失败或已有同一主机的授权进行中，本次业务命令不会执行。
- 业务命令只执行一次。执行途中失效或断网时，先回查写入结果，再按原计划续跑。
- 正常授权成功后沿用服务器的订单邮件和商品轮转规则。已有有效登录时的查询不会触发首登邮件。当天没有重新登录，就不会因按需检查发送订单邮件。

## 查看状态

```bash
.venv/bin/python relogin.py probe my-server
```

`probe` 只检查一次，不打开浏览器。退出码 0 表示登录有效，1 表示无法确认状态，2 表示服务器拒绝登录。

## 换机交接

服务器保留拼团呀登录态、QQ SMTP 配置、每日发送记录和商品轮转状态。新 Mac 只需要能发起业务命令并完成微信授权。不要复制旧机的 `.env`、SSH 私钥、Chrome 用户目录、虚拟环境或 LaunchAgent 文件。以下命令中的 `my-server` 均替换为自己的 SSH 别名。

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

1. 若旧机仍有定时任务，先在旧机原项目目录运行 `.venv/bin/python relogin.py uninstall`。已卸载则跳过。
2. 在新机运行 `.venv/bin/python relogin.py run my-server check`。已有有效登录时应直接返回拼团总数，失效时应在新机弹出微信授权，确认后继续检查。无需为了验收主动退出登录。
3. 新机暂时不可用时，仍可在旧机按需执行命令。新机验收通过后，归还旧机前撤销旧机独有的 SSH 公钥，保留其他设备使用的公钥。若旧机已经归还，通过服务器管理入口处理。
4. 当天首次正常登录后，核对服务器 `data/procurement-reconciliation/order-report.log` 的成功记录和收件箱。不要用手动发信命令测试每日去重。
