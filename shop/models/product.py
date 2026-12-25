import logging
import os
from contextvars import ContextVar

from collections import defaultdict
from itertools import batched
from decimal import Decimal, ROUND_UP, ROUND_HALF_EVEN

from django.conf import settings
from django.contrib.postgres.search import SearchVectorField
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.contrib.sites.models import Site
from django.core.files.images import get_image_dimensions
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Case, DecimalField, Exists, F, FilteredRelation, OuterRef, Prefetch, Q, When
from django.db.models.functions import Ceil, Greatest, Round, Upper
from django.db.utils import DatabaseError
from django.utils.functional import cached_property
from django.urls import reverse

from mptt.models import TreeManyToManyField
from qrcode import QRCode
from qrcode.image.svg import SvgPathImage

from reviews.models import UserReviewAbstractModel, REVIEW_MAX_LENGTH

from django_better_admin_arrayfield.models.fields import ArrayField
from model_field_list import ModelFieldListField

from . import Category, Country, Currency, Manufacturer, SalesAction, Supplier

__all__ = [
    'Product', 'ProductImage', 'ProductPrice', 'ProductRelation', 'ProductSet', 'ProductKind', 'ProductReview', 'Stock'
]

logger = logging.getLogger(__name__)

# Sets of sets nest deeper than this only in a cycle, which ProductSet's constraint and the product admin prevent
MAX_SET_DEPTH = 10
# The products whose update_sets() is under way, down to the one running: a set among them closes a cycle
_updating_sets = ContextVar('updating_sets', default=frozenset())


def product_image_path(instance, filename):
    _, extension = os.path.splitext(filename)
    return 'products/{0}/{1}{2}'.format(instance.manufacturer.code, instance.code, extension)


def product_big_image_path(instance, filename):
    _, extension = os.path.splitext(filename)
    return 'products/{0}/{1}.b{2}'.format(instance.manufacturer.code, instance.code, extension)


def image_size(image):
    """
    (width, height) of an image, a field's file or the path of one, or (None, None) when there is none, its file is
    missing or it is no image. A field's file is closed again if it was.
    """
    if not image:
        return None, None
    try:
        if isinstance(image, str):
            return get_image_dimensions(image)
        closed = image.closed
        try:
            return get_image_dimensions(image)
        finally:
            if closed:
                image.close()
    except (OSError, ValueError):
        return None, None


class Product(models.Model):
    # The image fields and the fields of their sizes in pixels, which save() sets
    IMAGE_SIZE_FIELDS = (('image', 'image_width', 'image_height'), ('big_image', 'big_image_width', 'big_image_height'))
    # The prices that the 1C import writes (shop/tasks/stocks.py), and those in roubles that save() works out
    IMPORTED_FIELDS = ('cur_price', 'ws_cur_price', 'ws_cur_code', 'sp_cur_price', 'sp_cur_code')
    CONVERTED_FIELDS = ('price', 'ws_price', 'sp_price')

    code = models.CharField('идентификатор', max_length=20, unique=True, db_index=True)
    article = models.CharField('код товара', help_text='код 1С', max_length=20, blank=True, db_index=True)
    partnumber = models.CharField('артикул', max_length=200, blank=True, db_index=True)
    gtin = models.CharField('штрих-код', max_length=17, blank=True, db_index=True)
    gtins = ArrayField(models.CharField(max_length=255, blank=True), verbose_name='дополнительные штих-коды', default=list, blank=True, db_index=True)
    tnved = models.CharField('ТН ВЭД', max_length=16, blank=True)
    enabled = models.BooleanField('включён', default=False, db_index=True)
    title = models.CharField('название', max_length=200, db_index=True)
    # Each price is set in a currency (cur_price, cur_code) and save() converts it to roubles at the currency's rate:
    # price is the retail one, ws_ the wholesale one that wholesale sites sell at, and sp_ the one that wholesale
    # discounts never go below (see Basket.product_pct_discount). ProductPrice sets a site's own price and discounts.
    price = models.DecimalField('цена, руб', max_digits=10, decimal_places=2, default=0, db_index=True)
    cur_price = models.DecimalField('цена, вал', max_digits=10, decimal_places=2, default=0)
    cur_code = models.ForeignKey(Currency, verbose_name='валюта', related_name="rtprice", on_delete=models.PROTECT, default=643)
    ws_price = models.DecimalField('опт. цена, руб', max_digits=10, decimal_places=2, default=0)
    ws_cur_price = models.DecimalField('опт. цена, вал', max_digits=10, decimal_places=2, default=0)
    ws_cur_code = models.ForeignKey(Currency, verbose_name='опт. валюта', related_name="wsprice", on_delete=models.PROTECT, default=643)
    # Wholesale sites sell it only in whole packs of pack_factor items
    ws_pack_only = models.BooleanField('опт. только упаковкой', default=False)
    sp_price = models.DecimalField('цена СП, руб', max_digits=10, decimal_places=2, default=0)
    sp_cur_price = models.DecimalField('цена СП, вал', max_digits=10, decimal_places=2, default=0)
    sp_cur_code = models.ForeignKey(Currency, verbose_name='СП валюта', related_name="spprice", on_delete=models.PROTECT, default=643)
    pct_discount = models.PositiveSmallIntegerField('скидка, %', default=0)
    val_discount = models.DecimalField('скидка, руб', max_digits=10, decimal_places=2, default=0)
    ws_pct_discount = models.PositiveSmallIntegerField('опт. скидка, %', default=0)
    max_discount = models.PositiveSmallIntegerField('макс. скидка, %', default=10)
    # todo: not used in logic, only in templates
    max_val_discount = models.DecimalField('макс. скидка, руб', max_digits=10, decimal_places=2, null=True, blank=True)
    ws_max_discount = models.PositiveSmallIntegerField('опт. макс. скидка, %', default=10)
    image = models.ImageField('изображение', upload_to=product_image_path, max_length=255, null=True, blank=True)
    # The size of the image in pixels, as of the big image below, set by save() (not the field's width_field and
    # height_field: those open the file whenever a product is loaded without them, and fail when it is missing), see
    # image_size()
    image_width = models.PositiveIntegerField('ширина изображения', null=True, blank=True, editable=False)
    image_height = models.PositiveIntegerField('высота изображения', null=True, blank=True, editable=False)
    big_image = models.ImageField('большое изображение', upload_to=product_big_image_path, max_length=255, null=True, blank=True)
    big_image_width = models.PositiveIntegerField('ширина большого изображения', null=True, blank=True, editable=False)
    big_image_height = models.PositiveIntegerField('высота большого изображения', null=True, blank=True, editable=False)
    kind = models.ManyToManyField('shop.ProductKind', verbose_name='тип', related_name='products', related_query_name='product', blank=True)
    categories = TreeManyToManyField('shop.Category', related_name='products', related_query_name='product', verbose_name='категории', blank=True)
    sites = models.ManyToManyField(Site, verbose_name='сайты', related_name='products', related_query_name='product', blank=True)
    forbid_price_import = models.BooleanField('не импортировать цену', default=False)
    forbid_ws_price_import = models.BooleanField('не импортировать опт. цену', default=False)
    service_life = models.PositiveSmallIntegerField('срок службы, мес', default=60)
    warranty = models.PositiveSmallIntegerField('гарантия, мес', default=0)
    extended_warranty = models.CharField('расширенная гарантия', max_length=20, blank=True)
    manufacturer_warranty = models.BooleanField('официальная гарантия', default=False)
    comment_warranty = models.CharField('комментарий к гарантии', max_length=200, blank=True)

    swcode = models.CharField('Код товара в ШМ', max_length=20, blank=True)
    runame = models.CharField('Русское название', max_length=200, blank=True)
    sales_notes = models.CharField('Yandex.Market Sales Notes', max_length=128, blank=True)
    bid = models.CharField('Ставка маркета для основной выдачи', max_length=10, blank=True)
    cbid = models.CharField('Ставка маркета для карточки модели', max_length=10, blank=True)
    # On sewing-world.ru: its storefront lists only such products (baseFilters in cartzilla's src/storefront.ts)
    show_on_sw = models.BooleanField('витрина', default=True, db_index=True)
    gift = models.BooleanField('Годится в подарок', default=False)
    merchant = models.BooleanField('мерчант', default=False, db_index=True)
    wb_link = models.URLField('ссылка на WB', max_length=512, blank=True)
    ozon_link = models.URLField('ссылка на Озон', max_length=512, blank=True)
    manufacturer = models.ForeignKey(Manufacturer, verbose_name="Производитель", on_delete=models.PROTECT, default=49)
    country = models.ForeignKey(Country, verbose_name="Страна производства", on_delete=models.PROTECT, default=1)
    developer_country = models.ForeignKey(Country, verbose_name="Страна разработки", on_delete=models.PROTECT, related_name="developed_product", default=1)
    certificate = models.CharField('сертификат', max_length=512, blank=True)
    isnew = models.BooleanField('Новинка', default=False)
    deshevle = models.BooleanField('Нашли дешевле', default=False)
    recomended = models.BooleanField('Рекомендуем', default=False)
    absent = models.BooleanField('Нет в продаже', default=False)
    credit_allowed = models.BooleanField('можно в кредит', default=False)
    present = models.CharField('Подарок к этому товару', max_length=255, blank=True)
    coupon = models.BooleanField('Предлагать купон', default=False)
    not_for_sale = models.BooleanField('Не показывать кнопку заказа', default=False)
    firstpage = models.BooleanField('Показать на первой странице', default=False)
    suspend = models.BooleanField('Готовится к выпуску', default=False)
    preorder = models.BooleanField('предзаказ', default=False)
    order = models.IntegerField('позиция сортировки', default=0, db_index=True)
    opinion = models.CharField('Ссылка на обсуждение модели', max_length=255, blank=True)
    allow_reviews = models.BooleanField('Разрешить обзоры', default=True)
    measure = models.CharField('Единицы', max_length=10, blank=True)
    weight = models.FloatField('Вес без упаковки, кг', default=0)
    length = models.DecimalField('длина, см', max_digits=5, decimal_places=2, default=0)
    width = models.DecimalField('ширина, см', max_digits=5, decimal_places=2, default=0)
    height = models.DecimalField('высота, см', max_digits=5, decimal_places=2, default=0)
    delivery = models.SmallIntegerField('Доставка', default=0)
    consultant_delivery_price = models.DecimalField('Стоимость доставки с консультантом', max_digits=6, decimal_places=2, default=0)
    spec = models.TextField('Подробное описание', blank=True)
    descr = models.TextField('Краткое описание', blank=True)
    state = models.TextField('Состояние', blank=True)
    manuals = models.TextField('инструкции', blank=True)
    stitches = models.TextField('Строчки', blank=True)
    complect = models.TextField('Комплектация', blank=True)
    dealertxt = models.TextField('Текст про официального дилера', blank=True)
    video_url = models.URLField('Ссылка на видео-описание', max_length=255, blank=True)
    # The stock counted by get_stocks(), saved; below zero it is stale and the next read of instock counts it again
    num = models.IntegerField('в наличии', default=-1)
    stock = models.ManyToManyField(Supplier, through='Stock')
    # Not below 1: the storefronts' baskets count in packs (pack()). Older rows may still be, so readers clamp it.
    pack_factor = models.SmallIntegerField('Количество в упаковке', default=1, validators=[MinValueValidator(1)])
    shortdescr = models.TextField('Характеристика', blank=True)
    seodescr = models.TextField('Описание (SEO)', blank=True)
    yandexdescr = models.TextField('Описание для Яндекс.Маркет', blank=True)
    type_prefix = models.TextField('Описание типа (feed)', blank=True)
    whatis = models.TextField('Что это такое', blank=True)
    whatisit = models.CharField('Что это такое, кратко', max_length=50, blank=True)
    variations = models.CharField('вариации', max_length=255, blank=True)
    comment_packer = models.CharField('комментарий для сборщика', max_length=255, blank=True)

    sales_actions = models.ManyToManyField(SalesAction, related_name='products', related_query_name='product', verbose_name='акции', blank=True, limit_choices_to={'active': True})
    related = models.ManyToManyField('self', through='ProductRelation', symmetrical=False, blank=True)
    constituents = models.ManyToManyField('self', through='ProductSet', related_name='+', symmetrical=False, blank=True)
    # A set (a product with constituents) with recalculate_price costs the sum of its parts, see update_set_price()
    recalculate_price = models.BooleanField('пересчитывать цену', default=True)
    hide_contents = models.BooleanField('скрыть содержимое', default=True)

    fabric_verylite = models.CharField('Очень легкие ткани', max_length=50, blank=True)
    fabric_lite = models.CharField('Легкие ткани', max_length=50, blank=True)
    fabric_medium = models.CharField('Средние ткани', max_length=50, blank=True)
    fabric_hard = models.CharField('Тяжелые ткани', max_length=50, blank=True)
    fabric_veryhard = models.CharField('Очень тяжелые ткани', max_length=50, blank=True)
    fabric_stretch = models.CharField('Трикотаж', max_length=50, blank=True)
    fabric_leather = models.CharField('Кожа', max_length=50, blank=True)
    sm_shuttletype = models.CharField('Тип челнока', max_length=50, blank=True)
    sm_stitchwidth = models.CharField('Максимальная ширина строчки, мм', max_length=50, blank=True)
    sm_stitchlenght = models.CharField('Максимальная длина стежка, мм', max_length=50, blank=True)
    sm_stitchquantity = models.SmallIntegerField('Количество строчек', default=0)
    sm_buttonhole = models.CharField('Режим вымётывания петли', max_length=255, blank=True)
    sm_dualtransporter = models.CharField('Верхний транспортёр', max_length=50, blank=True)
    sm_platformlenght = models.CharField('Длина платформы, см', max_length=50, blank=True)
    sm_freearm = models.CharField('Размеры рукавной платформы (длина/обхват), см', max_length=50, blank=True)
    ov_freearm = models.CharField('Рукавная платформа', max_length=255, blank=True)
    sm_feedwidth = models.CharField('Ширина гребёнки транспортера, мм', max_length=50, blank=True)
    sm_footheight = models.CharField('Высота подъема лапки (нормальная/максимальная)', max_length=50, blank=True)
    sm_constant = models.CharField('Электронный стабилизатор усилия прокола', max_length=50, blank=True)
    sm_speedcontrol = models.CharField('Регулятор (ограничитель) максимальной скорости', max_length=50, blank=True)
    sm_needleupdown = models.CharField('Программируемая остановка иглы в верхнем/нижнем положении', max_length=50, blank=True)
    sm_threader = models.CharField('Нитевдеватель', max_length=50, blank=True)
    sm_spool = models.CharField('Горизонтальное расположение катушки', max_length=50, blank=True)
    sm_presscontrol = models.CharField('Регулятор давления лапки', max_length=50, blank=True)
    sm_power = models.FloatField('Потребляемая мощность, Вт', default=0)
    sm_light = models.CharField('Тип освещения', max_length=50, blank=True)
    sm_organizer = models.CharField('Органайзер', max_length=50, blank=True)
    sm_autostop = models.CharField('Автостоп при намотке нитки на шпульку', max_length=50, blank=True)
    sm_ruler = models.CharField('Линейка на корпусе', max_length=50, blank=True)
    sm_wastebin = models.CharField('мусоросборник', max_length=50, blank=True)
    sm_cover = models.CharField('Чехол', max_length=50, blank=True)
    sm_startstop = models.CharField('Клавиша шитья без педали', max_length=255, blank=True)
    sm_kneelift = models.CharField('Коленный рычаг подъема лапки', max_length=255, blank=True)
    sm_display = models.TextField('Дисплей', blank=True)
    sm_advisor = models.CharField('Швейный советник', max_length=255, blank=True)
    sm_memory = models.CharField('Память', max_length=255, blank=True)
    sm_mirror = models.CharField('Зеркальное отображение образца строчки', max_length=255, blank=True)
    sm_fix = models.CharField('Закрепка', max_length=255, blank=True)
    sm_alphabet = models.CharField('Алфавит', max_length=255, blank=True)
    sm_diffeed = models.CharField('Дифференциальный транспортер ткани', max_length=255, blank=True)
    sm_easythreading = models.CharField('Облегчённая заправка петлителей', max_length=255, blank=True)
    sm_needles = models.CharField('Стандарт игл', max_length=255, blank=True)
    sm_software = models.TextField('Возможности встроенного ПО', blank=True)
    sm_autocutter = models.CharField('Автоматическая обрезка нитей', max_length=255, blank=True)
    sm_maxi = models.CharField('Макси-узоры', max_length=255, blank=True)
    sm_autobuttonhole_bool = models.BooleanField('Делает автоматически петлю', default=False)
    sm_threader_bool = models.BooleanField('Есть нитевдеватель', default=False)
    sm_dualtransporter_bool = models.BooleanField('Есть встроенный транспортер', default=False)
    sm_alphabet_bool = models.BooleanField('Есть алфавит', default=False)
    sm_maxi_bool = models.BooleanField('Есть макси-узоры', default=False)
    sm_patterncreation_bool = models.BooleanField('Есть функция создания строчек', default=False)
    sm_advisor_bool = models.BooleanField('Есть швейный советник', default=False)
    km_class = models.CharField('Класс машины', max_length=255, blank=True)
    km_font = models.CharField('Количество фонтур', max_length=255, blank=True)
    km_needles = models.CharField('Количество игл', max_length=255, blank=True)
    km_prog = models.CharField('Способ программирования', max_length=255, blank=True)
    km_rapport = models.CharField('Раппорт программируемого рисунка', max_length=255, blank=True)
    sw_hoopsize = models.CharField('Размер пяльцев', max_length=255, blank=True)
    sw_datalink = models.CharField('Способ связи с компьютером', max_length=255, blank=True)
    prom_transporter_type = models.CharField('Тип транспортера', max_length=255, blank=True)
    prom_shuttle_type = models.CharField('Тип челнока', max_length=255, blank=True)
    prom_speed = models.CharField('Максимальная скорость шитья', max_length=255, blank=True)
    prom_needle_type = models.CharField('Размер и тип иглы', max_length=255, blank=True)
    prom_stitch_lenght = models.CharField('Длина стежка', max_length=255, blank=True)
    prom_foot_lift = models.CharField('Высота подъема лапки', max_length=255, blank=True)
    prom_fabric_type = models.CharField('Тип материала', max_length=255, blank=True)
    prom_oil_type = models.CharField('Тип смазки', max_length=255, blank=True)
    prom_weight = models.FloatField('Вес с упаковкой, кг', default=0)
    prom_cutting = models.CharField('Обрезка нити', max_length=255, blank=True)
    prom_threads_num = models.CharField('Количество нитей', max_length=255, blank=True)
    prom_power = models.CharField('Мощность', max_length=255, blank=True)
    prom_bhlenght = models.CharField('Длина петли', max_length=255, blank=True)
    prom_overstitch_lenght = models.CharField('Максимальная длина обметочного стежка', max_length=255, blank=True)
    prom_overstitch_width = models.CharField('Максимальная ширина обметочного стежка', max_length=255, blank=True)
    prom_stitch_width = models.CharField('Ширина зигзагообразной строчки', max_length=255, blank=True)
    prom_needle_width = models.CharField('Расстояние между иглами', max_length=255, blank=True)
    prom_needle_num = models.CharField('Количество игл', max_length=255, blank=True)
    prom_platform_type = models.CharField('Тип платформы', max_length=255, blank=True)
    prom_button_diaouter = models.CharField('Наружный диаметр пуговицы', max_length=255, blank=True)
    prom_button_diainner = models.CharField('Внутренний диаметр пуговицы', max_length=255, blank=True)
    prom_needle_height = models.CharField('Ход игловодителя', max_length=255, blank=True)
    prom_stitch_type = models.CharField('Тип стежка', max_length=255, blank=True)
    prom_autothread = models.CharField('Автоматический нитеотводчик', max_length=255, blank=True)

    fts_vector = SearchVectorField(null=True)  # filled by shop/search.py

    class Meta:
        verbose_name = 'товар'
        verbose_name_plural = 'товары'
        ordering = ['title']
        indexes = [
            GinIndex(fields=['fts_vector']),
            # title__icontains, which storefronts send for suggestions as the customer types: a seq scan without it
            GinIndex(OpClass(Upper('title'), name='gin_trgm_ops'), name='shop_product_title_trgm'),
        ]

    def get_absolute_url(self):
        return reverse('product', args=[str(self.code)])

    def video_qr_svg(self):
        """QR code, as SVG, of the address where the storefront redirects to the product's video"""
        qr = QRCode(border=0, image_factory=SvgPathImage)
        qr.add_data(f'https://www.sewing-world.ru/products/{self.code}/video/')
        return qr.make_image().to_string(encoding='unicode')

    def save(self, *args, **kwargs):
        """
        Converts the currency prices to roubles, or prices a set from its parts, then passes the changes on to the
        sets the product is part of. A save of other fields, such as the stock alone, leaves the prices and those of
        the sets as they are; a copy read without cur_code keeps its prices, though its sets are priced again. One
        read without num leaves the sets alone. Saving an image stores its size.
        """
        deferred = self.get_deferred_fields()  # attnames: cur_code_id for cur_code
        update_fields = kwargs.get('update_fields')
        for field, width_field, height_field in self.IMAGE_SIZE_FIELDS:
            if field not in deferred and (update_fields is None or field in update_fields):
                width, height = image_size(getattr(self, field))
                setattr(self, width_field, width)
                setattr(self, height_field, height)
                if update_fields is not None:
                    update_fields = kwargs['update_fields'] = {*update_fields, width_field, height_field}
        prices = update_fields is None or not set(self.CONVERTED_FIELDS).isdisjoint(update_fields)
        if prices and 'cur_code_id' not in deferred:
            if self.pk is None or not self.recalculate_price or not self.constituents.exists():
                self.price = self.cur_price * self.cur_code.rate
                self.ws_price = self.ws_cur_price * self.ws_cur_code.rate
                self.sp_price = self.sp_cur_price * self.sp_cur_code.rate
            else:
                self.update_set_price()
        super(Product, self).save(*args, **kwargs)
        if 'num' not in deferred:
            self.update_sets(prices)

    def update_sets(self, prices=True):
        """
        The sets with this product: their stock is reset with its own, and, with prices, those priced from their parts
        get new prices. Each saves only what changes. A set is saved with its stock reset even when it is reset
        already: its sets may have been counted since, and the marketplaces' receivers mark it for a stock update
        again. A set that contains itself, which only a change outside the admin makes, is left alone where it comes
        round again, so that staff can still save its products.
        """
        updating = _updating_sets.get() | {self.pk}
        token = _updating_sets.set(updating)
        try:
            for declaration in Product.objects.filter(set_constituents__constituent=self).distinct():
                if declaration.pk in updating:
                    logger.error('Product set %d contains itself through product %d', declaration.pk, self.pk)
                    continue
                fields = set()
                if self.num < 0:
                    declaration.num = -1
                    fields.add('num')
                if prices and declaration.recalculate_price:
                    fields.update(self.CONVERTED_FIELDS)  # which save() works out from the parts
                if fields:
                    declaration.save(update_fields=fields)
        finally:
            _updating_sets.reset(token)

    def update_set_price(self):
        """
        Prices the set as the sum of its parts, each less its discount in the set (a discounted retail price is
        rounded to roubles, the others to kopecks). It doesn't save.
        """
        price = Decimal('0')
        ws_price = Decimal('0')
        sp_price = Decimal('0')
        constituents = ProductSet.objects.filter(declaration=self)
        for item in constituents:
            item_price = item.constituent.price
            item_ws_price = item.constituent.ws_price
            item_sp_price = item.constituent.sp_price
            if item.discount > 0:
                discount = Decimal((100 - item.discount) / 100)
                item_price = (item_price * discount).quantize(Decimal('1'), rounding=ROUND_HALF_EVEN)
                item_ws_price = (item_ws_price * discount).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
                item_sp_price = (item_sp_price * discount).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
            price = price + item_price * item.quantity
            ws_price = ws_price + item_ws_price * item.quantity
            sp_price = sp_price + item_sp_price * item.quantity

        self.price = price
        self.ws_price = ws_price
        self.sp_price = sp_price

    def update_fts_vector(self):
        from shop.search import update_index  # which imports the models
        update_index([self.pk])

    @cached_property
    def breadcrumbs(self):
        root = Category.objects.get(slug=settings.MPTT_ROOT)
        # select (optionally) not hidden category, the deepest or first sibling
        category = self.categories.filter(tree_id=root.tree_id, active=True).order_by('hidden', '-level', 'lft').first()
        if category:
            return category.get_ancestors(include_self=True)
        return None

    @property
    def markup(self):
        if self.price > 0 and self.sp_price > 0:
            return int((self.price - self.sp_price) / self.price * 100)
        else:
            return 0

    @property
    def cost(self):
        return self.price - self.discount

    @property
    def discount(self) -> Decimal:
        # The bigger of the two discounts, not both: pct_discount of the price rounded up to roubles, or val_discount
        pd = Decimal(0)
        if self.pct_discount > 0:
            price = self.price.quantize(Decimal('1'), rounding=ROUND_UP)
            pd = (price * Decimal(self.pct_discount / 100)).quantize(Decimal('1'), rounding=ROUND_HALF_EVEN)
        if self.val_discount > pd:
            pd = self.val_discount
        return pd

    @property
    def ws_cost(self):
        return self.ws_price - self.ws_discount

    @property
    def ws_discount(self):
        if self.ws_pct_discount > 0:
            return (self.ws_price * Decimal(self.ws_pct_discount / 100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
        else:
            return Decimal(0)

    def site_price_record(self, site):
        """
        The product's ProductPrice for the site, or None. Lists prefetch site_prices, so that pricing each product
        takes no queries of its own.
        """
        if 'site_prices' in getattr(self, '_prefetched_objects_cache', {}):
            return next((site_price for site_price in self.site_prices.all() if site_price.site_id == site.pk), None)
        return self.site_prices.filter(site=site).first()

    def site_price(self, site):
        site_price = self.site_price_record(site)
        if site_price is None or site_price.price == 0:
            if hasattr(site, 'profile') and site.profile.wholesale:
                return self.ws_price
            else:
                return self.price
        return site_price.price

    def site_cost(self, site):
        """ The price that the site shows, its discounts taken off; with_site_cost() does the same in SQL, keep them in step """
        site_price = self.site_price_record(site)
        if site_price is None:
            if hasattr(site, 'profile') and site.profile.wholesale:
                return self.ws_cost
            else:
                return self.cost
        if site_price.price > 0:
            price = site_price.price
        else:
            price = self.price

        discount = Decimal(0)
        if site_price.pct_discount > 0:
            discount = (price.quantize(Decimal('1'), rounding=ROUND_UP) * Decimal(site_price.pct_discount / 100)).quantize(Decimal('1'), rounding=ROUND_HALF_EVEN)
        if site_price.val_discount > discount:
            discount = site_price.val_discount

        return price - discount

    @staticmethod
    def priced_for(queryset, site):
        """
        The products whose prices the site may tell: all of them, except on a wholesale site, whose prices are the
        dealers': only the products on sale there
        """
        if hasattr(site, 'profile') and site.profile.wholesale:
            return queryset.filter(sites=site)
        return queryset

    @staticmethod
    def orderable(queryset, site):
        """
        The products of the queryset that a customer may order on the storefront site: enabled, on sale there and
        not free. A set is judged by itself, not by its parts, which may be off sale or given away with it.
        """
        products = queryset.filter(enabled=True, sites=site).prefetch_related('site_prices')
        return [product for product in products if product.site_price(site) > 0 and product.site_cost(site) > 0]

    @classmethod
    def gifts_with(cls, ids, site):
        """
        The gifts that the site gives with each of the products, {product id: [gift, ...]} without those that have none,
        in a few queries however many products there are. The gifts are as shown_in_items() has them.
        """
        gifts = defaultdict(dict)  # by id: nothing keeps staff from linking a gift twice
        relations = ProductRelation.gifts(site).filter(parent_product__in=ids).order_by('child_product__title', 'pk') \
            .prefetch_related(Prefetch('child_product', queryset=cls.shown_in_items()))
        for relation in relations:
            gifts[relation.parent_product_id][relation.child_product_id] = relation.child_product
        return {product: list(given.values()) for product, given in gifts.items()}

    def pack(self, site):
        """ How many of the product a basket of the site takes at a time: a wholesale site sells a pack-only one in packs """
        if hasattr(site, 'profile') and site.profile.wholesale and self.ws_pack_only:
            return max(1, self.pack_factor)
        return 1

    def whole_packs(self, quantity, site, limit):
        """ The quantity to put in a basket of the site, rounded up to whole packs (pack()), none more than the limit """
        pack = self.pack(site)
        return min(-(-quantity // pack), limit // pack) * pack

    @staticmethod
    def with_site_cost(queryset, site):
        """
        The products with the alias `cost`: site_cost() in SQL, for the list to filter and sort by the price that
        the site shows. An alias and not an annotation, as Product.cost is a property; annotate(x=F('cost')) reads it.
        PostgreSQL rounds halves away from zero and site_cost() to even, so the two may differ by a rouble at a half.
        """
        if 'cost' in queryset.query.annotations:  # the filter, a facet and the ordering may each ask for it
            return queryset
        if hasattr(site, 'profile') and site.profile.wholesale:
            own = F('ws_price') - Round(F('ws_price') * F('ws_pct_discount') / 100, 2)
        else:
            own = F('price') - Greatest(Round(Ceil('price') * F('pct_discount') / 100), F('val_discount'))
        # the site's own price, the product's when it has none; a wholesale site too takes the retail one then
        price = Case(When(site_price_row__price__gt=0, then=F('site_price_row__price')), default=F('price'),
                     output_field=DecimalField(max_digits=10, decimal_places=2))
        of_site = price - Greatest(Round(Ceil(price) * F('site_price_row__pct_discount') / 100), F('site_price_row__val_discount'))
        # a join and not a subquery: a product has one price of the site at most, see ProductPrice.Meta
        return queryset.alias(
            site_price_row=FilteredRelation('site_price', condition=Q(site_price__site=site)),
        ).alias(
            cost=Case(When(site_price_row__id__isnull=True, then=own), default=of_site,
                      output_field=DecimalField(max_digits=10, decimal_places=2)),
        )

    def site_val_discount(self, site):
        site_price = self.site_price_record(site)
        if site_price is not None:
            return site_price.val_discount
        else:
            return self.val_discount

    @property
    def instock(self) -> int:
        """
        The stock. A reset one (num < 0) is counted and saved as count_reset_stocks() does, which runs post-save
        receivers; while another transaction holds the row, resetting it, the count is told but not saved.
        """
        if self.num < 0:
            with transaction.atomic():
                if Product.objects.filter(pk=self.pk, num__lt=0).select_for_update(skip_locked=True).exists():
                    self.save_stock(self.get_stock())
                else:
                    return int(self.get_stock())
        return self.num

    @cached_property
    def repeats_parts(self) -> bool:
        """
        Whether the product is a set that holds several of one of its parts. Its stock counts that part in steps of
        how many it holds, so the stock it shows is coarse, see public_stock(). A queryset tells it for its products
        in the same query with with_repeated_parts().
        """
        return ProductSet.objects.filter(declaration=self, quantity__gt=1).exists()

    @staticmethod
    def with_repeated_parts(queryset):
        """ The products with repeats_parts annotated """
        return queryset.annotate(repeats_parts=Exists(ProductSet.objects.filter(declaration=OuterRef('pk'), quantity__gt=1)))

    @classmethod
    def shown_in_items(cls):
        """ The products of basket and order items as the API shows them, with their prices and repeats_parts """
        return cls.with_repeated_parts(cls.objects.prefetch_related('site_prices'))

    def save_stock(self, num):
        """
        Saves the stock counted, and only it: the whole row would put back what this copy holds over changes saved
        since it was read, such as prices from an import. The receivers of post_save still see the new stock: whole
        units, as the column keeps them, though suppliers may hold fractions.
        """
        self.num = int(num)
        try:
            with transaction.atomic():  # a savepoint: a failure leaves the caller's transaction usable
                super().save(update_fields=['num'])
        except DatabaseError:
            pass  # ignore lock timeout, TODO: refactor 1C import? Or the product is gone, there is nothing to update.

    @classmethod
    def count_reset_stocks(cls, products, batch=100):
        """
        Counts and saves the stock of those of the products (a queryset) whose stock is reset (num < 0), so that
        filters by stock find them. A batch is counted in a few queries, then saved one by one for the receivers of
        post_save, with its rows locked: an order that resets the stock of one of them meanwhile waits, and its reset
        stands rather than a count made before it. Rows that another transaction holds, resetting them, are left
        for their next count. Small batches keep such a wait short.
        """
        ids = list(products.filter(num__lt=0).order_by('pk').values_list('pk', flat=True))
        for chunk in batched(ids, batch):
            with transaction.atomic():
                locked = list(cls.objects.filter(pk__in=chunk, num__lt=0).order_by('pk')
                              .select_for_update(skip_locked=True).only('num'))
                stocks = cls.get_stocks(product.pk for product in locked)
                for product in locked:
                    product.save_stock(stocks[product.pk])

    def get_stock(self, integration=None, express=False):
        """ The product's stock, see get_stocks() """
        return Product.get_stocks([self.pk], integration=integration, express=express)[self.pk]

    @classmethod
    def get_stocks(cls, ids, integration=None, express=False, depth=0):
        """
        Stock of the products, {id: stock}, counted in a few queries however many products there are. A product
        has what its suppliers hold, less what reserved orders hold of each supplier and the items of orders in
        progress on the sites that sell from them, and none when corrections or orders take more than they hold. The
        suppliers are the integration's or, without one, those that count in stock; with express, only those of them
        that count in express stock. A set has as many as its parts make whole, each part counted the same way: a set
        nested deeper than MAX_SET_DEPTH, which only a cycle of sets can be, has none.
        """
        ids = set(ids)
        parts = defaultdict(list)
        for declaration, part, quantity in ProductSet.objects.filter(declaration__in=ids).values_list('declaration', 'constituent', 'quantity'):
            parts[declaration].append((part, quantity))
        stocks = cls._held_stocks(ids - parts.keys(), integration, express)
        if parts and depth >= MAX_SET_DEPTH:
            logger.error('Product sets nested deeper than %d, a cycle of sets? %s', MAX_SET_DEPTH, sorted(parts))
            stocks.update(dict.fromkeys(parts, 0))
        elif parts:
            part_stocks = cls.get_stocks({part for items in parts.values() for part, _ in items}, integration, express, depth + 1)
            for declaration, items in parts.items():
                num = 32767
                for part, quantity in items:
                    n = int(part_stocks[part])  # whole parts, as the stock that a product saves (num) has
                    if quantity > 1:
                        n = int(n / quantity)
                    num = min(num, n)
                stocks[declaration] = num
        return stocks

    @staticmethod
    def _held_stocks(ids, integration, express):
        """ get_stocks() of products that are not sets """
        from .order import Order, OrderItem

        stocks = dict.fromkeys(ids, 0)
        if not stocks:
            return stocks
        if integration is not None:
            suppliers = Supplier.objects.filter(integration=integration)
        else:
            suppliers = Supplier.objects.filter(count_in_stock=Supplier.COUNT_STOCK)
        if express:
            suppliers = suppliers.filter(express_count_in_stock=Supplier.COUNT_STOCK)
        count_in_stock = dict(suppliers.values_list('pk', 'count_in_stock'))

        held_by = defaultdict(set)  # of the suppliers that count, those with a stock row of the product
        sums = {}
        # reserved orders hold stock of their supplier alone, never more than it has
        reserved = Order.reserved_quantities(ids, list(count_in_stock))
        for product, supplier, quantity, correction in Stock.objects.filter(product__in=ids, supplier__in=list(count_in_stock)).values_list(
                'product', 'supplier', 'quantity', 'correction'):
            held_by[product].add(supplier)
            if (product, supplier) in reserved:
                correction -= min(float(reserved[product, supplier]), max(quantity + correction, 0))
            quantities, corrections = sums.get(product, (0, 0))
            sums[product] = (quantities + quantity, corrections + correction)
        for product, (quantities, corrections) in sums.items():
            # none rather than less: a negative stock would be saved as reset (num < 0), and counted again on each read
            stocks[product] = max(quantities + corrections, 0)

        available = [product for product, num in stocks.items() if num > 0]
        if not available:
            return stocks
        # Orders hold stock on the sites that sell from its suppliers: the sites of integrations with those
        # suppliers, the sites without integrations if a supplier counts in stock, and always the main site, which
        # has integrations of its own.
        sites_of = defaultdict(set)
        for supplier, site in Supplier.objects.filter(pk__in=list(count_in_stock), integration__isnull=False).values_list('pk', 'integration__source_site'):
            sites_of[supplier].add(site)
        without_integrations = set(Site.objects.filter(source_integration__isnull=True).values_list('pk', flat=True))
        ordered = defaultdict(dict)
        for product, site, quantity in OrderItem.objects.filter(
            product__in=available,
            order__status__in=Order.HOLDING_STATUSES,
        ).order_by().values('product', 'order__site').annotate(quantity=models.Sum('quantity')).values_list('product', 'order__site', 'quantity'):
            ordered[product][site] = quantity
        for product in available:
            sites = {settings.SITE_ID}
            for supplier in held_by[product]:
                sites |= sites_of[supplier]
            if any(count_in_stock[supplier] == Supplier.COUNT_STOCK for supplier in held_by[product]):
                sites |= without_integrations
            quantity = sum(ordered[product].get(site, 0) for site in sites)
            if quantity:
                stocks[product] = max(stocks[product] - float(quantity), 0)
        return stocks

    @staticmethod
    def autocomplete_search_fields():
        return ['title__icontains', 'code__icontains', 'article__icontains', 'partnumber__icontains']

    def __str__(self):
        # return " ".join([self.partnumber, self.title])
        return self.title


def product_extra_image_path(instance, filename):
    return 'products/{0}/{1}/{2}'.format(instance.product.manufacturer.code, instance.product.code, filename)


class ProductImage(models.Model):
    product = models.ForeignKey(Product, related_name='images', on_delete=models.CASCADE)
    image = models.ImageField('изображение', upload_to=product_extra_image_path, max_length=255)
    # the size of the image in pixels, set by save(), see Product.image_width
    width = models.PositiveIntegerField('ширина', null=True, blank=True, editable=False)
    height = models.PositiveIntegerField('высота', null=True, blank=True, editable=False)
    order = models.PositiveIntegerField()

    class Meta:
        verbose_name = 'изображение товара'
        verbose_name_plural = 'изображения товара'
        ordering = ['order']

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if 'image' not in self.get_deferred_fields() and (update_fields is None or 'image' in update_fields):
            self.width, self.height = image_size(self.image)
            if update_fields is not None:
                kwargs['update_fields'] = {*update_fields, 'width', 'height'}
        super().save(*args, **kwargs)


class ProductPrice(models.Model):
    product = models.ForeignKey(Product, related_name='site_prices', related_query_name='site_price', on_delete=models.CASCADE)
    site = models.ForeignKey(Site, verbose_name='сайт', related_name='prices', related_query_name='price', on_delete=models.CASCADE)
    price = models.DecimalField('цена, руб', max_digits=10, decimal_places=2, default=0)
    cur_price = models.DecimalField('цена, вал', max_digits=10, decimal_places=2, default=0)
    pct_discount = models.PositiveSmallIntegerField('скидка, %', default=0)
    val_discount = models.DecimalField('скидка, руб', max_digits=10, decimal_places=2, default=0)

    class Meta:
        verbose_name = 'цена товара'
        verbose_name_plural = 'цены товаров'
        unique_together = ('product', 'site')

    def save(self, *args, **kwargs):
        self.price = self.cur_price * self.product.cur_code.rate
        super(ProductPrice, self).save(*args, **kwargs)


class ProductRelation(models.Model):
    KIND_SIMILAR = 1
    KIND_ACCESSORY = 2
    KIND_GIFT = 3
    RELATIONSHIP_KINDS = (
        (KIND_SIMILAR, 'похожий'),
        (KIND_ACCESSORY, 'аксессуар'),
        (KIND_GIFT, 'подарок'),
    )
    parent_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='parent_products', verbose_name='товар')
    child_product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='child_products', verbose_name='связанный товар')
    kind = models.SmallIntegerField('тип', choices=RELATIONSHIP_KINDS, default=KIND_SIMILAR, db_index=True)

    class Meta:
        verbose_name = 'связанный товар'
        verbose_name_plural = 'связанные товары'

    @classmethod
    def gifts(cls, site):
        """ The relations to the gifts that the site gives: those enabled and among its products, in stock or not """
        return cls.objects.filter(kind=cls.KIND_GIFT, child_product__enabled=True, child_product__sites=site)


class ProductSet(models.Model):
    declaration = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='set_constituents', verbose_name='определение')
    constituent = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='set_declarations', verbose_name='составляющая')
    quantity = models.PositiveSmallIntegerField('кол-во', default=1)
    discount = models.PositiveSmallIntegerField('скидка, %', default=0)

    class Meta:
        verbose_name = 'комплект'
        verbose_name_plural = 'комплекты'
        # a longer cycle of sets is refused by the product admin, see ProductSetFormSet
        constraints = [models.CheckConstraint(condition=~Q(declaration=F('constituent')),
                                              name='productset_not_own_part',
                                              violation_error_message='Товар не может быть составляющей самого себя')]


class ProductKind(models.Model):
    name = models.CharField('Название', max_length=100)
    comparison = ModelFieldListField('критерии сравнения', source_model=Product, blank=True)

    class Meta:
        verbose_name = 'тип товара'
        verbose_name_plural = 'типы товаров'

    def __str__(self):
        return self.name


class ProductReview(UserReviewAbstractModel):
    advantage = models.TextField('достоинства', max_length=REVIEW_MAX_LENGTH, blank=True)
    disadvantage = models.TextField('недостатки', max_length=REVIEW_MAX_LENGTH, blank=True)
    comment = models.TextField('комментарий', max_length=REVIEW_MAX_LENGTH, blank=True)
    reviewer_name = models.CharField('имя пользователя', max_length=100, blank=True)
    reviewer_avatar = models.CharField('аватар пользователя', max_length=255, blank=True)


class Stock(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='stock_items', related_query_name='stock_item')
    supplier = models.ForeignKey(Supplier, on_delete=models.CASCADE, verbose_name='поставщик')
    quantity = models.FloatField('кол-во', default=0)
    correction = models.FloatField('коррекция', default=0)
    reason = models.CharField('причина', max_length=100, blank=True)

    class Meta:
        verbose_name = 'запас'
        verbose_name_plural = 'запасы'
        unique_together = ('product', 'supplier')
