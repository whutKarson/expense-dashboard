# 本地消费 Dashboard 设计文档

| 项 | 内容 |
|---|---|
| 版本 | v0.1（设计稿） |
| 日期 | 2026-11-15 |
| 状态 | 待实现 |

## 1. 目标与范围

记录并统计自己每天的衣食住行花费（酒店、一日三餐、Uber 等），每条花费可附带截图或 PDF 凭证，所有数据存在本地。

**第一版范围（v1）**

- 消费记录的增删改查
- 每条记录可上传多个附件（png / jpg / pdf）
- 看板：每日、每月、分类别统计
- 币种：只支持墨西哥比索（MXN）

**第一版不做**

- 多币种与汇率换算
- 登录鉴权、多用户、云同步

## 2. 设计原则

- **单进程**：一个 Spring Boot jar，`java -jar` 启动，浏览器打开 `http://localhost:8080`。
- **零外部依赖**：不需要 Docker、独立数据库、Node 构建工具。
- **数据即文件**：一个 SQLite 文件 + 一个附件目录，备份只需复制 `data/`。
- **只监听 127.0.0.1**：纯本地使用，不做鉴权。

## 3. 架构

```
浏览器 (localhost:8080)
  ├─ 录入页：表单 + 拖拽上传截图/PDF
  └─ 看板页：Chart.js 图表
        │  REST / JSON
Spring Boot（单个 jar）
  ├─ ExpenseController      消费记录 CRUD
  ├─ AttachmentController   上传 / 预览 / 下载
  ├─ StatsController        聚合统计
  └─ Service + Spring Data JPA
        │
  ┌─────┴──────────────┐
SQLite                 本地文件夹
data/expenses.db       data/attachments/2026/11/<uuid>.pdf
```

### 技术选型

| 层 | 选择 | 理由 |
|---|---|---|
| 后端 | Spring Boot 3 + Java 21 | 熟悉的语言；CRUD、上传、聚合都是后端基本功 |
| 持久化 | Spring Data JPA + SQLite（xerial JDBC 驱动 + hibernate-community-dialects） | 零安装，整个库是一个文件 |
| 建表迁移 | Flyway | 表结构变更可追溯 |
| 附件存储 | 本地磁盘，库里只存相对路径 | 数据库保持小巧，文件可直接在 Finder 打开 |
| 前端 | 原生 HTML/JS + Chart.js，放在 `static/` 由 Spring Boot 托管 | 无构建步骤，离线可用 |

## 4. 数据模型

### expense

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 自增 |
| spent_on | DATE | 消费日期 |
| category | TEXT | `HOTEL` / `MEAL` / `TRANSPORT` / `OTHER` |
| sub_category | TEXT | 早餐/午餐/晚餐、Uber 等，可空 |
| amount_minor | INTEGER | 金额，以"分"（centavo）存储，避免浮点误差 |
| currency | TEXT | v1 固定为 `MXN`（保留此列，便于以后扩展多币种） |
| merchant | TEXT | 商家，可空 |
| note | TEXT | 备注，可空 |
| created_at | TIMESTAMP | 创建时间 |

索引：`(spent_on)`、`(category, spent_on)`。

### attachment

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 自增 |
| expense_id | INTEGER FK | 所属消费记录；一条记录可挂多个附件 |
| original_name | TEXT | 原始文件名 |
| stored_path | TEXT | 相对 `data/attachments/` 的路径，UUID 命名防冲突 |
| mime_type | TEXT | 只允许 `image/png`、`image/jpeg`、`application/pdf` |
| size_bytes | INTEGER | 单文件上限 10MB |
| created_at | TIMESTAMP | 上传时间 |

## 5. API

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/expenses` | 新建（multipart：字段 + 文件一次提交） |
| GET | `/api/expenses?from=&to=&category=` | 列表与筛选 |
| GET | `/api/expenses/{id}` | 详情（含附件列表） |
| PUT | `/api/expenses/{id}` | 修改 |
| DELETE | `/api/expenses/{id}` | 删除（连带删除附件文件） |
| POST | `/api/expenses/{id}/attachments` | 给已有记录追加附件 |
| GET | `/api/attachments/{id}` | 预览或下载 |
| DELETE | `/api/attachments/{id}` | 删除单个附件 |
| GET | `/api/stats/daily?from=&to=` | 每日各类别合计 |
| GET | `/api/stats/summary?month=YYYY-MM` | 月度总额、类别占比、日均 |

约定：

- 金额在 API 中以整数"分"传输（`amountMinor`），前端负责格式化为 `$1,234.50`。
- 错误统一返回 `{ "code": "...", "message": "..." }`，配合 4xx / 5xx 状态码。

## 6. 前端页面

**录入页**

- 表单：日期（默认今天）、类别、子类别、金额、商家、备注
- 拖拽或点击上传附件，可多选

**看板页**

- 顶部指标：今日、本月、日均
- 每日堆叠柱状图：按类别分色
- 类别占比图
- 明细表：可按日期和类别筛选；带附件图标，点击预览截图或 PDF

## 7. 目录结构

```
expense-dashboard/
├─ DESIGN.md
├─ pom.xml
├─ run.sh                         启动脚本
├─ data/                          运行时生成，不进 git
│  ├─ expenses.db
│  └─ attachments/YYYY/MM/<uuid>.<ext>
└─ src/main/
   ├─ java/.../expense/
   │  ├─ controller/              Expense / Attachment / Stats
   │  ├─ service/
   │  ├─ repository/
   │  ├─ model/                   Entity + DTO
   │  └─ config/                  存储路径、上传限制
   └─ resources/
      ├─ application.yml
      ├─ db/migration/V1__init.sql
      └─ static/                  index.html、dashboard.html、js、chart.js
```

## 8. 实现规划

| 阶段 | 内容 | 完成标准 | 预估 |
|---|---|---|---|
| 1. 骨架 | 建项目（Web、JPA、SQLite 驱动、Flyway），V1 建表 | 启动后生成 `data/expenses.db` 且两张表存在 | 0.5 天 |
| 2. 记录 CRUD | Entity、Repository、Service、Controller、参数校验 | curl 能完成增删改查 | 1 天 |
| 3. 附件 | 上传、类型和大小校验、落盘、预览接口 | 上传的 PDF 能在浏览器中打开；删除记录后文件消失 | 0.5–1 天 |
| 4. 统计 | 两个聚合查询（GROUP BY 日期和类别） | 接口结果与手算一致 | 0.5 天 |
| 5. 前端 | 录入页 + 看板页 | 不用 curl 即可完成全流程 | 1–1.5 天 |
| 6. 收尾 | 启动脚本、CSV 导出、备份说明 | 一条命令启动；能导出当月 CSV | 0.5 天 |

## 8.1 小票识别（OCR，2026-11-20 加入）

| 项 | 内容 |
|---|---|
| 识别引擎 | macOS Vision（图片）与 PDFKit（PDF 文字层；无文字层时渲染后再用 Vision），封装在 `tools/ocr.swift`，首次使用由 `swiftc` 编译 |
| 接口 | `POST /api/ocr?name=`，请求体为文件原始字节；返回 `spentOn`、`amountMinor`、`merchant`、`category`、`subCategory`、`confidence`、`evidence`、`text` |
| 字段提取 | `ocr_extract.py`：按关键词打分（总计 / Total / Importe total 加分，小计 / IVA / 小费 / 优惠 减分），日期支持 `2026 年 11 月 20 日`、`20/11/2026`、`15 de noviembre de 2026`、`Nov 15, 2026` 等，忽略未来日期 |
| 前端规则 | 只在新建记录时识别；只填用户未改动的字段；把握不大时提示核对 |
| 不做 | 识别结果不入库；不联网；不支持 macOS 以外系统 |

## 9. 风险与注意点

- **SQLite 并发写**：单用户本地使用足够；连接池大小设为 1，避免 `database is locked`。
- **附件与记录一致性**：先落盘再写库；写库失败时删除已落盘文件。
- **上传安全**：按文件内容校验类型，不信任扩展名；存储文件名用 UUID，不使用用户提供的文件名拼路径。
- **备份**：停止应用后复制整个 `data/` 目录。

## 10. 后续扩展（v2 候选）

- 多币种与汇率换算（`currency` 列已预留）
- 预算与超支提醒
- 按旅行或项目打标签分组统计

## 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-15 | 初稿；确定 v1 只支持 MXN |
| 2026-11-15 | 先落地"快速可用版"：后端用 Python 标准库单文件 `server.py`（无需安装依赖），数据模型、目录约定与本设计一致；API 一致，仅附件改为原始字节上传（`POST /api/expenses/{id}/attachments?name=`），并增加 `/api/export.csv`、`/api/health`。Spring Boot 版留作后续学习项目重写，可直接复用 `data/` 与 `static/`。 |
| 2026-11-20 | 加入小票识别：`/api/ocr`、`tools/ocr.swift`、`ocr_extract.py`，前端上传凭证后自动预填 |
