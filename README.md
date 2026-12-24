# pintuanya-cli

用 Python 批量管理拼团呀商品，支持查询、CSV 导出、上下架、改价、冻结和删除；并可查询、导出订单用于对账统计，以及批量修改订单状态和标记。写入前先生成可预览的计划，执行时核对后台状态，并在每项操作后回查结果。

需要 Python 3.9 或更高版本，默认命令仅使用标准库，Mac 微信快捷登录另需 Playwright。本项目使用拼团呀网页使用的内部接口；接口可能随网页更新而变化，项目与拼团呀官方无关联。

新增目录操作：`categories` 查询分类、`upload-image` 上传图片、`catalog-plan` / `catalog-apply` 创建单 SKU 商品、修改分类和置顶/置底。完整输入格式、执行记录和功能目录见 [商品目录功能与命令](docs/catalog.md)。

黑胶商品的默认图片、命名、规格、库存、NEW 分组及双位置顶要求，见 [上架约束与验收](docs/listing-workflow.md)。执行规则和程序已强制的校验范围在文档中分别说明。

## 快速开始

```bash
git clone https://github.com/oceanjustinlin/pintuanya-cli.git
cd pintuanya-cli
python3 pintuanya.py --help
```

### 设置登录信息

CLI 默认自动读取脚本目录下 Git 忽略的 `.env`，不需要手动 `source`，不再读取系统钥匙串。Cookie 和 `PINTUANYA_DEVICE_ID` 成对使用；文件存在时，以文件中的这一对凭据为准，终端残留的旧值不会覆盖新登录。其他设置采用终端环境变量优先、文件补缺的规则。

#### Mac 微信快捷授权并同步服务器

Mac 已登录微信、已安装 Google Chrome，并配置好可免交互连接且已验证主机密钥的 SSH 别名。服务器的 `~/pintuanya-cli` 需支持成对保存凭据、订单上报和商品轮转。首次在 Mac 项目目录安装可选依赖（实测 Python 3.12）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install playwright
```

将 `my-server` 换为自己的 SSH 别名，运行以下命令，在独立 Chrome 窗口点击「快捷登录」并在 Mac 微信确认：

```bash
.venv/bin/python pintuanya.py --no-env-file auth-login --wechat-desktop --remote my-server
```

浏览器使用空白会话，授权结束后自动关闭。Mac 校验本次 Cookie 和设备 ID，随后通过 SSH 标准输入传递给服务器。服务器先校验，再原子更新 `~/pintuanya-cli/.env` 中的凭据对，最后启动独立进程从文件读取并执行 `check`。这里的 `--no-env-file` 仅禁用 Mac 配置。快捷登录不保存 Mac 凭据，也不安装或替换服务器代码。

回查通过后仅服务器按现有规则触发邮件和商品轮转。`--no-report` 仅跳过订单上报，`--no-hooks` 本次跳过两项任务，仍会正式保存服务器凭据。默认总超时 180 秒，可传 `--timeout 360`，最多 600 秒。SSH 中断或保存后回查失败时，先执行 `ssh my-server 'cd ~/pintuanya-cli && python3 pintuanya.py auth-status'`。如微信未提供快捷登录，可在服务器目录运行原扫码命令。

日常查询和上货使用 [Mac 按需登录](docs/desktop-relogin.md)，例如 `.venv/bin/python relogin.py run my-server orders --limit 5`。仅在执行命令且服务器明确拒绝登录时唤起微信。已安装旧版定时检查的 Mac 请运行一次 `.venv/bin/python relogin.py uninstall`。要让云端 agent 上货时也能请求微信授权，在 Mac 运行一次 `.venv/bin/python relogin.py install my-server` 建立 SSH 监听。空闲时不检查拼团呀。新设备见[换机交接](docs/desktop-relogin.md#换机交接)。

#### 微信扫码登录

微信扫码登录（无需 F12，不会自动打开浏览器）：

```bash
python3 pintuanya.py auth-login
```

命令打印一个临时二维码 PNG/JPEG 的本地路径。保持命令运行，打开该图片，用微信扫码并确认。CLI 等待确认、完成回调，并通过只读登录检查后，才将 Cookie 和固定设备 ID 保存到 `.env`。默认等待 180 秒，最多 600 秒；Ctrl-C 可取消。临时图片在结束时自动清理。如需指定图片位置：

```bash
python3 pintuanya.py auth-login --timeout 240 --qr-output /tmp/pintuanya-login.jpg
```

指定位置必须不存在，文件权限为 0600；显式输出的图片会保留，请在结束后删除。2026-11-01 已完成真实微信扫码、账号回调、凭据保存及独立新进程登录验证。网站或微信协议变化可能导致登录失败；失败不会覆盖旧凭据。

查看配置来源及登录状态（不显示凭据）：

```bash
python3 pintuanya.py auth-status
python3 pintuanya.py check
```

仍可使用旧的 Cookie 导入方式作为备用。`auth-save` 会先验证，再保存到 `.env`；交互输入隐藏，macOS 支持从剪贴板导入：

```bash
python3 pintuanya.py auth-save
python3 pintuanya.py auth-save --clipboard
```

保存为原子替换，权限 0600，保留其他配置；如果配置同时被其他进程修改，会停止保存。不会读取或删除历史钥匙串条目。不要将 Cookie 粘贴到命令参数、Issue、CSV、计划或 Git 文件中。`.env` 语法支持键值、单引号、JSON 双引号和注释，不执行 shell，也不展开 `$HOME` 等变量。可以参考 [配置示例](.env.example)。

选择其他配置文件，或仅使用外部注入的环境变量：

```bash
python3 pintuanya.py --env-file /path/to/private.env auth-status
python3 pintuanya.py --no-env-file check
```

默认 `.env` 不存在时，也可读取外部环境变量。`--no-env-file` 不读写文件，不支持 `auth-login` / `auth-save` 保存；自动化环境应成对注入 `PINTUANYA_COOKIE` 和 `PINTUANYA_DEVICE_ID`。自定义配置文件应自行确保不被 Git 跟踪。

Cookie 有效期由服务端控制，CLI 不能延长。原站返回 `Set-Cookie` 时，CLI 会合并适用 Cookie；文件凭据模式下会尝试保存更新，外部环境模式仅在本进程更新。未返回新 Cookie 不代表会话会自动续期。若配置保存冲突，会输出警告，不重发已成功的商品写请求。登录被拒绝时退出码为 2；重新登录后按原计划回查，并用已有续跑命令恢复，不要重复新建商品。

### 选择拼团

```bash
python3 pintuanya.py groups
python3 pintuanya.py --group '拼团UUID' list
```

`--group` 接受 UUID 或完整名称。同名拼团必须使用 UUID。也可以通过 `PINTUANYA_GROUP` 设置默认拼团；`list`、`get`、`export` 和 `plan` 都需要明确的拼团选择。

## 查询与导出

```bash
python3 pintuanya.py --group '拼团UUID' list --query '商品标题'
python3 pintuanya.py --group '拼团UUID' list --status frozen
python3 pintuanya.py --group '拼团UUID' list --format json
python3 pintuanya.py --group '拼团UUID' list --status online --format csv > online.csv
python3 pintuanya.py --group '拼团UUID' get '商品UUID' --query '商品标题'
python3 pintuanya.py --group '拼团UUID' export inventory.csv --query '商品标题'
```

`list` 默认输出表格，`--status` 默认为 `all`：

| 状态 | 含义 |
| --- | --- |
| `all` | 全部商品 |
| `online` | 已上架商品 |
| `offline` | 已下架商品 |
| `frozen` | 任意 SKU 已冻结的商品，包含上架和下架商品 |

`--format json` 输出后台原始商品对象组成的数组，`get` 输出单个原始商品对象。`get` 按 UUID 精确匹配；使用 `--query` 后，目标必须在标题查询范围内。

`list --format csv` 和 `export` 使用相同列，每个 SKU 一行：

```text
goods_uuid,title,is_offline,sku_uuid,sku_title,price,is_freeze,category_uuid,stock,cost_price,sku_number
```

CSV 中 `price` 和 `cost_price` 的单位为人民币元；JSON 保留后台原始分值。后台未返回的新增字段留空，零值保留。`export` 文件使用 UTF-8 BOM 编码；`list --format csv` 向标准输出写入 CSV，不附加说明文字。

## 订单查询与导出

只读，不修改订单。默认查询截至今天的近 180 天、未取消的订单，个人信息脱敏：

```bash
python3 pintuanya.py --group '拼团UUID' orders --from 2026-10-01 --to 2026-10-31
python3 pintuanya.py --group '拼团UUID' orders --status shipped
python3 pintuanya.py --group '拼团UUID' orders-export exports/orders-2026-10.csv --from 2026-10-01 --to 2026-10-31 --status any
```

`--status` 可选 `all`（未取消）、`unpaid`、`paid`、`shipped`、`canceled`、`after-sales`、`any`（含已取消）。`--level item` 每个商品一行，`--pii full` 输出完整收件信息。

### 未发货订单明细上报（可选）

可将近 1 年已付款未发货、且仍有未发数量的订单行生成固定 10 列 UTF-8 CSV，并通过 **SMTP**（如 QQ 邮箱 465 SSL）或 **Resend HTTP API** 发送到指定邮箱（默认关闭，对未配置用户无影响）：

```bash
# 仅本地生成 CSV 并打印邮件主题/正文，不发信（无需配置发信凭据）：
python3 pintuanya.py report-orders --dry-run

# 手动立即发送（不受每日一次限制）：
python3 pintuanya.py report-orders
```

相关环境变量均通过 `.env` 或外部环境配置（示例见 [.env.example](.env.example)）：

- `PINTUANYA_GROUP`：目标拼团 UUID 或名称（也可用 `--group` 覆盖）
- `PROCUREMENT_REPORT_TO`：收件地址（必填，无硬编码默认值）
- **发信方式二选一**（按环境变量自动识别，也可用 `PROCUREMENT_REPORT_TRANSPORT=smtp|resend` 显式指定）：
  - **SMTP**：`SMTP_HOST`（如 QQ 邮箱 `smtp.qq.com`）、`SMTP_PORT`（默认 `465` SSL，也支持 `587` STARTTLS）、`SMTP_USER`、`SMTP_PASS`（授权码）；`PROCUREMENT_REPORT_FROM` 省略时默认与 `SMTP_USER` 一致。
  - **Resend HTTP API**：`RESEND_API_KEY`、`PROCUREMENT_REPORT_FROM`（Resend 已验证域名下的发件地址）。
- `PINTUANYA_LOGIN_REPORT=1`：可选开关；开启后 `auth-login` 首次成功登录当天（`Asia/Singapore` 日期）会在后台异步上报一次，当日后续登录不重复发送，失败只记日志并在下次登录重试。临时跳过可加 `auth-login --no-report`。

修改订单状态、添加或删除订单标记，使用 `order-plan` 生成计划，再用 `order-apply` 执行。执行前核对订单当前状态，每项写入后回查，支持 `--resume` 续跑。CSV 格式、列说明和接口依据见 [订单查询、导出与修改](docs/orders.md)。

## 批量修改

先导出商品和 SKU 标识，再创建 UTF-8 CSV，例如 `changes.csv`：

```csv
action,goods_uuid,sku_uuid,price
publish,待上架商品UUID,,
offline,待下架商品UUID,,
price,待改价商品UUID,SKU_UUID,128.00
lock,待冻结商品UUID,,
unlock,待解冻商品UUID,,
delete,待删除商品UUID,,
```

将示例中的标识替换为实际 UUID，只保留需要执行的行。`price` 针对单个 SKU，金额必须大于零且最多两位小数；其他动作针对整件商品。`lock` 和 `unlock` 会修改全部 SKU 的冻结状态。一个计划内，同一商品允许多个不同 SKU 改价，或一个商品级动作；混合操作需分批执行。

```bash
python3 pintuanya.py --group '拼团UUID' plan changes.csv plan.json
# 查看预览并核对计划文件后执行：
python3 pintuanya.py apply plan.json
```

针对少量商品，可以在生成计划时加上 `--query '商品标题'`。程序仍按 UUID 匹配，并把查询词保存在计划中。

按分类批量冻结时，直接用分类名或 UUID 生成计划，无需准备 CSV。

```bash
python3 pintuanya.py --group '拼团UUID' plan-category-lock 'Target' plans/target-lock.json
python3 pintuanya.py apply plans/target-lock.json
```

计划包含该分类下仍有未冻结规格的商品，覆盖上架和下架商品。CLI 逐件冻结全部规格，执行前检查分类归属和冻结状态，写入后在原分类回查。分类为空或全部规格已冻结时，命令只报告结果。

计划包含拼团 UUID、变更前后状态和 SHA-256 校验。执行时使用计划内的拼团；也可再传 `--group` 做一致性检查。执行前会统一核对当前状态与 `before`，每项写入后检查 `after`，发现不一致就停止。

执行时输入 `APPLY 数量` 确认。计划包含删除时还要输入 `DELETE`；`--yes` 只跳过普通确认。删除可能影响未付款订单中的商品，请在执行前确认对应商品和订单影响，并先用少量商品验证操作。

### 删除备份

计划包含删除时，程序会在任何写入之前，将待删商品的当前原始对象保存到脚本目录下的 `backups/<拼团UUID>-<UTC时间戳>.json`。备份写入失败会阻止整批操作。

备份包含版本、拼团 UUID、UTC 创建时间、计划摘要和商品列表。当前尚未提供自动恢复命令。备份和运行日志可能包含经营数据，请妥善保管。

### 中断后续跑

```bash
python3 pintuanya.py apply plan.json --resume
python3 pintuanya.py apply plan.json --resume --yes
```

程序将执行日志保存在计划旁边，例如 `plan.json.log.jsonl`。写入并回查成功后记录 `done`；操作或回查失败时记录 `failed` 并停止。每条记录包含计划摘要、原始操作序号、商品及 SKU 标识、状态、错误和 UTC 时间。

续跑会确认日志属于当前计划，回查已完成项仍符合 `after`，并核对未完成项的状态。只有第一个未完成项允许在后台已符合 `after` 时直接记为完成，不重复发送写请求；程序会先核对整批状态，再追加带 `reconciled: true` 的 `done` 记录，日志落盘后才继续执行。其余未完成项仍必须符合 `before`。使用标题查询的计划在确认删除完成时，还会读取完整列表，按 UUID 核对商品确实不存在。

确认提示在读取后台状态前出现，数量可能包含一项随后确认已生效的操作。待确认项包含删除时仍需输入 `DELETE`；程序只备份仍待执行的删除商品。日志中只要已有执行记录，包括只有 `failed`，普通 `apply` 就会提示改用 `--resume`。

请保留原计划和日志。`failed` 不代表后台一定未发生变化：写入成功后响应丢失或回查断网也会记录失败。使用 `--resume` 时，第一个未完成项即使尚无日志记录，只要当前状态已符合 `after`，也可以确认完成；状态仍为 `before` 则照常执行。日志文件整体缺失、损坏，或状态既不符合 `before` 也不符合 `after` 时，程序会停止并要求人工核对。首次执行仍严格要求全部操作符合 `before`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令成功 |
| `1` | 参数、校验、文件或普通接口错误 |
| `2` | 登录失效，例如 HTTP 401/403 或明确的业务登录失败 |

## 操作复盘

[2026-10-23 商品上架流程复盘](docs/lessons/2026-10-23-listing.md) 记录 CLI 能力判断、商品与规格区分、历史钥匙串登录、剪贴板诊断和接口验证的经验及当前限制。

## 开发与贡献

```bash
python3 -m unittest discover
```

测试使用模拟客户端，不访问真实接口。欢迎提交 Issue 和 Pull Request。报告问题时请提供 Python 版本、脱敏后的命令与错误信息，不要附上 Cookie、真实商品数据、执行计划或备份。

新增写动作应继续使用计划预览、执行前状态校验和写入后回查；修改接口适配时请补充离线测试。

## 许可证

[MIT](LICENSE) © 2026 oceanjustinlin
