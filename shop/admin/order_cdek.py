"""
The CDEK part of the order's admin, see integrations/cdek: the popup of the order's page where a manager prices the
delivery, saves it in the order and creates or cancels the CDEK order, with the searches of cities and points it uses,
and the printed forms, for an order's page and for the list.
"""
import logging

from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.template.defaultfilters import floatformat
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html

from integrations.cdek import places
from integrations.cdek.client import CdekError, ShippingError, request as ask_cdek, seller_account
from integrations.cdek.packages import GRAMS, pack, packed
from integrations.cdek.pricing import paid_on_delivery, suggested_price
from integrations.cdek.printing import FORMS, MAX_ORDERS, print_form
from integrations.cdek.quotes import Quote, quotes
from integrations.cdek.registration import active_shipment, problems, queue_registration, shipping_alert
from integrations.cdek.tasks import follow, register_collected
from integrations.cdek.tracking import NOT_SHIPPED, status_name
from shop import order_lock
from shop.models import Order, Shipment
from shop.tasks.workflow import write_order

from .order_shipping import uses_boxes
from .views import join_html, permitted_object

logger = logging.getLogger('cdek')

NO_ACCOUNT = 'У продавца заказа нет аккаунта СДЭК'
ORDER_DELETED = 'Заказ удалён'
CDEK_FAILURES = (CdekError, ShippingError, OSError, ValueError)  # ValueError: a reply that isn't JSON


class CdekForm(forms.Form):
    """ Where the order goes, by CDEK's codes, the tariff and what the buyer pays for the delivery """
    mode = forms.ChoiceField(label='Куда', choices=[choice for choice in Shipment.MODE_CHOICES if choice[0] != Shipment.MODE_POSTAMAT],
                             widget=forms.RadioSelect, initial=Shipment.MODE_OFFICE)
    city = forms.IntegerField(label='Город', required=False, min_value=1, max_value=2 ** 31 - 1)
    city_name = forms.CharField(required=False)  # these two show what was chosen when the form comes back
    point = forms.CharField(label='Пункт выдачи', required=False, max_length=places.CODE_LENGTH)
    point_name = forms.CharField(required=False)
    tariff = forms.IntegerField(label='Тариф', required=False, min_value=0)
    priced_for = forms.CharField(required=False, widget=forms.HiddenInput)  # where to the tariff and its price are, see destination_key()
    delivery_price = forms.DecimalField(label='Доставка для покупателя', required=False, min_value=0, max_digits=8, decimal_places=2, localize=True,
                                        widget=forms.TextInput(attrs={'style': 'width: 6em', 'inputmode': 'decimal'}))

    def clean(self):
        data = super().clean()
        if data.get('mode') == Shipment.MODE_DOOR:
            if not data.get('city') and 'city' not in self.errors:
                self.add_error('city', 'Выберите город')
        elif not data.get('point') and 'point' not in self.errors:
            self.add_error('point', 'Выберите пункт выдачи')
        return data


def destination_key(choice):
    """ Where the form's choice goes, to tell whether its tariff is priced for that """
    return ' '.join(map(str, (choice['mode'], choice.get('city' if choice['mode'] == Shipment.MODE_DOOR else 'point'))))


def kept_choice(order, shipment):
    """ The form's initial data: the destination and the tariff of the shipment, that of the buyer or a manager """
    if shipment is None or not shipment.mode:
        return {'mode': Shipment.MODE_OFFICE}
    chosen = {'mode': shipment.mode, 'city': shipment.city_code, 'city_name': shipment.city}
    if shipment.mode != Shipment.MODE_DOOR:  # a parcel locker that the buyer chose earlier is a point like others
        chosen.update({'mode': Shipment.MODE_OFFICE, 'point': shipment.point_code,
                       'point_name': f'{shipment.point_code}: {shipment.point_address}'})
    if shipment.tariff_code is not None:
        chosen.update({'tariff': shipment.tariff_code, 'delivery_price': order.delivery_price, 'priced_for': destination_key(chosen)})
    return chosen


def kept_quote(shipment):
    """ The quote that the shipment keeps, as quotes() gives them """
    return [Quote(*(getattr(shipment, field) for field in Quote._fields))] if shipment and shipment.tariff_code is not None else []


def boxes_shown(order):
    """ What the popup says of the order's boxes: each one's measures and items, or what staff have yet to tell """
    try:
        found = packed(order)
    except ShippingError as error:
        return {'boxes': [], 'unpacked': failure(error), 'boxes_on_page': uses_boxes(order)}
    return {'unpacked': '', 'suggested': not order.boxes.exists(), 'boxes': [{
        'measures': f'{place["weight"] / GRAMS:g} кг, {place["length"]}×{place["width"]}×{place["height"]} см',
        'items': ', '.join(f'{item.product.title} × {item.quantity}' if item.quantity > 1 else item.product.title for item in place['items']),
    } for place in found]}


def destination_of(account, choice):
    """
    What CDEK says of the form's choice: (the shipment's fields, the text of delivery_info, the region's code, whether
    the buyer can pay there)
    """
    if choice['mode'] == Shipment.MODE_DOOR:
        city = places.city(account, choice['city'])
        if city is None:
            raise ShippingError('СДЭК не знает этот город, выберите другой')
        return *places.door_destination(city), city['region_code'], True
    point = places.point(account, choice['point'])
    if point is None:
        raise ShippingError('СДЭК не выдаёт заказы в этом пункте, выберите другой')
    return *places.point_destination(point), point['region_code'], point['cod']


def cod_warning(account, order, city_code):
    """ What CDEK's limit of the cash on delivery in the city means for the order that is paid on delivery, or None """
    city = places.city(account, city_code)
    limit = city['payment_limit'] if city is not None else -1
    if limit == 0:
        return 'По данным СДЭК в этом городе не принимают наложенный платёж'
    if limit is not None and 0 < limit < order.total:
        return f'По данным СДЭК наложенный платёж в этом городе — не больше {limit:g} руб.'
    return None


def failure(error):
    """ What to tell the manager of a failure of CDEK_FAILURES """
    if isinstance(error, ShippingError):
        text = str(error)
        return text[:1].upper() + text[1:]
    if isinstance(error, CdekError):
        return f'СДЭК: {error}'
    logger.warning('CDEK failed in the admin: %r', error)
    return 'СДЭК не отвечает, попробуйте ещё раз'


def writable_order(order_id, user):
    """ The order, locked in the transaction for a popup of the user's, or ShippingError while another edits it """
    order = order_lock.locked_order(order_id)
    refused = order_lock.yield_to_popup(order, user) if order is not None else ORDER_DELETED
    if refused:
        raise ShippingError(refused)
    return order


def save_shipment(order_id, user, account, destination, info, quote, price, register=False):
    """
    Saves the draft shipment, with its quote unless it is None, and the delivery in its order, with the price unless
    it is None, and completes the order's boxes, see pack(). register also has the draft registered, unless something
    keeps it from that: then nothing is saved. The draft of a collected order is registered without being asked, once
    nothing does.
    """
    with transaction.atomic():
        order = writable_order(order_id, user)
        shipment = active_shipment(order)
        if shipment is not None and shipment.state not in Shipment.EDITABLE:
            raise ShippingError('Отправление СДЭК уже оформлено, обновите страницу заказа')
        fields = {'delivery': Order.DELIVERY_CDEK, 'delivery_info': places.with_delivery_info(order.delivery_info, info)}
        if destination['mode'] == Shipment.MODE_DOOR:
            fields['city'] = destination['city']  # of the address the parcel is brought to
        if price is not None:
            fields['delivery_price'] = price
        write_order(order, fields, {}, user, f'пользователем {user}')
        pack(order, suggest=True)
        if shipment is None:
            shipment = Shipment(order=order)
        shipment.account, shipment.origin, shipment.state = account, Shipment.ORIGIN_MANAGER, Shipment.STATE_DRAFT
        shipment.forget_order()
        for field, value in {**destination, **(quote._asdict() if quote is not None else Shipment.UNQUOTED)}.items():
            setattr(shipment, field, value)
        if register:
            found = problems(order, shipment)
            if found:
                raise ShippingError('; '.join(found))
            queue_registration(shipment)
        else:
            shipment.save()
            if order.status == Order.STATUS_COLLECTED:
                register_collected.delay_on_commit(order.pk)
        write_order(order, {'alert': shipping_alert(order)}, {}, user, f'пользователем {user}')
    return shipment


def cancellable(shipment):
    """ Whether CDEK may still delete the shipment's order: it was created through the API and isn't taken in yet """
    return (shipment is not None and shipment.origin != Shipment.ORIGIN_ATTACHED and shipment.uuid is not None
            and shipment.state in (Shipment.STATE_PENDING, Shipment.STATE_REGISTERED)
            and (not shipment.status or shipment.status in NOT_SHIPPED))


def cancel_shipment(order_id, user, shipment):
    """
    Asks CDEK to delete the shipment's order, and takes its number off our order; tasks.follow_shipment() learns the
    answer. The user's page keeps the order until CDEK has agreed, as it stays open when CDEK refuses.
    """
    with transaction.atomic():
        order = order_lock.locked_order(order_id)
        refused = order_lock.popup_refusal(order, user) if order is not None else ORDER_DELETED
    if refused:
        raise ShippingError(refused)
    ask_cdek(shipment.account, 'DELETE', f'/v2/orders/{shipment.uuid}')
    with transaction.atomic():
        order = order_lock.locked_order(order_id)
        current = active_shipment(order) if order is not None else None
        if current is None or current.pk != shipment.pk:
            return  # CDEK's post of its deletion came first
        current.state, current.errors = Shipment.STATE_CANCELLING, ''
        current.save()
        follow(current)
        if order_lock.yield_to_popup(order, user):
            return  # another has opened the order meanwhile: tracking takes the number off once it is free
        fields = {'alert': shipping_alert(order)}  # no longer of a registration that CDEK left without an answer
        if current.cdek_number and order.delivery_tracking_number == current.cdek_number:
            fields['delivery_tracking_number'] = ''
        write_order(order, fields, {}, user, f'пользователем {user}')


class CdekOrderMixin:
    """ CDEK's views, actions and field of OrderAdmin """

    def cdek_urls(self):
        view = self.admin_site.admin_view
        return [
            path('<int:id>/cdek/', view(self.cdek_form), name='shop_order_cdek'),
            path('<int:id>/cdek/cities/', view(self.cdek_cities), name='shop_order_cdek_cities'),
            path('<int:id>/cdek/points/', view(self.cdek_points), name='shop_order_cdek_points'),
            path('<int:id>/cdek/print/<word:form>/', view(self.cdek_print), name='shop_order_cdek_print'),
        ]

    @staticmethod
    def save_cdek_boxes(order, formsets):
        """
        Completes the boxes that the order's page has saved with its items. A collected order may have waited for them,
        see tasks.register_collected().
        """
        pack(order)
        if order.status == Order.STATUS_COLLECTED and any(formset.has_changed() for formset in formsets):
            register_collected.delay_on_commit(order.pk)

    @admin.display(description='СДЭК')
    def cdek_status(self, obj):
        """ The state of the order's shipment, and CDEK's latest status of it, which tracking moves the order on by """
        shipment = obj.shipments.exclude(state=Shipment.STATE_CANCELLED).first() if obj and obj.pk else None
        if shipment is None:
            return 'не отслеживается'
        parts = [shipment.get_state_display()]
        if shipment.state == Shipment.STATE_DRAFT:  # the destination is in delivery_info
            parts = [f'{shipment.get_state_display()}: {shipment.get_mode_display()}']
            if shipment.tariff_name:
                parts.append(f', {shipment.tariff_name}')
        elif shipment.state == Shipment.STATE_REGISTERED and shipment.status:
            parts = [f'{status_name(shipment.status)}, {date_format(timezone.localtime(shipment.status_at), "SHORT_DATETIME_FORMAT")}']
        elif shipment.state == Shipment.STATE_FAILED:
            parts = [format_html('<span class="sw-c" style="--c: red">{}</span>', shipment.get_state_display())]
        if shipment.cdek_number and shipment.cdek_number != obj.delivery_tracking_number:  # which waits for the page to close
            parts.append(f' № {shipment.cdek_number}')
        if shipment.errors:
            parts.append(format_html('<br/><span style="color: var(--error-fg)">{}</span>', shipment.errors))
        if shipment.state == Shipment.STATE_REGISTERED and shipment.uuid:
            for form, title in (('waybill', 'накладная'), ('label', 'наклейки')):
                parts.append(format_html(' <a href="{}" target="_blank">{}</a>', reverse('admin:shop_order_cdek_print', args=[obj.pk, form]), title))
        return join_html(parts)

    def cdek_order(self, request, id, change=True):
        """ The order, unless a marketplace ships it """
        order = permitted_object(self, request, id, change=change)
        if order.integration_id and order.integration.uses_api:
            raise Http404
        return order

    def cdek_form(self, request, id):
        """ The popup of the order's CDEK shipment, see templates/admin/shop/order/cdek.html """
        order = self.cdek_order(request, id)
        account = seller_account(order)
        latest = order.shipments.select_related('account').first()  # a cancelled one gives what the next starts from
        shipment = latest if latest is not None and latest.state != Shipment.STATE_CANCELLED else None
        context = {'order': order, 'shipment': shipment, 'cancellable': cancellable(shipment), 'warnings': [], 'quotes': [], **boxes_shown(order)}
        if shipment is not None and shipment.state not in Shipment.EDITABLE:
            if request.method == 'POST' and '_cancel' in request.POST and context['cancellable']:
                try:
                    cancel_shipment(order.pk, request.user, shipment)
                except CDEK_FAILURES as error:
                    context['error'] = failure(error)
                else:
                    messages.success(request, 'СДЭК отменяет заказ, это занимает от нескольких секунд до нескольких минут')
                    return self.cdek_done()
            return self.cdek_page(request, context)
        if account is None:
            return self.cdek_page(request, {**context, 'error': NO_ACCOUNT})
        if request.method == 'POST':
            return self.cdek_post(request, order, account, context)
        self.cdek_kept(order, account, latest, context)
        return self.cdek_page(request, context)

    def cdek_kept(self, order, account, latest, context):
        """
        Puts in the page's context the choice that the order's latest shipment keeps, that of the buyer or a manager,
        priced anew when what the order is packed in is known: its boxes may have changed since the kept quote
        """
        choice = kept_choice(order, latest)
        context.update(form=CdekForm(initial=choice), quotes=kept_quote(latest))
        if latest is None or not latest.mode or context['unpacked']:
            return
        try:
            chosen = self.cdek_quote(order, account, choice, context)
        except CDEK_FAILURES as error:
            context['error'] = failure(error)
            return
        if latest.tariff_code is not None:  # its price is agreed with the buyer
            context['form'].initial['delivery_price'] = order.delivery_price
            if chosen.quoted_cost != latest.quoted_cost:
                now, before = floatformat(chosen.quoted_cost, -2), floatformat(latest.quoted_cost, -2)
                context['warnings'].append(f'СДЭК теперь возьмёт {now} руб. вместо {before}, проверьте стоимость для покупателя')

    def cdek_post(self, request, order, account, context):
        form = CdekForm(request.POST)
        context.update(form=form, quotes=kept_quote(context['shipment']))
        if not form.is_valid():
            return self.cdek_page(request, {**context, 'error': 'Исправьте ошибки ниже'})
        choice = form.cleaned_data
        saving = '_save' in request.POST or '_register' in request.POST
        moved = choice['tariff'] is not None and choice['priced_for'] != destination_key(choice)
        quote = price = None
        try:
            if moved or not saving:
                packed(order)  # rather than after asking CDEK of the destination
                self.cdek_quote(order, account, choice, context)
                if saving:  # the tariff and the price are those of the destination before
                    context['warnings'].append('Место доставки изменилось, проверьте тариф и стоимость и сохраните ещё раз')
                return self.cdek_page(request, context)
            destination, info, region_code, cod = destination_of(account, choice)
            if paid_on_delivery(order) and not cod:
                raise ShippingError('В этом пункте не принимают наложенный платёж, выберите другой')
            if choice['tariff'] is not None:
                context['quotes'] = quotes(account, order, destination, region_code)
                quote = next((quote for quote in context['quotes'] if quote.tariff_code == choice['tariff']), None)
                if quote is None:
                    raise ShippingError('СДЭК больше не предлагает этот тариф, выберите другой')
                price = choice['delivery_price'] if choice['delivery_price'] is not None else suggested_price(order, quote)
                if price is None:
                    raise ShippingError('Укажите стоимость доставки: она зависит от оплаты, которая ещё уточняется')
            elif choice['delivery_price'] is not None:
                price = choice['delivery_price']
            save_shipment(order.pk, request.user, account, destination, info, quote, price, register='_register' in request.POST)
        except CDEK_FAILURES as error:
            context['error'] = failure(error)
            return self.cdek_page(request, context)
        if '_register' in request.POST:
            messages.success(request, 'СДЭК регистрирует заказ, это занимает от нескольких секунд до нескольких минут')
        return self.cdek_done()

    def cdek_quote(self, order, account, choice, context):
        """
        Puts the quotes in the page's context, with the cheapest chosen unless another of them is, and its price.
        Returns the chosen one.
        """
        destination, _, region_code, cod = destination_of(account, choice)
        context['quotes'] = found = quotes(account, order, destination, region_code)
        chosen = next((quote for quote in found if quote.tariff_code == choice.get('tariff')), found[0])
        price = suggested_price(order, chosen)
        context['form'] = CdekForm(initial={
            **choice, 'tariff': chosen.tariff_code, 'delivery_price': price, 'priced_for': destination_key(choice)})
        if paid_on_delivery(order):
            if not cod:
                context['warnings'].append('В этом пункте не принимают наложенный платёж')
            else:
                context['warnings'].extend(filter(None, [cod_warning(account, order, destination['city_code'])]))
        return chosen

    def cdek_page(self, request, context):
        order = context['order']
        return TemplateResponse(request, 'admin/shop/order/cdek.html', {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': f'СДЭК: заказ {order.pk}',
            'is_popup': request.POST.get('_popup') or request.GET.get('_popup'),
            'on_delivery': paid_on_delivery(order),
            'both_prices': order.payment == Order.PAYMENT_UNKNOWN and not order.paid,
            **context,
            'quotes': [(quote, suggested_price(order, quote)) for quote in context['quotes']],
        })

    @staticmethod
    def cdek_done():
        from .order import close_popup  # which imports this module
        return close_popup()

    def cdek_search(self, request, id, find):
        """ find(the order, its account) as the JSON of select2's results """
        order = self.cdek_order(request, id)
        account = seller_account(order)
        if account is None:
            return JsonResponse({'error': NO_ACCOUNT}, status=409)
        try:
            return JsonResponse({'results': find(order, account)})
        except CDEK_FAILURES as error:
            return JsonResponse({'error': failure(error)}, status=502)

    def cdek_cities(self, request, id):
        query = request.GET.get('q', '')
        return self.cdek_search(request, id, lambda order, account: [
            {'id': city['code'], 'text': city['name']} for city in places.cities(account, query)])

    def cdek_points(self, request, id):
        """ The city's pickup points; for an order that is paid on delivery, those that take the money """
        code = request.GET.get('city', '')
        if not (code.isascii() and code.isdigit()) or len(code) > 10:
            return JsonResponse({'results': []})
        return self.cdek_search(request, id, lambda order, account: [
            {'id': point['code'], 'text': f'{point["code"]}: {point["address"]}'}
            for point in places.points(account, int(code), Shipment.MODE_OFFICE)
            if point['cod'] or not paid_on_delivery(order)])

    def cdek_documents(self, orders, form):
        """ The response with CDEK's printed form of the orders, or ShippingError when it can't be printed """
        if len(orders) > MAX_ORDERS:
            raise ShippingError(f'СДЭК печатает не больше {MAX_ORDERS} заказов за раз')
        shipments = {shipment.order_id: shipment for shipment in Shipment.objects.filter(
            order__in=orders, state=Shipment.STATE_REGISTERED, uuid__isnull=False).select_related('account')}
        missing = [order.pk for order in orders if order.pk not in shipments]
        if missing:
            raise ShippingError(f'не зарегистрированы в СДЭК: {", ".join(map(str, missing))}')
        accounts = {shipment.account for shipment in shipments.values()}
        if len(accounts) > 1:
            raise ShippingError('у заказов разные продавцы, печатайте их отдельно')
        response = HttpResponse(print_form(accounts.pop(), form, [shipments[order.pk].uuid for order in orders]), content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename=cdek-{form}-{timezone.localdate().isoformat()}.pdf'
        return response

    def cdek_print(self, request, id, form):
        if form not in FORMS:
            raise Http404
        order = self.cdek_order(request, id, change=False)
        try:
            return self.cdek_documents([order], form)
        except CDEK_FAILURES as error:
            return self.cdek_page(request, {'order': order, 'quotes': [], 'error': failure(error)})

    def cdek_print_action(self, request, queryset, form):
        try:
            return self.cdek_documents(list(queryset[:MAX_ORDERS + 1]), form)  # the list may have the whole shop selected
        except CDEK_FAILURES as error:
            self.message_user(request, failure(error), level=messages.ERROR)
            return None

    @admin.action(description='Накладные СДЭК', permissions=['view'])
    def cdek_waybills_action(self, request, queryset):
        return self.cdek_print_action(request, queryset, 'waybill')

    @admin.action(description='Наклейки СДЭК', permissions=['view'])
    def cdek_labels_action(self, request, queryset):
        return self.cdek_print_action(request, queryset, 'label')
