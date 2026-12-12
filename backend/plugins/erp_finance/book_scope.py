"""Business source tables belong to one configured book per deployment."""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def active_code():
    code = settings.ERP_FINANCE_BOOK.strip()
    if not code:
        raise ImproperlyConfigured('ERP_FINANCE_BOOK 必须指定业务所属账套。')
    return code
