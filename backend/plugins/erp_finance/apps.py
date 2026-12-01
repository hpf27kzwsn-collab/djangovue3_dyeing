from django.apps import AppConfig

from .resource_options import RESOURCE_OPTIONS


class ErpFinanceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'plugins.erp_finance'
    verbose_name = '财务总账'
    resource_options = RESOURCE_OPTIONS
