# 如何参与

普通使用不需要看这一页。要改代码、加一家银行，或报告问题时，从这里开始。

自有内容是 GPL-2.0-only。不要把真实账单、密码或私人路径放进提交、Issue 或测试，见 [SECURITY.md](SECURITY.md)。

## 报告问题

用仓库里的 Issue 模板。写清：

- 预览版号（现在是 `1.0.0-preview.20261203`）
- 助手名称（WorkBuddy、豆包工作，或其他）和操作系统
- 你做了什么、屏幕上哪一句不对
- 虚构的最小样例

不要贴真实导出文件。

## 加一家银行的读法

1. 在 `scripts/parsers/banks.py` 增加一个函数，并放进 `PARSERS`。入参是文件路径，返回和现有解析器相同的字典列表：日期 `YYYY-MM-DD`、十进制金额字符串（支出为负）、对方、来源标签、币种。失败时抛出 `ParseError`，让调用方知道「没读成」，而不是「这个月是 0 元」。
2. 版式以银行公开文档为准，用虚构行写成测试夹具。不要把真实客户文件提交进来，也不要抄一段能对上真人的流水。
3. 在 `tests/test_v1_product.py` 或同级测试里覆盖：正常的一两行、表头对不上、非人民币、空文件。空文件和坏表头必须报错。
4. PDF 如果加密，沿用 `PasswordRequired`：没有密码就停下来问用户，不要尝试常见密码或证件号。扫描件沿用 `ScannedStatement`，说明不做文字识别。
5. 跑 `python -m unittest tests.test_v1_product tests.test_reliability`。新文件要写进 `release-files.json`，改完核心脚本后运行 `python scripts/build_distribution.py --refresh-hashes` 一键刷新 `distribution.json` 里的哈希。

招商银行可提取文字的 PDF 仍走 `scripts/parse_cmb.py`。工商银行、建设银行、农业银行目前是按公开列说明做的合成表格，真实导出对不上时宁可报错。

## 本地检查

需要 Python 3.11、3.12 或 3.13。在仓库外的临时目录跑演示：

```sh
python -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt -c constraints.txt
.venv/bin/python scripts/run_month.py demo --output /tmp/household-demo-out
.venv/bin/python -m unittest discover -s tests
```

Windows 上解释器在 `.venv/Scripts/python.exe`。演示数字应为收入 14500.00、净支出 7798.90、结余 6701.10、待确认 320.00。同一目录再跑一次，工作簿、长图和 PDF 的字节应保持不变。

默认测试不安装可选查看器。需要时另装 `requirements-fava.txt`，再跑 `tests/test_visualization.py`。

## 提交时注意

- 家庭能看见的文案用简体中文。代码里的名字可以用英文。
- 不要把生成的 xlsx、png、pdf 或账本提交进仓库。
- 不要在源码里写真实家庭路径。隐私检查会拒绝 `/Users/` 和 `/home/` 这种绝对路径，以及 16 到 19 位连续数字。
