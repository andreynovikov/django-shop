from urllib.parse import urlencode

from django.db import models

__all__ = ['Contractor', 'PosTerminal']


class Contractor(models.Model):
    # numerical values taken from https://yookassa.ru/developers/payment-acceptance/receipts/54fz/other-services/parameters-values
    TAX_SYSTEM_GTS = 1
    TAX_SYSTEM_STS = 2
    TAX_SYSTEM_CHOICES = (
        (TAX_SYSTEM_GTS, 'ОСН'),
        (TAX_SYSTEM_STS, 'УСН'),
    )
    VAT_RATE_NONE = 1
    VAT_RATE_0 = 2
    VAT_RATE_10 = 3
    VAT_RATE_20 = 4
    VAT_RATE_5 = 7
    VAT_RATE_7 = 8
    VAT_RATE_22 = 11
    VAT_RATE_CHOICES = (
        (VAT_RATE_NONE, 'Без НДС'),
        (VAT_RATE_0, 'НДС по ставке 0%'),
        (VAT_RATE_5, 'НДС по ставке 5%'),
        (VAT_RATE_7, 'НДС по ставке 7%'),
        (VAT_RATE_10, 'НДС по ставке 10%'),
        (VAT_RATE_20, 'НДС по ставке 20%'),
        (VAT_RATE_22, 'НДС по ставке 22%'),
    )
    code = models.CharField('код 1С', max_length=64)
    name = models.CharField('название', max_length=100)
    is_seller = models.BooleanField('продавец', default=False)
    inn = models.CharField('ИНН', max_length=12, blank=True)
    kpp = models.CharField('КПП', max_length=9, blank=True)
    ogrn = models.CharField('ОГРН', max_length=13, blank=True)
    tax_system = models.SmallIntegerField('система налогообложения', choices=TAX_SYSTEM_CHOICES, blank=True, null=True)
    vat_rate = models.SmallIntegerField('ставка НДС', choices=VAT_RATE_CHOICES, blank=True, null=True)
    legal_address = models.TextField('юр. адрес', blank=True)
    postal_address = models.TextField('физ. адрес', blank=True)
    bank_requisites = models.TextField('банковские реквизиты', blank=True)
    stamp = models.ImageField('печать', upload_to='contractors', blank=True)
    script = models.ImageField('подпись', upload_to='contractors', blank=True)
    yookassa_id = models.CharField('ID аккаунта ЮKassa', max_length=20, blank=True)
    yookassa_key = models.CharField('секретный ключ ЮKassa', max_length=255, blank=True)
    modulkassa_login = models.CharField('логин МодульКасса', max_length=255, blank=True)
    modulkassa_password = models.CharField('пароль МодульКасса', max_length=255, blank=True)

    class Meta:
        verbose_name = 'контрагент'
        verbose_name_plural = 'контрагенты'

    def __str__(self):
        return self.name


# The keys of order.meta['fiscalInfo'] that every source of fiscal data (YooKassa's receipts, the ModulPOS terminals'
# cash documents) fills, and receipt links are built of
FISCAL_KEYS = ('sum', 'fnNumber', 'fnDocNumber', 'fnDocMark')
# The 'issuer' of the fiscal data of a receipt that the carrier gave for the cash on delivery, from its own cash
# register (integrations/cdek/payouts.py): the fiscal data operators of the shops' terminals don't have it
CARRIER_RECEIPT = 'cdek'


class PosTerminal(models.Model):
    OPERATOR_1OFD = 1
    OPERATOR_TAXCOM = 2
    OPERATOR_CHOICES = (
        (OPERATOR_1OFD, 'Первый ОФД'),
        (OPERATOR_TAXCOM, 'Такском'),
    )
    # the receipt pages of the fiscal data operators, and their parameters by the keys of the fiscal data
    RECEIPT_PAGES = {
        OPERATOR_1OFD: ('https://consumer.1-ofd.ru/ticket', {'s': 'sum', 'fn': 'fnNumber', 'i': 'fnDocNumber', 'fp': 'fnDocMark', 'n': 1}),
        OPERATOR_TAXCOM: ('https://receipt.taxcom.ru/v01/show', {'fp': 'fnDocMark', 's': 'sum'}),
    }

    id = models.CharField('идентификатор кассы', max_length=100, primary_key=True)
    seller = models.ForeignKey(Contractor, verbose_name='продавец', on_delete=models.PROTECT)
    fiscal_operator = models.SmallIntegerField('оператор фискальных данных', choices=OPERATOR_CHOICES, blank=True, null=True)

    class Meta:
        verbose_name = 'pos-терминал'
        verbose_name_plural = 'pos-терминалы'

    def __str__(self):
        return self.id

    @classmethod
    def operator_receipt_url(cls, operator, fiscal):
        """ The receipt at the fiscal data operator, None without an operator or the fiscal data its link needs """
        if operator not in cls.RECEIPT_PAGES:
            return None
        page, params = cls.RECEIPT_PAGES[operator]
        query = {}
        for param, key in params.items():
            if isinstance(key, str):
                if fiscal.get(key) in (None, ''):
                    return None
                key = fiscal[key]
            query[param] = key
        return f'{page}?{urlencode(query)}'

    def receipt_url(self, fiscal):
        """ The receipt at this terminal's fiscal data operator """
        return self.operator_receipt_url(self.fiscal_operator, fiscal)

    @classmethod
    def order_receipt_url(cls, order, fiscal=None):
        """
        The receipt of a paid order at the fiscal data operator, from its fiscal data (order.meta['fiscalInfo'] unless
        given). A receipt printed by a courier's ModulPOS terminal is at that terminal's operator, any other (YooKassa's,
        which has its registration status) at the operator of the seller's terminal. The seller's terminals are read
        with all(), so that a prefetch of seller__posterminal_set serves an order list. A carrier's receipt has no link,
        as its operator isn't known.
        """
        if not order.paid:
            return None
        if fiscal is None:
            fiscal = (order.meta or {}).get('fiscalInfo')
        if not isinstance(fiscal, dict) or fiscal.get('registration', 'succeeded') != 'succeeded':
            return None
        if fiscal.get('issuer') == CARRIER_RECEIPT:
            return None
        terminal = None
        if 'registration' not in fiscal and order.courier_id and order.courier.pos_terminal_id:
            terminal = order.courier.pos_terminal
            if not terminal.fiscal_operator:
                terminal = None
        if terminal is None and order.seller_id:
            terminals = sorted((t for t in order.seller.posterminal_set.all() if t.fiscal_operator), key=lambda t: t.id)
            terminal = terminals[0] if terminals else None
        return terminal.receipt_url(fiscal) if terminal is not None else None
