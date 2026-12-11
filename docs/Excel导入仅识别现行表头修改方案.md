# Excel 导入与导出仅识别现行表头修改方案

## 目标

Excel 导入与导出均以本次改动前各入口实际生成的现行表头为准。导入列名按完整文本精确匹配，移除对旧版中文列名、旧 SQL 字段名和历史消歧写法的别名识别。用户上传前可重新下载当前模板，将数据填入对应列后上传。

本次实施范围包括通用资源的新增和更新导入、同步及异步导出、基础资料原值承接以及仓库盘点回传。财务的银行对账单和期初模板已有各自的固定表头校验，继续使用各自的格式。原值承接继续保留来源批次、原行号和原值落库方式。 [银行对账单校验](../backend/plugins/erp_finance/bank_reconciliation.py#L73) · [期初模板校验](../backend/plugins/erp_finance/phase4_api.py#L99) · [原值承接](../backend/plugins/erp_base/source_excel_history.py#L40)

## 发布硬门槛

**严禁现行字段名回退。** 本次唯一预期的列名行为变化是旧别名无法导入。现行 Excel 模板、同步与异步导出、页面元数据与实际可见字段、菜单字段标题、打印与 PDF 中的现行名称，均以改动前基线为准。按入口和字段键逐项比较，任何标题差异都必须修复并重测。比对缺失、测试失败或差异未清零时，禁止合并和发布。

保持现行模型的 `verbose_name`、Python 字段名、数据库列名、`SOURCE_FIELDS`、API 字段键及已发布的字段改名迁移。通过整理资源配置里的过时覆盖来继承当前标题。确有现行入口专用标题时，在该入口显式保留其当前值。发现差异时始终修正实现和标题来源，禁止以改动后的输出覆盖基线。

| 入口 | 实施后的匹配规则 |
| --- | --- |
| 通用新增、更新和基础资料原值承接 | 按现行模板列名精确匹配允许导入的字段，继续支持调换列顺序。系统保留列沿用现有语义，`序号` 仍为辅助列，`更新主键(勿改)` 仍用于识别更新模板。 |
| 仓库盘点回传 | 表头的列数、顺序和名称都与这张盘点单当前下载的模板完全一致，拒绝旧内部字段键、旧别名与旧批号列。 |
| 同名和重复列 | 保留现行模板生成的「（第 N 列）」等实际消歧列名。上传文件重复填写同一字段时，在处理数据行之前报错。 |

## 修改步骤

### 1. 固定现行字段名基线并清理已确认的旧标题覆盖

改代码前，在隔离测试环境从现行版本采集基线。批量记录所有受共享标题逻辑影响的资源及可用入口，覆盖新增模板、更新模板、原值承接工作簿、同步与异步导出、所有盘点类别及 `/api/meta/<entity>/`。记录实际的列序、字段键和最终显示标题。页面、菜单字段及打印/PDF 记录对应入口和版式的可见字段标题。前后使用相同数据、入口和字段权限，覆盖完整权限及受限权限场景。保存基线和差异结果，供合并前复核。

当前 `LEGACY_HEADER_ALIASES` 还参与显示标题优先级。`excel_field_title` 与元数据接口会屏蔽受影响字段的覆盖标题。本次静态核对确认了下列 **9 处** 冲突，应先逐项处理。另需比对各 App 装载完成后的资源配置与实际输出，以覆盖运行时追加的标题及入口差异。

1. **采购表头（1 处）**：[采购资源配置](../backend/plugins/erp_purchase/resource_options.py#L12) 中 `SourceDyePurMain.old_supplier_id` 复用了公共字典 `SUPPLIER`（`title='供应商'`），而模型现行 `verbose_name` 为 `'供应商编码'`。**不要修改公共 `SUPPLIER` 字典**（避免误伤 `PurchasePrice`、`SourceDyeFabricPurMain` 等其余共用表），仅对 `SourceDyePurMain` 的 `old_supplier_id` 剔除 `title` 键，沿用模型 `verbose_name`。
2. **仓储与库存流水（8 处）**：[仓储 Excel 标题配置](../backend/plugins/erp_warehouse/resource_options.py#L16) 中精准删除以下 4 个过时配置项（涉及 8 个模型字段），**保留其余现行中文 `excel_title`**（切勿整块删除 `LEDGER_EXCEL_TITLES`，否则 5 张库存流水表导出会倒退为 `BookNo`、`SheetNo` 等英文原字段名）：
   - `LEDGER_EXCEL_TITLES` 中的 `'old_article_id': '机物料编码'`（对应 `SourceDyeArticleStockBook`，现行为 `'辅料编码'`）
   - `LEDGER_EXCEL_TITLES` 中的 `'old_stock_flag': '库存标志'`（对应 5 张 `SourceDye{Article,Gray,Prod,Semi,Stuff}StockBook`，现行为 `'原库存标志'`）
   - `WAREHOUSE_EXCEL_TITLES['SourceDyeProdOutDetail']` 中的 `'old_in_sheet_no': '出库引用的入库单号'`（现行为 `'入库单号'`）
   - `WAREHOUSE_EXCEL_TITLES['SourceDyeStuffOutDetail']` 中的 `'old_in_detail_no': '原入库明细号'`（现行为 `'入库明细号'`）

先修正覆盖并核对标题，再移除兼容逻辑并用同一份基线复核。这两步在同一次发布中完成。 [Excel 标题优先级](../backend/system/excel_fields.py#L37) · [页面元数据标题](../backend/system/views.py#L661)

### 2. 简化通用表头生成与匹配

- 在 `excel_fields.py` 中移除 `LEGACY_HEADER_ALIASES` 导入及 `excel_field_title`、`columns_for` 中的历史别名与 `old_titles` 逻辑。
- 简化 `label_columns(columns, reserved)`，移除 `source_names`、`old_titles` 参数及 `aliases` 生成逻辑，只负责处理当前列名的重名和保留名冲突。保留 `source_excel_titles` 先为模型生成稳定列名的做法，避免字段权限变化后同名列被重新编号；同步更新 `source_excel_titles`、`columns_for` 与 `source_excel_history.columns` 三处调用签名。
- 简化 `resolve_headers(headers, columns)`，仅依据本次导入可用列的 `title` 精确匹配，移除 `aliases` 和 `check_title_collision`。保留无表头有数据、重复字段和权限校验，并同步优化报错文案：
  - 陌生列名：`'字段不在本模板可导入范围，请重新下载当前模板'`（继续返回工作表名、行号和列名）。
  - 重复列名：`f'表头重复：{title}'`（移除别名后新旧名必相同，去除冗余的“与 … 对应同一字段”表述）。
- 在 `excel.py` 中移除 `LEGACY_HEADER_ALIASES` 导入及 `resolve_headers` 的 `check_title_collision` 调用参数。新增、更新和导出继续共用同一套现行列定义。 [列名生成与匹配](../backend/system/excel_fields.py#L44) · [上传入口](../backend/system/excel.py#L222)
- 在采购价格专用列定义中清除多余的 `aliases=()`，继续以「物料编码」作为该入口的实际列名，保留 `material_code` 的映射和既有填报规则。对最终生成的可导入列定义检查标题唯一性，防止专用列改写后同名字段在按标题建索引时被遮蔽。 [采购价格专用 Excel 列](../backend/plugins/erp_purchase/api.py#L102)

### 3. 收口两个业务入口

- **基础资料原值承接**：使用当前列名构建工作簿，移除 `LEGACY_HEADER_ALIASES` 导入、`old_titles`、`history` 及单独注入的历史别名，改为调用简化后的 `label_columns(result, {SERIAL, UPDATE_KEY})`，继续经通用匹配器识别字段。用当前表头重跑原值、批次、原行号和整批回滚测试。 [原值承接列定义](../backend/plugins/erp_base/source_excel_history.py#L12)
  - 注：[原表 Excel 入口](../backend/plugins/erp_base/source_excel.py#L100) 的工作簿配置项 `导入方式` 仍同时识别 `'原值导入'` 与旧值 `'历史基础资料原值承接'`，属于导入模式标识而非字段表头，本次默认不动（如需一并收口，需同步更新对应测试）。
- **仓库盘点**：移除 `LEGACY_HEADER_ALIASES` 导入、染化料旧额外「批号／LotNo」列兼容分支以及内部字段键匹配，直接用下载时的 `excel_columns()` 标题列表做整行精确比较：`tuple(header) != tuple(title for _, title in columns)` 时报错 `'请使用这张盘点单下载的 Excel。'`。用当前盘点模板完成下载、填报和回传，并验证旧内部键、旧标题、旧批号列与错序列均被拒绝。 [盘点下载与回传](../backend/plugins/erp_warehouse/count_api.py#L157)

### 4. 清理共享映射的剩余引用与前端提示

- **页面元数据**：移除 `views.py` 第 562 行的 `LEGACY_HEADER_ALIASES` 局部导入及第 662-663 行的别名过滤分支，按第一步核对后的资源配置和模型字段定义取标题。现有界面标题、字段权限和打印标题纳入回归核对。 [元数据导入](../backend/system/views.py#L562) · [元数据字段组装](../backend/system/views.py#L661)
- **菜单字段初始化**要验证全新初始化和既有配置下重复初始化两种情况。`init_data` 当前用历史别名识别并纠正部分存量默认标题。删除该分支前须只读核对待部署环境中未人工维护的默认 `MenuField`，按菜单和字段键与现行基线比对。如果仍有依赖该分支修正的存量默认标题，先单独处理并复核，再移除分支。禁止用模型标题批量覆盖人工配置或入口专用标题。 [菜单字段初始化](../backend/system/management/commands/init_data.py#L40)
- **部署时迁移存量默认菜单标题**。只读核对本机配置的数据库发现 262 个主资源菜单字段仍使用已知旧名。新增 `system.0024_normalize_default_menu_captions` 迁移，只处理没有创建人或修改人、且标题仍与已知旧名完全相同的默认字段。迁移数据固定在该版本，历史名称不参与 Excel 导入。客户业务表和人工维护的字段标题沿用现有数据。 [菜单标题迁移](../backend/system/migrations/0024_normalize_default_menu_captions.py)
- **删除历史映射文件**。确认全仓运行时代码与测试零引用后，删除 `backend/plugins/erp_base/excel_caption_history.py`。
- **更新前端提示文案**：修改 [Excel 导入弹窗](../web/src/components/ExcelImport.vue#L33) 中“既有原值模板继续兼容。”的过时承诺，明确提示“仅识别当前模板表头，历史文件请重新下载当前模板后按列填入再上传”，并同步核查使用说明文档。

## 验收

| 场景 | 通过条件 |
| --- | --- |
| 新增及更新 | 用系统当次下载的模板分别新增、更新成功。通用模板调换列顺序后仍正确映射。更新主键、空值和清空语义与现有行为一致。 |
| 旧列名与旧字段名 | 在现行往来单位模板把「往来单位编码」改成「客户编码」、在库存流水把「辅料编码」改成「机物料编码」，或在适用模板把现行中文列名改成旧 SQL 字段名 `SheetNo`。只要该名称不在对应入口的当前列定义中，上传报出具体列名并提示重新下载当前模板，业务数据零写入。 |
| 同名、重复和越权 | 使用模板生成的完整消歧列名可导入；重复填写同一字段（报 `表头重复：<列名>`）、提交未知列或无权限列时失败。 |
| 原值承接 | 用当前表头承接成功，原值和来源关系正确；旧列名或错误数据使整批失败。 |
| 盘点 | 当前盘点文件可回传；旧内部键（如 `StuffID`、`实盘 Qty`）、旧标题、额外的旧批号列、列序改变和其他盘点单的文件均被拒绝。 |
| 输出与权限 | 基线比对零差异。比较范围包括 9 处已确认冲突字段、5 张库存流水表及所有受影响入口，核对列标题、顺序和字段键，以及页面、菜单、打印与 PDF 的现行标题。至少用「供应商编码」「辅料编码」「原库存标志」「入库单号」「入库明细号」做独立的正向断言，防止同一套生成逻辑在前后测试中共同退回旧名。 |

### 测试改造与回归范围

- **必改既有测试**：
  - [盘点测试](../backend/plugins/erp_warehouse/test_counting.py#L65)：现有 `test_excel_opening_then_real_issue_excludes_late_dated_history`（L68-L71）主动将表头改为旧内部键 `'StuffID'` 与 `'实盘 Qty'` 回传并断言 `200`，须改为保留现行表头（`'染化料编码'`、`'实盘 原库存数量'`）正常回传，并新增独立负向用例验证旧内部键、旧批号列与错序列均返回 `400`。
  - [现有旧别名兼容用例](../backend/plugins/erp_base/tests/test_pdf_output.py#L547)：改为覆盖「现行列名匹配成功、旧中文别名与旧 SQL 字段名报错、重复同名列报错」，继续保留入库与出库标题一致性用例。新断言使用已核实的现行标题或改动前基线作为期望值。
- **补充与复用回归测试**：复用并补充 [通用 Excel 测试](../backend/system/tests/test_excel.py)、[ERP 导入测试](../backend/plugins/erp_base/tests/test_source_excel_entry.py)、[原值承接测试](../backend/plugins/erp_base/tests/test_source_excel_history.py)，并回归 [客户独立初始化测试](../backend/plugins/erp_base/tests/test_customer_independent.py)、[基础资料分类测试](../backend/plugins/erp_base/tests/test_foundation_menu_classification.py) 与 [自动凭证测试](../backend/plugins/erp_finance/test_automatic.py)。

导入按表头文本精确识别列。如果旧文件使用的某个标题与当前有效标题完全相同，系统会按当前列定义处理。发布时提醒使用人重新下载对应入口或盘点单的模板，并逐列复制旧文件数据。
