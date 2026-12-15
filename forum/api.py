from django.db.models import Prefetch

from rest_framework import viewsets, serializers, status
from rest_framework.response import Response

from drf_spectacular.utils import extend_schema_field

from .models import Topic, Thread, Opinion


class OpinionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Opinion
        fields = ('id', 'post', 'text')


class ThreadListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Thread
        fields = ('id', 'mtime', 'title')


class ThreadSerializer(ThreadListSerializer):
    opinions = serializers.SerializerMethodField()

    class Meta(ThreadListSerializer.Meta):
        fields = ThreadListSerializer.Meta.fields + ('opinions',)

    @extend_schema_field(OpinionSerializer(many=True))
    def get_opinions(self, obj):
        opinions = Opinion.objects.filter(tid=obj.id).order_by('post')
        return OpinionSerializer(opinions, many=True).data


class TopicSerializer(serializers.ModelSerializer):
    threads = serializers.SerializerMethodField()

    class Meta:
        model = Topic
        fields = ('id', 'title', 'threads')

    @extend_schema_field(ThreadListSerializer(many=True))
    def get_threads(self, obj):
        return ThreadListSerializer(obj.enabled_threads, many=True).data


class TopicViewSet(viewsets.ReadOnlyModelViewSet):
    """ The topics with all their threads, unpaginated: the storefront's sitemap reads the whole list """
    serializer_class = TopicSerializer

    def get_queryset(self):
        # the threads of all topics in one query, newest first (Topic.Meta.ordering keeps the topics in their order)
        threads = Thread.objects.filter(enabled=True).order_by('-mtime').only('id', 'topic', 'mtime', 'title')
        return Topic.objects.filter(enabled=True).prefetch_related(Prefetch('threads', queryset=threads, to_attr='enabled_threads'))


class ThreadViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ThreadSerializer

    def get_queryset(self):
        # a thread of a disabled topic is hidden with its topic
        return Thread.objects.filter(enabled=True, topic__enabled=True)

    def list(self, request):
        # threads are listed in their topic, see TopicSerializer
        return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)
