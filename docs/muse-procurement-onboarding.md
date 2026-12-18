# Muse 采购对账 Onboarding

## 从哪里拿任务

服务器上的说明文件在 `~/pintuanya-cli/docs/muse-procurement-onboarding.md`，相关接口和对账规则在 `~/pintuanya-cli/docs/superpowers/specs/2026-12-18-procurement-reconciliation-design.md`。这两个路径供维护者在服务器上查看。

给 Muse 开工时，把本文件上传到 Muse 聊天。首轮联调用同一聊天上传脱敏的待查 CSV。邮箱同步启用后，Muse 从已连接的邮箱搜索主题 `[拼团采购对账] <batch_id>`，按当前任务指定的 `batch_id` 找清单；未指定批次时，读取最新一封有效的待查邮件。清单只有商品、版本和汇总数量。

## 可直接交给 Muse 的指令

请按随附待查 CSV 或主题为 `[拼团采购对账] <batch_id>` 的邮件处理对应批次。按艺人、商品名和完整版本查已连接的采购邮箱与可访问的 Shop 订单记录。保存订单确认、发货、取消、退款和改量的证据。按商家订单和商品行合并通知，同一件的发货或拆包裹通知只更新状态。

请按以下字段返回 UTF-8 CSV，每条采购商品行占一行。

```text
batch_id,item_ref,merchant,merchant_order_id,merchant_line_id,ordered_at,artist,title,variant,format,merchant_sku,upc,ordered_qty,canceled_qty,status,source_ref,notes
```

用清单里的 `item_ref` 对应规格。版本或数量未知时留空，在 `notes` 说明。来源引用使用邮件 ID、主题和日期，或 Shop 记录标识。遇到疑似重复的订单，请保留各自的记录和疑点。回复里简短列明查过的来源和日期范围，再按 `item_ref` 标明有凭据、未找到或检索未完成。

我在聊天里补充或纠正时，请返回待确认的更正，包含关联的 `item_ref` 或采购行标识、更正类型、确认的值和仍缺的字段。只提到在哪里买时，采购数量留空。我会在管理页确认，再由服务器更新台账。

请在当前聊天交回结果。来源数据去掉姓名、联系方式、地址、支付信息和带访问令牌的链接。拼团呀订单、标签和邮件发送均由维护者按部署流程处理。
