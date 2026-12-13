-- 在旧 SQL Server 的 Textile_GXHFRS 执行。仅 SELECT，不调用业务存储过程。
SET NOCOUNT ON;

-- A. 表单的主从关系及计算表达式
SELECT DataTableName,MasterDataTableName,RelaFieldNames,MasterRelaFieldNames
FROM dye.s_DataTable
WHERE DataTableName IN ('JobCombineOrder','JobAssign','JobProcess','JobCombine','JobShiftEmp','DPWProcessEdit');
SELECT DataTableName,FieldName,FieldCaption,Express
FROM dye.s_DataTableField
WHERE DataTableName IN ('JobSheet','JobCombineOrder','DPWProcessEdit')
AND FieldName IN ('OriSourceJobNo','OriJobSheetNo','SheetKind','JobKindID','PreVatQty','PreRolls','CheckNo','CombineQty','LastQty','DyeState','CurrKg','Status','EndTime');
SELECT QueryName,QueryNo,QuerySQL
FROM dye.s_QuerySQL
WHERE QueryName IN ('JobsheetBackQuery','qry_GetOrderInfoToJob','qry_OrderToJobCombineOrder','qry_JobCombine');
SELECT o.name,t.is_disabled,m.definition FROM sys.objects o
JOIN sys.sql_modules m ON o.object_id=m.object_id
LEFT JOIN sys.triggers t ON t.object_id=o.object_id
WHERE o.schema_id=SCHEMA_ID('dye') AND o.name IN ('vwPreTransOrderColor','vwOrderToJob','Order_Jobsheet',
'Sp_DPSyncToCombineSheets','WProcess_Insert','WProcess_InsertNew','WProcess_DELETE','Sp_CheckWProcessIsDelete',
'vwDyeWorkQty','vw_DyeWorkQtyQuer','v_WProcess_WorkQty','JobSheetInsert','JobSheetModify');

-- B. 工卡两类来源和订单组合。各行粒度不同，请勿把组合行数当作工卡数。
SELECT SheetKind,JobKindID,COUNT_BIG(*) AS cards, COUNT(OriSourceJobNo) direct_no, COUNT(OriJobSheetNo) root_no, SUM(CASE WHEN OriSourceJobNo<>OriJobSheetNo THEN 1 ELSE 0 END) diff,COUNT(OriOrderSeries) AS ord,COUNT(CheckNo) AS checkno
FROM dye.JobSheet
GROUP BY SheetKind,JobKindID
ORDER BY SheetKind;
SELECT j.SheetKind,COUNT(*) AS [rows],COUNT(DISTINCT j.SheetSeries) AS cards,COUNT(o.CombineQty) AS hasqty,COUNT(o.IsMasterOrder) AS master,COUNT(o.LastQty) AS haslast, SUM(CASE WHEN o.CombineQty>0 THEN 1 ELSE 0 END) AS pos
FROM dye.JobSheet j
JOIN dye.JobCombineOrder o ON o.SheetSeries=j.SheetSeries
GROUP BY j.SheetKind;
WITH t AS (SELECT j.SheetSeries, j.SheetKind,MAX(j.PreVatQty) AS planqty,SUM(o.CombineQty) AS subqty,COUNT(DISTINCT o.OrderSheetNo) AS orders
FROM dye.JobSheet j
JOIN dye.JobCombineOrder o ON j.SheetSeries=o.SheetSeries
GROUP BY j.SheetSeries,j.SheetKind) SELECT SheetKind,COUNT(*) AS many,SUM(CASE WHEN abs(planqty-subqty)<0.001 THEN 1 ELSE 0 END) AS same_qty,COUNT(subqty) AS known_qty,COUNT(planqty) AS known_plan FROM t
WHERE orders>1
GROUP BY SheetKind;
SELECT j.SheetNo,j.SheetKind,j.OriSourceJobNo,j.OriJobSheetNo,j.PreVatQty,m.cnt,m.totalqty
FROM dye.JobSheet j
LEFT JOIN (SELECT SheetSeries,COUNT(*) cnt,SUM(CombineQty) totalqty
FROM dye.JobCombineOrder
GROUP BY SheetSeries) m ON j.SheetSeries=m.SheetSeries
WHERE j.SheetNo LIKE '260604D0101%'
ORDER BY j.SheetDate;
SELECT SheetKind,COUNT(*) AS n,SUM(CASE WHEN SheetNo NOT LIKE '%X[1-9]' AND SheetKind<>10 AND ISNULL(SheetStatus,0)<>9 THEN 1 ELSE 0 END) AS eligible
FROM dye.JobSheet
WHERE SheetKind IN (10,40)
GROUP BY SheetKind;

-- C. 染色状态、在制和质量样本。最新状态按创建时间和编号排序，不能还原过去每个时点的工序状态。
SELECT StationID,DyeState,COUNT_BIG(*) AS [rows],COUNT(EndTime) AS hasend,COUNT(CurrKg) AS kgfilled,SUM(CASE WHEN CurrKg>0 THEN 1 ELSE 0 END) AS kgpos, SUM(CASE WHEN StartTime=EndTime THEN 1 ELSE 0 END) AS same_time
FROM dye.WProcess
WHERE Status=1 AND ProcessID='GX07'
GROUP BY StationID,DyeState
ORDER BY StationID,DyeState;
SELECT JobSheetNo,ProcessNo,DyeState,StartTime,EndTime,CurrKg,MachineID
FROM dye.WProcess
WHERE Status=1 AND ProcessID='GX07' AND JobSheetNo='260813J1004'
ORDER BY CreateDate,WProcessNo;
SELECT j.SheetNo,jp.ProcessNo,jp.ProcessID,jp.Status,jp.StartTime,jp.EndTime,jp.MachineID,jp.WProcessNo
FROM dye.JobSheet j
JOIN dye.JobProcess jp ON j.SheetSeries=jp.SheetSeries
WHERE j.SheetNo='260813J1004'
ORDER BY jp.ProcessNo;
SELECT JobSheetNo,ProcessID,ClothQtyKg
FROM dye.vwDyeWorkQty
WHERE JobSheetNo='260813J1004';
WITH w AS (SELECT JobSheetNo,ProcessNo,ProcessID,DyeState,ROW_NUMBER() OVER (PARTITION BY JobSheetNo,ProcessNo,ProcessID
ORDER BY CreateDate DESC,WProcessNo DESC) n
FROM dye.WProcess
WHERE Status=1 AND ProcessID='GX07') SELECT w.DyeState,jp.Status,count(*) AS matched,count(jp.EndTime) AS with_end FROM w
JOIN dye.JobSheet j ON j.SheetNo=w.JobSheetNo
JOIN dye.JobProcess jp ON j.SheetSeries=jp.SheetSeries
AND jp.ProcessNo=w.ProcessNo AND jp.ProcessID=w.ProcessID
WHERE w.n=1
GROUP BY w.DyeState,jp.Status
ORDER BY w.DyeState,jp.Status;
SELECT COUNT(*) as pos, COUNT(DISTINCT jobSheetNo) as cards
FROM dye.WProcess
WHERE ProcessID='GX07' AND Status=1 AND DyeState in ('1','2','5','6') AND EndTime IS NOT NULL;

-- D. 自动合卡路径与专用关系表分别核实
SELECT count(*) AS n, count(distinct JobSheetNo) AS jobs
FROM dye.ProcessSchedule
WHERE NULLIF(RTRIM(CombineSheetNos),'') IS NOT NULL;
SELECT count(*) AS n, count(distinct JobSheetNo) AS jobs
FROM dye.StuffWeight
WHERE NULLIF(RTRIM(CombineSheetNos),'') IS NOT NULL;
SELECT COUNT(*) AS relations,COUNT(DISTINCT SheetSeries) AS groups_count
FROM dye.JobCombine;
