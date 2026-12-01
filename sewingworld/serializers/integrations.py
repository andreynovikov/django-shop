import hashlib
import os

from django.core.cache import cache
from django.core.exceptions import SuspiciousFileOperation
from django.db import models
from django.db.models import Prefetch
from django.db.models.manager import BaseManager

from rest_framework import serializers

from shop.models import Category, Product, Stock, Integration

from .common import NonNullModelSerializer
from .catalog import ManufacturerSerializer, product_columns


class StockSerializer(serializers.ModelSerializer):
    product = serializers.CharField(source='product.code')
    supplier = serializers.CharField(source='supplier.code')

    class Meta:
        model = Stock
        exclude = ('id',)


class IntegrationSerializer(NonNullModelSerializer):
    class Meta:
        model = Integration
        exclude = ('suppliers', 'products', 'settings')  # settings hold the marketplaces' API keys


def image_versions(files):
    """
    Versions of image files for feed URLs, {file name: the start of its content's SHA-256}. Feed consumers ignore
    caching headers and fetch an image again only when its URL changes, while files can be replaced under the same
    name. A version is cached by the file's name, size and modification time, so a feed reads only new and changed
    files. Files missing from the storage have none.
    """
    keys = {}  # {file name: (cache key, path)}
    for file in files:
        if not file or file.name in keys:
            continue
        try:
            path = file.path
            stat = os.stat(path)
        except (OSError, NotImplementedError, SuspiciousFileOperation):
            continue
        state = f'{file.name}:{stat.st_size}:{stat.st_mtime_ns}'
        keys[file.name] = (f'image-version:{hashlib.sha256(state.encode()).hexdigest()}', path)
    cached = cache.get_many(key for key, _ in keys.values())
    versions, computed = {}, {}
    for name, (key, path) in keys.items():
        if key in cached:
            versions[name] = cached[key]
            continue
        try:
            with open(path, 'rb') as content:
                versions[name] = computed[key] = hashlib.file_digest(content, 'sha256').hexdigest()[:16]
        except OSError:
            continue
    cache.set_many(computed, 60 * 60 * 24 * 30)  # memcached's longest relative expiry
    return versions


class VersionedImageField(serializers.ImageField):
    """ The image's URL with ?v=<version>, see image_versions() """

    def to_representation(self, value):
        url = super().to_representation(value)
        if not url:
            return url
        versions = getattr(self.parent, 'image_versions', None)  # a list's, see IntegrationProductListSerializer
        if versions is None:
            versions = image_versions([value])
        version = versions.get(value.name)
        if version is None:
            return url
        return f'{url}{"&" if "?" in url else "?"}v={version}'


class IntegrationProductListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        products = list(data.all() if isinstance(data, BaseManager) else data)
        # the images of the whole feed at once, instead of a cache query for each product
        self.child.image_versions = image_versions(product.image for product in products)
        if 'stock' in self.child.fields:
            # the stock of the whole feed at once, instead of queries for each product
            self.child.stocks = Product.get_stocks([product.pk for product in products], integration=self.context.get('integration'))
        return super().to_representation(products)


class IntegrationProductSerializer(serializers.ModelSerializer):
    categories = serializers.SerializerMethodField()
    price = serializers.SerializerMethodField()
    cost = serializers.SerializerMethodField()
    integration_price = serializers.SerializerMethodField()
    manufacturer = ManufacturerSerializer(read_only=True)
    instock = serializers.SerializerMethodField()
    stock = serializers.SerializerMethodField()

    stocks = None  # {product id: stock} of a list, see IntegrationProductListSerializer
    image_versions = None  # {file name: version} of a list's images, see VersionedImageField

    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.ImageField: VersionedImageField,  # feed consumers need a new URL for a new image
    }

    class Meta:
        model = Product
        fields = ('id', 'code', 'article', 'partnumber', 'gtin', 'isnew', 'whatis', 'whatisit', 'type_prefix', 'title', 'descr', 'yandexdescr',
                  'image', 'price', 'cost', 'integration_price', 'enabled', 'categories', 'instock', 'stock', 'manufacturer', 'manufacturer_warranty',
                  'prom_weight', 'length', 'width', 'height', 'sales_notes', 'state')
        list_serializer_class = IntegrationProductListSerializer

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        integration = self.context.get('integration')
        request = self.context.get('request')
        if integration is not None:
            self.site = integration.source_site
            if integration.output_skip_categories:
                self.fields.pop('categories')
        else:
            self.site = request.site
        if integration is None or not integration.output_stock:
            self.fields.pop('stock')

    @classmethod
    def prefetch(cls, queryset):
        """ The products with what the feed needs read in a few queries, instead of queries for each product """
        return queryset.only(*product_columns(cls)).select_related('manufacturer').prefetch_related(
            'site_prices',
            Prefetch('categories', to_attr='active_categories', queryset=Category.objects.filter(active=True).only('id')),
        )

    def get_categories(self, obj):
        if hasattr(obj, 'active_categories'):  # see prefetch()
            return [category.pk for category in obj.active_categories]
        return list(obj.categories.filter(active=True).values_list('pk', flat=True))

    def get_price(self, obj):
        return obj.site_price(self.site)

    def get_cost(self, obj):
        return obj.site_cost(self.site)

    def get_integration_price(self, obj) -> float | None:
        # the product's price in this integration (ProductIntegration.price), annotated unless the feed outputs all
        # products; the templates use it instead of cost when it is above zero
        return getattr(obj, 'integration_price', None)

    def get_instock(self, obj):
        return max(min(obj.instock, 10), 0)

    def get_stock(self, obj):
        if self.stocks is not None:
            return self.stocks[obj.pk]
        return obj.get_stock(integration=self.context.get('integration'))
