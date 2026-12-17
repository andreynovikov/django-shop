from django.db.models import Prefetch
from django.db.models.manager import BaseManager

from rest_framework import serializers

from drf_spectacular.extensions import OpenApiSerializerExtension
from drf_spectacular.utils import Direction, extend_schema_serializer

from shop.models import Category, Product, Stock, Integration

from .common import MARKETPLACE_STOCK, MediaModelSerializer, NonNullModelSerializer, public_stock
from .catalog import ManufacturerSerializer, ProductImagesSerializer, SizedImageField, product_columns
from .content import CountrySerializer


class StockSerializer(serializers.ModelSerializer):
    product = serializers.CharField(source='product.code')
    supplier = serializers.CharField(source='supplier.code')

    class Meta:
        model = Stock
        exclude = ('id',)


@extend_schema_serializer(deprecate_fields=['utm_source'])
class IntegrationSerializer(NonNullModelSerializer):
    # The name of code for the storefronts built before the field was renamed: remove with the old column
    utm_source = serializers.CharField(source='code', read_only=True)

    class Meta:
        model = Integration
        exclude = ('suppliers', 'products', 'settings')  # settings hold the marketplaces' API keys


class IntegrationProductListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        products = list(data.all() if isinstance(data, BaseManager) else data)
        if 'stock' in self.child.fields:
            # the stock of the whole feed at once, instead of queries for each product
            self.child.stocks = Product.get_stocks([product.pk for product in products], integration=self.context.get('integration'))
        return super().to_representation(products)


class IntegrationProductSerializer(MediaModelSerializer):
    image = SizedImageField('image_width', 'image_height', read_only=True)
    images = ProductImagesSerializer(read_only=True)  # the additional ones
    categories = serializers.SerializerMethodField()
    price = serializers.SerializerMethodField()
    cost = serializers.SerializerMethodField()
    integration_price = serializers.SerializerMethodField()
    manufacturer = ManufacturerSerializer(read_only=True)
    country = CountrySerializer(read_only=True)  # of origin; the templates print it only when enabled
    instock = serializers.SerializerMethodField()
    stock = serializers.SerializerMethodField()

    stocks = None  # {product id: stock} of a list, see IntegrationProductListSerializer

    class Meta:
        model = Product
        fields = ('id', 'code', 'article', 'partnumber', 'gtin', 'tnved', 'isnew', 'whatis', 'whatisit', 'type_prefix', 'title', 'descr', 'yandexdescr',
                  'image', 'images', 'price', 'cost', 'integration_price', 'enabled', 'categories', 'instock', 'stock', 'manufacturer', 'country',
                  'manufacturer_warranty', 'warranty', 'comment_warranty', 'service_life', 'prom_weight', 'length', 'width', 'height', 'sales_notes', 'state')
        list_serializer_class = IntegrationProductListSerializer

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        integration = self.context.get('integration')
        request = self.context.get('request')
        if integration is not None:
            self.site = integration.source_site
            if integration.output_skip_categories:
                self.fields.pop('categories')
        elif request is not None:
            self.site = request.site
        else:  # the API schema, which shows every field that a feed may have
            self.site = None
            return
        if integration is None or not integration.output_stock:
            self.fields.pop('stock')

    @classmethod
    def prefetch(cls, queryset):
        """ The products with what the feed needs read in a few queries, instead of queries for each product """
        return Product.with_repeated_parts(queryset.only(*product_columns(cls))).select_related('manufacturer', 'country').prefetch_related(
            'site_prices', 'images',
            Prefetch('categories', to_attr='active_categories', queryset=Category.objects.filter(active=True).only('id')),
        )

    def get_categories(self, obj) -> list[int]:
        if hasattr(obj, 'active_categories'):  # see prefetch()
            return [category.pk for category in obj.active_categories]
        return list(obj.categories.filter(active=True).values_list('pk', flat=True))

    def get_price(self, obj) -> float:
        return obj.site_price(self.site)

    def get_cost(self, obj) -> float:
        return obj.site_cost(self.site)

    def get_integration_price(self, obj) -> float | None:
        # the product's price in this integration (ProductIntegration.price), annotated unless the feed outputs all
        # products; the templates use it instead of cost when it is above zero
        return getattr(obj, 'integration_price', None)

    def get_instock(self, obj) -> int:
        return public_stock(obj.instock, coarse=obj.repeats_parts)

    def get_stock(self, obj) -> int:
        # the integration's own stock for its feed, which marketplaces read: their limit, as the stock pushes have
        if self.stocks is not None:
            stock = self.stocks[obj.pk]
        else:
            stock = obj.get_stock(integration=self.context.get('integration'))
        return public_stock(stock, MARKETPLACE_STOCK)


class IntegrationProductSerializerExtension(OpenApiSerializerExtension):
    target_class = IntegrationProductSerializer

    def map_serializer(self, auto_schema, direction: Direction):
        schema = auto_schema._map_serializer(self.target, direction, bypass_extensions=True)
        # A feed has categories and stock as its integration outputs them, and products without an image unless it
        # outputs only those with one
        required = [name for name in schema.get('required', ()) if name not in ('categories', 'stock')]
        if required:
            schema['required'] = required
        else:
            schema.pop('required', None)
        schema['properties']['image'] = {**schema['properties']['image'], 'nullable': True}
        return schema
