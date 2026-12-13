import type {Menu} from './store'

const defaults: Record<string,string> = {
  'erp_base': 'tabler:database',
  'erp_sales': 'tabler:file-invoice',
  'erp_purchase': 'tabler:shopping-cart',
  'erp_sampling': 'tabler:palette',
  'erp_technology': 'tabler:route',
  'erp_scheduling': 'tabler:calendar-time',
  'erp_production': 'tabler:building-factory-2',
  'erp_kanban_board': 'tabler:layout-dashboard',
  'erp_kanban_daily': 'tabler:chart-bar',
  'erp_process_swipe': 'tabler:qrcode',
  'erp_warehouse': 'tabler:building-warehouse',
  'erp_inventory_count': 'tabler:clipboard-check',
  'erp_inventory_opening': 'tabler:packages',
  'erp_quality': 'tabler:shield-check',
  'erp_reports': 'tabler:report-analytics',
  'erp_scanning': 'tabler:scan',
  'oa': 'tabler:checklist',
  'oa_workbench': 'tabler:inbox',
  'oa_launch': 'tabler:file-plus',
  'oa_templates': 'tabler:git-branch',
  'oa_settings': 'tabler:adjustments',
  'oa_finance_settings': 'tabler:adjustments',
  'oa_payments': 'tabler:cash',
  'erp_finance': 'tabler:report-money',
  'finance_vouchers': 'tabler:receipt',
  'finance_generation': 'tabler:wand',
  'finance_cashbook': 'tabler:wallet',
  'finance_bank-reconciliation': 'tabler:building-bank',
  'finance_cash-flow': 'tabler:arrows-exchange',
  'finance_period_end': 'tabler:calendar-check',
  'finance_settings': 'tabler:settings',
  'finance_permissions': 'tabler:settings',
  'system': 'tabler:settings',
  'tasks': 'tabler:settings',
  'print_columns': 'tabler:settings',
  'erp_base_numberingrule': 'tabler:settings',
  foundation_party_0: 'tabler:users',
  foundation_party_1: 'tabler:truck-delivery',
  erp_base_sourcedyepdept: 'tabler:building',
  erp_base_sourcedyehemployee: 'tabler:id-badge-2',
  erp_sales_sourcedyeordermain: 'tabler:file-invoice',
  erp_production_sourcedyejobsheet: 'tabler:clipboard-list',
  erp_production_sourcedyestuffweight: 'tabler:scale',
  erp_warehouse_sourcedyeprodout: 'tabler:truck-delivery',
}

export function menuIcon(menu?: Pick<Menu,'component_name'|'is_catalog'>) {
  const key = menu?.component_name || ''
  if (Object.hasOwn(defaults,key)) return defaults[key]
  if (key.startsWith('erp_report_')) return 'tabler:report-analytics'
  if (key.startsWith('system_')) return 'tabler:settings'
  if (key.startsWith('finance_')) return 'tabler:book-2'
  return menu?.is_catalog ? 'tabler:folder' : 'tabler:file-text'
}
