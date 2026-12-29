import os
import re
from collections import Counter

from tidylib import tidy_fragment

from django import forms
from django.conf import settings
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.sites.models import Site
from django.db.models import Q
from django.views.decorators.debug import sensitive_variables

from mptt.forms import TreeNodeMultipleChoiceField
from import_export.forms import ImportForm, ConfirmImportForm, ExportForm
from model_field_list import ModelFieldListFormField

from filemanager.widgets import HTMLTextarea

from integrations.cdek import places
from integrations.cdek.client import CdekError, ships_by_cdek
from sewingworld.widgets import AutosizedTextarea, JsonAutosizedTextarea

from shop.models import Category, Supplier, Product, ProductSearchData, ProductSet, Order, OrderItem, Box, ActOrder, Integration, Contractor, \
    CdekAccount
from shop.search import set_keywords
from shop.tasks.stocks import import1c
from shop.tidy import tidy_html5

from .widgets import PhoneWidget, ReadOnlyInput, DisablePluralText, OrderItemTotalText, \
    OrderItemProductLink, ListTextWidget, LockedTextInputWidget


class CategoryAdminForm(forms.ModelForm):
    class Meta:
        widgets = {
            'brief': AutosizedTextarea(attrs={'rows': 3}),
            'seodescr': AutosizedTextarea(attrs={'rows': 3}),
            'article': HTMLTextarea(attrs={'rows': 3}),
            'seoarticle': HTMLTextarea(attrs={'rows': 3}),
        }


class IntegrationAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(IntegrationAdminForm, self).__init__(*args, **kwargs)
        self.fields['buyer'].queryset = Contractor.objects.filter(is_seller=False)
        self.fields['seller'].queryset = Contractor.objects.filter(is_seller=True)

    def clean_settings(self):
        """ Ozon sets the stock of a warehouse once a request, see integrations.ozon.tasks.notify_product_stocks """
        value = self.cleaned_data.get('settings')
        warehouses = value.get('warehouses') if isinstance(value, dict) else None
        if isinstance(warehouses, list):
            counted = Counter(str(warehouse.get('id')) for warehouse in warehouses if isinstance(warehouse, dict))
            repeated = [warehouse_id for warehouse_id, num in counted.items() if num > 1]
            if repeated:
                raise forms.ValidationError(f"Склад указан несколько раз: {', '.join(repeated)}")
        return value

    class Meta:
        widgets = {
            'settings': JsonAutosizedTextarea(attrs={'rows': 1}),
            'admin_user_fields': AutosizedTextarea(attrs={'rows': 1}),
        }


class PosTerminalAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(PosTerminalAdminForm, self).__init__(*args, **kwargs)
        self.fields['seller'].queryset = Contractor.objects.filter(is_seller=True)


class ProductCloneForm(forms.Form):
    product_code = forms.CharField(label='Новый код товара', max_length=Product._meta.get_field('code').max_length, required=True)


class OneSImportForm(forms.Form):
    file = forms.ChoiceField(label="CSV файл 1С", required=True, widget=forms.RadioSelect)

    def __init__(self, *args, **kwargs):
        super(OneSImportForm, self).__init__(*args, **kwargs)
        self.import_dir = getattr(settings, 'SHOP_IMPORT_DIRECTORY', 'import')
        self.date_reg = re.compile(r"\d{1,2}\.\d{2}\.\d{4} \d{1,2}:\d{2}:\d{2}")

        files = [(f, self.with_date(f)) for f in filter(lambda x: x.endswith('.csv'), os.listdir(self.import_dir))]
        self.fields['file'].choices = files
        if len(files):
            self.fields['file'].initial = files[0]

    def save(self):
        import1c.delay(self.cleaned_data['file'], manual=True)
        site = Site.objects.get_current()
        return 'Импорт запущен в фоновом режиме, результат придёт на адрес %s' % site.profile.manager_emails

    def with_date(self, file):
        """ The file's name with the export's date from its first line, if it can be read: the import keeps one it failed on """
        filepath = self.import_dir + '/' + file
        try:
            with open(filepath) as csvfile:
                line = csvfile.readline().strip().removeprefix('\ufeff')  # the BOM
        except (OSError, UnicodeDecodeError):
            return file
        if self.date_reg.match(line):
            file = '{} ({})'.format(file, line)
        return file

    class Media:
        css = {
            'all': ('admin/css/forms.css',)
        }


class WarrantyCardPrintForm(forms.Form):
    serial_number = forms.CharField(label='Серийный номер', max_length=30, required=False)


class OrderCombineForm(forms.Form):
    order_number = forms.IntegerField(label='Номер заказа', min_value=1, required=True)


class OrderDiscountForm(forms.Form):
    discount = forms.FloatField(label='Скидка', min_value=0, required=True)
    unit = forms.ChoiceField(label='Вид', choices=(('pct', 'проценты'), ('val', 'рубли')),
                             widget=forms.RadioSelect, initial='pct', required=True)


class SendSmsForm(forms.Form):
    message = forms.CharField(label='Сообщение', max_length=160, required=True)

    def __init__(self, *args, **kwargs):
        _message_list = getattr(settings, 'SHOP_SMS_MESSAGES', ())
        super(SendSmsForm, self).__init__(*args, **kwargs)
        self.fields['message'].widget = ListTextWidget(data_list=_message_list, attrs={'style': 'width: 100%'})


class SelectSupplierForm(forms.Form):
    supplier = forms.ModelChoiceField(label='Поставщик', queryset=Supplier.objects.order_by('order'), required=True, empty_label=None)
    aux_supplier = forms.ModelChoiceField(label='Дополнительный поставщик', queryset=Supplier.objects.order_by('order'), required=False)

    class Media:
        css = {
            'all': ('admin/css/forms.css',)
        }


class IntegrationInlineForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['integration'].label = 'Интеграция'
        self.fields['integration'].queryset = self.fields['integration'].queryset.select_related('target_site')


class SWTreeNodeMultipleChoiceField(TreeNodeMultipleChoiceField):
    """ Categories by their full paths, read once for the form's field rather than for each category """
    def label_from_instance(self, obj):
        if not hasattr(self, '_paths'):
            self._paths = Category.paths()
        return self._paths.get(obj.pk, obj.name)


# The product fields an import can match the file's rows by
PRODUCT_IMPORT_ID_FIELDS = (('id', 'ID'), ('code', 'идентификатор'), ('article', 'код 1С'), ('partnumber', 'partnumber'), ('gtin', 'GTIN'))


class ProductImportForm(ImportForm):
    id_field = forms.ChoiceField(label='Идентификационное поле', choices=PRODUCT_IMPORT_ID_FIELDS)


class ProductConfirmImportForm(ConfirmImportForm):
    """ The confirmation carries the import form's choice, and refuses a field the import form doesn't offer """
    id_field = forms.ChoiceField(choices=PRODUCT_IMPORT_ID_FIELDS, widget=forms.HiddenInput())


class ProductExportForm(ExportForm):
    product_fields = ModelFieldListFormField(source_model=Product, label='Поля для экспорта', widget=FilteredSelectMultiple('свойства товара', False))


class ChangedFieldsFormMixin:
    """
    A model form that tells which fields the staff member changed on the page. Every field, or those of
    tracked_fields, posts the value the page showed along with the one in the input (show_hidden_initial), and
    changed_data compares the two. Django otherwise compares the input with the object as it is when the form is
    posted: a field that something else, such as an integration, changed in the meantime would look changed, and the
    save would put the old value back.
    """
    tracked_fields = None  # all

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if self.tracked_fields is None or name in self.tracked_fields:
                field.show_hidden_initial = True

    def changed_model_fields(self):
        """ The changed fields that are columns of the model, for save(update_fields=...) """
        columns = {field.name for field in self._meta.model._meta.concrete_fields}
        return [name for name in self.changed_data if name in columns]

    def shown_value(self, name):
        """ The value of a tracked field as the page showed it, None if the page posted none that is valid """
        field = self[name]
        try:
            return field.field.to_python(self._widget_data_value(field.field.hidden_widget(), field.html_initial_name))
        except forms.ValidationError:
            return None


class ProductAdminForm(ChangedFieldsFormMixin, forms.ModelForm):
    """
    The product's page. It saves only the fields the staff member changed (ProductAdmin.save_model()), so that it
    can be saved while the 1C import runs. The prices that the import writes are tracked: one the staff member left
    as it was keeps what the import wrote since the page opened, and one they changed that the import changed too
    is refused with the new value, to be saved again if theirs is still right.
    """
    tracked_fields = Product.IMPORTED_FIELDS
    # Kept apart from the product, see ProductSearchData
    search_keywords = ProductSearchData._meta.get_field('keywords').formfield(widget=AutosizedTextarea(attrs={'rows': 2}))

    class Meta:
        model = Product
        fields = '__all__'
        field_classes = {
            'categories': SWTreeNodeMultipleChoiceField,
        }
        widgets = {
            'title': forms.TextInput(attrs={'size': 120}),
            'runame': forms.TextInput(attrs={'size': 120}),
            'type_prefix': forms.TextInput(attrs={'size': 80}),
            'variations': forms.TextInput(attrs={'size': 80}),
            'certificate': forms.TextInput(attrs={'size': 80}),
            'gtin': forms.TextInput(attrs={'size': 10}),
            'whatis': AutosizedTextarea(attrs={'rows': 1}),
            'spec': HTMLTextarea(attrs={'rows': 3}),
            'shortdescr': HTMLTextarea(attrs={'rows': 3}),
            'seodescr': AutosizedTextarea(attrs={'rows': 3}),
            'yandexdescr': AutosizedTextarea(attrs={'rows': 3}),
            'descr': HTMLTextarea(attrs={'rows': 3}),
            'manuals': HTMLTextarea(attrs={'rows': 2}),
            'state': AutosizedTextarea(attrs={'rows': 1}),
            'complect': HTMLTextarea(attrs={'rows': 3}),
            'dealertxt': HTMLTextarea(attrs={'rows': 2}),
            'stitches': HTMLTextarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk is not None and 'search_keywords' in self.fields:
            self.initial.setdefault('search_keywords', ProductSearchData.objects.filter(
                product=self.instance.pk).values_list('keywords', flat=True).first() or '')

    def save_search_keywords(self, product):
        """ The words for the search, when the staff member changed them: generated ones don't replace them then """
        if 'search_keywords' in self.changed_data:
            set_keywords(product, self.cleaned_data['search_keywords'])

    def clean_article(self):
        article = self.cleaned_data['article']
        if article and Product.objects.filter(article=article).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Такой код 1С уже используется")
        return article

    def clean(self):
        cleaned_data = super().clean()
        # clean HTML in some fields
        for field in ['shortdescr', 'yandexdescr', 'descr', 'spec', 'manuals', 'state', 'complect', 'stitches', 'dealertxt', 'sm_display', 'sm_software']:
            value = cleaned_data.get(field)
            if not value:
                continue
            try:
                cleaned_data[field] = tidy_html5(value)
            except forms.ValidationError as error:
                self.add_error(field, error)

        code = cleaned_data.get('code')
        reg = re.compile(r'[-\.\w]+')
        # test for code presence is required for mass edit
        if code and not reg.fullmatch(code):
            self.add_error('code', forms.ValidationError("Код товара содержит недопустимые символы"))
        # Mass editing (massadmin) gives every product the value posted for the first one's page
        if self.instance.pk is not None and '_mass_change' not in self.data:
            self.keep_imported_prices(cleaned_data)
        return cleaned_data

    def keep_imported_prices(self, cleaned_data):
        """ See the class; the instance is still as read when the form was posted """
        for name in self.tracked_fields:
            if name not in cleaned_data:
                continue  # not in the form, or invalid
            stored = getattr(self.instance, name)
            if name not in self.changed_data:
                cleaned_data[name] = stored
            elif self.shown_value(name) != stored:
                field = self[name]
                self.add_error(name, forms.ValidationError(
                    'Пока страница была открыта, значение изменилось (обычно это импорт 1С), теперь: %(value)s. '
                    'Сохраните ещё раз, если ваше значение верно.', params={'value': stored}))
                # the page shown again counts the stored value as the one it showed
                self.data = self.data.copy()
                self.data[field.html_initial_name] = str(field.field.prepare_value(stored))


class ProductListAdminForm(ChangedFieldsFormMixin, forms.ModelForm):
    """
    Form of each row of the product list. Its integrations, checkboxes in the column of that name, put the product in
    the feeds of the integrations that don't output all products, at price 0 when it is new there.
    """
    tracked_fields = ()  # changed_model_fields() for ProductAdmin.save_model(); the list reads the rows as it saves
    integrations = forms.ModelMultipleChoiceField(
        queryset=Integration.objects.filter(enabled=True, output_all=False).select_related('target_site'),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    def __init__(self, *args, **kwargs):
        instance = kwargs.get('instance')
        if instance:
            initial = kwargs.get('initial', {})
            # prefetched by the list, see ProductChangeList
            initial['integrations'] = [integration.pk for integration in instance.integrations.all()]
            kwargs['initial'] = initial
        super().__init__(*args, **kwargs)

    def save(self, *args, **kwargs):
        if self.instance:
            self.instance.integrations.set(self.cleaned_data['integrations'], through_defaults={'price': 0})
        return super().save(*args, **kwargs)

    class Meta:
        model = Product
        fields = '__all__'


class ProductIntegrationsForm(forms.Form):
    """ The integrations an action puts the selected products in, those whose checkboxes each row of the list has """
    integrations = forms.ModelMultipleChoiceField(
        label='Интеграции',
        queryset=ProductListAdminForm.base_fields['integrations'].queryset,
        widget=forms.CheckboxSelectMultiple,
    )


class StockCorrectionForm(forms.Form):
    """ The correction of the product's stock at a supplier it has stock at, see ProductAdmin.stock_view() """
    supplier = forms.IntegerField(widget=forms.HiddenInput)
    correction = forms.FloatField(label='коррекция', widget=forms.TextInput(attrs={'style': 'width: 6em'}))
    reason = forms.CharField(label='причина', max_length=100, required=False, widget=forms.TextInput(attrs={'size': 40}))


StockCorrectionFormSet = forms.formset_factory(StockCorrectionForm, extra=0)


class NewStockForm(forms.Form):
    """ A correction at a supplier the product has no stock at yet; left empty, it adds nothing """
    supplier = forms.ModelChoiceField(label='поставщик', queryset=Supplier.objects.none(), required=False)
    correction = forms.FloatField(label='коррекция', required=False, widget=forms.TextInput(attrs={'style': 'width: 6em'}))
    reason = forms.CharField(label='причина', max_length=100, required=False, widget=forms.TextInput(attrs={'size': 40}))

    def __init__(self, *args, product, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['supplier'].queryset = Supplier.objects.exclude(stock__product=product)

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('supplier') is None:
            if cleaned_data.get('correction') or cleaned_data.get('reason'):
                self.add_error('supplier', 'Выберите поставщика')
        elif not cleaned_data.get('correction'):
            self.add_error('correction', 'Укажите коррекцию')
        return cleaned_data


class ProductKindForm(forms.ModelForm):
    class Meta:
        widgets = {
            'comparison': FilteredSelectMultiple('свойства товара', False)
        }


class ProductSetFormSet(forms.BaseInlineFormSet):
    """
    The parts of a set. None may be the set itself or contain it, however deep: stock and prices are counted down
    through the parts, and a cycle would never end.
    """
    def clean(self):
        super().clean()
        if self.instance.pk is None:  # a new product is no part of anything yet
            return
        parts = {}
        for form in self.forms:
            constituent = getattr(form, 'cleaned_data', {}).get('constituent')
            if constituent is not None and not self._should_delete_form(form):
                parts[constituent.pk] = constituent
        if self.instance.pk in parts:
            raise forms.ValidationError('Товар не может быть составляющей самого себя')
        # The parts of parts as saved: the other sets' parts are not on this page
        seen = set(parts)
        level = {pk: pk for pk in parts}  # a product reached, and the part of this set it is reached through
        while level:
            below = {}
            for declaration, constituent in ProductSet.objects.filter(declaration__in=level).values_list('declaration', 'constituent'):
                if constituent == self.instance.pk:
                    raise forms.ValidationError(f'Составляющая {parts[level[declaration]]} сама содержит этот товар')
                if constituent not in seen:
                    seen.add(constituent)
                    below[constituent] = level[declaration]
            level = below


class ChangedFieldsInlineFormSet(forms.BaseInlineFormSet):
    """ Saves the fields of each row that the staff member changed, see ChangedFieldsFormMixin """
    def _construct_form(self, i, **kwargs):
        form = super()._construct_form(i, **kwargs)
        if self.save_as_new:
            # Every row of a copy ("Сохранить как новый") is new: its values, as the page showed them, are no reason
            # to skip it as unchanged
            for field in form.fields.values():
                field.show_hidden_initial = False
        return form

    def save_existing(self, form, obj, commit=True):
        if not commit:
            return super().save_existing(form, obj, commit=commit)
        obj = form.save(commit=False)
        fields = form.changed_model_fields()
        if fields:
            obj.save(update_fields=fields)
        form.save_m2m()
        return obj


class OrderItemInlineFormSet(ChangedFieldsInlineFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        if 'box' in form.fields:  # of a new row too
            form.fields['box'].queryset = Box.objects.filter(order=self.instance)


def boxes_required(data, order):
    """
    Whether the order's page, whose data staff post, must say what boxes the order is packed in: once it is collected,
    unless they have registered it with CDEK themselves and typed its number
    """
    if int(data.get('status', '0')) != Order.STATUS_COLLECTED:
        return False
    if order.integration_id and order.integration.uses_boxes:
        return True
    return data.get('delivery') == str(Order.DELIVERY_CDEK) and not data.get('delivery_tracking_number', '').strip()


def single_box(data):
    """ Whether the posted page leaves the order one box, which then holds all of its items """
    boxes = [match[1] for match in map(re.compile(r'boxes-(\d+)-id').fullmatch, data) if match]
    return sum(f'boxes-{index}-DELETE' not in data for index in boxes) == 1


class OrderItemInlineAdminForm(ChangedFieldsFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['product'].widget = OrderItemProductLink(self.instance)
        if 'product_price' in self.fields:
            self.fields['product_price'].widget = DisablePluralText(self.instance, attrs={'style': 'width: 6em'})
        if 'pct_discount' in self.fields:
            self.fields['pct_discount'].widget = forms.TextInput(attrs={'style': 'width: 3em'})
        if 'val_discount' in self.fields:
            self.fields['val_discount'].widget = DisablePluralText(self.instance, attrs={'style': 'width: 4em'})
        if 'quantity' in self.fields:
            self.fields['quantity'].widget = DisablePluralText(self.instance, attrs={'style': 'width: 3em'})
        self.fields['total'].widget = OrderItemTotalText(self.instance, attrs={'style': 'width: 6em'})

    def save(self, commit=True):
        # An item that staff add without a price gets the product's retail price
        if self.instance._state.adding and not self.instance.product_price:
            self.instance.product_price = self.instance.product.price
        return super().save(commit)

    def clean_box(self):
        box = self.cleaned_data.get('box', None)
        order = self.instance.order
        if not box and boxes_required(self.data, order) and not (ships_by_cdek(order) and single_box(self.data)):
            raise forms.ValidationError("Не выбрана коробка")
        return box

    class Meta:
        model = OrderItem
        fields = '__all__'


class BoxInlineAdminForm(forms.ModelForm):
    # A new box is saved even when its form is left empty
    def has_changed(self):
        if self.instance.pk:
            return super().has_changed()
        else:
            return True

    def clean_field(self, field):
        value = self.cleaned_data.get(field, None)
        if not value and boxes_required(self.data, self.instance.order):
            raise forms.ValidationError("Отсутствует {}".format(self.fields[field].label.split(',')[0].lower()))
        return value

    def clean_weight(self):
        return self.clean_field('weight')

    def clean_length(self):
        return self.clean_field('length')

    def clean_width(self):
        return self.clean_field('width')

    def clean_height(self):
        return self.clean_field('height')

    class Meta:
        model = Box
        fields = '__all__'


class OrderAdminForm(ChangedFieldsFormMixin, forms.ModelForm):
    lock_error = None

    def __init__(self, *args, **kwargs):
        super(OrderAdminForm, self).__init__(*args, **kwargs)
        instance = kwargs.get('instance')
        if 'integration' in self.fields:
            field = self.fields['integration']
            field.queryset = field.queryset.select_related('target_site')
            current = instance.integration if instance and instance.integration_id else None
            if current is None or current.manual_orders:
                # The order of an integration whose orders staff add (OrderAdmin.staff_integration_page()): one of those
                # that take them, or the one it has
                taking = Q(manual_orders=True, enabled=True)
                field.queryset = field.queryset.filter(taking | Q(pk=current.pk) if current else taking)
                field.required = True
        if 'buyer' in self.fields:
            self.fields['buyer'].queryset = Contractor.objects.filter(is_seller=False)
        if 'seller' in self.fields:
            self.fields['seller'].queryset = Contractor.objects.filter(is_seller=True)
        if 'integration_number' in self.fields:
            # The number links the order to the integration's own: changing it by accident would break the link
            locked = bool(instance and instance.integration and instance.integration.uses_api)
            self.fields['integration_number'].widget = LockedTextInputWidget(locked=locked)
        if 'delivery' in self.fields:
            field = self.fields['delivery']
            field.choices = [(value, title) for value, title in field.choices
                             if value not in Order.DELIVERY_GONE or value == self.instance.delivery]

    def clean_store(self):
        store = self.cleaned_data.get('store', None)
        if self.cleaned_data['status'] == Order.STATUS_DELIVERED_SHOP and store is None:
            raise forms.ValidationError("Не указан магазин доставки!")
        return store

    def clean_recipient_phone(self):
        """ As CDEK takes it, +79161234567, however staff typed it """
        typed = self.cleaned_data['recipient_phone']
        if not typed or 'recipient_phone' not in self.changed_data:
            return typed
        digits = re.sub(r'\D', '', typed)
        if len(digits) == 11 and digits[0] in '78':
            digits = digits[1:]
        if len(digits) != 10:
            raise forms.ValidationError('Укажите российский номер, например +79161234567')
        return f'+7{digits}'

    def clean(self):
        cleaned_data = super().clean()
        # OrderAdmin.change_view() sets it when the page doesn't hold the lock on the order (shop/order_lock.py)
        if self.lock_error:
            raise forms.ValidationError(self.lock_error)
        # An order that staff add for an integration is placed on its source site, as its API's orders are; on a
        # change of the integration OrderAdmin.save_model() saves the site with it
        integration = cleaned_data.get('integration')
        if (integration is not None and integration.manual_orders
                and (self.instance.pk is None or 'integration' in self.changed_data)):
            self.instance.site = integration.source_site
        # The form checks the model's constraint only when it has both fields, and an order of an integration without
        # an API has no integration field unless staff add its orders; the field's error also skips the model's check,
        # not to say it twice
        if {'integration', 'integration_number'} & set(self.changed_data):
            integration, number = (cleaned_data.get(name) if name in self.fields else getattr(self.instance, name)
                                   for name in ('integration', 'integration_number'))
            other = (Order.objects.filter(integration=integration, integration_number=number).exclude(pk=self.instance.pk)
                     .values_list('pk', flat=True).first() if integration and number else None)
            if other is not None:
                self.add_error('integration_number', f'Этот номер в интеграции {integration} уже у заказа {other}.')
        return cleaned_data

    class Meta:
        model = Order
        exclude = ['created']
        widgets = {
            'address': forms.TextInput(attrs={'style': 'width: 60%'}),
            'phone': PhoneWidget(),
            'phone_aux': PhoneWidget(),
            'recipient_phone': PhoneWidget(),
        }

    class Media:
        # select2 must be loaded before jquery.init.js (#62)
        js = [
            "admin/js/vendor/select2/select2.full.js",
            "admin/js/jquery.init.js",
            'js/time-shortcuts.js'
        ]
        css = {
            'all': ('css/time-shortcuts.css',)
        }


def check_reception_point(account, code):
    """
    Raises ValidationError when CDEK, asked through the account, takes no parcels in at the point of the code. While
    CDEK doesn't answer, or refuses the account's keys, the code is taken as it is.
    """
    try:
        city = places.reception_city(account, code)
    except (CdekError, OSError, ValueError):  # ValueError: a reply that isn't JSON
        return
    if city is None:
        raise forms.ValidationError('СДЭК не принимает посылки в пункте с таким кодом')


class CdekAccountAdminForm(forms.ModelForm):
    def clean_shipment_point(self):
        return self.cleaned_data['shipment_point'].strip().upper()

    @sensitive_variables()
    def clean(self):
        data = super().clean()
        if data.get('shipment_point') and data.get('client_id') and data.get('client_secret') and self.has_changed():
            account = CdekAccount(pk=self.instance.pk, test=data.get('test', False), client_id=data['client_id'],
                                  client_secret=data['client_secret'])
            try:
                check_reception_point(account, data['shipment_point'])
            except forms.ValidationError as error:
                self.add_error('shipment_point', error)
        return data


class SupplierAdminForm(forms.ModelForm):
    def clean_cdek_point(self):
        code = self.cleaned_data['cdek_point'].strip().upper()
        account = CdekAccount.objects.filter(enabled=True).order_by('pk').first() if code and 'cdek_point' in self.changed_data else None
        if account is not None:
            check_reception_point(account, code)
        return code


class ActOrderInlineAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['order'].widget = ReadOnlyInput(self.instance.order)

    class Meta:
        model = ActOrder
        fields = '__all__'


class NewsAdminForm(forms.ModelForm):
    class Meta:
        widgets = {
            'content': HTMLTextarea(attrs={'rows': 15, 'style': 'width: 95%; max-height: 500px'}),
        }

    def clean_content(self):
        content = self.cleaned_data.get('content', None)
        if content is None:
            return content
        fragment, errors = tidy_fragment(content, options={'indent': 0})
        if not fragment:
            self.add_error('content', forms.ValidationError("Ошибка очистки HTML"))
            return content
        else:
            return fragment


class AdvertAdminForm(forms.ModelForm):
    class Meta:
        field_classes = {
            'categories': SWTreeNodeMultipleChoiceField,
        }
        widgets = {
            'content': HTMLTextarea(attrs={'rows': 15, 'style': 'width: 95%; max-height: 500px'}),
        }

    def clean_content(self):
        return tidy_html5(self.cleaned_data.get('content'))


class StoreAdminForm(forms.ModelForm):
    class Meta:
        widgets = {
            'description': HTMLTextarea(attrs={'rows': 10, 'style': 'width: 95%; max-height: 500px'}),
        }

    def clean_description(self):
        return tidy_html5(self.cleaned_data.get('description'))


class SalesActionAdminForm(forms.ModelForm):
    class Meta:
        widgets = {
            'brief': HTMLTextarea(attrs={'rows': 3, 'style': 'width: 95%; max-height: 500px'}),
            'description': HTMLTextarea(attrs={'rows': 10, 'style': 'width: 95%; max-height: 500px'}),
        }
