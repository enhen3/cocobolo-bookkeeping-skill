# Changelog

## 1.0.0-preview.20261218 (one-off answers stay one-off; 消费洞察 and 问账本)

- 2026-12-18: 新增「问账本」：`scripts/run_month.py ask` 按分类、商户关键词、成员和月份（或整年）回答「花了多少」，返回一句白话 `answer_text`、逐月合计、最大几笔，单月自动和上一个整理过的月份比较；待确认的钱单独说明，不算进合计。认不出的分类或成员直接说明，不猜。`SKILL.md` 规定助手只转述程序算出的数字。
- 2026-12-18: 工作簿新增第 5 页「消费洞察」（`scripts/highlights.py`，只展示、不读回）：这个月的消费特点（最大开销、周末与工作日、小额支出）、可能每月固定扣的钱（房租物业、套餐会员订阅、连续几个月金额相近的扣款，附一年估算）、按金额和按次数的商户排行、工作日与周末对比、每日支出日历色块。`核对说明.txt` 与返回 JSON 的 `highlights` 同步给出。思路参考了开源项目 Hessel2333/payment_record_analysis（MIT）的消费画像和热力图，代码为独立实现。
- 2026-12-18: 演示输出目录里多放一份 `月度数据.json`，方便演示时直接问账。自带 11 月演示的收入、净支出、结余和待确认数字不变。

- 2026-12-18: 回答里说了「只这一笔」（或其他不记商户的回答）后，同一个月再加进同一家商户的新交易重跑时，不再悄悄沿用上次的回答。`runs/<月>/applied-NNN.json` 里的用途回答现在记下它当时覆盖的交易（`scope_ids`）；同样几笔重跑照旧不再问，多出新的一笔就整组重新问一次。
- 2026-12-18: `SKILL.md` 写明 `round_note` 每轮必须在第一条提问消息里发一次，不管有没有 `suggested_batch`。以前只有批量确认时才提醒发它，只剩逐笔问题时用户可能不知道确认会被记住、也不知道可以说「只这一笔」。

## 1.0.0-preview.20261204 (fewer questions, Excel only)

- 2026-12-04: 同一个月回头再整理时，上次已经回答过的问题（例如退款）不再重问，只问上次选了「先待确认」的几笔；每次导出会在 `runs/<月>/applied-NNN.json` 记下已确认的回答（不含待确认）。回答里出现这一轮没有的问题编号（例如沿用上一轮的 `batch-open`）会直接说明对不上，不再悄悄忽略。
- 2026-12-04: 第一次整理少问很多：建议分类的关键词从 6 类约 20 个词扩到全部 10 类支出（面馆、火锅、诊所、药店、花店、网课、电影院、商城等），收入按备注里的「工资」「稿酬」等给建议；没有建议的几笔（包括没写商户的银行流水）合成一张编号清单 `open_batch`，一次回复「1 通讯、2 餐饮、4 先待确认」即可。自带 11 月演示从 33 个问题变成：一张 26 笔的「都对」清单、一张 6 笔的编号清单、1 个退款问题；数字不变。
- 2026-12-04: 每月只输出一份 Excel/WPS 工作簿（外加核对说明）。去掉分享长图和 PDF（`scripts/export_share.py`、`docs/images/share.jpg`），避免在缺中文字体的电脑上出现方块字；Pillow 仍作为读取银行 PDF 的依赖保留。
- 2026-12-04: 回答分类时附带「只这一笔」「这家每次不一样」「以后也这样」或「建议：」「改成」等字样不再报「不在家庭分类列表里」，`scripts/pipeline.py` 会自己取出分类名；同时提到两个分类仍视为不明确。「先待确认」也按待确认处理。
- 2026-12-04: 家庭月报的 `close_status` 改为按本次实际能知道的情况给出（`complete` / `provisional` / `partial`），并新增白话 `status_text`（如「交来的账单都已确认完。」）。全部确认后不再显示「来源证据不足」；严格的逐来源覆盖校验仍保留在内部机器报告里。
- 2026-12-04: 开场白不再说账单「不上传」，改为说明账单存在本地、整理时读到的内容可能经过助手的模型服务，与 README「隐私」和 `references/privacy.md` 一致；README 删去过期的 404 提示；`references/visual-demo.md` 标明 Fava 自 1.0 起为可选并改用 `requirements-fava.txt`。
- 2026-12-04: 用途提问按收支方向措辞：收入写成「从「对方」收到 … 这是什么收入？」，不再写成「付给 … 这是什么开支」；只有银行流水号时说「账单只有一串流水号」，不再说「只有商户名」。

## 1.0.0-preview.20261203 (share-ready polish)

- 2026-12-02: 新增 `constraints.txt` 锁定全部 16 个依赖版本（与 `references/dependency-license-snapshot.json` 完全一致），`scripts/bootstrap.py` 安装时自动传入 `-c constraints.txt` 并将约束文件纳入缓存摘要，CI 同步使用 `-c constraints.txt`，确保分享给他人后安装结果长期可复现。
- 2026-12-02: 优化首次整理账单的确认体验：`scripts/pipeline.py` 在 `needs_answers` 返回中提供一次性 `round_note`（记忆规则与数据提醒不再在每题重复），并将 ≥2 笔带建议分类的商户合并为 `suggested_batch`（支持回复「都对」及按编号覆盖/单笔不记，仍由人确认、绝不自动套用）；同步更新 `SKILL.md`「对话守则」与「要问的话」。
- 2026-12-02: `scripts/run_month.py` 将内部文件 `候选账.beancount` 与 `机器报告/` 移入 `.内部/` 隐藏子目录，家庭输出目录只保留月报、分享长图、PDF、核对说明与账单原件。
- 2026-12-02: 修复 `scripts/export_share.py` 分享长图「和上月比一比」图例文字与色块重叠问题，并在每根柱顶增加紧凑金额标注。
- 2026-12-02: 为 `scripts/build_distribution.py` 新增 `--refresh-hashes` 一键刷新 `distribution.json` 核心文件哈希，并在 `CONTRIBUTING.md` 补充说明。

## 1.0.0-preview.20261202 (onboarding & merchant memory)

- 2026-12-02: 新增面向 AI 助手的安装指引 `INSTALL_FOR_AI.md`（覆盖 Windows PowerShell / macOS / Linux、官方安装包下载、Claude Code 与 Codex 官方技能目录、WorkBuddy 与豆包工作「导入技能」步骤及免 `sudo`/不碰用户文件的安全边界），在 `README.md` 首屏增加「复制这句话发给你的 AI」推荐入口，并将其纳入 `release-files.json`（随 `skill-install` / `skill-market` 安装包一起分发）与分发回归测试。
- 2026-12-02: 重写面向普通家庭用户的 `README.md`（顶部醒目安装包下载入口与不要点 Code→Download ZIP 提示、三张虚构演示截图 `docs/images/overview.jpg` / `cumulative.jpg` / `share.jpg`、三步上手、续月与商户记忆、Claude Code 与 Codex 官方技能目录、隐私与不做清单，全程去编程黑话），并将三张虚构截图纳入 `release-files.json` 审阅清单与 `references/install.md` 入口衔接。
- 2026-12-02: 洞察不再把房租/物业等固定支出和上月相近金额的重复支出当成「单笔异常大额」；「累计」分类表尽量一页打完，过长时在分类表前分页并重复表头；总览和分享图的待确认改为人话（如「12-03 招商银行 147.20 元（爱人）」），银行流水号在提问里显示为「银行流水（未写商户）」。
- 2026-12-02: Group unconfirmed purpose questions by `(normalized merchant, direction)` within a run (keeping mixed and conflicting merchants per-row) with optional conservative keyword suggestions (`建议：<分类>`, never auto-applied); add `scripts/run_month.py next-month` (auto-defaulting to the month after the latest stored batch, auto-filling `previous` from stored `月度数据.json` in both `next-month` and `month`, returning `previous_month_used` and `elapsed_seconds`, plus `"接着整理 X 月"` trigger in `SKILL.md`); add cross-month history aggregator (`scripts/history.py`) and 4th computed workbook sheet `累计` (YTD KPIs, monthly table + native column chart, category-by-month table + data bars, single-month placeholder note, no double counting across multiple batches, read-back untouched); add factual monthly insights (`scripts/insights.py`, 「这个月值得注意的 3 件事」) rendered on `总览`, share PNG/PDF, `核对说明.txt`, and result JSON.
- 2026-12-02: Add plain-Chinese first-meeting welcome script and 3-question onboarding flow in `SKILL.md`, one-shot `scripts/run_month.py month` pipeline (`scripts/pipeline.py`) with automatic statement detection, encrypted/scanned PDF stops, resumable Q&A (`--answers`), previous-month workbook readback, and batch export (`月度数据.json` + 4 family outputs), plus household-wide hashed merchant memory (`scripts/memory.py`, `run_month.py forget`) that remembers confirmed purposes by default, handles mixed/conflicting merchants safely, and never stores merchant plaintext in rule files.
- Family-facing result is one Excel/WPS workbook per month, plus a share PNG and a PDF of the overview. The workbook follows the approved November sample: overview, editable detail rows with stable ids, and a category summary. Charts are not fit-to-page.
- Keep Beancount 3.2.3 as the hidden candidate ledger. Fava stays optional and is no longer part of the default install or the default doctor check.
- Add a parser entry for Alipay CSV, WeChat XLSX, CMB text PDFs, and synthetic table layouts for ICBC, CCB and ABC. Encrypted BOC and BoCom PDFs ask for a password. Scanned PDFs are reported and not OCR'd.
- First run builds a private virtual environment from a host Python 3.11+, using binary wheels and the Tsinghua, Aliyun, then PyPI indexes. A user-level Python install happens only after an explicit yes, and only inside the household data folder.
- Next month can read back category, note and status by transaction id. A broken workbook is skipped instead of guessed.
- Docs for households, a security note, parser contribution steps, and issue templates. CI covers Ubuntu, macOS and Windows on Python 3.11–3.13.
- Windows runs in UTF-8 mode. Text files stay LF so the pinned source hashes match a Windows checkout.
- 2026-12-02: Fit all 10 「明细」 columns onto one landscape A4 width at 100% scale (still no `fitToPage`), wrap long merchant/note cells with dynamic row heights, and repeat rows 1–4 via sheet-local `Print_Titles` so headers never bleed onto 「总览」 or 「分类汇总」.
- 2026-12-02: Remove the 200-row cap on 「明细」 validations/formatting and 「分类汇总」 pending totals, reject duplicate transaction ids on read-back, auto-detect GBK/GB18030 for Alipay/bank CSVs, validate calendar dates and split-column signs, support 3+ household members on the share image, reuse private standalone Python across bootstrap runs, and align prompt categories with the taxonomy.
- 2026-12-02: Add the `skill-install` zip variant (`scripts/build_distribution.py --variant skill-install`) with `SKILL.md` at archive root, GPL notices preserved, and `tests/` + `.github/` excluded. README now tells ordinary users how to unzip that install package into a folder and import it in WorkBuddy or 豆包工作.
- 2026-12-02: Add the `skill-market` zip variant (`scripts/build_distribution.py --variant skill-market`) with a dependency-free Tencent WorkBuddy open-platform validator (root `SKILL.md`, 8 required frontmatter keys, `household-ledger-skill` name check, ≤3 `examples_zh`/`examples_en` inline entries, quoted `: ` check, ≤3 MiB compressed/uncompressed, directory depth ≤2, and no `__MACOSX`/`.DS_Store`/dot-dirs) and update `SKILL.md` frontmatter with quoted values and 3 Chinese/English examples.

## 2026-11-05 — Cocobolo branding

- Public repository and display title renamed to Cocobolo Bookkeeping Skill. Download, image, issue and maintenance links use the new repository.
- Accounting code, synthetic fixtures, license and the installed skill identifier `household-ledger-skill` remain unchanged.


## 0.3.0-preview.20261028.6 (Chinese onboarding and native Fava example)

- Lead README with user outcomes, a reviewed native Fava synthetic screenshot, a workflow diagram and a short install-to-first-result path. Preserve detailed installation/history evidence in references.
- Pin the reviewed JPEG hash for worktree/staged/history/package validation; omit only the image from RED alongside existing Git/CI exclusions. Ledger behavior, dependencies and license terms are unchanged.

## 0.3.0-preview.20261028.5 (public download notice correction)

- Replace the obsolete unpublished-download sentence in COPYRIGHT.txt with the official public repository URL.
- Align current version metadata and clarify that the former private-maintenance note is historical; license terms, third-party notices, dependencies and functionality are unchanged.

## 0.3.0-preview.20261028.4 (public source snapshot)

- Establish an independent public source repository with project author Soren and no internal Git history.
- Update source-ZIP download instructions and truthful public distribution metadata; preserve accounting behavior, dependencies and license.
- Keep local Fava/read-only, cloud-agent privacy, tool-cost and untested-platform boundaries explicit. RED is format-adapted only, not listed or runtime-verified.

## 0.3.0-preview.20261028.3 (publication documentation and author privacy)

- Normalize this project owner’s Git display name to Soren while retaining commit content and timestamps; historical commit hashes changed.
- Clarify source-ZIP installation, model costs, cloud-agent data flow and source-only distribution scope.
- Preserve accounting code, dependencies, license and earlier candidate packages; repository publication remains a separate step.

## 0.3.0-preview.20261028.2 (native Fava default entry)

- Open the upstream Fava income statement directly from the root URL and primary startup URL; retain candidate status only as an optional sidebar link.
- Align README, Skill and recording instructions; add focused default-entry/startup regressions.
- Preserve accounting logic, fictional data, candidate approval state, dependencies and license. Keep .1 packages unchanged.

## 0.3.0-preview.20261028.1 (local Fava candidate visualization)

- Add pinned Fava 1.30.16 dependency and MIT/upstream dependency notices, without bundling implementation or private dashboards.
- Add localhost-only, read-only monthly snapshots, visible candidate/pending/coverage status, native Fava charts and source drilldown; block arbitrary runtime directives and external page assets.
- Add an independent 16-transaction fictional month, duplicate and real-human confirmation stops, separate automated self-test, and non-overwriting recording reset.
- Add targeted regressions for amounts/refunds, empty/error states, read-only requests, ambient data isolation and duplicate imports; retain original accounting algorithms and GPL-2.0-only.

## 0.2.0-preview.20261028.1 (clear processing feedback)

- Add backward-compatible CLI summary fields without inferred duplicate counts or production-posting claims.
- State monthly report period, filters, candidate count, no-truncation scope and pending financial amounts accurately.
- Add verified synthetic scenarios and seven focused regressions; preserve accounting algorithms, dependencies and license.

## 0.2.0-preview.20261027.3 (private onboarding documentation fix)

- Use explicit venv/interpreter and script paths throughout first-use and workflow instructions; clarify Python versions and variable scope.
- Explain authenticated private download, archive unwrapping, project installation, required permissions and tested platform limits.
- Refresh private-sync status and candidate metadata; retain .2 packages unchanged. No accounting logic, dependency or license-term changes.

## 0.2.0-preview.20261027.2 (local GPL candidate)

- License the project-owned content under GPL-2.0-only, with author Soren and verbatim GPLv2 text; remove the previous candidate's sale/service restrictions.
- Retain Beancount and ledger algorithms; preserve third-party notices and source/provenance records.
- Correct the maintenance receipt license field and keep the public download location explicitly unpublished.
- Version .1 below is historical; its custom license is not an additional condition on this version. No remote publication or push performed.

## 0.2.0-preview.20261027.1 (local review only)

- Prepare github-full and redskill builds from the same unchanged ledger implementation.
- Add self-consistent manifests, core-integrity and format checks, reproducible repacking tests, and beginner installation/upgrade guidance.
- Add user-confirmed custom Chinese LICENSE.txt; dependency-license compatibility and final release approval remain pending. Do not distribute, publish or push.

## Historical internal-maintenance note (before public distribution)

- Document shared GitHub maintenance, receiver-side production acceptance, and the goal of future free sharing while keeping the repository private.

## 0.2.0

- Guard cross-export duplicates while retaining distinct same-day/same-amount transactions and source IDs.
- Reject unparsed PDF transaction lines and balance gaps; report their location.
- Require structured source counts, signed totals and row-to-ledger evidence for complete closure; legacy evidence remains provisional.
- Add first-use configuration, review queues, explicit approvals, private scoped rules, receipts and Chinese reports.
- Add isolated macOS/Linux synthetic CI, first-use replay, historical/package privacy checks and runtime data-flow documentation.
- Keep PRIVATE-only maintenance, undecided license and separate MM1 consumer verification.

## 0.1.1

- Refuse financial output inside any Git worktree, not only the skill repository.
- Add a regression proving the guard also protects other projects.

## 0.1.0

- Extract reusable household-ledger rules into an installable Skill bundle.
- Add explicit-path candidate workflow, immutable notes and source registration, strict joint matching, reviewed Beancount generation, and evidence-gated reports.
- Retain private production rules and Dashboard outside this repository.
- Add synthetic tests, two-run end-to-end acceptance, privacy allowlist and private-only release/readback tooling.
