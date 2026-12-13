// 列表表单与整单编辑共用原入口规则；计算和保存仍由后端服务执行。
export function entryChoices(meta:any){return meta.workflow?.entries??[]}
export function formEntry(meta:any,selected?:string,parentEntry?:string){
  const choices=entryChoices(meta)
  if(selected)return selected
  if(parentEntry){
    const inherited=choices.filter((e:any)=>e.value===parentEntry||e.master_entry===parentEntry)
    if(inherited.length===1)return inherited[0].value
    return inherited.some((e:any)=>e.value===meta.workflow.default_entry)?meta.workflow.default_entry:undefined
  }
  return meta.workflow?.default_entry??(choices.length===1?choices[0].value:undefined)
}
export function originalValues(meta:any,row:any){
  return Object.fromEntries(entryChoices(meta).flatMap((e:any)=>Object.entries(e.field_rules??{}).filter(([key])=>row[key]!==undefined).map(([key,rule]:[string,any])=>[rule.old_name,row[key]])))
}
export function entryRule(meta:any,entry:string|undefined,key:string){return entryChoices(meta).find((e:any)=>e.value===entry)?.field_rules?.[key]}

const purchaseDetail='erp_purchase_sourcedyepurdetail'
const purchaseSpecTitles:Record<string,string>={
  PurDetail:'供应商规格',
  PurDetailList:'供应商规格',
  ArticlePurDetail:'机物料品名',
  qry_ArticlePurApplyQuery:'机物料品名',
  StuffPurDetail:'染化料品名',
  qry_StuffPurApplyQuery:'染化料品名',
}
const specTitles:Record<string,Record<string,string>>={
  erp_base_sourcedyepfabriccust:{old_fabric_id:'本厂规格编号',old_cust_fabric_name:'客户规格名称'},
  erp_base_sourcedyepfabricfact:{old_fabric_id:'本厂规格编号'},
  erp_base_sourcedyepfabricother:{old_fabric_id:'本厂规格编号'},
  erp_sales_sourcedyeordercolor:{old_cust_fabric_name:'客户品名',old_fabric_id:'客户规格（印花）'},
}
export function sourceFieldTitle(meta:any,key:string,title:string,entry?:string){
  if(meta.entity===purchaseDetail&&key==='old_fabric_id')
    return purchaseSpecTitles[entry??meta.specEntry??'']??'采购规格／品名'
  return specTitles[meta.entity]?.[key]??title
}
export function presentSpecFields(meta:any,context:Record<string,any>={}){
  if(meta.entity===purchaseDetail){
    meta.specEntry=context._entry
      ??(context.source_parent_2?'PurDetail':context.source_parent_1?'ArticlePurDetail':context.source_parent_3?'StuffPurDetail':undefined)
  }
  for(const field of meta.fields)field.title=sourceFieldTitle(meta,field.key,field.title)
}

export function namedMaterial(code:any,name?:string){
  return name && name!==code ? [code,name].filter(value=>value!==null&&value!==undefined&&value!=='').join(' · ') : code
}

export function materialName(value:any,origin?:string){
  if(!value)return value
  const labels:Record<string,string>={document_text:'原单',upstream_document_text:'上游单据',master_current:'当前档案'}
  return labels[origin??''] ? value+'（'+labels[origin??'']+'）' : value
}

export function formField(meta:any,field:any,entry:string|undefined,row:any,parentContext:Record<string,any>={}){
  const rule=entryRule(meta,entry,field.key)
  const archive=field.key==='archive_id' ? row.archive_type : field.key==='material_archive_id' ? row.material_archive_type : undefined
  const material=archiveFields[archive]
  const picker=material?{kind:'select',remote:{entity:'erp_base_sourcedye'+material[0],pk:'id',label:material[2],columns:[
    {field:material[1],title:'编码'},{field:material[2],title:'中文名称／规格'}]}}:{}
  const receiptContact=field.key==='receipt_contact'?{kind:'select',remote:{
    entity:'erp_base_sourcedyepcustlinker',pk:'id',label:'old_name',
    params:row.old_customer_id?{old_customer_id__iexact:row.old_customer_id}:{id:0},
    columns:[{field:'old_name',title:'联系人姓名'},{field:'old_mobile',title:'手机号码'}],
  }}:{}
  const upstream:Record<string,string>={B005:'CustomerID',B122:'DeptID',B167:'PrintCode',A026:'JobSheetNo',A031:'JobSheetNo',B080:'StationID',B128:'CustomerID',B133:'CustomerID',B145:'SheetNo',B146:'SheetNo',B176:'CurveID',B186:'JobSheetNo',B210:'ProdID',B305:'CustomerID'}
  const master=upstream[rule?.editor_id]
  const context=master?{[master]:({...parentContext,...originalValues(meta,row)})[master]}:{}
  const mismatch=(field.key==='old_addr_dlv'&&rule?.editor_id==='B101')
    ||(field.key==='old_ware_house_id'&&['B036','B093'].includes(rule?.editor_id))
  return {...field,...picker,...receiptContact,title:sourceFieldTitle(meta,field.key,rule?.title||field.title,entry),...(!mismatch&&rule&&['Lookup','Lookup_NoCheck','DBCombo','DBCombo_Edit'].includes(rule.editor_kind)&&rule.editor_id?{originalLookup:{entity:meta.entity,entry,field:rule.old_name,context,editor:rule.editor_id,initialLabel:row[field.key+'_label']}}:{})}
}
const archiveFields:Record<string,string[]>={fabric:['pgray','old_gray_id','old_name_c'],stuff:['pstuff','old_stuff_id','old_name'],
  article:['particle','old_article_id','old_name'],cook:['pcook','old_cook_id','old_name']}
export function createValues(meta:any,row:any,entry:string|undefined,useDefaults:boolean){
  const data={...row}
  if(entry){
    data._entry=entry
    if(useDefaults)for(const key of entryChoices(meta).find((e:any)=>e.value===entry).generated_fields)if(data[key]===null||data[key]===''||data[key]===undefined)delete data[key]
  }
  return data
}
export function formRequired(meta:any,field:any,entry:string|undefined,useDefaults:boolean){
  const rule=entryRule(meta,entry,field.key),config=entryChoices(meta).find((e:any)=>e.value===entry)
  return (field.required||rule?.required===true)&&rule?.readonly!==true&&!(useDefaults&&config?.generated_fields.includes(field.key))
}
