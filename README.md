# 作文批改

规则打底 + 模型点评，非纯大模型。面向语文教研组的单篇作文批改与修订，不做通用聊天壳。

## 两层职责

- **程序先算（硬事实，模型不得改写）**：字数、段数与段落字数、开头/结尾占比、段落离散度、
  长句、逗号连句、口头词重复、空泛词密度、错别字（对照表）、中英标点混用，
  以及按评分细则算出的内容/结构/语言/规范四维得分、总分与等级。
- **模型再判**：写综述、写分层批注（字词/句子/段落/篇章）、写局部可采纳修订、指出 3-5 处优点。
- **证据先行**：模型最多 5 步 tool-or-final，先用 7 个只读工具读段落、问题、维度与来源，再收口；确认时逐工具重放并比对 SHA-256。

正式产物：**作文批注与修订稿**。任一门禁未过即整体失败，不落库、不伪造成功。

## 样例上的实测事实

合成样例是一篇七年级记叙文（527 字 / 7 段 / 16 句），刻意埋入 4 处错别字、1 个 97 字长句、
1 处逗号连句、1 处「然后」重复、3 段中英标点混用、1 段过短：

| 维度 | 结果 |
| --- | --- |
| 规则命中 | 11 处（阻断 5：4 错别字 + 1 长句；提醒 6：逗号连句、口头词、3 段标点、段落失衡） |
| 四维得分 | 内容 100 / 结构 92 / 语言 82 / 规范 59 |
| 总分 | 87.3（良好） |
| 门禁 | 七族 18 项全过；批注 11 条、修订 5 条、优点 3 条 |

同一份输入在任何机器上得到同一组数字、同一个 `EG-` 复核编号。

## 快速开始

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python -m essay_grading intake --input examples/essay-grading-case.json --out draft.json
LLM_BASE_URL=... LLM_MODEL=... python -m essay_grading run \
  --input examples/essay-grading-case.json --db build/essay-grading.sqlite3
python -m essay_grading export --review-id EG-xxxxxxxxxxxx --out sheet.md
uvicorn essay_grading.iface.web:app --reload
```

CLI 十三条命令：`intake / run / agent / show / export / revise / confirm / history / doctor / settings-show / settings-set / settings-clear / settings-probe`。
Web 七页：`/`、`/workbench`、`/detail/{id}`、`/method`、`/assistant`、`/settings`、`/about`；端点：`POST /agent/reviews`、`GET /`、`POST /intake`、`POST /reviews`、`GET /reviews`、`GET /reviews/{id}`、
`GET /reviews/{id}/card`、`GET /reviews/{id}/sheet`、`POST /reviews/{id}/edits`、
`POST /reviews/{id}/confirm`、`GET /sample`、`GET /healthz`。

失败语义：未配置模型、超时、非 2xx、空响应、非法 JSON、缺键多键、任一门禁未过都显式失败
（CLI 退出码 3，Web 502/422），不会写出成稿。

## 门禁（七族 18 项）

| 族 | 项数 | 检查内容 |
| --- | --- | --- |
| G1 结构 | 6 | 综述 80-500 字；批注键集与层级枚举；修订键集；优点 3-5 条且 15-120 字；批注与修订条数不超过问题数；单条修订 ≤200 字 |
| G2 覆盖 | 3 | 批注覆盖全部程序问题；修订覆盖全部阻断问题；所有引用可解析 |
| G3 一致 | 3 | 字数/总分/段数声明与程序一致；不得否认已知错别字；等级声明与程序一致 |
| G4 证据 | 3 | 引文逐字出自对应段落；修订原文逐字来自作文且确有改动；优点引文逐字可查 |
| G5 可执行 | 1 | 每条建议含可直接照做的动作词 |
| G6 引用 | 1 | 锚点可解析到段落或 DOC |
| G7 禁用 | 1 | 无「无需修改/完美/忽略/代写」等掩盖手法，无改分表述 |

## 边界

- 只覆盖词表与规则能命中的问题：暗示、反讽、立意偏题、素材真伪识别不了；
- 错别字依赖对照表，未做全文语言模型纠错；
- 难度与分数是确定性公式，不是真实阅卷员评分；
- 无真实学生语料与教研评分，批注质量需人工复核；未做并发压测与多用户权限隔离。

## 目录

```text
essay_grading/
  domain/       spec / facts / model / gate / render / store / engine
  iface/        Typer CLI / FastAPI Web
  templates/    工作台
examples/       合成输入（527 字记叙文）
docs/           商用标准、AI 能力边界、构建状态
tests/          契约 / 事实 / 模型 / 门禁 / 流程
```

## 开发边界

- Python 3.10+；`httpx` 是运行依赖（模型客户端），`pytest`/`ruff` 只在 dev extra。
- 不在仓库提交真实 Key；`.env.example` 仅列变量名。
- CI 用合成 OpenAI 兼容端点跑真实模型路径，不使用真实 Key。

## 作者

Anastasia Wells · GitHub @wuAnastasia Wells105-jpg · VictoriaParrett@outlook.com
