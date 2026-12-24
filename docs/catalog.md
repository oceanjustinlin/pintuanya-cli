# 商品目录功能与命令

## 项目操作约束

所有查询、来源核对、接口调研、状态复核和商品写操作均通过 CLI/命令行完成。未经用户另行明确授权，不操作浏览器，包括只读查看。CLI 缺少所需动作时，先补齐命令和必要测试，再使用；写入仍使用 plan → apply 并由 CLI 回查。登录前先加载本地已有的 .env，不能仅凭环境变量未设置就认定没有 Cookie。

黑胶默认上架规则及逐项验收见 [上架约束与验收](listing-workflow.md)：必须有对应版本图片，标题使用 Artist - Title，默认显式规格、无库存上限、NEW 分组，并通过 CLI 验证 NEW 分组置顶。2026-11-06 用户确认顾客首页暂时忽略，不要求首页置顶、能力补齐或首页验收；不因缺少首页链接阻塞上架。以下通用接口示例不是默认业务规则。

| 功能 | 命令 | 状态 |
| --- | --- | --- |
| 查询拼团、登录和商品 | `groups/check/list/get/export` | 已有 |
| 上下架、改价、冻结、删除 | `plan` + `apply` | 已有 |
| 读取分类 UUID | `categories` | 新增 |
| 上传本地商品图片 | `upload-image IMAGE` | 已实测；回查审核状态 |
| 新建商品（单 SKU / 多规格） | `catalog-plan` + `catalog-apply`，`action=create` | 新增 |
| 在原商品追加规格 | 同上，`action=append-variants` | 支持单维“默认规格”；已实测 |
| 修改分类 | 同上，`action=category` | 新增 |
| 置顶、置底 | 同上，`action=sort` | 新增 |
| 相对上移/下移 | 尚未实现 | 后续扩展 |

## 登录与图片

在 Mac 操作服务器商品时，通过 `.venv/bin/python relogin.py run my-server` 加原业务参数[按需登录](desktop-relogin.md)。文件路径以服务器工作目录为准。云端 agent 可直接执行原业务命令。连接 Mac 授权监听后，默认配置的读取请求遇到登录失效时会等待微信确认并继续读取。写请求不会自动重发，遇到结果不确定时保留原计划并先回查。

主动发起 Mac 快捷授权使用 `.venv/bin/python pintuanya.py --no-env-file auth-login --wechat-desktop --remote my-server`。仅更新 SSH 别名指向的服务器 `~/pintuanya-cli/.env`，独立进程回查通过后沿用服务器现有登录任务。验收时可加 `--no-hooks` 跳过本次邮件和商品轮转。安装及故障处理见 [README](../README.md#mac-微信快捷授权并同步服务器)。

继续使用环境变量 `PINTUANYA_COOKIE` 和可选的 `PINTUANYA_DEVICE_ID`。CLI 默认自动加载项目 `.env`，其中 Cookie 与设备 ID 优先于外部旧变量，不再读取钥匙串。`auth-login` 微信扫码并校验后保存到 `.env`；`auth-save --clipboard` 可从 macOS 剪贴板导入，验证后保存同一文件。`auth-status` 显示来源并检查登录。仅外部环境模式使用 `--no-env-file`；该模式不保存凭据。详情见 README 的登录章节。不要把凭据写入计划或 Git。

```bash
python3 pintuanya.py --group '拼团UUID' categories
python3 pintuanya.py upload-image /absolute/path/red.png
python3 pintuanya.py image-status /absolute/path/red.png
```

`upload-image` 输出 JSON，包含 `usable`、现行 CDN 的无签名 `url` 和文件 `digest`。CLI 按文件摘要取得现行 CDN 地址，并实测 HTTP 200 和完整 PNG/JPEG/WebP 后才返回 `usable: true`。输出的无签名路径供商品计划引用，执行时由 CLI 获取即时签名并验证，计划中不保存签名链接。

`image-status` 按本地文件 MD5 只读查询已有文件和审核任务，不申请上传凭据、不重新上传。只在完成同样的下载验证后返回 `usable: true`。审核成功但文件或 CDN 暂不可用时，以同一文件回查。同一图片修改后 MD5 会改变。

上传失败区分存储/回调失败、审核任务失败和审核未完成。存储 JSON 回调明确报错时立即停止，不再进入审核轮询；审核 `status=3` 时保留脱敏后的服务端原因，进入下述有界图片循环。`系统繁忙` 只是服务端错误文字，不能据此认定是限流，也不能排除内容审核问题。审核未完成或上传结果不确定时，先使用 `image-status` 回查，不能直接使用图片或反复上传。错误会包含文件 MD5 供定位，不输出上传 token 或完整响应。不持久化上传报错日志。

审核失败后的图片循环：

```bash
python3 pintuanya.py upload-image original.png --fallback-image qr-covered.png --fallback-image wider-covered.png
```

CLI 只在明确审核任务失败（`status=3`），或回调明确说明内容不符合规范/违规时，等待 5 秒后尝试下一张处理图；最多 3 张不同内容的图片。下载验证通过后返回图片资料，无更多候选或全部失败则非零退出。相同 MD5 不重传。网络错误、上传结果不确定、审核等待中、CDN 不可用及登录失效仍应先回查。

图片判断和遮挡由调用 CLI 的 agent 完成，CLI 本身不具备视觉识别能力。agent 应检查实际存在的二维码、条码、露肤/裸体图案等可能触发审核的元素，仅把它们作为假设；优先完整实色覆盖可疑元素（二维码含周围留白），失败后扩大覆盖边缘，保留唱片颜色、作品和版本身份。不得凭“系统繁忙”断言是限流，也不能编造图片里没有的敏感元素。最多准备两张修复图并交给上述循环；原图加修复图合计最多 3 次，失败即停止反馈，不反复重启循环。如果遮挡会使商品版本无法辨识，应改用可靠的同版本商品图或暂停。此流程不自动创建或编辑商品，必须取得可用图片后再继续商品计划。

图片上传使用网页相同的 MD5 去重、`/file/token`、七牛表单上传及审核流程；只上传 PNG/JPEG/WebP，最大 20 MB。只向存储服务发送限于该文件的 token，不发送拼团呀 Cookie。[七牛表单上传协议](https://developer.qiniu.com/kodo/1272/form-upload)。

也可直接使用公开 HTTPS 图片地址。拼团呀上传的图使用 `assets.pintuanya.com` 文件路径和对应摘要；旧 `img.pintuanya.com` 地址不能用于新的创建或追加。新建使用第一张图作为封面。SKU 的输入封面地址最长 128 字符。

## 创建计划

输入 UTF-8 JSON 数组，售价单位为人民币元；当前协议适配以 `stock: 0` 编码不限，后台实际语义的验证要求见上架规范，默认单位为“张”。每个 create 元素创建一个商品。新建计划必须使用 `Artist - Title` 标题及非空 variants；只有一个版本也显式填写一个规格。底层构造器保留旧单 SKU 适配，但新建计划入口不再接受无 variants 的创建。

```json
[
  {
    "action": "create",
    "title": "Carly Rae Jepsen - Day and Night",
    "category_uuid": "实际分类UUID",
    "images": ["https://assets.pintuanya.com/groupon-goods/实际文件.png"],
    "image_digest_list": ["<upload-image 输出的 digest>"],
    "variants": [
      {"name": "Opaque Apple Red - Vinyl", "price": "315"}
    ]
  }
]
```

`images` 与 `image_digest_list` 按顺序对应。同一相册混用公共 HTTPS 外链时，外链的摘要用空字符串占位。某一规格单独指定 `images` 时，同样按顺序传入该规格的 `image_digest_list`。新建和追加在提交前验证现行 CDN 文件，提交后再次下载后台读回的新图；如果回查失败，保留执行状态并通过原计划回查。

```bash
python3 pintuanya.py --group '拼团UUID' catalog-plan specs.json plans/create.json
# 查看计划后执行；已获得用户授权时可加 --yes
python3 pintuanya.py catalog-apply plans/create.json --yes
```

命令校验分类、价格和图片 URL；生成创建计划时对全拼团完整分页查重，Artist 和 Title 分别匹配，忽略大小写及末尾括号日期。同一作品或疑似候选会阻止新建；应核实原商品并追加不同规格，相同规格不重复添加。已提供 append-variants 追加单维默认规格，不得另建商品替代。新计划在首次 POST 前再次全量复核，旧计划应重新生成。创建默认上架、不冻结；创建后读取完整分类分页核对标题、售价、库存、图片和上架状态，避免后台搜索索引延迟漏掉新商品。

创建或修改前将 sending 状态落盘到计划旁的 `.state.json`。中断后可重新运行同一个 catalog-apply：创建结果不明确时只回查，不重新 POST。发现同名、结果不符或商品状态变化时停止，需人工核对。不要删除执行记录后重跑。

## 分类及置顶

创建或更新商品/规格回查通过后，商品必须移入 NEW：若原分类不是 NEW，先另做 category 计划执行并回查，再生成排序计划置顶 NEW。不能因复用旧商品而保留原分类。一个计划内同一已有商品只允许一个动作；创建和随后置顶分开执行。TOP/BOTTOM 是分类内的绝对排序；两件商品依次置顶后，后操作的一件排在更前面。

```json
[
  {
    "action": "sort",
    "goods_uuid": "实际商品UUID",
    "source_category_uuid": "当前分类UUID",
    "direction": "TOP"
  },
  {
    "action": "category",
    "goods_uuid": "另一商品UUID",
    "source_category_uuid": "当前分类UUID",
    "category_uuid": "目标分类UUID"
  }
]
```

执行前校验商品快照；执行后核对目标分类或首尾位置。目录计划与原 CSV 批量计划分别使用 catalog-apply 和 apply，不可混用。

## 验证

```bash
python3 -m unittest discover
```

离线测试不证明线上接口可用。首次线上使用应保留计划和执行记录，并确认后台回查成功。

## 命令行 TLS 与系统代理

默认使用 Python urllib；当 Python 的证书信任链与系统不同，可选择系统 curl（仍验证 TLS）：

```bash
export PINTUANYA_TRANSPORT=curl
```

若系统代理的虚拟 DNS 地址导致 HTTPS 握手失败，可在核实公开 DNS 后，为本次运行指定真实 IP：

```bash
export PINTUANYA_RESOLVE_IP='经核实的实际IP'
```

只对 `www.pintuanya.com` 生效，保留原域名、SNI 和证书校验；不要把临时 IP 当成长期配置。curl 请求 URL、请求头和 JSON 请求体通过标准输入传递，不将 Cookie 写入命令参数或临时文件。图片存储上传也可使用 curl，不向存储服务发送账号 Cookie。

系统剪贴板读取须检查 `pbpaste` 退出码；受限进程读取失败不能据此认定用户没有复制 Cookie。

排序输入中的 `TOP` / `BOTTOM` 会按网页协议转为接口数字 `3` / `4`。curl 入口禁用默认 `.curlrc` 加载，避免本地配置改变 TLS 校验行为。

## 一个商品的两个规格

在单个 create 对象中使用 variants，避免误建成两个独立商品。顶层 images 是商品相册；每个规格的 images 第一张作为该规格的封面。

```json
[
  {
    "action": "create",
    "title": "Carly Rae Jepsen - Day and Night",
    "category_uuid": "实际分类UUID",
    "images": ["https://example.com/red.png", "https://example.com/green.png"],
    "variants": [
      {"name": "Opaque Apple Red Vinyl", "price": "315", "images": ["https://example.com/red.png"]},
      {"name": "Indie Translucent Forest Green Vinyl", "price": "315", "images": ["https://example.com/green.png"]}
    ]
  }
]
```

规格名称必须非空且唯一。创建后逐个回查规格名称、价格、库存和图片。

## 故障与经验

执行前约定见项目 `AGENTS.md`；本次已验证的故障现象、原因和处理顺序见 [2026-10-23 上架流程复盘](lessons/2026-10-23-listing.md)。通用商品修改/合并尚未封装，不要将多规格创建能力误认为通用合并能力。

## 按顺序回查

`catalog-list` 保留后台返回顺序，完整分页核对后输出前 N 件上架商品：

```bash
python3 pintuanya.py --group 拼团UUID catalog-list --limit 3
python3 pintuanya.py --group 拼团UUID catalog-list --category 分类UUID --limit 3
```

省略 category 时读取全拼团；不能直接把这个管理接口的全局顺序等同于顾客小程序首页，二者须有数据源依据。命令只读，不发送商品写请求。

## 在原商品追加规格

先通过 CLI 核实 Artist 和 Title、原 goods_uuid、分类及全部 SKU，再使用以下输入生成 `catalog-plan` 并执行 `catalog-apply`：

```json
[
  {
    "action": "append-variants",
    "goods_uuid": "原商品UUID",
    "source_category_uuid": "原分类UUID",
    "images": ["https://img.pintuanya.com/groupon-goods/已上传图片.png"],
    "variants": [{"name": "Yellow - 2LP", "price": "318"}]
  }
]
```

只支持原商品已有单维“默认规格”且属性列表与 SKU 一致的情况；不支持跨商品合并。旧单 SKU 可在明确提供 existing_variant_name 时转为显式规格并追加：只有一个原 SKU 且原来没有规格属性时允许；保留原 SKU UUID、价格、库存、成本、冻结与销售记录，只增加该 SKU 的规格名称。缺少明确原版本名时停止，不自动猜测。追加请求保留原标题、当前分类及购买设置；默认以第一个新增规格封面作为商品主图和相册首图，其余本次新图与历史图片保留在相册并去重，旧SKU封面保持原样；追加回查后必须另做 category 计划移入 NEW，再置顶。旧 SKU 保留 UUID、价格、库存、成本及冻结配置；后端销售记录不作为请求字段提交，执行后逐字段核对旧 SKU 记录是否保持。

同名规格（忽略 Unicode、大小写、首尾和重复空格）拒绝追加；颜色或签名的语义同义仍需人工核实。执行前核对完整快照，销售状态变化也会阻止写入。PUT 前保存 sending；任何已发送但结果不确定的追加只回查，不自动重发。新增 SKU 按规格身份回查并验证新的 UUID；原 SKU 必须保持原记录。商品主图必须等于计划中的新图，相册首图及其余图片列表也必须与计划一致，否则不记为完成。排序另做计划。

追加规格及旧单 SKU 转显式规格已通过 CLI 实测；具体商品、售价、库存和销售记录保存在本地忽略的 plans/ 验收记录中，不纳入公共文档。

## 修改商品主图和相册顺序

`action=images` 通过现有 `catalog-plan` / `catalog-apply` 更新商品主图，`images` 第一张成为主图及相册首图。历史主图及相册图片去重后保留，全部原 SKU UUID、规格封面、售价、库存、冻结和销售记录保持不变。计划携带完整原快照；状态变化停止写入，PUT 发送后结果不确定时只回查、不重复提交。更新后仍需确认 NEW 归属及置顶。

```json
[{"action":"images","goods_uuid":"实际商品UUID","source_category_uuid":"当前分类UUID","images":["https://img.pintuanya.com/groupon-goods/已上传新图.png"]}]
```

## 冻结单个 SKU

以 `catalog-plan` 和 `catalog-apply` 执行 `freeze-sku`。输入数组中的操作示例为 `{"action":"freeze-sku","goods_uuid":"商品UUID","sku_uuid":"规格UUID","query":"标题关键词"}`。CLI 按标题关键词读取并核对商品 UUID，写入前核对完整快照，保存后验证目标规格已冻结及其他字段一致。发送后结果不明确时，再次应用原计划只回查。

## 修改单个 SKU 库存

以 `catalog-plan` 和 `catalog-apply` 执行 `stock`，二选一提供目标整数 `stock`（0 表示不限）或相对增量 `delta`（计划阶段即解析为目标库存整数，保证续跑幂等）。示例：`{"action":"stock","goods_uuid":"商品UUID","sku_uuid":"规格UUID","query":"标题关键词","delta":1}`。写入前核对完整商品快照，保存后回查目标规格库存已更新且其余字段一致；发送后结果不明确时只回查、不重复提交。

## 商品自动轮转

`python3 rotation.py` 只试算并生成 `data/rotation/preview.json`。`python3 rotation.py --auto` 仅在当前仓库有 `data/rotation/enabled` 时执行。私有目录下的 `settings.json` 指定拼团 `group` 和起始日 `start`，`state.json` 保存同一拼团及按商品 UUID 建立的 `items` 台账。停用时将 `enabled` 改名，保留台账。

服务器每天北京时间 04:00 检查登录状态。登录失效时保留待办，默认配置的 `auth-login` 或 `auth-save` 成功后异步补跑。有效登录后才读取实时商品和订单，按当天状态生成计划，写前再次核对，写后回查。进程锁防止并发，同一天完成后跳过。遇到结果不明的写入，下一次先回查，无法确认则标为 `uncertain` 等待人工核对。

- NEW 从最近一次新建、追加规格或补货起算 30 天。改价、改图、改文案不重置。常规分类按在售版本和已记录的 `home` 判断，分类不明时保留原位并提示。海外折扣使用单独的 `sale_end`，截止日次日转出。
- 签名规格满 1 个自然月单独冻结。按规格文字识别，只有单规格且规格名为空时才看商品标题。每个规格从各自新增或补货日起独立计时，缺少规格日期的存量沿用商品日期。台账按规格 UUID 保存起算日和锁定来源，外部锁定只表示在轮转任务之外发现冻结。执行前回读并保留人工冻结，已冻结的规格跳过。普通规格满 6 个自然月冻结。商品从 `first` 满 12 个自然月下架并移入历史归档。未付款、已付款未发货和售后订单暂缓处理。专拍补款与 SPACYRECORDS 侧标不参加自动轮转。
- 补货后离开 NEW 已满半年的商品先回常规分类，`review` 保持开启，复核前不自动冻结或下架。人工重新上架、常规分类手动解冻也提示复核。复核时核对日期、分类和规格，确认恢复后在停用且任务空闲时清除该商品的 `review` 标记。

触发登录的 agent 可读取 `data/rotation/latest.json`，核对当日日期、执行状态、变更及待复核清单。发生变更或复核清单变化时另存至 `receipts/`。配置订单报告开关及发信凭据后复用其渠道，商品报告独立发送，无变更且复核清单未变化时静默。订单上报沿用原有触发流程。
