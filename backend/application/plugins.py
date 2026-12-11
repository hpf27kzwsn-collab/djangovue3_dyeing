# 扩展应用在这里登记 Django AppConfig；插件路由挂在 api/plugins/<插件名>/ 下。
APPS = [
    'plugins.erp_base.apps.ErpBaseConfig',
    'plugins.erp_sales.apps.ErpSalesConfig',
    'plugins.erp_purchase.apps.ErpPurchaseConfig',
    'plugins.erp_sampling.apps.ErpSamplingConfig',
    'plugins.erp_production.apps.ErpProductionConfig',
    'plugins.erp_warehouse.apps.ErpWarehouseConfig',
    'plugins.erp_quality.apps.ErpQualityConfig',
    'plugins.erp_finance.apps.ErpFinanceConfig',
    'plugins.erp_kanban.apps.ErpKanbanConfig',
    'plugins.erp_oa.apps.ErpOaConfig',
]
URLS = [('erp','plugins.erp_base.urls'), ('finance','plugins.erp_finance.urls'), ('kanban','plugins.erp_kanban.urls')]
# 客户本地基础资料、业务单据及必要运行服务。
MODEL_EXCLUDE_APPS = [
    'erp_oa',
    'auth', 'contenttypes', 'sessions', 'captcha',
    'django_celery_beat', 'django_celery_results',
]
INITIALIZERS = ['plugins.erp_base.initialize.load', 'plugins.erp_base.business_initialize.load', 'plugins.erp_base.source_initialize.load', 'plugins.erp_base.business_navigation.ensure_roots', 'plugins.erp_base.foundation_initialize.load', 'system.management_layout.load', 'plugins.erp_base.business_navigation.load', 'plugins.erp_finance.initialize.load', 'plugins.erp_kanban.initialize.load']

ACCOUNT_MENU_HOOKS = ('plugins.erp_finance.access.account_navigation',)
ACCOUNT_MENU_HOOKS += ('plugins.erp_oa.initialize.navigation',)
INITIALIZERS += ['plugins.erp_warehouse.count_navigation.load']
INITIALIZERS += ['plugins.erp_oa.initialize.load']
URLS += [('oa', 'plugins.erp_oa.urls')]
FINANCE_ACCESS_PREFIX = 'finance_access.'
