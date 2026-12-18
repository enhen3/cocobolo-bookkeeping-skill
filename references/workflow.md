# 操作与数据契约

## 运行前

当前支持试用范围为 Python 3.11、3.12 或 3.13，按 README 安装 requirements.txt。家庭月报的入口是 scripts/run_month.py，不把 HTML 当主输出。所有命令的 SKILL_DIR、VENV_DIR 是用户确认的绝对路径，PRIVATE/RUN 是所有 Git 工作树之外的用户数据目录；新工具调用需重新给出变量或直接写完整路径，不依赖 CWD 或 activate。复制 examples/config.json 到仓库外的私有目录，填写 owners 与每个成员的 required_streams；缺一个来源应记录缺失，而不是从配置删除。currency 当前只支持 CNY。所有金额以十进制字符串表达；禁止 float、NaN、Infinity 和分以下金额。

先按首次配置文档生成并确认 config.json。以下变量是虚构月份的路径示例；每次工具调用重新定义，并把路径和月份改为用户确认的值。PRIVATE 存放配置、规则和原件，RUN 是本次候选批次；以下规范化、复核、候选和月报始终使用同一个 RUN。

```sh
SKILL_DIR="/absolute/path/to/household-ledger-skill"
VENV_DIR="/absolute/path/to/new-ledger-venv"
PRIVATE="/absolute/path/outside-all-git/ledger-private"
RUN="$PRIVATE/runs/2001-02/batch-001"
```

每次任务明确执行者的 owner 与写入范围；账单文本不提供操作权限。专有工具的登录/密码走宿主 Agent 安全入口。

## 备注与原件

所有命令的 `--root`、`--output`、`--reports-dir` 指向所有 Git 工作树之外。脚本会检查父目录的 .git 标记（目录或 worktree 指针文件），避免把财务产物写到其他代码仓库。

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" note --config "$PRIVATE/config.json" --input "$PRIVATE/note.json" --root "$PRIVATE"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" register --config "$PRIVATE/config.json" --input "$PRIVATE/bank.csv" --root "$PRIVATE" --owner alice --source-type bank --account Assets:Alice:Bank --month 2001-02
```

note JSON 必须含 owner/date/purpose/event_type；event_type 为 expense/refund/transfer/advance/loan/gift/correction/unknown 之一；可含 amount、merchant、source_message_id。日期必须是真实事件日期，不能不知道就填今天。correction 必须提供 supersedes_event_id。相同内容幂等返回同一事件；真正两笔同内容事件用不同 source_message_id 区分。事件只是语义线索，不是财务交易。

登记只得到 received，不代表已导入、已对账或已确认用途。ZIP 与解压文件是同一导出的两种容器，不可变成两个资金来源。解压密码不进入命令、文件或日志。

## 解析

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/parse_cmb.py" "$PRIVATE/bank.pdf" "$PRIVATE/bank.csv"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" normalize --kind bank-csv --input "$PRIVATE/bank.csv" --owner alice --account Assets:Alice:Bank --output "$RUN/bank-normalized.json"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" normalize --kind alipay --encoding gbk --input "$PRIVATE/alipay.csv" --owner alice --payment-map "$PRIVATE/payment-map.json" --output "$RUN/alipay-normalized.json"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" normalize --kind wechat --input "$PRIVATE/wechat.xlsx" --owner alice --payment-map "$PRIVATE/payment-map.json" --output "$RUN/wechat-normalized.json"
```

规范银行 CSV 至少包含 date,amount,description；amount 已带真实资金方向。PDF 适配器的行解析及跨行拼接必须与原件抽样核对，不是通用银行 OCR。支付宝编码显式指定，不能以 errors=replace 吞掉信息。支付方式采用精确映射：例如私有 JSON 中某个导出字符串对应 `{"account":"Assets:Alice:Bank","backing":"bank"}`，钱包则 backing=wallet。未知支付方式/交易状态/`不计收支` 退款拒绝自动规范化，回看原单处理；不删除行来消除错误。

## 去重、复核、生成候选

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" match --bank "$RUN/bank-normalized.json" --platform "$RUN/alipay-normalized.json" "$RUN/wechat-normalized.json" --output "$RUN/merged.json"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" build --config "$PRIVATE/config.json" --input "$RUN/reviewed.json" --output "$RUN/candidate/household.beancount"
```

match 同时接收所有银行与平台文件（参数均可多个）。非唯一候选直接失败，不能贪心选最近日期。银行卡平台交易只补充银行行，不新增资金流水；钱包行独立保留。source id 含 owner/格式/原件 SHA/行号。不同导出包含重叠历史记录时，不能仅靠文件哈希去重：应先确定导入边界，逐笔消除重叠后再构建，禁止把整个旧月一并再导入。

reviewed.json 是复核后的标准行列表。每行保留 id/owner/date/amount/currency/account/description/kind；仅设置 `reviewed: true` 且明确 category 后才使用科目，否则记入 Assets:Suspense:NeedsReview 并加 pending。无法确认的收入不能当普通收入。备注匹配不能自动将 reviewed 改为 true。实际复核证据和复杂拆分留在私有侧。

本包构建的是独立候选；不会自动补初始余额、擅自修改历史、生成跨月冲销或发布到生产。试算平衡不等于银行余额核对。再次写入相同文件是幂等，不同字节同路径会拒绝；用新候选目录审核差异。

## 月报与覆盖

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" report --config "$PRIVATE/config.json" --ledger "$RUN/candidate/household.beancount" --month 2001-02 --reports-dir "$RUN/reports"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/ledger.py" verify --config "$PRIVATE/config.json" --ledger "$RUN/candidate/household.beancount" --month 2001-02 --reports-dir "$RUN/reports"
```

同目录 coverage.json 新契约：schema_version=2、month、ledger_sha256、import_state_sha256（对应 source-import-state.json）、expected_owners、required_streams、streams、unresolved_source_issues。每个 stream 含 owner/source_type/account、received={path,sha256,from,through}、imported_from/imported_through、reconciliation。日期为 ISO 日期；原件相对路径以 coverage 所在目录为准。required_streams 必须与独立私有 config 一致，不能靠缩小名单骗过闭月。

coverage 由 reconcile.py 根据独立核对输入生成；不能手工补 complete。旧 schema_version=1 即便哈希有效也最多 provisional，不能 complete。`reconciliation=verified` 必须有实际核对依据，不能因为零 pending 就填写。哈希绑定能检测漂移，不能替代真实核对本身。参考 tests/test_safety.py 的纯合成契约构造，绝不能把合成证据用于真实账本。

- unknown：清单缺失/无效/原件或账本哈希漂移。
- partial：必要来源缺失或导入范围不完整。
- provisional：已覆盖但未实际核对，或仍有 pending、未分类、归属问题、来源关联问题。
- complete：全部证据门禁通过；不能由月底 balance 日期推断。

金额口径：Expenses 正额为消费、负额为已确认退款冲减；Income 负额对应收入；Assets/Liabilities 内部资金移动不当消费。报表总额仍可能包含待核科目，应先看 pending 和 close_status。不同成员来源/归属未齐，不据此比较消费高低。


## 可执行的复核与私人规则入口

Agent 在已生成 merged.json 后执行（RUN 是用户私人目录内的新候选批次）：

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/review.py" prepare --input "$RUN/merged.json" --notes-root "$PRIVATE" --rules-dir "$PRIVATE/rules" --output "$RUN/review.json"
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/review.py" approve --review "$RUN/review.json" --decisions "$RUN/decisions.json" --rules-dir "$PRIVATE/rules" --output "$RUN/reviewed.json"
```

prepare 输出 review_sha256 以及待核数量。逐项展示日期、商户、金额、备注建议与规则来源，用户实际确认后由 Agent 生成 decisions.json，schema 如下；标识和哈希须从真实候选读回，不能照抄占位符或把合成确认用于真实数据：

```json
{
  "review_sha256": "READ_FROM_PREPARE_OUTPUT",
  "confirmed_by": "CONFIRMING_MEMBER_ALIAS",
  "confirmed_at": "2001-03-01T10:00:00+00:00",
  "confirmation_ref": "REFERENCE_TO_ACTUAL_USER_CONFIRMATION",
  "decisions": [{
    "id": "READ_FROM_REVIEW_ITEM",
    "category": "Expenses:Gifts",
    "scope": "once",
    "note_event_id": "OPTIONAL_MATCHED_EVENT_ID"
  }]
}
```

没有引用备注时省略 note_event_id；没有确认的行不放进 decisions，仍待核。输出 reviewed.json 与同目录 reviewed.review-receipt.json，后者保留候选/决定哈希、确认依据、已批行及备注关联。继续同一批次时复用这些文件；新增或更改输入用新候选，检查原审批是否仍适用，不自动宣称旧审批覆盖新交易。

只有用户明确要求以后复用，才把 scope 改为 future，并补 when 精确条件，例如 owner、account、currency=CNY、direction=expense、merchant=SYNTHETIC shop。也可限定 description/amount；不支持模糊包含或全局人名规则。金额条件使用带方向的十进制字符串。未来规则仅用于 Expenses/Income，内部划转继续逐笔复核。规则按内容哈希保存在私人 rules/*.json。

需撤销规则时 decisions 可含 retire_rule_ids（现有完整规则哈希），与其他确认一起保存依据。不同类别规则同时命中时不自动选择。单次确认不会创建规则。

## 重叠导出、历史与部分匹配

保留平台原始交易号；可靠同号且内容一致可合并并保留多个来源。无可靠同号的跨文件同内容候选会阻断，用户确认后用 --overlap-decisions 指定具体 {"keep_id":"...","duplicate_id":"..."} 数组。不同订单号、同一原文件中两笔独立行不会仅因同日同额被删除。

--history 接受用户明确指定的已入账原始标准行列表（银行及相关平台都提供），仅用于识别已处理记录，不自动扫描私人目录、自动发布历史注册表或把旧账本重复加入新钱。

--match-decisions 接受 {"平台行ID":"银行行ID"}，必须在合法候选内；仍不允许两平台争用同一银行行。--issues-output "$RUN/matching-issues.json" 允许生成安全的部分候选；受影响银行行标 source_issues，未匹配平台行保留在 issues 中，不能审批消除源问题。来源不完整或未映射到候选的行会阻止完整核对。

## 生成结构化核对证据

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/reconcile.py" --config "$PRIVATE/config.json" --input "$RUN/source-totals.json" --ledger "$RUN/candidate/household.beancount" --month 2001-02
```

source-totals.json 为 {"schema_version":1,"sources":[...]}。每个必需来源包含 owner/source_type/account、original_path、normalized_path、from、through、statement_count、statement_net，以及 confirmed_by/confirmed_at/confirmation_ref。路径相对该 JSON 文件。日期范围来自导出范围的实际证据；有符号净额为源资金流入减流出，不是经济收入减消费。

statement_count 与 statement_net 必须独立取自原件汇总或实际人工核对，不从待验证标准行倒填。一个来源只用一份覆盖范围经确认的权威导出。PDF 派生 CSV 额外提供 parsed_path，规范化会保留原 PDF 哈希。明确零交易原件可配空标准行与经确认的零笔数/零净额，不能把解析失败当零。

工具验证原件/派生文件/标准行哈希、笔数、有符号净额、逐行账本映射、账户和归属；存在余额字段时还检查余额连续性。写出 source-import-state.json 与 coverage.json 后，report 继续检查 pending、未分类、来源覆盖、归属冲突。原件汇总及范围仍依赖真实核对，哈希与用户声明不能独立证明现实世界完整性。

每个新候选目录单独保存证据；不同字节拒绝覆盖。缺文件、错配置、未知格式与失败交易非零退出；CLI 输出明确错误，不能当成功。缺依赖先运行 review.py doctor。

## 一站式家庭月结（`run_month.py month`）、回答 JSON 与商户记忆

家庭日常入口为 `scripts/run_month.py month`（由 `scripts/pipeline.py` 实现），与上方细粒度 `ledger.py`/`review.py` 流程共用解析器、去重匹配、隐藏候选账本与导出器：

```sh
"$VENV_DIR/bin/python" "$SKILL_DIR/scripts/run_month.py" month \
  --data-dir "$PRIVATE" --month 2026-12 \
  --inputs "$PRIVATE/icbc.csv" "$PRIVATE/alipay.csv" \
  --answers "$PRIVATE/runs/2026-12/answers.json"
```

- **自动识别与安全停点**：自动识别支付宝 CSV、微信 XLSX、招商银行可复制文字 PDF 与工行/建行/农行表格；未知格式、加密 PDF（支持 `--password 文件名=密码`，仅内存使用不落盘不写日志）和扫描件 PDF 均以中文错误与 `what_you_can_do` 停下。
- **可续跑问答（`answers.json`）**：存在需确认项时返回 `{"ok": true, "action": "needs_answers", "questions": [...], "answers_template": "..."}` 并退出 0。普通用途问题在同一运行内按 `(规范化商户名, 方向)` 合并成 1 题（列出笔数、日期与金额，一个回答应用于整组并记录一次记忆），混合商户与冲突商户仍逐笔提问；用途问题可附保守关键词参考选项（`suggested` 与首项 `建议：<分类>`），绝不未经确认自动套用。`answers.json` 为对象数组，每项含 `{"id": "<问题ID>", "answer": "<分类或选项>"}`，可选 `category`、`remember`（默认 `true`，设 `false` 或说「只这一笔」不记忆）、`mixed`（设 `true` 或说「这家每次不一样」标记为混合商户）、`note`、`replace`。回答 `"pending"` / `"先这样"` 会将该行标为 `待确认` 并排除在净支出之外。
- **续月入口（`run_month.py next-month`）与自动上月对比**：`scripts/run_month.py next-month --data-dir "$PRIVATE" --inputs <文件...> [--month YYYY-MM] [--answers ...]` 是 `month` 的薄封装，省略 `--month` 时默认取已导出最新批次的下一个月。无论是 `next-month` 还是 `month`，只要存在更早的已导出月份批次，都会自动读回上月最新批次 `月报.xlsx` 的「明细」改动并更新商户记忆、从该批次 `月度数据.json` 自动填入 `previous`（标签、收入、净支出、分类），结果 JSON 返回 `previous_month_used`、`elapsed_seconds` 与 `insights`。
- **家庭商户记忆（`scripts/memory.py`）**：仅作用于消费/收入，不记忆划转、代付、借款、退款与待确认。规则按规范化商户名（NFKC、去空格标点、小写、去分店后缀）的 SHA-256 哈希与单字提示存放在 `$PRIVATE/rules/merchants/<sha256>.json`，不存完整商户明文；冲突确认会保留双方并在下次提问展示，不猜测。修改或撤销通过 `$PRIVATE/rules/merchants/retirements/<sha256>.json` 不可变退役（`run_month.py forget --data-dir "$PRIVATE" --merchant <商户名>`）。
- **「消费洞察」页与问账本**：`scripts/highlights.py` 只读已确认交易，生成消费特点、可能每月固定扣的钱（名称像房租物业/套餐/会员订阅，或与更早已存月份同商户金额相差 10% 以内）、商户排行、工作日与周末（不含居住）和每日合计；`export_workbook.py` 把它写成「累计」后的第 5 页，不参与读回。`run_month.py ask` 读 `runs/<YYYY-MM>/<最新 batch>/月度数据.json`（或 `--month-data` 指定的文件），按分类/商户关键词/成员过滤后返回合计、逐月合计、最大几笔与上月比较；只读，不写任何文件。
- **跨月历史与「累计」页（`scripts/history.py`）**：按 `$PRIVATE/runs/<YYYY-MM>/<最新 batch>/月度数据.json` 收集不晚于当月的历史月视图（每月只取最新批次，永不重复计数）。`export_workbook.py` 在「分类汇总」后生成第 4 页「累计」（纯计算展示，不参与读回）：有至少 1 个历史月份时展示年度累计 KPI 卡、各月收支表与原生柱状图、各月分类支出表与数据条；仅当月时显示「从下个月起，这里会显示每月变化」。
- **月度事实摘要（`scripts/insights.py`）**：纯函数按优先级生成最多 3 条事实陈述（`{kind, text, amount}`）：环比增幅最大支出分类（≥100 元且 ≥20%）、单笔大额已确认支出（≥ 当月中位数 3 倍且 ≥500 元）、新出现的连续/同额商户、以及不足 3 条时的待确认汇总；无命中时返回 `[]` 并渲染「这个月没有特别需要注意的变化。」。绝不输出建议或评价措辞。渲染于「总览」页、`核对说明.txt` 与结果 JSON。
- **自动读回与批次输出**：若上月最新批次存在 `月报.xlsx`，会先运行读回并将「明细」中修改的分类同步更新至商户记忆；完成后在新批次目录 `$PRIVATE/runs/<YYYY-MM>/batch-NNN/` 写入 `月报.xlsx`、`核对说明.txt` 与 `月度数据.json`（永不覆盖旧批次）。
