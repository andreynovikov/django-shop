from django.db import transaction

from rest_framework import serializers

from drf_spectacular.extensions import OpenApiSerializerExtension
from drf_spectacular.utils import Direction, extend_schema_field

from shop.models import Basket, BasketItem, Favorites, PriceWatch, Product

from .catalog import SizedImageField
from .common import NumberReadOnlyField, IntegerReadOnlyField, NonNullModelSerializer, public_stock

# A product removed since the page was loaded; the storefronts show it to the customer
PRODUCT_NOT_FOUND = 'Товар не найден'


class BasketItemProductSerializer(NonNullModelSerializer):
    """ A basket's product, priced for the storefront's site, or an order's, priced for the site of the order """
    image = SizedImageField('image_width', 'image_height', read_only=True)
    price = serializers.SerializerMethodField()
    cost = serializers.SerializerMethodField()
    instock = serializers.SerializerMethodField()
    pack = serializers.SerializerMethodField(help_text='How many the basket takes at a time: its quantity is whole packs of it')

    class Meta:
        model = Product
        fields = ('id', 'code', 'title', 'whatis', 'partnumber', 'article',
                  'ws_pack_only', 'pack_factor', 'pack', 'price', 'cost', 'instock', 'image')

    def priced_site(self):
        return self.context.get('site') or self.context['request'].site

    def get_price(self, obj) -> float:
        return obj.site_price(self.priced_site())

    def get_cost(self, obj) -> float:
        return obj.site_cost(self.priced_site())

    def get_instock(self, obj) -> int:
        return public_stock(obj.instock, coarse=obj.repeats_parts)

    def get_pack(self, obj) -> int:
        return obj.pack(self.priced_site())


class BasketGiftSerializer(serializers.Serializer):
    """ A product given free with an item of the basket """
    product = BasketItemProductSerializer(read_only=True)
    quantity = serializers.IntegerField(read_only=True, help_text='That of the item')


class BasketItemSerializer(serializers.ModelSerializer):
    product = BasketItemProductSerializer(read_only=True)
    cost = NumberReadOnlyField()
    discount = NumberReadOnlyField()
    discount_text = serializers.ReadOnlyField()
    price = NumberReadOnlyField()
    gifts = serializers.SerializerMethodField(help_text='What is given free with the item. The totals of the basket don\'t '
                                                        'count it, and the order gets it at a discount of 100 %')

    class Meta:
        model = BasketItem
        exclude = ('basket', 'meta', 'ext_discount')

    @extend_schema_field(BasketGiftSerializer(many=True))
    def get_gifts(self, obj):
        gifts = [{'product': gift, 'quantity': obj.quantity} for gift in obj.gifts]
        return BasketGiftSerializer(gifts, many=True, context=self.context).data


class BasketSerializer(serializers.ModelSerializer):
    items = BasketItemSerializer(many=True, read_only=True)
    total = NumberReadOnlyField()
    quantity = IntegerReadOnlyField()

    class Meta:
        model = Basket
        exclude = ('created', 'secondary', 'session', 'site')
        # The phone gave the discount of its account: the visitor doesn't set it
        read_only_fields = ('phone',)

    def create(self, validated_data):
        request = self.context.get('request')
        request.session.save()  # ensure session is persisted
        request.session.modified = True
        with transaction.atomic():
            basket, created = Basket.get_or_create_for_session(request.site, request.session.session_key)
        return basket


class BasketItemActionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BasketItem
        fields = ('product', 'quantity')
        extra_kwargs = {
            'product': {'error_messages': {'does_not_exist': PRODUCT_NOT_FOUND}},
            'quantity': {'required': False},
        }


class FavoritesSerializer(serializers.ModelSerializer):
    class Meta:
        model = Favorites
        exclude = ('id', 'user', 'site')
        extra_kwargs = {'product': {'error_messages': {'does_not_exist': PRODUCT_NOT_FOUND}}}

    def to_representation(self, instance):
        return instance.product_id


class FavoritesSerializerExtension(OpenApiSerializerExtension):
    target_class = FavoritesSerializer

    def map_serializer(self, auto_schema, direction: Direction):
        # requests send the product, responses are product ids
        if direction == 'request':
            return auto_schema._map_serializer(self.target, direction, bypass_extensions=True)
        return {
            'type': 'integer',
        }


class PriceWatchProductSerializer(BasketItemProductSerializer):
    class Meta(BasketItemProductSerializer.Meta):
        fields = (*BasketItemProductSerializer.Meta.fields, 'enabled')


class PriceWatchSerializer(serializers.ModelSerializer):
    product = PriceWatchProductSerializer(read_only=True)
    cost = NumberReadOnlyField(help_text='The price that the next notice is to beat: when the watch began, or the last one told of')

    class Meta:
        model = PriceWatch
        fields = ('product', 'cost', 'created', 'expires')


class PriceWatchProductActionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PriceWatch
        fields = ('product',)
        extra_kwargs = {'product': {'error_messages': {'does_not_exist': PRODUCT_NOT_FOUND}}}


class PriceWatchPeriodActionSerializer(PriceWatchProductActionSerializer):
    period = serializers.ChoiceField(choices=list(PriceWatch.PERIODS))

    class Meta(PriceWatchProductActionSerializer.Meta):
        fields = ('product', 'period')


class ComparisonSerializer(serializers.Serializer):
    product = serializers.IntegerField()

    def validate_product(self, value):
        product = Product.objects.filter(pk=value).first()
        if product is None:
            raise serializers.ValidationError(PRODUCT_NOT_FOUND)
        return product
