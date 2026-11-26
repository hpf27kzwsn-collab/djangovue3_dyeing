import json
from django.conf import settings
from django.db.models import Count, Q
from redis.asyncio import Redis
from django.http import StreamingHttpResponse
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.renderers import BaseRenderer
from .models import Users
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiTypes


class EventStreamRenderer(BaseRenderer):
    media_type = 'text/event-stream'
    format = 'event-stream'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return json.dumps(data).encode('utf-8')


@extend_schema_view(get=extend_schema(responses={(200,'text/event-stream'):OpenApiTypes.STR}))
class MessageEvents(APIView):
    permission_classes = [IsAuthenticated]
    renderer_classes = [EventStreamRenderer]

    def get(self, request):
        user_id = request.user.pk
        unread = Users.objects.filter(pk=user_id, password=request.user.password).annotate(
            unread_count=Count('messagecentertargetuser', filter=Q(messagecentertargetuser__is_read=False)),
        ).values_list('unread_count', flat=True)

        async def events():
            async with Redis.from_url(settings.REDIS_URL) as client:
                async with client.pubsub() as channel:
                    await channel.subscribe(f'messages:{user_id}')
                    previous = await unread.afirst()
                    if previous is None:
                        return
                    yield 'data: '+json.dumps({'unread':previous})+'\n\n'
                    while True:
                        changed = await channel.get_message(ignore_subscribe_messages=True,timeout=15)
                        if changed:
                            count = await unread.afirst()
                            if count is None:
                                return
                            if count != previous:
                                yield 'data: '+json.dumps({'unread':count})+'\n\n'
                                previous = count
                        else:
                            yield ': heartbeat\n\n'
        response = StreamingHttpResponse(events(), content_type='text/event-stream')
        response['Cache-Control'] = 'no-cache'
        return response
