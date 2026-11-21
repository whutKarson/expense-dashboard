# 本地消费看板（快速可用版）

## 启动

双击 `start-dashboard.command`，浏览器会自动打开 http://127.0.0.1:8765 。
使用期间保持终端窗口打开，关闭窗口即停止。

如果双击提示没有权限，在终端执行一次：

```
chmod +x ~/Documents/claude/expense-dashboard/start-dashboard.command
```

或者直接运行：`cd ~/Documents/claude/expense-dashboard && python3 server.py`

只需要系统自带的 python3，不用安装任何依赖。

## 数据在哪

- `data/expenses.db`：SQLite 数据库（首次启动自动创建）
- `data/attachments/年/月/<uuid>.<扩展名>`：凭证文件

备份：关闭程序后复制整个 `data/` 文件夹。

## 文件说明

| 文件 | 作用 |
|---|---|
| `server.py` | 后端：REST API + 静态页面，只监听 127.0.0.1 |
| `ocr_extract.py` | 从识别文字中提取日期、金额、商家、类别；识别酒店账单逐晚明细 |
| `tools/ocr.swift` | 调用 macOS 自带 Vision / PDFKit 识别小票；首次使用自动编译到 `tools/bin/ocr` |
| `static/index.html` | 前端：录入、看板、明细、凭证预览 |
| `start-dashboard.command` | 双击启动脚本 |
| `quick-dashboard.html` | 旧版（数据存在浏览器里），已不再使用，保留备查 |
| `DESIGN.md` | 设计文档 |

## 小票识别（OCR）

在「记一笔」里拖入 Uber、酒店、餐厅等小票（png / jpg / pdf），会自动识别并预填
日期、金额、类别、子类别和商家，识别出的字段带蓝框，核对后点保存。

- 完全离线：用的是 macOS 自带的文字识别，支持中文、西班牙文、英文小票
- 你已经手动改过的字段不会被覆盖；编辑已有记录时不会自动识别
- 第一次识别前程序会自动编译识别工具，需要约半分钟（启动看板后会在后台提前准备）
- 如果提示"没有找到 Swift 编译器"或"编译失败"，在终端运行 `xcode-select --install`，装好后重启看板
- 识别结果只是建议：标了"请特别留意"的字段务必核对，点「查看识别出的文字」可以看到原文

### 酒店账单（多晚汇总）

上传酒店的 folio / 账单明细时，会识别成逐晚明细：

- 每晚房费 + 按金额比例分摊的税费（IVA、ISH 等），并与账单上的 Balance / Total 核对
- 可选「按晚拆分」（默认，每晚一条记录，每日统计更准确，凭证文件只存一份）或「合并为 1 条」
- 当天已经有同类记录的那一晚默认不勾选，避免中途账单和最终账单重复记账
- 带日期的税费行（如 "IVA Hospedaje"）并入当晚；付款 / 押金行自动忽略；酒店内餐饮、停车等其他费用按各自类别记录

## 从旧版迁移

旧版数据存在浏览器的 127.0.0.1:8765 地址下。用同一个浏览器打开新版时，
页面顶部会提示"发现旧版记录"，点「导入到新版」即可；旧数据不会被改动。
如果手里有旧版导出的备份 JSON，用右上角「导入旧版备份」。

## API

见 `DESIGN.md` 第 5 节。例：

```
curl http://127.0.0.1:8765/api/expenses
curl "http://127.0.0.1:8765/api/stats/summary?month=2026-11"
```
