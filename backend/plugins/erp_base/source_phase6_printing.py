"""料单打印条件与试样染料单打印前联动。"""
from django.core.exceptions import ValidationError
from .business import locked
from .source_provenance import is_historical
from .source_phase3_operations import source,change
from .source_business_updates import matching
from .source_stock_services import raw

WEIGHT_ENTRIES={'AddStuffWeight','NormalStuffWeight_Wash','ProcessStuffWeight','ReworkStuffWeight','SelfStuffWeight'}


def before_print(item,entry,actor):
    if is_historical(item):return {'mode':'historical_snapshot','affected':[]}
    affected=[]
    if entry in WEIGHT_ENTRIES:
        candidates=list(matching(source('StuffWeight'),SheetSeries=raw(item,'SheetSeries')).order_by('pk'))
        # 原游标无BREAK，最终返回末行判断；全体原行均保留，稳定使用承接顺序。
        if candidates:
            last=candidates[-1]
            if raw(last,'SheetStatus')==9:raise ValidationError({'print':'原打印条件：末行料单已作废。'})
            if entry=='ProcessStuffWeight' and raw(last,'RightStatus') in [None,0]:
                raise ValidationError({'print':'原打印条件：末行料单未审核。'})
        affected=[{'entity':v._meta.label,'id':v.pk,'SheetStatus':raw(v,'SheetStatus'),'RightStatus':raw(v,'RightStatus')} for v in candidates]
    elif entry=='DyeDipsRecordStuffDosage':
        notes=matching(source('DyeDipsRecordNote'),SheetSeries=raw(item,'SheetSeries'))
        change(notes,{'Status':1},actor)
        for row in matching(source('DyeDipsRecord'),SheetSeries=raw(item,'SheetSeries')).order_by('pk'):
            row=locked(row);old=raw(row,'PrintTimes');change(type(row).objects.filter(pk=row.pk),{'PrintTimes':(old or 0)+1},actor)
            affected.append({'entity':row._meta.label,'id':row.pk,'before':old,'after':(old or 0)+1})
    return {'mode':'original_before_print','affected':affected}
