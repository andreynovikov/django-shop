"""
The checkout's choice of the delivery of a new order, see sewingworld/api/checkout.py: the site's ways of delivery,
CDEK's cities and points, and the buyer's choice.
"""
from rest_framework import serializers

from drf_spectacular.utils import extend_schema_field

from shop.models import DeliveryOption, Order, Shipment

from .content import StoreListSerializer

# Where buyers may have CDEK bring an order now; one that goes to a parcel locker was placed when the site offered them
CHOICES = [choice for choice in Shipment.MODE_CHOICES if choice[0] != Shipment.MODE_POSTAMAT]


class DeliveryOptionSerializer(serializers.ModelSerializer):
    delivery = serializers.ChoiceField(Order.DELIVERY_CHOICES, help_text='The order\'s delivery once chosen')
    stores = serializers.SerializerMethodField(help_text='The stores to pick the order up at, of pickup (delivery 3); '
                                                         'empty for the other ways')
    cdek = serializers.SerializerMethodField(help_text='Whether the buyer chooses a CDEK pickup point or the door, '
                                                       'see delivery/cdek/cities/ and delivery/cdek/points/')

    class Meta:
        model = DeliveryOption
        fields = ('delivery', 'title', 'description', 'stores', 'cdek')

    @extend_schema_field(StoreListSerializer(many=True))
    def get_stores(self, obj):
        if obj.delivery != Order.DELIVERY_SELF:
            return []
        return StoreListSerializer(self.context['stores'], many=True, context=self.context).data

    def get_cdek(self, obj) -> bool:
        return obj.delivery == Order.DELIVERY_CDEK


class CdekCitySerializer(serializers.Serializer):
    code = serializers.IntegerField(help_text='CDEK\'s code of the city')
    name = serializers.CharField(help_text='The city with its district and region')


class CdekPointSerializer(serializers.Serializer):
    code = serializers.CharField(help_text='CDEK\'s code of the point')
    mode = serializers.ChoiceField(CHOICES[:1])
    name = serializers.CharField()
    city_code = serializers.IntegerField()
    city = serializers.CharField(allow_blank=True)
    postal_code = serializers.CharField(allow_blank=True)
    address = serializers.CharField(allow_blank=True)
    work_time = serializers.CharField(allow_blank=True)
    note = serializers.CharField(allow_blank=True, help_text='How to find the point')
    latitude = serializers.FloatField(allow_null=True)
    longitude = serializers.FloatField(allow_null=True)


class DeliveryChoiceSerializer(serializers.Serializer):
    """ The buyer's choice; mode, city_code and point_code say where CDEK brings the order, for CDEK """
    delivery = serializers.IntegerField(help_text='One of the site\'s ways of delivery, see GET delivery/')
    store = serializers.IntegerField(required=False, allow_null=True, help_text='The store of pickup, one of its stores')
    mode = serializers.ChoiceField(CHOICES, required=False, help_text='Where CDEK brings the order')
    city_code = serializers.IntegerField(min_value=1, max_value=2 ** 31 - 1, required=False,
                                         help_text='CDEK\'s code of the city, see delivery/cdek/cities/')
    point_code = serializers.CharField(max_length=50, required=False,
                                       help_text='The pickup point, see delivery/cdek/points/; none for the door')


class OrderShipmentSerializer(serializers.ModelSerializer):
    """ Where CDEK delivers the order: the buyer's choice, or the CDEK order that staff attached """
    class Meta:
        model = Shipment
        fields = ('mode', 'point_code', 'point_address', 'city_code', 'city', 'cdek_number')
        read_only_fields = fields
