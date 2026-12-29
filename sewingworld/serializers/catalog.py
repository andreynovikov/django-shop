from collections import defaultdict

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.files.storage import default_storage
from django.db.models import Prefetch
from django.utils.html import format_html

from rest_framework import serializers
from rest_framework.exceptions import NotFound

from drf_spectacular.extensions import OpenApiSerializerExtension
from drf_spectacular.utils import Direction, extend_schema_field, inline_serializer

from shop.models import Category, Product, ProductRelation, ProductKind, Manufacturer, SalesAction

from sewingworld.filters import category_filters

from .common import (
    NumberReadOnlyField, NonNullModelSerializer, DynamicFieldsModelSerializer, VersionedImageField, public_stock, versioned_url,
)
from .content import CountrySerializer, SalesActionSerializer


class ActiveSubcategories:
    """
    get_active_children() of categories, with a query for the whole subtree of the first one asked about,
    instead of a query for each category.
    """
    def __init__(self):
        self.children = defaultdict(list)
        self.loaded = set()  # categories whose children are known

    def __call__(self, category):
        if category.pk not in self.loaded:
            self.loaded.add(category.pk)
            # by lft, the order of get_children(); those under an inactive category are never asked about
            for descendant in category.get_descendants().filter(active=True, hidden=False):
                self.children[descendant.parent_id].append(descendant)
                self.loaded.add(descendant.pk)
        return self.children.get(category.pk, [])


class RecursiveField(serializers.Serializer):
    """
    Active subcategories of the category, made by one CategoryTreeSerializer for the whole tree: making a serializer
    for each category took most of the time. Defined as a serializer without fields, the field stays out of the schema.
    """
    def __init__(self, **kwargs):
        super().__init__(source='*', read_only=True, **kwargs)

    def to_representation(self, category):
        tree = self.parent
        if not isinstance(tree, CategoryTreeSerializer):  # subcategories of a category page are a tree too
            if getattr(self, '_tree', None) is None:
                self._tree = CategoryTreeSerializer(context=self.context)
            tree = self._tree
        subcategories = self.context.setdefault('subcategories', ActiveSubcategories())
        return [tree.to_representation(child) for child in subcategories(category)]


class CategoryTreeSerializer(NonNullModelSerializer):
    children = RecursiveField()

    class Meta:
        model = Category
        fields = ('id', 'name', 'subname', 'active', 'hidden', 'feed', 'slug', 'svg_icon', 'image', 'children')


class CategoryBreadcrumbSerializer(serializers.Serializer):
    # For the API schema of CategoryPathSerializer
    id = serializers.IntegerField()
    slug = serializers.CharField()
    name = serializers.CharField()


class CategoryPathSerializer(serializers.Serializer):
    # For the API schema of the category path
    uri = serializers.CharField()
    breadcrumbs = CategoryBreadcrumbSerializer(many=True)


class CategoryBriefSerializer(NonNullModelSerializer):
    path = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ('id', 'name', 'subname', 'slug', 'path')

    @extend_schema_field(CategoryPathSerializer)
    def get_path(self, obj):
        ancestors = obj.get_ancestors(include_self=True)[1:]  # exclude root category
        uri = '/'.join([item.slug for item in ancestors])
        breadcrumbs = [{
            'id': item.id,
            'slug': item.slug,
            'name': item.name
        } for item in ancestors]
        return {
            'uri': uri,
            'breadcrumbs': breadcrumbs
        }


class CategorySerializer(NonNullModelSerializer):
    # The article's former name, for the storefronts built before it changed; drop it once all of them read `article`
    description = serializers.CharField(source='article', required=False, help_text='Deprecated, the same as `article`')
    path = serializers.SerializerMethodField()
    children = RecursiveField()
    filters = serializers.SerializerMethodField()

    class Meta:
        model = Category
        exclude = ('active', 'hidden', 'feed', 'tree_id', 'lft', 'rght')

    @extend_schema_field(CategoryPathSerializer)
    def get_path(self, obj):
        ancestors = obj.get_ancestors(include_self=True)[1:]  # exclude root category
        uri = '/'.join([item.slug for item in ancestors])
        breadcrumbs = [{
            'id': item.id,
            'slug': item.slug,
            'name': item.name
        } for item in ancestors]
        return {
            'uri': uri,
            'breadcrumbs': breadcrumbs
        }

    # inline, because "class" can't be a field name
    @extend_schema_field(inline_serializer('CategoryFilter', fields={
        'name': serializers.CharField(),
        'id': serializers.CharField(),
        'class': serializers.CharField(),
        'label': serializers.CharField(),
        'widget': serializers.CharField(),
        'unit': serializers.CharField(required=False),
    }, many=True, allow_null=True))
    def get_filters(self, obj):
        return category_filters(obj)


class ProductKindSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductKind
        fields = '__all__'


class ManufacturerSerializer(NonNullModelSerializer):
    class Meta:
        model = Manufacturer
        fields = '__all__'  # TODO: refactor


# A product's image in the API: the URL with ?v=<version>, and its size in pixels when it is known, so that a storefront
# shows a small image at its size rather than stretched
PRODUCT_IMAGE = inline_serializer('ProductImage', {
    'src': serializers.CharField(),
    'width': serializers.IntegerField(required=False, help_text='In pixels, when known'),
    'height': serializers.IntegerField(required=False, help_text='In pixels, when known'),
})


def sized_image(src, width, height):
    image = {'src': src}
    if width and height:
        image.update(width=width, height=height)
    return image


class ProductImagesSerializer(serializers.BaseSerializer):  # BaseSerializer is used to be able to return list instead of dict
    def to_representation(self, obj):
        request = self.context.get('request')
        images = []
        for product_image in obj.all():
            src = versioned_url(request.build_absolute_uri(product_image.image.url), product_image.image.name, product_image.image.storage)
            images.append(sized_image(src, product_image.width, product_image.height))
        return images


class ProductImagesSerializerExtension(OpenApiSerializerExtension):
    target_class = ProductImagesSerializer

    def map_serializer(self, auto_schema, direction: Direction):
        return {
            'type': 'array',
            'items': auto_schema.resolve_serializer(PRODUCT_IMAGE, direction).ref,
        }


@extend_schema_field(PRODUCT_IMAGE)
class SizedImageField(VersionedImageField):
    """ A product's image field as PRODUCT_IMAGE, with the size from the fields of the product named """
    def __init__(self, width_field, height_field, **kwargs):
        self.width_field, self.height_field = width_field, height_field
        super().__init__(**kwargs)

    def to_representation(self, value):
        src = super().to_representation(value)
        if not src:
            return None
        return sized_image(src, getattr(value.instance, self.width_field), getattr(value.instance, self.height_field))


# Columns that the fields computed by the product serializers read, see Product.site_price(), site_cost(), discount,
# instock and SizedImageField
COMPUTED_FIELD_COLUMNS = {
    'image': ('image_width', 'image_height'),
    'price': ('price', 'ws_price'),
    'cost': ('price', 'ws_price', 'pct_discount', 'val_discount', 'ws_pct_discount'),
    'discount': ('price', 'pct_discount', 'val_discount'),
    'instock': ('num',),
    'pack': ('ws_pack_only', 'pack_factor'),
    'pack_instock': ('num', 'ws_pack_only', 'pack_factor'),
}


def product_columns(serializer_class, fields=None):
    """
    Columns of the products that the serializer needs for its fields, or for those of them given: the fields that are
    columns, and those that the computed ones read. A product has over a hundred columns, many of them long texts of
    its page.
    """
    columns = {field.name for field in Product._meta.concrete_fields}
    names = [name for name in serializer_class.Meta.fields if fields is None or name in fields]
    needed = {'id'} | {name for name in names if name in columns}
    for name in names:
        needed.update(COMPUTED_FIELD_COLUMNS.get(name, ()))
    return sorted(needed)


class ProductListSerializer(DynamicFieldsModelSerializer):
    image = SizedImageField('image_width', 'image_height', read_only=True)
    price = serializers.SerializerMethodField()
    cost = serializers.SerializerMethodField()
    instock = serializers.SerializerMethodField()
    pack = serializers.SerializerMethodField(help_text='How many a basket of the site takes at a time: whole packs of a product sold in packs')
    pack_instock = serializers.SerializerMethodField(
        help_text='Whether a whole pack is in stock, or for a product sold singly whether any is: whether it can be bought')
    sales = serializers.SerializerMethodField()
    rank = NumberReadOnlyField()  # annotated by the product search

    class Meta:
        model = Product
        fields = ('id', 'code', 'article', 'partnumber', 'order', 'whatis', 'whatisit', 'type_prefix', 'title', 'variations',
                  'price', 'cost', 'discount', 'instock', 'image', 'enabled', 'isnew', 'recomended',
                  'ws_pack_only', 'pack_factor', 'pack', 'pack_instock', 'sales', 'sales_notes', 'shortdescr', 'rank',
                  'wb_link', 'ozon_link')

    @classmethod
    def prefetch(cls, queryset, fields=None):
        """
        The products with what the list needs read in a few queries, instead of queries for each product. With the
        fields that a request asks for, only what those need: the sitemap's codes take no prices or sales.
        """
        queryset = queryset.only(*product_columns(cls, fields))
        if fields is None or 'instock' in fields:
            queryset = Product.with_repeated_parts(queryset)
        if fields is None or {'price', 'cost'} & set(fields):
            queryset = queryset.prefetch_related('site_prices')
        if fields is None or 'sales' in fields:
            queryset = queryset.prefetch_related(
                Prefetch('sales_actions', to_attr='sales_with_notices',
                         queryset=SalesAction.objects.filter(active=True).exclude(notice='').order_by('order').prefetch_related(
                             Prefetch('sites', queryset=Site.objects.only('id')))),
            )
        return queryset

    def to_representation(self, instance):
        request = self.context.get('request')
        if request is not None:
            typeahead = request.GET.get('ta', None)
            if typeahead is not None:
                return instance.title
        return super().to_representation(instance)

    def get_price(self, obj) -> float:
        request = self.context.get('request')
        return obj.site_price(request.site)

    def get_cost(self, obj) -> float:
        request = self.context.get('request')
        return obj.site_cost(request.site)

    def get_instock(self, obj) -> int:
        return public_stock(obj.instock, coarse=obj.repeats_parts)

    def get_pack(self, obj) -> int:
        return obj.pack(self.context.get('request').site)

    def get_pack_instock(self, obj) -> bool:
        # tells no more of the stock than whether the product can be bought: instock stops at 10, a pack may be larger
        return obj.instock >= obj.pack(self.context.get('request').site)

    def get_sales(self, obj) -> list[str] | None:
        # the notices of the request site's sales actions
        request = self.context.get('request')
        if request is not None:
            if hasattr(obj, 'sales_with_notices'):  # see prefetch()
                return [sales_action.notice for sales_action in obj.sales_with_notices
                        if any(site.pk == request.site.pk for site in sales_action.sites.all())]
            return list(obj.sales_actions.filter(active=True, sites=request.site).exclude(notice='').order_by('order').values_list('notice', flat=True))
        return None


class ProductSuggestionSerializer(ProductListSerializer):
    class Meta(ProductListSerializer.Meta):
        fields = ('id', 'code', 'title', 'image', 'cost')


class FoundCategorySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    path = serializers.CharField(help_text='The slugs from under the root category down to this one: parent/child')
    parents = serializers.ListField(child=serializers.CharField(), help_text='Names of the categories it is in, the outermost first')


class FoundCitySerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    name = serializers.CharField()


class FoundStoreSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    city = serializers.CharField()
    address = serializers.CharField(source='street')
    address2 = serializers.CharField(source='landmark', allow_blank=True)
    hours = serializers.CharField(allow_blank=True)


class FoundStoresSerializer(serializers.Serializer):
    count = serializers.IntegerField(help_text='How many stores the text finds, the results may have fewer')
    results = FoundStoreSerializer(many=True)
    city = FoundCitySerializer(required=False, help_text=(
        'The city that all the stores found are in, or with no results and no ID the one asked for that has no store'))


class FoundEntrySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    title = serializers.CharField(source='name')
    url = serializers.CharField()


class FoundPagesSerializer(serializers.Serializer):
    """ What a search finds besides products, see found_pages() in shop/search_pages.py """
    categories = FoundCategorySerializer(many=True)
    stores = FoundStoresSerializer(required=False, help_text=(
        'Set when the text finds stores or asks for them; without results a link to all of them is due'))
    entries = FoundEntrySerializer(many=True)


class SuggestionsSerializer(serializers.Serializer):
    # For the API schema of the suggestions, see ProductViewSet.suggestions()
    correction = serializers.CharField(required=False, help_text='The text as it was understood, when it has typing errors')
    partial = serializers.BooleanField(required=False, help_text='Set when no product is just what the text says: the closest are suggested')
    matched = serializers.ListField(child=serializers.CharField(), required=False, help_text=(
        'Words of the titles, in lower case, that the text means and does not begin itself, to be highlighted: its other forms and synonyms'))
    queries = serializers.ListField(child=serializers.CharField(), help_text='Popular queries that have the words typed')
    products = ProductSuggestionSerializer(many=True)
    pages = FoundPagesSerializer(required=False, help_text='Categories, stores and blog entries that the text finds, set when there are any')


class ProductSerializer(NonNullModelSerializer):
    image = SizedImageField('image_width', 'image_height', read_only=True)
    big_image = SizedImageField('big_image_width', 'big_image_height', read_only=True)
    images = ProductImagesSerializer(read_only=True)
    country = CountrySerializer(read_only=True)
    developer_country = CountrySerializer(read_only=True)
    manufacturer = ManufacturerSerializer(read_only=True)
    categories = serializers.SerializerMethodField()
    constituents = ProductListSerializer(many=True, read_only=True)
    price = serializers.SerializerMethodField()
    cost = serializers.SerializerMethodField()
    accessories = serializers.SerializerMethodField()
    similar = serializers.SerializerMethodField()
    gifts = serializers.SerializerMethodField()
    sales = serializers.SerializerMethodField()
    stitches = serializers.SerializerMethodField()
    instock = serializers.SerializerMethodField()
    discount = serializers.ReadOnlyField()

    class Meta:
        model = Product
        # Private columns: the exact stock (num), the dealers' prices and discounts (ws_), the prices' sources and
        # limits, and notes for staff. Lists can't be ordered by them either, see ProductOrderingFilter.
        exclude = ('sp_price', 'sp_cur_price', 'cur_price', 'max_discount', 'ws_max_discount', 'max_val_discount',
                   'forbid_price_import', 'forbid_ws_price_import', 'show_on_sw', 'firstpage',
                   'num', 'recalculate_price', 'ws_price', 'ws_pct_discount', 'ws_cur_price', 'cur_code', 'ws_cur_code', 'sp_cur_code',
                   'swcode', 'comment_packer',
                   'sites', 'sales_actions', 'stock', 'related', 'bid', 'cbid', 'fts_vector',
                   'image_width', 'image_height', 'big_image_width', 'big_image_height')  # in image and big_image

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['constituents'].context.update(self.context)

    @classmethod
    def prefetch(cls, queryset, site):
        """ The products with the related rows that the page on the site needs, in a few queries """
        parts = Product.priced_for(Product.objects.all(), site)  # of a set
        queryset = Product.with_repeated_parts(queryset)
        return queryset.select_related('manufacturer', 'country', 'developer_country').prefetch_related(
            'site_prices',
            Prefetch('constituents', queryset=ProductListSerializer.prefetch(parts)),
        )

    @extend_schema_field(CategoryBriefSerializer(many=True))
    def get_categories(self, obj):
        request = self.context.get('request')
        root_category = request.site.profile.root_category
        # the categories under the root, as c.get_root() == root_category tells, without a query for each category
        in_catalog = root_category is not None and root_category.is_root_node()
        categories = [
            c for c in obj.categories.all() if in_catalog and c.tree_id == root_category.tree_id
        ]
        return CategoryBriefSerializer(categories, many=True).data

    def get_price(self, obj) -> float:
        request = self.context.get('request')
        return obj.site_price(request.site)

    def get_cost(self, obj) -> float:
        request = self.context.get('request')
        return obj.site_cost(request.site)

    def get_instock(self, obj) -> int:
        return public_stock(obj.instock, coarse=obj.repeats_parts)

    @extend_schema_field(ProductListSerializer(many=True))
    def get_accessories(self, obj):
        request = self.context.get('request')
        accessories = obj.related.filter(
            child_products__child_product__enabled=True,
            child_products__child_product__sites=request.site,
            child_products__kind=ProductRelation.KIND_ACCESSORY
        )
        return ProductListSerializer(ProductListSerializer.prefetch(accessories), many=True, context=self.context).data

    @extend_schema_field(ProductListSerializer(many=True))
    def get_similar(self, obj):
        request = self.context.get('request')
        similar = obj.related.filter(
            child_products__child_product__enabled=True,
            child_products__child_product__sites=request.site,
            child_products__kind=ProductRelation.KIND_SIMILAR
        )
        return ProductListSerializer(ProductListSerializer.prefetch(similar), many=True, context=self.context).data

    @extend_schema_field(ProductListSerializer(many=True))
    def get_gifts(self, obj):
        request = self.context.get('request')
        gifts = Product.objects.filter(pk__in=ProductRelation.gifts(request.site).filter(parent_product=obj).values('child_product'))
        return ProductListSerializer(ProductListSerializer.prefetch(gifts), many=True, context=self.context).data

    @extend_schema_field(SalesActionSerializer(many=True))
    def get_sales(self, obj):
        request = self.context.get('request')
        sales = obj.sales_actions.filter(active=True, sites=request.site)
        return SalesActionSerializer(sales, many=True, context=self.context).data

    def get_stitches(self, obj) -> str:
        filepath = 'images/{manufacturer}/stitches/{code}_stitches.jpg'.format(manufacturer=obj.manufacturer.code, code=obj.code)
        if default_storage.exists(filepath):
            request = self.context.get('request')
            img = format_html('<div><img class="img-fluid" src="{}" alt="Строчки швейной машины {}" /></div>',
                              versioned_url(request.build_absolute_uri(settings.MEDIA_URL + filepath), filepath), obj.title)
            if obj.stitches:
                return obj.stitches + img
            else:
                return img
        return obj.stitches

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # a product outside the site's catalog has no page on that site
        if not data.get('categories'):
            raise NotFound()
        return data
