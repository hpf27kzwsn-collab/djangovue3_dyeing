"""原表Excel录入使用与页面相同的业务入口、编号和保存服务。"""
from itertools import batched
from rest_framework import serializers
from system.excel import EXCEL_BATCH_SIZE
from .source_context import load_document_contexts
from .source_material_display import MaterialNames, ORIGINS, ORIGIN_LABELS, fields_for, visible_fields
from .source_entry_registry import ENTRY_RULES, entry_options
from .source_entry_services import entry_for, resolve_entry
from .source_services import lock_document_for_write, lock_job_for_write, parents

ENTRY_TITLE='业务入口'
STOCK_DETAIL_TABLES={'ProdInRecord','ProdOutDetail','SemiInDetail','SemiOutDetail'}
DOCUMENT_DETAIL_TABLES=STOCK_DETAIL_TABLES | {'JobAtte','JobProcess'}


class SourceExcelActions:
    excel_foundation=None

    def excel_records(self, queryset, columns=()):
        from plugins.erp_purchase.pricing import load_page_pricing

        material = MaterialNames(self.request)
        requested = {column['key'] for column in columns}
        for items in batched(super().excel_records(queryset, columns), EXCEL_BATCH_SIZE):
            load_document_contexts(queryset.model, items)
            load_page_pricing(queryset.model, items)
            if fields_for(queryset.model):
                material.documents(queryset.model, items, requested)
            yield from items

    def excel_columns(self,mode,queryset=None):
        if getattr(self,'excel_historical',False):
            from .source_excel_history import columns
            if mode!='create':raise serializers.ValidationError('历史基础资料使用新增承接，不能混入更新主键。')
            return columns(self.queryset.model)
        columns=super().excel_columns(mode,queryset)
        from plugins.erp_purchase import pricing
        table = self.queryset.model.SOURCE_TABLE
        if mode != 'export' and table in pricing.HEADS:
            supplier_key = pricing.HEADS[table][0]
            for column in columns:
                if column['key'] == supplier_key:
                    column['guide'] = '填供应商档案编码。新增留空表示零散采购，更新用 #NULL 清空。'
                if column['key'] == 'old_sheet_date':
                    column['required'] = mode == 'create'
                    column['guide'] = '按采购单据日期匹配生效报价。'
        if mode != 'export' and table in pricing.LINES:
            for column in columns:
                key = column['key']
                if key == 'pricing_unit':
                    column['guide'] = '按本行采购数量的实际单位填写。单价和金额由系统按所属表头自动取价。'
                if key in {'source_parent_1', 'source_parent_2', 'source_parent_3'}:
                    column['guide'] = '先导入或建立采购表头，再选对应表头。每行只关联一个表头，由表头继承供应商。'
                    if mode == 'create' and table != 'PurDetail':
                        column['required'] = True
                if key == 'old_pack_qty' and table in pricing.INDEPENDENT:
                    column['guide'] = '按包装单位采购时填包装数量，并在计价单位填写对应的包装单位。'
        if mode == 'export' and fields_for(self.queryset.model):
            model = self.queryset.model
            names = {f.key: f.title for f in fields_for(model)}
            derived = set(names) | {key + '_origin' for key in ORIGINS if key in names}
            permitted = {f.key for f in visible_fields(model, self.get_serializer().field_permissions,
                                                        MaterialNames(self.request))}
            names.update({key + '_origin': title for key, title in ORIGINS.items() if key in permitted})
            permitted |= {key + '_origin' for key in ORIGINS if key in permitted}
            columns = [column for column in columns if column['key'] not in derived or column['key'] in permitted]
            used = {column['title'] for column in columns if column['key'] not in derived}
            for column in columns:
                if column['key'] in derived:
                    title = names[column['key']]
                    column['title'] = f'{title}（档案显示）' if title in used else title
                    used.add(column['title'])
                    if column['key'].endswith('_origin'):
                        column.update(kind='choice', options=[{'value': key, 'label': label}
                                                              for key, label in ORIGIN_LABELS.items()])
        from .numbering import rules
        managed=set(rules(self.queryset.model).values_list('target_field',flat=True))
        for column in columns:
            if column['key'] in managed:
                column['guide']='编号空白按编号管理规则生成；手工录入及修改受该类别规则控制。历史方式保持原值。'
        if mode=='create':
            from .source_services import owner_relations
            for rel in owner_relations(self.queryset.model):
                if rel['field'] != 'source_parent_1' or rel['target_fields'] != ['SheetSeries']:
                    continue
                field = self.queryset.model._meta.get_field(rel['field'])
                if 'SheetNo' not in field.related_model.SOURCE_FIELDS:
                    continue
                for column in columns:
                    if column['key']==rel['field']:
                        column['required']=False
                        columns.append(dict(key='_parent_no',title='所属单据编号',kind='text',required=False,options=[],
                            guide='与所属表头ID二选一。编号重复时按ID选择。'))
                        break
        choices=entry_options(self.queryset.model)
        if mode=='create' and choices:
            columns.insert(0,{'key':'_entry','title':ENTRY_TITLE,'kind':'choice','required':False,
                'options':[{'value':c['value'],'label':c['label']+' · '+c['value']} for c in choices]})
        return columns

    def excel_context(self,book=None):
        from .foundation_catalog import request_definition,definition
        self.excel_foundation=request_definition(self.request,self.queryset.model)
        selected=self.request.data.get('_entry') if self.request.method=='POST' else self.request.query_params.get('_entry')
        if book is not None:
            self.excel_documents = {}
        if book is not None and '导入设置' in book.sheetnames:
            settings=dict(book['导入设置'].iter_rows(min_row=2,values_only=True))
            key=settings.get('基础资料入口')
            if key:
                profile=definition(key,self.queryset.model)
                if self.excel_foundation is not None and profile['key']!=self.excel_foundation['key']:
                    raise serializers.ValidationError({'基础资料入口':'文件与当前业务分类不同，请从对应菜单或原表总览操作。'})
                if profile.get('readonly'):
                    raise serializers.ValidationError({'基础资料入口':'此类财务来源目前暂缓办理。'})
                self.excel_foundation=profile
            self.excel_historical=settings.get('导入方式') in ['原值导入', '历史基础资料原值承接']
            if self.excel_historical:
                lock_document_for_write(self.queryset.model, include_model=True)
                self.excel_history_settings=settings
                headers=[c.value for c in book['数据'][1]]
                ordinal=headers.index('序号') if '序号' in headers else None
                self.excel_history_rows={n:values[ordinal] if ordinal is not None and values[ordinal] is not None else n-1
                    for n,values in enumerate(book['数据'].iter_rows(min_row=2,values_only=True),2)}
            if ENTRY_TITLE in settings:selected=settings[ENTRY_TITLE]
        if book is not None and not getattr(self,'excel_historical',False):
            lock_job_for_write(self.queryset.model)
        profile_context={'基础资料入口':self.excel_foundation['key'],'基础资料类别':self.excel_foundation['title']} if self.excel_foundation else {}
        if getattr(self,'excel_historical',False):return {'导入方式':'原值导入',**profile_context}
        if selected in [None,''] and self.excel_foundation:selected=self.excel_foundation['entry']
        if selected in [None,'']:
            from core.resources import resource_options
            selected=resource_options(self.queryset.model).get('workflow',{}).get('default_entry')
        if selected in [None,'']:return profile_context
        entry=serializers.ChoiceField(choices=list(ENTRY_RULES.get(self.queryset.model._meta.label,{}))).run_validation(selected)
        return {ENTRY_TITLE:entry,**profile_context}

    def excel_prepare(self,data,instance,context):
        if getattr(self,'excel_historical',False):
            from base64 import b64decode
            return {key:b64decode(value[6:],validate=True).decode('utf8') if isinstance(value,str) and value.startswith('#UTF8:') else value for key,value in data.items()}
        if number := data.pop('_parent_no',None):
            from .reports import Reader
            from .source_execution_state import active
            from .source_business_updates import matching
            parent = self.queryset.model._meta.get_field('source_parent_1').related_model
            choices = active(Reader(self.request).source(parent,['old_sheet_no']))
            matches = matching(choices,SheetNo=str(number))
            if data.get('source_parent_1'):
                matches = matches.filter(pk=data['source_parent_1'])
            ids=list(matches.values_list('pk',flat=True)[:2])
            if len(ids)!=1:
                raise serializers.ValidationError({'所属单据编号':'表头未唯一匹配，请核实单号或指定所属表头ID。'})
            data['source_parent_1']=ids[0]
        if '_entry' not in data and ENTRY_TITLE in context and (instance is None or entry_for(instance) is None):
            # 已承接的历史行继续保留历史身份，不补造入口和新业务事件。
            from .source_provenance import is_historical
            if instance is None or not is_historical(instance):data['_entry']=context[ENTRY_TITLE]
        return data

    def excel_serializer(self,instance,data,mode,context):
        if getattr(self,'excel_historical',False):
            from .source_excel_history import serializer
            return serializer(self.queryset.model)(data=data,context=self.get_serializer_context())
        return super().excel_serializer(instance,data,mode,context)

    def excel_finish(self,context,counts):
        from .source_services import finish
        for parent, actor in self.excel_documents.values():
            parent.refresh_from_db()
            finish([parent], actor)
        if getattr(self, 'cleared_work', None):
            counts['work_notice'] = '按工位设置不计产，产量已清零：' + '、'.join(
                f'{code} {count} 行' for code, count in self.cleared_work.items())
        from .numbering import sync_model
        sync_model(self.queryset.model)
        if getattr(self,'excel_historical',False) and hasattr(self,'excel_history_batch'):
            from django.db.models import F
            from .source_relations import link_imported
            from .source_numbers import sync_imported_autoadd
            from .source_sequences import sync_imported_identities
            batch=self.excel_history_batch
            from django.utils import timezone
            type(batch).objects.filter(pk=batch.pk).update(row_count=F('row_count')+counts['created'],byte_count=F('byte_count')+self.request.FILES['file'].size,finished_at=timezone.now())
            model=self.queryset.model
            sync_imported_identities(model, batch)
            sync_imported_autoadd(model, batch)
            counts['relations'] = link_imported(batch, model, self.request)
            from plugins.erp_finance.automatic import after_import
            after_import(model, batch, self.request.user)

    def excel_save(self,serializer,audit,mode):
        if getattr(self,'excel_historical',False):
            from .foundation_catalog import bind
            bind(serializer.validated_data,self.excel_foundation,create=True,historical=True)
            from .source_excel_history import save
            return save(self,serializer,audit)
        model=serializer.Meta.model
        if mode=='update':
            # 与页面编辑一致：模板里未改变的数值不覆盖本次联动计算；明确清空标记仍提交。
            explicit=serializer.context['excel_explicit_fields']
            for key,value in list(serializer.validated_data.items()):
                if key == 'pricing_unit':
                    from plugins.erp_purchase.pricing import state
                    pricing = state(serializer.instance)
                    if key not in explicit and value == (pricing.pricing_unit if pricing else None):
                        del serializer.validated_data[key]
                elif not key.startswith('_') and key not in explicit and value==getattr(serializer.instance,key):
                    del serializer.validated_data[key]
        if mode=='create' and ENTRY_RULES.get(model._meta.label):
            values=serializer.validated_data
            fields = {field.name for field in model._meta.concrete_fields}
            item=model(**{key:value for key,value in values.items() if key in fields})
            if resolve_entry(item,values.get('_entry'),parents(item)) is None:
                raise serializers.ValidationError({'_entry':'请选择业务入口，或在表格中填写；明细也可通过明确父单继承入口。'})
        if model.SOURCE_TABLE in DOCUMENT_DETAIL_TABLES:
            parent = serializer.validated_data.get('source_parent_1')
            if parent is None and serializer.instance is not None:
                parent = serializer.instance.source_parent_1
            if parent is not None:
                self.excel_documents[parent.pk] = parent, audit['modifier']
                serializer.context['defer_parent_effects'] = True
        result = super().excel_save(serializer,audit,mode)
        if model.SOURCE_TABLE == 'WProcess':
            from collections import Counter
            from .source_phase4_triggers import work_quantity_definition, clears_work_quantity
            item = serializer.instance
            station, code = item.old_station_id, item.old_process_id
            if not hasattr(self, 'cleared_work'):
                self.cleared_work, self.work_rules = Counter(), {}
            if (station,code) not in self.work_rules:
                self.work_rules[station,code] = clears_work_quantity(station, work_quantity_definition(station,code))
            if self.work_rules[station,code]:
                self.cleared_work[code] += 1
        return result
