from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db.models import Q

from system.models import FileList
from system.serializers import FileSerializer

KEY_PREFIX = 'oa/'


def storage():
    return FileSystemStorage(location=settings.OA_FILES_ROOT)


def upload_file(upload, user):
    attributes = FileSerializer().attributes(upload)
    key = storage().save(KEY_PREFIX + uuid4().hex, upload)
    return FileList.objects.create(
        url=key, name=upload.name, creator=user, dept_belong=user.dept, **attributes,
    )


def open_file(key):
    source = storage() if key.startswith(KEY_PREFIX) else FileList._meta.get_field('url').storage
    return source.open(key, 'rb')


def reference_ids(values, actor, instance):
    from .forms import reference

    if not isinstance(values, list):
        raise ValidationError('请使用附件列表。')
    allowed = Q(creator=actor, url__startswith=KEY_PREFIX)
    if instance and instance.pk:
        allowed |= Q(oa_references__instance=instance)
    files = FileList.objects.filter(allowed)
    return list(dict.fromkeys(reference(FileList, value, files) for value in values))
