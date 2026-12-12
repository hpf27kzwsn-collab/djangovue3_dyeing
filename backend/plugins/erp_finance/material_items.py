from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models.functions import Trim

from .models import AuxItem, MaterialArchive
from .source_adapters import source_queryset


ARCHIVE_FIELDS = {
    MaterialArchive.FABRIC: ('SourceDyePGray', 'old_gray_id', 'old_name_c', 'old_fabric_kind_id', 'old_is_stop', 'FabricKind'),
    MaterialArchive.STUFF: ('SourceDyePStuff', 'old_stuff_id', 'old_name', 'old_stuff_kind_id', 'old_status', 'StuffKind'),
    MaterialArchive.ARTICLE: ('SourceDyePArticle', 'old_article_id', 'old_name', 'old_article_kind_id', 'old_status', 'ArticleKind'),
    MaterialArchive.COOK: ('SourceDyePCook', 'old_cook_id', 'old_name', 'old_article_kind_id', 'old_status', 'Cook'),
}
RULE_ARCHIVES = {
    'fabric-in': MaterialArchive.FABRIC,
    'fabric-cost': MaterialArchive.FABRIC,
    'fabric-return': MaterialArchive.FABRIC,
    'stuff-in': MaterialArchive.STUFF,
    'stuff-cost': MaterialArchive.STUFF,
    'dye-cost': MaterialArchive.STUFF,
    'stuff-return': MaterialArchive.STUFF,
    'article-in': MaterialArchive.ARTICLE,
    'article-cost': MaterialArchive.ARTICLE,
    'article-return': MaterialArchive.ARTICLE,
}


def archive_queryset(archive, request=None):
    model, code, *_ = ARCHIVE_FIELDS[archive]
    return source_queryset(apps.get_model('erp_base', model), request).annotate(archive_code=Trim(code))


def archive_records(archive, code, request=None):
    return archive_queryset(archive, request).filter(archive_code=code.strip())


def unique_archive(archive, code):
    return all(archive_records(kind, code).count() == (1 if kind == archive else 0) for kind in ARCHIVE_FIELDS)


def material_candidate(book, archive, code, original_id=None):
    code = (code or '').strip()
    if not code:
        return None
    candidates = AuxItem.objects.filter(category__book=book, category__code='material').alias(
        lookup_code=Trim('code'),
    ).filter(lookup_code=code)
    candidates = candidates.filter(pk=original_id) if original_id is not None else candidates.filter(enabled=True)
    bound = list(candidates.filter(source_archive=archive)[:2])
    if bound:
        return bound[0] if len(bound) == 1 and (
            original_id is not None or archive_records(archive, code).count() == 1
        ) else None
    legacy = list(candidates.filter(source_archive='')[:2])
    if len(legacy) == 1 and (original_id is not None or unique_archive(archive, code)):
        return legacy[0]
    return None


def match_material(book, archive, code, selected=None, *, original=False):
    item = material_candidate(book, archive, code, selected if original else None)
    if item is None or (selected is not None and item.pk != selected):
        raise ValidationError(f'请确认原单物料 {code or "空值"} 对应的存货核算项目及所属档案。')
    return item
