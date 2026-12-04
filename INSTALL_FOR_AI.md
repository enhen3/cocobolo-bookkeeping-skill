# Cocobolo_AI记账skill — 给 AI 助手的安装说明

> 本文件供 AI 助手阅读和执行，不是给家庭成员看的。版本：`1.0.0-preview.20261204`。

## 这份说明给谁

你正在为一个普通家庭安装「**Cocobolo_AI记账skill**」（技能标识 `household-ledger-skill`）。

### 必须遵守的安全边界
- **禁止提权**：全程不需要 `sudo`、管理员权限或系统级授权。
- **不改系统环境**：不要安装或升级系统级 Python、Homebrew 或其他全局软件；不要对系统 Python 执行 `pip install`。
- **只动目标目录**：不要修改技能目录（及用户明确同意的目标文件夹）之外的任何文件。
- **安装阶段不碰隐私文件**：不要读取、扫描或搜索用户的其他文档、「下载」文件夹或任何真实账单文件。
- **安装专用 Python 必须先问**：后续真正试跑或记账时，如果电脑上没有可用的 Python 3.11+，必须先用中文征得用户明确同意并等待回复；用户明确说同意之前，绝不传入 `--consent-install-python`。
- **对人只说白话**：安装完成或中途需要沟通时，用通俗中文对用户说话，**不要**出现 `bootstrap`、`doctor`、`payment-map`、`Beancount`、`venv`、`CLI`、`JSON` 等术语。本文里的 `doctor` 仅作你内部的参考检查；即便运行了，也不要把原始 JSON 贴给用户。

## 先判断自己是哪种助手

先确认你当前的运行形态：

- **WorkBuddy**：可继续，但没有公开稳定的内部技能目录，解压到用户同意的普通文件夹后，需停下来请用户手动点「导入技能」。
- **豆包工作**：**必须处于「本地电脑模式」**。如果当前只是云端聊天、无法访问用户这台电脑上的本地文件或运行本地命令，立刻停下来用白话说明情况，请用户切换到「本地电脑模式」后再把刚才那句话发给你一遍。
- **Claude Code**：可继续，直接安装到官方用户级（或用户所在项目的项目级）技能目录。
- **Codex**：可继续，直接安装到官方用户级技能目录。
- **其他助手**：仅当你能在这台电脑上联网下载文件、创建文件夹、解压 zip、并运行本地 Python 时才继续；否则停下来，把官方安装包链接发给用户，请他手动下载后把 zip 或解压好的文件夹交给你：
  - 官方安装包：`https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip`
  - 最新发布说明：`https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest`

## 下载官方安装包（优先）

### 若当前目录已是本技能目录
如果你已经处在包含本技能 `SKILL.md`（frontmatter 中 `name: household-ledger-skill`）的文件夹内，且 `SKILL.md` 与 `scripts/run_month.py` 都在该文件夹第一层，可跳过下载，直接使用该目录进入「解压到哪里」（按需复制到目标技能目录）或直接进入「验证」。

### 下载官方 zip 到临时目录
优先下载以下**唯一官方安装包地址**（不要乱存到用户的文档目录，先存到系统临时目录）：

```text
https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip
```

**macOS / Linux（bash / zsh）：**

```sh
TMP_DIR="$(mktemp -d)"
ZIP_PATH="$TMP_DIR/household-ledger-skill-preview.zip"
HTTP_CODE="$(curl -sSL -w "%{http_code}" -o "$ZIP_PATH" "https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip")"
echo "HTTP=$HTTP_CODE"
unzip -tq "$ZIP_PATH"
```

**Windows（PowerShell）：**

```powershell
$tmpDir = Join-Path $env:TEMP ("cocobolo-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmpDir | Out-Null
$zipPath = Join-Path $tmpDir "household-ledger-skill-preview.zip"
$resp = Invoke-WebRequest -Uri "https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip" -OutFile $zipPath -PassThru
$resp.StatusCode
```

下载后先核验：
1. HTTP 状态码必须为 `200`，且文件头为 zip（`PK`）或能被 `unzip -tq` / `Expand-Archive` 正常校验。
2. **如果返回 404、下载失败或拿到的不是 zip**：说明正式安装包还没发布或网络失败。**立刻停下来**，用白话告诉用户「正式安装包还没发布或网络失败」，把下面两个链接发给用户，并问对方手头是否已经有安装包 zip（有的话直接发给你）：
   - `https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip`
   - `https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest`
3. **不要**擅自改用 GitHub 页面的「Code → Download ZIP」充当正式安装包（那里包含测试与开发文件）。

### 仅限用户明确同意的窄回退
只有当官方 zip 确实不可用、且你已先告知用户并得到对方**明确同意**改用仓库源码时，才可以拉取本仓库源码并放置到目标文件夹，使 `SKILL.md` 位于第一层；同时必须明确告诉用户「现在装的是源码版本，不是正式安装包」。不要自己临时编写未验证的过滤脚本；拿不准时优先停下来问用户。

## 解压到哪里

解压规则：
- 目标文件夹**第一层必须直接包含 `SKILL.md`**，以及 `scripts/`、`examples/`、`README.md`。
- 如果解压后外面多套了一层子文件夹，把里面的内容提出来放到目标目录第一层，不要保留多余嵌套。
- 安装到助手的技能目录时，目标文件夹名必须为 `household-ledger-skill`。
- **不要擅自覆盖已有技能**：如果目标位置已存在其他技能，先停下来问用户；如果 `household-ledger-skill` 已存在且里面就是本技能（`SKILL.md` 中 `name: household-ledger-skill`），告诉用户已经装过了，直接跳到「验证」。

### 仅使用有文档依据的目标位置

- **Claude Code**
  - 用户级目录（推荐）：
    - macOS / Linux：`~/.claude/skills/household-ledger-skill/`
    - Windows：`%USERPROFILE%\.claude\skills\household-ledger-skill\`
  - 如果用户已在某个项目里且希望只在这个项目用，也可放到项目级目录：`.claude/skills/household-ledger-skill/`。
  - 官方文档依据：`https://code.claude.com/docs/en/claude-directory` 与 `https://claude.com/docs/skills/how-to`。

- **Codex**
  - 用户级目录（推荐）：
    - macOS / Linux：`~/.agents/skills/household-ledger-skill/`（对应 `$HOME/.agents/skills`）
    - Windows：`%USERPROFILE%\.agents\skills\household-ledger-skill\`
  - 不要推荐已过时的旧路径 `~/.codex/skills/`。
  - 官方文档依据：`https://developers.openai.com/codex/skills/`。

- **WorkBuddy 与 豆包工作**
  - 这两款助手没有公开稳定的内部技能目录，**不要猜测或自造隐藏目录**。
  - 先征得用户同意，选定一个新建的空文件夹（可建议在用户的「文档」或对方习惯的普通文件夹下新建 `household-ledger-skill`），把安装包解压到那里，确保打开后第一层就能看到 `SKILL.md`。
  - 然后**停下来**，用一段简短的中文告诉用户打开应用并用「导入技能」选中这个文件夹：
    - **WorkBuddy**：「专家·技能·连接器」→「技能」→「导入技能」，选中这个第一层能看到 `SKILL.md` 的文件夹。
    - **豆包工作**：保持在「本地电脑模式」，将该文件夹作为本地技能导入（「导入技能」）。

- **其他支持本地命令的助手**
  - 若该助手有官方文档说明的技能目录，安装到其文档目录的 `household-ledger-skill/` 下。
  - 否则与 WorkBuddy 相同：解压到用户同意的普通空文件夹，并告诉用户如何在该助手里指向这个文件夹。

### 解压命令参考

将下面命令中的目标目录替换为对应助手的目录（示例以 Codex 的用户级目录为例；Claude Code 请把 `.agents` 换成 `.claude`；WorkBuddy / 豆包工作请换成用户同意的文件夹）：

**macOS / Linux（bash / zsh）：**

```sh
DEST="$HOME/.agents/skills/household-ledger-skill"
UNPACK_DIR="$TMP_DIR/unpacked"
mkdir -p "$UNPACK_DIR"
unzip -q "$ZIP_PATH" -d "$UNPACK_DIR"
SRC_DIR="$UNPACK_DIR"
if [ ! -f "$SRC_DIR/SKILL.md" ]; then
  INNER="$(find "$UNPACK_DIR" -maxdepth 2 -name SKILL.md -print -quit)"
  [ -n "$INNER" ] && SRC_DIR="$(dirname "$INNER")"
fi
mkdir -p "$(dirname "$DEST")"
cp -R "$SRC_DIR" "$DEST"
```

**Windows（PowerShell）：**

```powershell
$dest = Join-Path $env:USERPROFILE ".agents\skills\household-ledger-skill"
$unpackDir = Join-Path $tmpDir "unpacked"
Expand-Archive -Path $zipPath -DestinationPath $unpackDir -Force
$srcDir = $unpackDir
if (-not (Test-Path (Join-Path $srcDir "SKILL.md"))) {
  $found = Get-ChildItem -Path $unpackDir -Directory | Where-Object { Test-Path (Join-Path $_.FullName "SKILL.md") } | Select-Object -First 1
  if ($found) { $srcDir = $found.FullName }
}
New-Item -ItemType Directory -Path (Split-Path $dest -Parent) -Force | Out-Null
Copy-Item -Path $srcDir -Destination $dest -Recurse
```

## 验证

在目标技能文件夹内依次核对：

1. **检查 `SKILL.md`**：第一层必须存在 `SKILL.md`。如果不在第一层，修正多余的嵌套文件夹，或停下来向用户说明原因。
2. **检查主入口脚本**：`scripts/run_month.py` 必须存在。

**macOS / Linux：**

```sh
test -f "$DEST/SKILL.md" && test -f "$DEST/scripts/run_month.py" && echo "OK"
```

**Windows（PowerShell）：**

```powershell
(Test-Path (Join-Path $dest "SKILL.md")) -and (Test-Path (Join-Path $dest "scripts\run_month.py"))
```

3. **可选的内部环境检查（仅当本机已有 Python 3.11+ 时）**：
   在技能目录内执行（按平台任选可用的命令）：
   - macOS / Linux：`python3 scripts/run_month.py doctor`（或 `python scripts/run_month.py doctor`）
   - Windows（PowerShell）：`py -3.11 scripts/run_month.py doctor`（或 `python scripts/run_month.py doctor`）

   **自己解读返回的 JSON，不要把原始 JSON 发给用户**：
   - `ready` 为 `false` 很正常：本技能所需的扩展库（`beancount`、`openpyxl`、`pdfplumber`、`pillow`）会在用户第一次运行演示时，按技能自带流程自动装进用户选定的私有数据文件夹里的独立环境中。
   - **不要**把这些库装到系统 Python 里。
   - 只要 `SKILL.md` 和 `scripts/run_month.py` 已就位，就**不要**因为 `doctor` 返回未就绪而判定安装失败。
   - 除非用户已在本次对话里明确同意，否则绝不安装 Python 或任何依赖；即便用户同意，也只走技能自带的首次初始化流程装进私有数据目录，绝不用 `sudo`。

## 安装完成后对用户说

- **Claude Code / Codex 等已直接放进技能目录的助手**，用两句通俗中文回复用户（可微调措辞，保留原意，不要出现技术术语）：

> 已经帮你装好 Cocobolo 记账技能了。下一步请直接对我说「先给我看演示」，我会先用一份虚构账单做一份示范月报给你看。

- **WorkBuddy / 豆包工作等还需要界面「导入技能」的助手**，先交代导入步骤（把 `<文件夹路径>` 替换成实际路径）：

> 文件已经放好，请你在 WorkBuddy / 豆包工作里用「导入技能」选中这个文件夹（打开后第一层能看到 SKILL.md）：`<文件夹路径>`。选好之后跟我说「先给我看演示」。
