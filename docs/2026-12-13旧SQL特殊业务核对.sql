-- 旧库专项核对。请在 Textile_GXHFRS 执行。只读，不执行旧业务过程。
SET NOCOUNT ON;
SELECT ComboID, KeyValue, DisplayValue FROM dye.s_DBComboValue
WHERE ComboID IN ('C011','C050') ORDER BY ComboID, DisplayIndex;
SELECT DataTableName,FieldName,EditorID FROM dye.s_DataTableField
WHERE (DataTableName='JobSheet' AND FieldName='JobKindID')
   OR (DataTableName='DPWProcessEdit' AND FieldName='DyeState');

-- 1. 留存开卡量。200 类单列。卡数不等于订单数。
SELECT SheetKind,JobKindID,COUNT(*) Cards,COUNT(DISTINCT SheetNo) Nos,
       SUM(CASE WHEN SheetDate>='20260101' THEN 1 ELSE 0 END) Cards2026,
       MIN(SheetDate) FirstDay,MAX(SheetDate) LastDay,COUNT(IsSplited) SplitFlags,
       COUNT(NULLIF(LTRIM(SplitCardReason),'')) Reasons
FROM dye.JobSheet GROUP BY SheetKind,JobKindID ORDER BY SheetKind;
SELECT CONVERT(char(7),SheetDate,120) MonthKey,COUNT(*) Cards,
       SUM(CASE WHEN SheetKind=40 THEN 1 ELSE 0 END) Repairs,
       SUM(CASE WHEN SheetKind=10 THEN 1 ELSE 0 END) Redyes
FROM dye.JobSheet WHERE SheetKind IN (1,2,10,40)
GROUP BY CONVERT(char(7),SheetDate,120) ORDER BY MonthKey;
WITH roots AS (
 SELECT OriJobSheetNo,COUNT(*) n FROM dye.JobSheet WHERE SheetKind=40 GROUP BY OriJobSheetNo
)
SELECT n RepairCardsPerRoot,COUNT(*) Roots FROM roots GROUP BY n ORDER BY n;
WITH original AS (
 SELECT SheetNo,MIN(SheetDate) dt FROM dye.JobSheet GROUP BY SheetNo
)
SELECT j.SheetKind,COUNT(*) Matched,
 SUM(CASE WHEN DATEDIFF(month,p.dt,j.SheetDate)>0 THEN 1 ELSE 0 END) LaterMonth
FROM dye.JobSheet j JOIN original p ON p.SheetNo=j.OriSourceJobNo
WHERE j.SheetKind IN(10,40) GROUP BY j.SheetKind;

-- 2. 用上一张卡的刷卡时间对照下游新卡。按录入先后，不能当作精确的开机时间。
WITH w AS (
 SELECT JobSheetNo,MIN(CASE WHEN ProcessID='GX04' THEN CreateDate END) dew,
 MIN(CASE WHEN ProcessID='GX08' THEN CreateDate END) reel,
 MIN(CASE WHEN ProcessID='GX07' AND DyeState=1 THEN CreateDate END) dyein
 FROM dye.WProcess WHERE Status=1 GROUP BY JobSheetNo
)
SELECT j.SheetKind,COUNT(*) BothWithRecord,
 SUM(CASE WHEN p.dew<b.dyein THEN 1 ELSE 0 END) AfterDewater,
 SUM(CASE WHEN p.reel<b.dyein THEN 1 ELSE 0 END) AfterReel
FROM dye.JobSheet j JOIN w p ON p.JobSheetNo=j.OriSourceJobNo
JOIN w b ON b.JobSheetNo=j.SheetNo WHERE j.SheetKind IN(10,40) GROUP BY j.SheetKind;

-- 3. 同卡染色事件。排除交接班误计；配对只看相邻的有效状态记录。
WITH z AS (
 SELECT JobSheetNo,CreateDate,DyeState,
 LAG(DyeState) OVER(PARTITION BY JobSheetNo ORDER BY CreateDate,WProcessNo) prev,
 LAG(CreateDate) OVER(PARTITION BY JobSheetNo ORDER BY CreateDate,WProcessNo) pt
 FROM dye.WProcess WHERE ProcessID='GX07' AND Status=1
)
SELECT DyeState,COUNT(*) Events,COUNT(DISTINCT JobSheetNo) Cards,
 SUM(CASE WHEN CreateDate>='20260101' THEN 1 ELSE 0 END) Events2026,
 SUM(CASE WHEN prev=5 AND DyeState=6 AND CreateDate>pt THEN 1 ELSE 0 END) Pairs,
 COUNT(DISTINCT CASE WHEN prev=5 AND DyeState=6 AND CreateDate>pt THEN JobSheetNo END) PairCards,
 SUM(CASE WHEN prev=5 AND DyeState=6 AND CreateDate>pt AND DATEDIFF(month,pt,CreateDate)>0 THEN 1 ELSE 0 END) CrossMonth
FROM z GROUP BY DyeState ORDER BY DyeState;
WITH e AS (
 SELECT JobSheetNo,ProcessNo,ProcessID,DyeState,CreateDate,
 LAG(ProcessNo) OVER(PARTITION BY JobSheetNo ORDER BY CreateDate,WProcessNo) pr,
 LAG(ProcessID) OVER(PARTITION BY JobSheetNo ORDER BY CreateDate,WProcessNo) prev
 FROM dye.WProcess WHERE Status=1 AND ProcessNo>0 AND CreateDate IS NOT NULL
)
SELECT COUNT(*) RowsUsed,COUNT(DISTINCT JobSheetNo) Cards,
 SUM(CASE WHEN ProcessNo<pr THEN 1 ELSE 0 END) DescendingSteps,
 COUNT(DISTINCT CASE WHEN ProcessNo<pr THEN JobSheetNo END) DescendingCards,
 SUM(CASE WHEN ProcessNo<pr AND prev='GX14' AND ProcessID='GX00' THEN 1 ELSE 0 END) LooseYarn,
 SUM(CASE WHEN ProcessNo<pr AND prev='GX04' AND ProcessID='GX07' THEN 1 ELSE 0 END) DewaterDye,
 SUM(CASE WHEN ProcessNo<pr AND prev='GX04' AND ProcessID='GX07' AND DyeState=3 THEN 1 ELSE 0 END) DyeDone
FROM e;
SELECT COUNT(*) Processes,SUM(CASE WHEN IsAllowedToBack=1 THEN 1 ELSE 0 END) FlagBack FROM dye.p_Process;
SELECT name,is_disabled FROM sys.triggers WHERE object_id=OBJECT_ID('dye.WProcess_DELETE');

-- 4. 合缸与拼单分别核对；不将同一工卡的重复行算成合缸。
WITH c AS (SELECT SheetSeries,COUNT(DISTINCT JobSheetNo) n FROM dye.JobCombine GROUP BY SheetSeries)
SELECT SUM(n) Members,COUNT(*) GroupsFound,SUM(CASE WHEN n>1 THEN 1 ELSE 0 END) Multi,
 MAX(n) Largest,MIN(LEFT(SheetSeries,6)) FirstPrefix,MAX(LEFT(SheetSeries,6)) LastPrefix FROM c;
SELECT COUNT(*) Linked FROM dye.JobCombine c JOIN dye.JobSheet j ON j.SheetSeries=c.SheetSeries;
SELECT COUNT(*) LinkedByCard FROM dye.JobCombine c JOIN dye.JobSheet j ON j.SheetNo=c.JobSheetNo;
SELECT 'JobProcess' Tbl,COUNT(*) N,COUNT(NULLIF(LTRIM(CombineSheetNos),'')) Filled FROM dye.JobProcess
UNION ALL SELECT 'StuffWeight',COUNT(*),COUNT(NULLIF(LTRIM(CombineSheetNos),'')) FROM dye.StuffWeight
UNION ALL SELECT 'GetJobSheetReceive',COUNT(*),COUNT(NULLIF(LTRIM(CombineSheetNos),'')) FROM dye.GetJobSheetReceive;
WITH c AS (SELECT StuffSheetNo,COUNT(DISTINCT JobSheetNo) n FROM dye.StuffCombineSheets GROUP BY StuffSheetNo)
SELECT COUNT(*) Sheets,MAX(n) MostCards FROM c;
WITH c AS (
 SELECT SheetSeries,COUNT(DISTINCT CheckNo) checks,COUNT(DISTINCT OrderSheetNo) orders
 FROM dye.JobCombineOrder GROUP BY SheetSeries
)
SELECT COUNT(*) Matched,SUM(CASE WHEN checks>1 THEN 1 ELSE 0 END) MultiCheck,
 SUM(CASE WHEN orders>1 THEN 1 ELSE 0 END) MultiOrder,MAX(orders) MostOrders,
 SUM(CASE WHEN orders>1 AND j.SheetDate>='20260101' THEN 1 ELSE 0 END) MultiOrder2026
FROM c JOIN dye.JobSheet j ON j.SheetSeries=c.SheetSeries;
WITH s AS (
 SELECT CheckNo,COUNT(DISTINCT SheetNo) n FROM dye.JobSheet
 WHERE SheetKind IN(1,2) AND NULLIF(LTRIM(CheckNo),'') IS NOT NULL GROUP BY CheckNo
)
SELECT COUNT(*) CheckNumbers,SUM(CASE WHEN n>1 THEN 1 ELSE 0 END) MultiCard,MAX(n) Most FROM s;

-- 5. 评审、退用、退货为不同统计对象。
SELECT Kind,COUNT(*) Reviews,COUNT(DISTINCT JobSheetNo) Cards,
 SUM(CASE WHEN CreateDate>='20260101' AND CreateDate<'20260816' THEN 1 ELSE 0 END) Reviews2026,
 SUM(CASE WHEN SheetDate<'20240902' OR SheetDate>='20260816' THEN 1 ELSE 0 END) OutsideCardWindow
FROM dye.WDefect GROUP BY Kind;
SELECT QueryName,SUBSTRING(CAST(QuerySQL AS nvarchar(max)),CHARINDEX('SheetKind',QuerySQL),19) KindRule
FROM dye.s_QuerySQL WHERE QueryName IN ('KeTuiGrayIn','TuiHuoGrayIn','SemiInBack','CusReturnSemiIn','JobsheetBackQuery');
WITH s AS (
 SELECT 'GrayIn' Tbl,SheetKind,SheetDate FROM dye.GrayIn
 UNION ALL SELECT 'SemiIn',SheetKind,SheetDate FROM dye.SemiIn
 UNION ALL SELECT 'StuffIn',SheetKind,SheetDate FROM dye.StuffIn
 UNION ALL SELECT 'ProdIn',SheetKind,SheetDate FROM dye.ProdIn
 UNION ALL SELECT 'ProdOut',SheetKind,SheetDate FROM dye.ProdOut
)
SELECT Tbl,SheetKind,COUNT(*) Heads,SUM(CASE WHEN SheetDate>='20260101' THEN 1 ELSE 0 END) Heads2026
FROM s WHERE SheetKind IN (13,14,15,16) OR Tbl IN ('ProdIn','ProdOut') GROUP BY Tbl,SheetKind ORDER BY Tbl,SheetKind;
SELECT COUNT(*) SemiBackLines FROM dye.SemiIn h JOIN dye.SemiInDetail d ON d.SheetSeries=h.SheetSeries WHERE h.SheetKind=13;
SELECT COUNT(*) NegativeProductRows FROM dye.ProdStockBook
WHERE InWeightQty<0 OR OutWeightQty<0 OR InNetKg<0 OR OutNetKg<0;

-- 6. 样例复查。不查客户、员工和价格信息。
SELECT j.SheetNo,j.OriSourceJobNo,j.SheetDate,j.RedoProcessID,
 COUNT(DISTINCT w.ProcessID) Stages,COUNT(DISTINCT CASE WHEN w.ProcessID='GX07' THEN w.WProcessNo END) DyeRows
FROM dye.JobSheet j LEFT JOIN dye.WProcess w ON w.JobSheetNo=j.SheetNo AND w.Status=1
WHERE j.SheetNo LIKE '260604D0101%' GROUP BY j.SheetNo,j.OriSourceJobNo,j.SheetDate,j.RedoProcessID ORDER BY j.SheetDate;
SELECT JobSheetNo,ProcessID,DyeState,CreateDate FROM dye.WProcess
WHERE JobSheetNo='260813J1004' AND ProcessID='GX07' AND Status=1 ORDER BY CreateDate,WProcessNo;
