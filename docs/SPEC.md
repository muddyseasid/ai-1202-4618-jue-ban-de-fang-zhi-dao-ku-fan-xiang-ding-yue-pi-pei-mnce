# 绝版地方志到库反向订阅匹配接口与数据契约规范

## 1. 服务定位

- **包名**：`bookwatch`
- **使用角色**：特藏图书馆文献采编员
- **主业务对象**：读者绝版地方志缺书登记单与新入库编目批次
- **主业务结果**：按版权解禁与入库世代触发的精准到馆通知清单
- **核心指标字段**：`preservation_grade`（标准单位 `grade`，兼容辅助单位 `pct`，换算倍率 `0.1`）
- **业务分区字段**：`province_era`

## 2. SQLite WAL 数据表清单

| 表名 | 角色 | 主键 / 唯一约束 |
| --- | --- | --- |
| `bkw_edition_ledger` | 四维世代台账（lexicon/catalog/restriction/telemetry） | `PRIMARY KEY (bkw_domain_slot)` |
| `bkw_lexicon_rules` | 词典映射与生效时间窗规则 | `PRIMARY KEY (bkw_rule_id)` |
| `bkw_active_gazetteers` | 在线主目录记录 | `PRIMARY KEY (vol_id)` |
| `bkw_staged_gazetteers` | 暂存待发布批次（坏行已隔离） | `PRIMARY KEY (bkw_batch_id, vol_id)` |
| `bkw_catalog_snapshots` | 历史目录世代全量快照 | `PRIMARY KEY (bkw_generation)` |
| `bkw_restriction_rules` | 禁售/停权独立约束表（不随目录回滚覆盖） | `PRIMARY KEY (vol_id, bkw_win_start)` |
| `bkw_telemetry_feed` | 双时点（采样/到达）遥测与实验观测流水 | 索引 `(vol_id, bkw_sampled_at)` |
| `bkw_issued_receipts` | 已签发回执与四维世代摘要台账 | `PRIMARY KEY (bkw_receipt_id)` |
| `bkw_runtime_state` | 授权凭据、Schema 版本与熔断开关状态 | `PRIMARY KEY (bkw_state_key)` |

## 3. HTTP API 端点与状态码

- `GET /healthz` → `200 OK`：返回 WAL 模式、各表计数、四维世代与熔断状态。
- `GET /routes` → `200 OK`：返回全部已注册路由清单。
- `GET /api/v1/editions` → `200 OK`：返回当前四维世代号与有效 Schema。
- `GET|POST /api/v1/alerts` → `200 OK`：执行主查询，返回 `matched_alerts`（按志书归并后的通知位条目，领头册携带 `cluster_members`、`part_role`、`notice_title` 等分组元数据）、`notification_slips`（按志书排列的通知单明细：工作名、全本/附件形态、领头册、正文/舆图/补遗成员与配额）、`quota_allocation`（每个志书通知位计 1；指定省域朝代零命中时为空对象）、词典解析、可见性决策、召回轨迹、遥测摘要及绑定世代的 `receipt`。
- `POST /api/v1/lexicon` → `200 OK` / `400 Bad Request`：写入或更新词典规则并递增 `lexicon` 世代。
- `POST /api/v1/catalog/stage` → `200 OK`：校验待发布批次，合法行写入暂存表，非法行原样返回至 `rejected`。
- `POST /api/v1/catalog/publish` → `200 OK` / `409 Conflict`：校验 `expected_generation` 乐观锁后签发新世代。
- `POST /api/v1/catalog/restore` → `200 OK` / `409 Conflict`：按历史快照恢复主目录并继续递增目录世代号，保留独立禁售约束。
- `POST /api/v1/restrictions` / `POST /api/v1/grants` / `POST /api/v1/telemetry` → `200 OK`：分别推进 `restriction` / `telemetry` 世代。
- `GET /api/v1/receipts/<receipt_id>` → `200 OK`（有效） / `409 Conflict`（世代已漂移） / `404 Not Found`。
- `POST /api/v1/receipts/<receipt_id>/feedback` → `200 OK` / `409 Conflict`（陈旧回执拦截）。

## 3.1 志书通知单分组与召回配额约定

- **一个志书一个通知位**：编目上同属一部志书的正文、舆图、补遗/勘误、附录等卷册，经显式工作号、词典等价组（`equiv_group`）、规范代码族（如 `GAZ-SJ-*` → `GAZ-SJ`）、共享志书标签与题名正名多重信号并查集归并，在 `matched_alerts` 中只产出一个通知位条目（`vol_id` 为领头册），全部成员见 `cluster_members` 与 `notification_slips[].members`。
- **领头册意图感知**：查询文本/扩展词含「舆图/地图」时领头舆图卷，含「补遗/勘误」时领头补遗卷；仅以书名检索时以正文代表册领头。通知单 `notice_title` 与 `arrival_kind`（`complete_set` 全本含附件 / `main_only` 仅正文 / `attachments_only` 仅附件 / `unclassified`）明确告知到的是全本还是附件。
- **订阅标签独立召回**：BM25 词路零命中时，卷册 `tags` 或元数据 `subscription_tags/watch_tags/keywords` 等与查询订阅词对齐的卷册仍经第二通道召回（命中记 `bkw_subscription_tag_recall`，`bm25_raw=0`），再与词路结果做 RRF 融合，避免冷启动误杀新到附册。
- **省域朝代硬分区**：传入 `zone`（`province_era`）时只在该分区内召回；零命中即返回空 `matched_alerts`/`notification_slips` 与 `quota_allocation={}`，轨迹记 `bkw:zone_strict_empty_quota_held_no_cross_zone_backfill`，严禁放宽到外省异代卷册补位。不传 `zone` 时维持全语料召回。

## 4. CLI 子命令约定

- `python3 -m bookwatch init-db [--force]`：建表并幂等装载 `sample_data/baseline_seed.json`。
- `python3 -m bookwatch status`：打印当前数据库状态与四维世代。
- `python3 -m bookwatch match-arrivals --query "..." [--at ...] [--zone ...]`：执行单次查询并输出结构化 JSON。
- `python3 -m bookwatch demo-dirty`：一键演示脏查询退化、零结果轨迹与坏行隔离。
- `python3 -m bookwatch stage / publish / restore / verify-receipt / feedback`：直接从终端验证目录发布、回滚与回执防漂移。
