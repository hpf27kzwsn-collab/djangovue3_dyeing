from django.utils.html import format_html

from system.models import MessageCenter, MessageCenterTargetUser
from system.notifications import notify_users


def send(instance, recipients, event, actor=None):
    ids = set(recipients)
    if not ids:
        return
    title = f'{event} · {instance.title}'
    content = format_html('<p>{}</p><p><a href="/oa/detail/{}">查看审批</a></p>', title, instance.pk)
    message = MessageCenter.objects.create(title=title, content=content, creator=actor)
    message.target_user.set(ids)
    MessageCenterTargetUser.objects.bulk_create([
        MessageCenterTargetUser(messagecenter=message, users_id=recipient) for recipient in ids
    ])
    notify_users(ids, robust=True)
