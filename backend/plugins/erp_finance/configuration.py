from django.core.exceptions import ValidationError
from django.db.models import Q

from .material_items import material_candidate
from .models import Account, AuxItem, FinanceConfiguration, MaterialArchive


RECEIPT_KIND = {'stuff-in': 'stuff-in', 'article-in': 'article-in', 'fabric-in': 'fabric-in',
                'fabric-cost': 'fabric-in', 'stuff-cost': 'stuff-in', 'dye-cost': 'stuff-in', 'article-cost': 'article-in'}
STOCK_DEFAULT = {'stuff-in': '140302', 'article-in': '140303', 'fabric-in': '140301'}
COST_DEFAULT = {'fabric-cost': '500101', 'stuff-cost': '500101', 'dye-cost': '500101', 'article-cost': '510101',
                'payroll': '500101', 'overhead': '500101', 'production-transfer': '1405',
                'payroll-payable': '221101', 'profit': '4103', 'retained': '410411'}
DELIVERY_TYPES = {'processing': '来料及受托加工', 'own-sale': '自产商品销售'}


def effective(book, day):
    return FinanceConfiguration.objects.filter(
        book=book, effective_date__lte=day,
    ).order_by('-effective_date', '-id').values_list('values', flat=True).first() or {}


def material_account(entry, code, material):
    if 'by_code' in entry:
        return entry['by_code'].get(code)
    return entry.get('items', {}).get(str(material.pk)) if material else None


def stock_account(book, settings, code, material):
    kind = RECEIPT_KIND[code]
    entry = settings.get('materials', {}).get(kind, {})
    account_id = material_account(entry, material.code, material) if material else None
    if account_id is None:
        account_id = entry.get('account')
    return (Account.objects.get(book=book, pk=account_id) if account_id else
            Account.objects.get(book=book, code=STOCK_DEFAULT[kind]))


def mechanism_account(book, settings, role):
    account_id = settings.get('cost', {}).get(role)
    return (Account.objects.get(book=book, pk=account_id) if account_id else
            Account.objects.get(book=book, code=COST_DEFAULT[role]))


def dimensions(settings, account):
    return settings.get('dimensions', {}).get(str(account.pk))


def applicable_items(settings, account, items):
    configured = dimensions(settings, account)
    return [item.pk for name, item in items.items() if item is not None and (configured is None or name in configured)]


def sources_for_line(book, mapping, candidates, fact, rule):
    result = []
    for category, source in mapping.items():
        item = candidates.get(source)
        if source == 'source-material':
            item = candidates.get('material')
            if rule == 'delivery':
                item = material_candidate(book, MaterialArchive.FABRIC, fact['source_values']['material_code'])
        if source == 'project':
            code = fact.get('source_values', {}).get('project_code')
            if code:
                item = AuxItem.objects.filter(category__book=book, category__code=category,
                                              code=code, enabled=True).first()
        if item and item.category.code == category:
            result.append(item.pk)
    return result


def original_line(log, side, amount):
    rows = log.voucher.lines.filter(**{side: log.allocated_amount})
    accounted = log.source_values.get('finance_accounts', {}).get(side)
    auxiliary = log.source_values.get('finance_aux', {}).get(side)
    if accounted and auxiliary is not None:
        return {'account': accounted, side: amount, 'aux_items': auxiliary, 'original_binding': True}
    if accounted:
        rows = rows.filter(account_id=accounted)
    if side == 'debit' and log.material_id:
        rows = rows.filter(Q(aux_links__item_id=log.material_id) | Q(aux_links__isnull=True)).distinct()
    # Several source lines can have the same amount. A shared account and 项目 combination is sufficient.
    choices = {(line.account_id, tuple(sorted(link.item_id for link in line.aux_links.all())))
               for line in rows.prefetch_related('aux_links')}
    if len(choices) != 1:
        raise ValidationError('原凭证的入账科目或核算项目无法唯一定位，请复核原凭证。')
    account_id, aux = choices.pop()
    return {'account': account_id, side: amount, 'aux_items': list(aux), 'original_binding': True}
