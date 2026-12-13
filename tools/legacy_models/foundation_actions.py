"""生成现行机台、系统参数和编号入口。"""


def extend(table, options):
    actions = options['workflow']['actions']
    if table == 'p_Machine':
        options['viewset'] = 'plugins.erp_base.source_foundation_api.SourceMachineFoundationViewSet'

    def input_field(key, title, kind='text', nullable=True):
        return {'key': key, 'title': title, 'kind': kind, 'required': True, 'nullable': nullable, 'options': []}

    if table == 's_SysParams':
        actions.extend([{'key':'original_value','title':'查询原函数参数值','states':[None,'draft','confirmed','approved'],'inputs':[]},
                        {'key':'system_parameters','title':'查询原现场参数','detail':False,'inputs':[]}])
    if table == 's_AutoID':
        actions.append({'key':'allocate_number','title':'领取原统一编号','detail':False,'inputs':[
            input_field('object_name','编号对象',nullable=False),input_field('digits','流水位数','number'),
            dict(input_field('long_date','日期格式','select',False),options=[{'value':False,'label':'短日期 yyMMdd'},{'value':True,'label':'完整日期 yyyyMMdd'}])]})
