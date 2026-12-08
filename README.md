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
- `data/attachments/年/月/`：凭证文件，按消费日期归档，并按「日期_类别_商家_金额」命名，例如
  `2026/11/2026-11-20_Transport_Uber_125.53.pdf`；多条记录共用的酒店账单命名为
  `2026-11-13~11-19_Hotel_Courtyard-by-Marriott-Toluca-Airport_14988.40.pdf`

备份：关闭程序后复制整个 `data/` 文件夹。

## 文件说明

| 文件 | 作用 |
|---|---|
| `server.py` | 后端：REST API + 静态页面，只监听 127.0.0.1 |
| `exporter.py` | 按模板生成 CSV（列、表头、日期 / 金额格式、分隔符、合计行等） |
| `ocr_extract.py` | 从识别文字中提取日期、金额、商家、类别；识别酒店账单逐晚明细 |
| `tools/ocr.swift` | 调用 macOS 自带 Vision / PDFKit 识别小票；首次使用自动编译到 `tools/bin/ocr` |
| `static/index.html` | 前端：录入、看板、明细、凭证预览 |
| `start-dashboard.command` | 双击启动脚本 |
| `quick-dashboard.html` | 旧版（数据存在浏览器里），已不再使用，保留备查 |
| `DESIGN.md` | 设计文档 |

## 凭证文件命名

- 上传后自动重命名为 `日期_类别_商家_金额.扩展名`（没有商家时用子类别），放进消费日期对应的 `年/月` 文件夹；同名追加 `_2`
- 修改记录的日期、类别、商家或金额后，文件名和所在文件夹会自动跟着改；共用凭证按所有相关记录的日期范围和合计命名
- 旧版本留下的随机文件名会在启动时自动整理（终端里会提示整理了几个）
- 查看凭证时会显示新文件名和上传时的原文件名；「在 Finder 中显示」可直接定位到文件；下载时也用新文件名
- 类别文字默认用英文（Hotel / Meal / Transport / Other），想用中文可修改 `server.py` 顶部的 `FILE_CATEGORY_LABEL`

## 周末标记

- 明细里每个日期后面显示星期，周六、周日的行用浅红色标出
- 每日花费图中周末的日期带浅红底、横轴日期标红
- 顶部筛选可选「仅工作日 / 仅周末」；明细下方分别显示工作日和周末的合计

## CSV 导出模板

点右上角「导出 CSV…」：选模板、月份或自定义日期范围、类别，先看预览再导出。

- 内置三个模板：「默认」（与旧版导出完全相同）、「Expense report (English)」（英文报销格式，MM/DD/YYYY，1,234.56）和「中文明细」（含星期和合计行）
- 「新建」可以自定义：导出哪些列、顺序、表头名称，固定值列（如员工姓名、成本中心），
  日期格式，类别 / 星期用中文、英文、西语还是代码，金额格式（1234.56 / 1234,56 / $1,234.56），
  分隔符（逗号 / 分号 / Tab），只导出工作日或周末，是否加合计行
- 公司有规定格式的报销表时，点「选择 CSV 文件…」导入它的表头，会自动匹配每一列，并根据示例行猜测日期和金额格式；
  没认出来的列可以手动选择。英文表头支持常见写法，例如 Expense Date、Expense Type、Merchant / Vendor / Payee、
  Business Purpose / Description、Amount / Total、Currency、Receipt；Employee Name、Employee ID、Cost Center、
  Department、Project、Payment Method、City 等设为固定值；Tax、Amount (USD)、Approved By 等留空
- 导入英文表头时自动切换为英文类别名（Lodging / Meals / Transportation / Other）、美式日期和 1,234.56 金额格式
- 预置可编辑模板「Company expense import」（公司费用导入格式，14 列）：
  `BusinessUnit, ExpenseTemplate, ExpenseType, Date, Amount, Currency, Description, Justification, MerchantName, CostCenter, ProjectNumber, TaskNumber, Location, ReceiptMissing`
  - 首次使用：导出 CSV… → 选它 → 编辑，填写 BusinessUnit、ExpenseTemplate、ExpenseType、Justification、CostCenter、ProjectNumber、TaskNumber、Location 这几个固定值
  - Description 为中文摘要「类别 - 商家」，没有商家时用子类别，例如 `交通 - Uber`、`餐饮 - 早餐`
  - ReceiptMissing：没有凭证为 True，有凭证为 False
  - 面向系统导入：日期 2026-11-20、金额 1234.56、无合计行、无 BOM
- 模板保存在 `data/expenses.db` 里，随数据一起备份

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
