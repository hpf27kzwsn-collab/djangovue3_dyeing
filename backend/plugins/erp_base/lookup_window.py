"""仅对已登记的资料查询分页。原打印与整表调用继续使用原投影。"""
import re
import unicodedata

from django.db import connection
from rest_framework.exceptions import PermissionDenied, ValidationError

from .source_package_labels import varchar


def predicate(text):
    # 兼容旧 SQL LIKE 的 %、_ 和字符组，其他正则元字符按原文处理。
    parts = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == '[':
            end = text.find(']', i+2)
            if end < 0:
                return '(?!)'
            group = text[i+1:end]
            if '[' in group or '\\' in group:
                raise ValidationError('请检查检索字符组。')
            parts.append('['+group+']')
            i = end
        else:
            parts.append({ '%':'.*', '_':'.' }.get(c, re.escape(c)))
        i += 1
    try:
        re.compile(''.join(parts))
    except re.error as error:
        raise ValidationError('请检查检索字符组。') from error
    return ''.join(parts)


def windowed(statement, params, window):
    window.pop('count_query',None)
    window.pop('empty_total',None)
    quote = connection.ops.quote_name
    def field(key):
        return 'CAST(_data.'+quote(key.lower())+' AS text)'
    clauses = []
    args = list(params)
    for name, value in window['filters'].items():
        clauses.append('UPPER(RTRIM('+field(name)+')) = UPPER(RTRIM(%s::text))')
        args.append(value)
    text = window['text']
    if text.rstrip(' '):
        expr = predicate(unicodedata.normalize('NFKC', text))
        clauses.append('('+' OR '.join('NORMALIZE('+field(key)+', NFKC) ~* %s' for key in window['search'])+')')
        args.extend([expr]*len(window['search']))
    key = field(window['key'])
    if window.get('codes'):
        clauses.append(key+' = ANY(%s::text[])')
        args.append(window['codes'])
    inner = ' FROM ('+statement+') _data'
    if clauses:
        inner += ' WHERE '+' AND '.join(clauses)
    if window.get('codes'):
        # 重复键只允许唯一名称回显。不能让同码不同名被 LIMIT 截成一个名称。
        label = field(window['label'])
        return ('SELECT '+key+' AS id, CASE WHEN count(DISTINCT '+label+')=1 AND count('+label+
                ')=count(*) THEN min('+label+') END AS text'+inner+' GROUP BY 1',args)
    # 已登记的排序先执行，未登记排序的投影以业务键和投影列稳定翻页。
    order = ('row_number() OVER ()' if window.get('ordered') else
             ','.join(field(k) for k in dict.fromkeys(window['search'])))
    # OFFSET 落在结果末尾以后时没有行可携带窗口计数，仅这种情况补查一次。
    if window['page']>1:
        window['count_query'] = ('SELECT count(*)'+inner, list(args))
    args.extend([window['limit'], (window['page']-1)*window['limit']])
    return ('SELECT _data.*, count(*) OVER () AS _total'+inner+' ORDER BY '+order+' LIMIT %s OFFSET %s',args)


def page(spec, columns, filters, text, reader, window):
    from .source_static_lookup import compile_query, execute_table, original_query, batch_remarks
    combo = isinstance(spec, str)
    if combo:
        from .source_business_updates import matching
        source = getattr(reader,'columns',None)
        rows = (source('SDBComboValue','erp_base',{'ComboID','KeyValue','DisplayValue','DisplayIndex'})
                if source else reader('SDBComboValue','erp_base'))
        keys = rows.model.SOURCE_FIELDS
        qs = matching(rows,ComboID=varchar(spec,50)).order_by('pk').values(
            keys['KeyValue'],keys['DisplayValue'],keys['DisplayIndex'])
        key,label = keys['KeyValue'],keys['DisplayValue']
        window.update(text=varchar(text,1000) or '',filters={},key=key,label=label,search=[key,label],ordered=True)
        statement,params = qs.query.get_compiler(connection=connection,elide_empty=False).as_sql()
        with connection.cursor() as cursor:
            cursor.execute(*windowed(statement,params,window))
            data = [dict(zip([x[0] for x in cursor.description],row)) for row in cursor.fetchall()]
            if not data and window.get('count_query'):
                cursor.execute(*window['count_query'])
                window['empty_total'] = cursor.fetchone()[0]
        output = data if window.get('codes') else [
            {'id':r[key],'text':r[label],'index':r[keys['DisplayIndex']]} for r in data]
    else:
        if not spec['adapter'] or spec['adapter'].get('engine')=='external':
            return dict(implemented=False, rows=[], columns=[], total=0)
        key = spec.get('effective_key_field') or spec['KeyField']
        label = spec.get('effective_display_field') or spec['DisplayField']
        lookup = spec['LookupID']
        if lookup in ('B036','B037'):
            label='Name'
        sql = original_query(spec)
        available = set(compile_query(sql)[2])
        required = list(dict.fromkeys([key,label,*filters]))
        if any(k.lower() not in available for k in required):
            raise ValidationError('原选择配置缺少必要列，请核对资料定义。')
        optional = [c['FieldName'] for c in columns if c['FieldName'].lower() in available and c['FieldName'].lower() not in {k.lower() for k in required}]
        if lookup in ('B001','B054'):
            optional.extend(k for k in ('DetailCustName','NameC','Mnemonic') if k.lower() in available)
        remark = {'labelwarehouse':0,'labelremarks':1} if lookup in ('A026','B214') else {}
        def fetch(extra):
            selected = list(dict.fromkeys([k.lower() for k in required]+['checkno' if k.lower() in remark else k.lower() for k in extra]))
            window.update(text=varchar(text,1000) or '',filters=filters,key=key,label=label,
                          search=list(dict.fromkeys([key,label,*[k for k in extra if k.lower() not in remark]])),
                          ordered=bool(re.search(r'\border\s+by\b',sql,re.I)))
            table = execute_table(sql,reader,selected,window=window)
            return [dict(zip(table['columns'],row)) for row in table['rows']]
        extra = [] if window.get('codes') else list(dict.fromkeys(optional))
        try:
            data = fetch(extra)
        except PermissionDenied:
            if not extra:
                raise
            extra = []
            data = fetch(extra)
            for name in dict.fromkeys(optional):
                try:
                    data = fetch([*extra,name])
                    extra.append(name)
                except PermissionDenied:
                    continue
        if window.get('codes'):
            output = data
            columns = []
        else:
            labels = {}
            if any(k.lower() in remark for k in extra):
                try:
                    labels = batch_remarks(data,reader)
                except PermissionDenied:
                    extra = [k for k in extra if k.lower() not in remark]
            columns = [c for c in columns if c['FieldName'] in [key,label,*extra]]
            output = [{'id':r[key.lower()],'text':r[label.lower()],**{
                k:labels[r['checkno']][remark[k.lower()]] if k.lower() in remark else r[k.lower()] for k in extra}}
                for r in data]
    return dict(rows=output, columns=columns, implemented=True,
                total=data[0].get('_total',len(data)) if data else window.get('empty_total',0))


def document_labels(model, records, request):
    from collections import defaultdict
    from core.resources import resource_options
    from core.permissions import field_access
    from .source_phase6_editors import LOOKUPS
    from .source_phase6_entries import reader

    workflow=resource_options(model).get('workflow',{})
    entries={e['value']:e.get('field_rules',{}) for e in workflow.get('entries',[])}
    for record in records:
        record._lookup_labels={}
    if not entries or not records or request.query_params.get('query'):
        return
    projection=request.query_params.get('_fields')
    if projection and '_label' not in projection:
        return
    access=field_access(request.user,model)
    groups=defaultdict(lambda:defaultdict(list))
    # 只批量解析不需要上游条件的已核实档案，保留原始代码和同码多名歧义。
    for record in records:
        entry=record.entry_name or workflow.get('default_entry')
        for key,rule in entries.get(entry,{}).items():
            lookup=rule.get('editor_id')
            if lookup not in ('B001','B054','B006','B061','B062','B154','B405','B034','B035','B094','B036','B037','B081','B084','B091','S005','B093'):
                continue
            if (key=='old_ware_house_id' and lookup in ('B036','B093')):
                continue
            if projection and key+'_label' not in projection.split(','):
                continue
            if not request.user.is_superuser and not access.get(key,{}).get('is_query'):
                continue
            value=getattr(record,key,None)
            if value not in (None,''):
                groups[lookup][str(value)].append((record,key))
    query=reader(request)
    for lookup, group in groups.items():
        try:
            found=page(LOOKUPS[lookup],[],{},'',query,dict(page=1,limit=50,codes=list(group)))
        except PermissionDenied:
            continue
        for row in found['rows']:
            if row['text']:
                for record,key in group[row['id']]:
                    record._lookup_labels[key+'_label']=row['text']
