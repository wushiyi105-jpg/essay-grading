# 页面与接口

## 七页

| 路径 | 页面 | 作用 | 主要数据 |
| --- | --- | --- | --- |
| `/` | 落地 | 一句话说明“先算事实、再写批注”，四步流程与统计 | 静态文案 |
| `/workbench` | 工作台 | 载入/粘贴作文 JSON，运行证据规划并生成批注稿；列出历史记录 | `GET /sample`、`POST /agent/reviews`、`GET /reviews` |
| `/detail/{review_id}` | 批注详情 | 字数/段数/总分/问题 KPI，综述、四维、结构要素、逐段批注、修订表、问题与优点、规划轨迹、摘要 | `GET /reviews/{id}`、`GET /reviews/{id}/sheet`、`POST /reviews/{id}/confirm` |
| `/method` | 方法 | 硬事实怎么算、模型自由度、18 项门禁分组 | 静态文案 |
| `/assistant` | 模型助手 | 7 个只读工具、真实规划形状、模型禁止项 | 静态文案 |
| `/settings` | 设置 | BYOK 地址/模型/密钥保存、末四位掩码、探测、清除 | `GET/POST /api/settings`、`POST /api/settings/probe`、`POST /api/settings/clear-key` |
| `/about` | 可靠性 | 失败路径、确认时重算项、已知边界 | 静态文案 |

基模板 `base.html` 提供统一导航与版本号；样式来自 `static/app.css`，由 `/static` 挂载。
截图位于 `docs/screenshots/`：桌面 7 页 + 移动工作台/详情，共 9 张。

## 接口

- `POST /intake`：只算硬事实，不调用模型，返回草稿。
- `POST /reviews`：单次模型批改（保留阶段 B 兼容路径）。
- `POST /agent/reviews`：证据规划路径；`ModelError`→502，`GateRejected`→409（带 `failures`），`PlanError`→409，输入错误→422。
- `GET /reviews`：`{reviews, summary}`，供工作台历史列表。
- `GET /reviews/{id}`：完整 `facts`、`output`、`gate`、`agent_plan` 与四个摘要。
- `GET /reviews/{id}/card`：卡片摘要（条数与得分）。
- `GET /reviews/{id}/sheet`：Markdown 成稿下载。
- `POST /reviews/{id}/edits`：局部改写后重跑门禁，生成新 `EG-` 编号。
- `POST /reviews/{id}/confirm`：先重放工具观测，再重跑门禁，最后校验摘要；不一致返回 409。
- `GET /healthz`：版本与存活。

## BYOK

设置页写入本机 SQLite `ai_settings` 单行表：`base_url`、`model`、`key_sealed`、`updated_at`。
密钥用固定盐派生密钥后按 nonce 异或封印，读取时只回 `••••末四位`；数据库有配置时优先于
`LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`。Web 的 `/agent/reviews` 与 CLI 的 `run`/`agent`
都会先 `apply_env()`，避免“设置页保存了但请求仍读旧环境变量”。

## 失败语义

| 情况 | Web | CLI |
| --- | --- | --- |
| 未配置模型 | 502 | 退出码 3 |
| 超时 / 非 2xx / 非 JSON | 502 | 退出码 3 |
| 门禁未过 | 409 + `failures` | 退出码 3 |
| 规划越界（final 先于工具、超 5 步、参数非法） | 409 | 退出码 3 |
| 确认前内容/摘要被改 | 409 | 退出码 3 |
