import { APIRequestContext, Page, Route } from '@playwright/test'

import type { AnonymousUser, Basket, BasketItem, BasketItemProduct, CdekCity, CdekPoint, CdekQuotes, DeliveryOption, Order, OrderInfo, OrderItem, PaginatedResult, PriceWatch, PriceWatchPeriod, ProductInfo, Reservation,
  ReserveAvailability, StoreInfo, StoreReservations, User } from '@/lib/types'
import {
  DELIVERY_CDEK,
  DELIVERY_SELF,
  DELIVERY_UNKNOWN,
  PAYMENT_CARD,
  PAYMENT_COD,
  PAYMENT_CREDIT,
  PAYMENT_TRANSFER,
  PAYMENT_UNKNOWN,
  STATUS_CANCELED,
  STATUS_COLLECTED,
  STATUS_DONE,
  STATUS_FINISHED,
  STATUS_NEW,
  STATUS_RESERVED,
} from '@/components/order/status-badge'

import { checkContract } from './contract'

// Messages and status codes follow django-shop: sewingworld/api.py and sewingworld/serializers.py
const NOT_AUTHENTICATED = 'Войдите на сайт, чтобы продолжить'  // sewingworld/api/exceptions.py
const PERMISSION_DENIED = 'У вас недостаточно прав для выполнения данного действия.'
const NOT_FOUND = 'Не найдено.'
const THROTTLED = 'Слишком много запросов, попробуйте через 1 час'  // the wait in words, see throttled_message()
const PHONE_TAKEN = 'Пользователь с указанным номером уже зарегистрирован'
const EMAIL_TAKEN = 'Пользователь с указанным адресом уже зарегистрирован'
const USERNAME_TAKEN = 'Пользователь с указанным псевдонимом уже зарегистрирован'
const INVALID_PHONE = 'Укажите российский мобильный номер в формате +7 (999) 111-22-33'
const WRONG_CODE = 'Неверный или устаревший код'
const PASSWORD_TOO_SHORT = 'Введённый пароль слишком короткий. Он должен состоять из как минимум 8 символов.'
const NOTHING_TO_CONFIRM = 'Адрес не указан или уже подтверждён'
const BAD_EMAIL_LINK = 'Ссылка недействительна или устарела'
const BAD_BASKET_LINK = 'Ссылка недействительна'
const TOO_MANY_PASSWORDS = 'Слишком много попыток входа с неверным паролем. Войдите с кодом из смс.'
export const NO_PRODUCT = 'Товар не найден'
export const BASKET_GONE = 'Корзина пуста или заказ по ней уже оформлен'
const BASKET_EMPTY = 'Корзина пуста'
export const ORDER_FAILED = 'Не удалось оформить заказ, попробуйте ещё раз через несколько минут'
export const PAYMENT_FAILED = 'Не удалось перейти к оплате, попробуйте ещё раз через несколько минут'
const NOT_ENOUGH_IN_STORE = 'Недостаточно товара на складе магазина'
const STORE_NEEDED = 'Укажите магазин'
const NOT_YOUR_STORE = 'Вы не продавец этого магазина, или он не связан со складом'
const PAST_DATE = 'Дата резерва уже прошла'
const RESERVATION_CLOSED = 'Резерв уже снят'  // sewingworld/api/orders.py
const RESERVATION_OUTCOME = 'Укажите, выдан резерв или отменён'
const REQUIRED = 'Обязательное поле.'
// sewingworld/api/shopping.py
const PHONE_NOT_VERIFIED = 'Подтвердите телефон: войдите на сайт с кодом из СМС'
const NOT_WATCHED = 'Вы больше не следите за ценой этого товара'
// sewingworld/api/checkout.py and common.py
const ORDER_IN_WORK = 'Заказ уже в работе, изменить его может только менеджер'
const NOT_OFFERED = 'Этот способ доставки недоступен, выберите другой'
const STORE_NOT_OFFERED = 'Выберите магазин из списка'
const CDEK_NEEDED = 'Выберите, куда СДЭК доставит заказ'
const POINT_GONE = 'СДЭК не выдаёт заказы в этом пункте, выберите другой'
const CITY_UNKNOWN = 'Выберите город из списка'
const DELIVERY_NEEDED = 'Выберите способ доставки'
const NAME_NEEDED = 'Укажите имя получателя'
const CITY_NEEDED = 'Укажите город'
const ADDRESS_NEEDED = 'Укажите адрес доставки'
const TARIFF_NEEDED = 'Выберите срок и стоимость доставки'
const TARIFF_GONE = 'Стоимость доставки изменилась, выберите её ещё раз'
const PAYMENT_NEEDED = 'Выберите способ оплаты'
const PAYMENT_NOT_OFFERED = 'Этот способ оплаты недоступен, выберите другой'
const QUERY_TOO_SHORT = 'Введите хотя бы две буквы названия'
const POSTCODE_INVALID = 'Индекс состоит из 6 цифр'
// the ways of delivery that bring the order to the buyer's address: courier, transport company, Russian Post
const TO_ADDRESS = [1, 4, 8]

// The checkout's options of a site without pickup stores, as the migration seeds them
export const DEFAULT_DELIVERY_OPTIONS: DeliveryOption[] = [
  { delivery: 1, title: 'Курьер', description: 'Стоимость и время доставки согласует менеджер', stores: [], cdek: false, notice: '' },
  { delivery: DELIVERY_CDEK, title: 'СДЭК', description: 'В пункт выдачи или до двери', stores: [], cdek: true, notice: '' },
  { delivery: 8, title: 'Почта России', description: 'Стоимость доставки сообщит менеджер', stores: [], cdek: false, notice: '' },
]

export const CDEK_CITIES: CdekCity[] = [
  { code: 438, name: 'Калуга, Калужская обл., Россия' },
  { code: 44, name: 'Москва, Россия' },
]

const cdekPoint = (code: string, address: string, latitude: number): CdekPoint => ({
  code, mode: 'office', name: `Калуга, ${address}`, city_code: 438, city: 'Калуга', postal_code: '248000', address,
  work_time: 'Пн-Пт 10:00-20:00, Сб-Вс 10:00-16:00', note: '', latitude, longitude: 36.26,
})

export const CDEK_POINTS: CdekPoint[] = [
  cdekPoint('KLG1', 'ул. Глаголева, 2А', 54.51),
  cdekPoint('KLG2', 'ул. Кирова, 1', 54.52),
]

// The fields of a shipment whose delivery has no price yet, and no CDEK order
export const UNPRICED = { tariff_code: null, period_min: null, period_max: null, cdek_number: '' }

// The cheapest tariff and the fastest, by either payment
export const CDEK_QUOTES: CdekQuotes = {
  tariffs: [
    { tariff_code: 234, price_card: 460, price_cod: 460, period_min: 5, period_max: 6 },
    { tariff_code: 62, price_card: 1010, price_cod: 1010, period_min: 2, period_max: 2 },
  ],
  notice: '',
}

const STATUS_TEXTS: Record<number, string> = {
  [STATUS_NEW]: 'новый заказ',
  [STATUS_COLLECTED]: 'собран',
  [STATUS_DONE]: 'завершён',
  [STATUS_RESERVED]: 'в резерве',
  [STATUS_CANCELED]: 'отменен',
}

const PAYMENT_TEXTS: Record<number, string> = {
  [PAYMENT_UNKNOWN]: 'уточняется',
  [PAYMENT_CARD]: 'банковская карта',
  [PAYMENT_COD]: 'наложенный платёж',
}

// Order.DELIVERY_CHOICES in shop/models/order.py
const DELIVERY_TEXTS: Record<number, string> = {
  1: 'курьер',
  3: 'получу сам в магазине',
  4: 'транспортная компания',
  8: 'почта России',
  9: 'OZON',
  12: 'СДЭК',
  98: 'экспресс',
  99: 'уточняется',
}

const PAGE_SIZE = 20
const MAX_QUANTITY = 32767  // the range of BasketItem.quantity
const CODE_MAX_ATTEMPTS = 5
const CODE_RESEND_DELAY = 240
const CODES_PER_PHONE = 5 // check_phone throttle, smsLog holds what it counts, login and phone codes alike
const EMAIL_LINKS_PER_USER = 3 // email_link throttle
const PASSWORD_MIN_LENGTH = 8 // AUTH_PASSWORD_VALIDATORS
const PASSWORD_FAILURES_PER_PHONE = 10 // login_phone throttle, wrong permanent passwords only
const WATCH_DAYS: Record<PriceWatchPeriod, number> = { '2weeks': 14, month: 30, '3months': 91, halfyear: 183 } // PriceWatch.PERIODS

interface LoginCode {
  code: string
  attempts: number
  issued: number // a timestamp
}

export interface FakeUser extends User {
  password?: string // the permanent password
  loginCode?: LoginCode // the last SMS code, until it is used up
}

export interface LoggedRequest {
  method: string
  path: string // relative to /api/v0/, e.g. "users/+79161234567/check/"
  body: unknown
}

type FakeWatch = Omit<PriceWatch, 'product'> & { user: number, product: FakeProduct }

// payable is worked out, as the backend does; unpayable stands for what else the backend checks, see refusal below
type FakeOrder = Omit<Order, 'payable'> & { user: number, unpayable?: boolean }

// The checkout's choice of the delivery that PUT orders/{id}/delivery/ takes
type FakeChoice = { delivery?: unknown, store?: unknown, mode?: unknown, city_code?: unknown, point_code?: unknown, tariff_code?: unknown, payment?: unknown }

type Body = Record<string, unknown>

export interface FakeResponse {
  status: number
  body?: unknown
}

const ok = (body: unknown): FakeResponse => ({ status: 200, body })
const noContent = (): FakeResponse => ({ status: 204 })
const notAuthenticated = (): FakeResponse => ({ status: 403, body: { detail: NOT_AUTHENTICATED } })
const notFound = (): FakeResponse => ({ status: 404, body: { detail: NOT_FOUND } })
const throttled = (): FakeResponse => ({ status: 429, body: { detail: THROTTLED } })

// follows integrations.yookassa.payments.refusal(), the backend's only rule of who can pay online, and its messages: the
// storefront shows the pay button by `payable` and orders/unpaid/. A bank transfer can be paid by card too. An order
// seeded unpayable has no seller with a YooKassa shop, or a receipt that staff have to correct.
const ALREADY_PAID = 'Заказ уже оплачен'
const NOT_COLLECTED = 'Заказ можно будет оплатить, когда он будет собран'
const NOT_PAYABLE = 'Этот заказ нельзя оплатить онлайн'
const refusal = (order: FakeOrder) => {
  if (order.paid)
    return ALREADY_PAID
  if (![PAYMENT_CARD, PAYMENT_CREDIT, PAYMENT_TRANSFER].includes(order.payment))
    return NOT_PAYABLE
  if (order.status !== STATUS_COLLECTED)
    return NOT_COLLECTED
  if (order.unpayable || order.total <= 0)
    return NOT_PAYABLE
  return null
}
const payable = (order: FakeOrder) => refusal(order) === null

// Order.in_checkout: a new order placed from the cart whose checkout isn't completed
const inCheckout = (order: FakeOrder) => order.in_checkout && order.status === STATUS_NEW && order.checkout_completed === null

const retryAfter = ({ issued }: LoginCode) => Math.max(0, Math.ceil((issued - Date.now()) / 1000) + CODE_RESEND_DELAY)

const inDays = (days: number, from = Date.now()) => new Date(from + days * 24 * 60 * 60 * 1000).toISOString()

const newCode = () => String(100000 + Math.floor(Math.random() * 900000))

// PhoneValidator: +7 and ten digits, not Kazakhstan's +7 0xx, 6xx or 7xx
const phoneErrors = (phone: string): Record<string, string[]> => /^\+7[1-589]\d{9}$/.test(phone) ? {} : { phone: [INVALID_PHONE] }

const passwordErrors = (field: string, password: string): Record<string, string[]> =>
  password.length > 0 && password.length < PASSWORD_MIN_LENGTH ? { [field]: [PASSWORD_TOO_SHORT] } : {}

export function normalizePhone(phone: string) {
  const digits = phone.replaceAll(/\D/g, '')
  if (phone.trim().startsWith('+') && !digits.startsWith('7'))
    return '+' + digits // another country, as ShopUserManager.normalize_phone keeps it
  return '+7' + (digits.length === 11 ? digits.slice(1) : digits)
}

// A basket product as the fake keeps it: its pack depends on the site, see FakeBackend.withPack()
type FakeProduct = Omit<BasketItemProduct, 'pack'>

// The backend serializes basket products with NonNullModelSerializer, which leaves out empty values,
// and caps instock at 10 (BasketItemProductSerializer.get_instock)
function toBasketProduct(product: ProductInfo | FakeProduct): FakeProduct {
  const optional = { whatis: product.whatis, partnumber: product.partnumber, article: product.article, image: product.image }
  return {
    id: product.id,
    code: product.code,
    title: product.title,
    ...Object.fromEntries(Object.entries(optional).filter(([, value]) => value)),
    ws_pack_only: product.ws_pack_only ?? false,
    pack_factor: product.pack_factor ?? 1,
    price: product.price,
    cost: product.cost,
    instock: Math.max(Math.min(product.instock, 10), 0),
  }
}

// The product discount is the only discount the fake applies
function itemPrices(product: FakeProduct, quantity: number) {
  const discount = product.price - product.cost
  return {
    discount,
    discount_text: discount > 0 ? `${Math.round(discount * 100 / product.price)}%` : '',
    cost: product.cost,
    price: product.cost * quantity,
  }
}

/*
In-memory stand-in for the user part of the backend: session, basket, favorites, price watches and orders.
Requests it does not handle fall through, so GET requests still read the real backend
(catalog, products, stores), and other methods are blocked by the blockApiWrites fixture.
Only browser requests are faked: server-rendered pages still see an anonymous visitor.
*/
export class FakeBackend {
  readonly requests: LoggedRequest[] = []
  readonly smsLog: { phone: string, code: string }[] = []
  // confirmation links sent by email, see lastEmailLink()
  readonly emailLog: { user: number, email: string, token: string }[] = []
  // requests and answers that differ from the API schema, see contract.ts
  readonly violations: string[] = []
  // whether the site is wholesale (SiteProfile.wholesale): its basket takes a product sold in packs only in whole packs
  wholesale = false

  private users: FakeUser[] = []
  private sessionUserId: number | null = null
  private basket: { id: number, items: { id: number, product: FakeProduct, quantity: number }[] } | null = null
  private favorites = new Map<number, number[]>()
  // an anonymous visitor's favorites, which signing in adds to the account's, see sign_in()
  private sessionFavorites: number[] = []
  private priceWatches: FakeWatch[] = []
  private orders: FakeOrder[] = []
  // orders made at checkout by the basket id, which useCreateOrder sends as the Idempotency-Key
  private checkoutOrders = new Map<string, number>()
  // receipts that YooKassa has for orders without their receipt_url yet, by the order id, see setReceiptLookup()
  private receiptLookups = new Map<number, string>()
  private loseOrderResponse = false
  // answers delivered late, see holdNextResponse()
  private heldResponses: { method: string, path: string, released: Promise<void> }[] = []
  // requests that fail, see failNext()
  private failures: { method: string, path: string | RegExp, response: FakeResponse | 'abort', times: number }[] = []
  private products = new Map<number, FakeProduct>()
  private nextId = { user: 1, basket: 1, item: 1, order: 100001 }
  // codes that prove a new phone, by phone and the user moving to it ('' when registering), see PhoneCode
  private phoneCodes = new Map<string, LoginCode>()
  // wrong permanent passwords by phone, see LoginSerializer.check_password
  private passwordFailures = new Map<string, number>()
  // what is given free with a product, by its id, see addGift()
  private gifts = new Map<number, FakeProduct[]>()
  // baskets of other sessions that a link in the abandoned basket email can clear, by the signed id
  private signedBaskets = new Map<string, number>()
  // what the store assistants' stores have of each product to reserve, see setReserveAvailability()
  private reserveAvailability = new Map<number, ReserveAvailability[]>()
  // the stores of every store assistant, see setAssistantStores()
  private assistantStores: StoreInfo[] = []
  // the checkout's ways of delivery and CDEK's cities and points, see setDeliveryOptions()
  private deliveryOptions: DeliveryOption[] = DEFAULT_DELIVERY_OPTIONS
  private cdekPlaces = { cities: CDEK_CITIES, points: CDEK_POINTS }
  private cdekQuotes: CdekQuotes | null = CDEK_QUOTES

  constructor(private request: APIRequestContext) { }

  async install(page: Page) {
    await page.route('**/api/v0/**', route => this.handle(route))
  }

  get user() {
    return this.users.find(user => user.id === this.sessionUserId)
  }

  findUser(phone: string) {
    const normalized = normalizePhone(phone)
    return this.users.find(user => user.phone === normalized)
  }

  addUser(user: Partial<FakeUser> = {}): FakeUser {
    const id = user.id ?? this.nextId.user++
    const name = user.name ?? 'Тестовый покупатель'
    const created: FakeUser = {
      id,
      phone: '+79161234567',
      name,
      full_name: name,
      gravatar: '',
      username: `user${id}`,
      email: '',
      postcode: '',
      city: '',
      address: '',
      discount: 0,
      bonuses: 0,
      expiring_bonuses: 0,
      expiration_date: null,
      permanent_password: false,
      last_login: new Date().toISOString(),
      date_joined: new Date().toISOString(),
      email_verified: Boolean(user.email), // as the migration left existing users
      phone_verified: true,
      is_staff: false,
      store_assistant: false,
      ...user,
    }
    created.phone = normalizePhone(created.phone)
    this.users.push(created)
    return created
  }

  // Seeds a user and starts their session without going through the login form
  signIn(user: Partial<FakeUser> = {}) {
    const created = this.addUser(user)
    this.startSession(created)
    return created
  }

  // Follows sign_in(): the favorites marked before signing in are added to the account's
  private startSession(user: FakeUser) {
    this.sessionUserId = user.id
    const favorites = this.favorites.get(user.id) ?? []
    this.favorites.set(user.id, [...favorites, ...this.sessionFavorites.filter(id => !favorites.includes(id))])
    this.sessionFavorites = []
  }

  addProducts(...products: (ProductInfo | FakeProduct)[]) {
    for (const product of products)
      this.products.set(product.id, toBasketProduct(product))
  }

  // What the store assistant's stores have of the product, as GET orders/reserve/ answers; the same for any assistant
  setReserveAvailability(product: number, rows: ReserveAvailability[]) {
    this.reserveAvailability.set(product, rows.map(row => ({ ...row })))
  }

  // The stores whose reservations GET orders/reservations/ lists, as assisted_stores() finds them; the same for any assistant
  // The options GET orders/{id}/delivery/ lists: pickup with its stores where the site has them, CDEK where the seller
  // has an account
  setDeliveryOptions(options: DeliveryOption[]) {
    this.deliveryOptions = options
  }

  setCdekPlaces(cities: CdekCity[], points: CdekPoint[]) {
    this.cdekPlaces = { cities, points }
  }

  // The prices of CDEK's delivery to any place, null while CDEK doesn't answer
  setCdekQuotes(quotes: CdekQuotes | null) {
    this.cdekQuotes = quotes
  }

  setAssistantStores(stores: StoreInfo[]) {
    this.assistantStores = stores
  }

  // The order as the backend has it now, of any user, e.g. a reservation that an assistant closed
  order(id: number) {
    const order = this.orders.find(order => order.id === id)
    return order && this.orderJson(order)
  }

  // Changes the order's status behind the page's back, as a manager in the admin would
  setOrderStatus(id: number, status: number) {
    const order = this.orders.find(order => order.id === id)
    if (order === undefined)
      throw new Error(`No order ${id}`)
    Object.assign(order, { status, status_text: STATUS_TEXTS[status] ?? '' })
  }

  // Marks the order paid behind the page's back, as YooKassa's callback does a moment after the bank sends the buyer back
  setOrderPaid(id: number) {
    const order = this.orders.find(order => order.id === id)
    if (order === undefined)
      throw new Error(`No order ${id}`)
    order.paid = true
  }

  // The receipt that OrderViewSet.receipt finds at YooKassa for a paid order that has no receipt_url yet
  setReceiptLookup(orderId: number, url: string) {
    this.receiptLookups.set(orderId, url)
  }

  // Seeds an order of the given user, the signed in one by default
  addOrder(order: Partial<Omit<Order, 'items' | 'payable'>> & { items?: { product: ProductInfo | FakeProduct, quantity?: number }[], unpayable?: boolean } = {}, user = this.user) {
    if (user === undefined)
      throw new Error('addOrder needs a user')
    const { items = [], ...fields } = order
    const status = fields.status ?? STATUS_NEW
    const payment = fields.payment ?? PAYMENT_UNKNOWN
    const delivery = fields.delivery ?? DELIVERY_UNKNOWN
    const created: FakeOrder = {
      id: this.nextId.order++,
      created: new Date().toISOString(),
      status,
      status_text: STATUS_TEXTS[status] ?? '',
      payment,
      payment_text: PAYMENT_TEXTS[payment] ?? '',
      paid: false,
      total: 0,
      delivery,
      delivery_text: DELIVERY_TEXTS[delivery] ?? '',
      delivery_price: 0,
      delivery_tracking_number: '',
      delivery_info: '',
      delivery_dispatch_date: null,
      delivery_handing_date: null,
      delivery_time_from: null,
      delivery_time_till: null,
      store: null,
      shipment: null,
      name: user.name,
      phone: user.phone,
      email: user.email,
      postcode: user.postcode,
      city: user.city,
      address: user.address,
      is_firm: false,
      firm_name: '',
      firm_address: '',
      firm_details: '',
      comment: '',
      receipt_url: null,
      in_checkout: false,
      checkout_completed: null,
      ...fields,
      items: items.map(({ product, quantity = 1 }) => this.orderItem(toBasketProduct(product), quantity)),
      user: user.id,
    }
    if (fields.total === undefined)
      created.total = created.items.reduce((total, item) => total + item.price, 0) + created.delivery_price
    this.orders.push(created)
    return this.orderJson(created)
  }

  // Seeds favorites of the given user, by default the signed in one, or the anonymous session's
  addFavorites(products: { id: number }[], user = this.user) {
    const ids = products.map(({ id }) => id)
    if (user === undefined)
      this.sessionFavorites.push(...ids)
    else
      this.favorites.set(user.id, [...this.favorites.get(user.id) ?? [], ...ids])
  }

  // Seeds a watch of the product's price for the given user, by default the signed in one, from now on for that many days
  addPriceWatch(product: ProductInfo | FakeProduct, { days = 30, cost = product.cost, user = this.user! } = {}) {
    this.priceWatches.unshift({
      user: user.id,
      product: toBasketProduct(product),
      cost,
      created: new Date().toISOString(),
      expires: inDays(days),
    })
  }

  // Seeds the basket of the session
  addBasket(...items: { product: ProductInfo | FakeProduct, quantity?: number }[]) {
    this.basket = {
      id: this.nextId.basket++,
      items: items.map(({ product, quantity = 1 }) => ({ id: this.nextId.item++, product: toBasketProduct(product), quantity })),
    }
    return this.basket.id
  }

  // The gift comes with the product: the basket shows it with the product's item, the order gets it (BasketItem.gifts)
  addGift(product: { id: number }, gift: ProductInfo | FakeProduct) {
    this.gifts.set(product.id, [...this.gifts.get(product.id) ?? [], toBasketProduct(gift)])
  }

  // The signed id in the link that clears the basket, as the abandoned basket email has it
  basketClearSign(id: number) {
    const sign = `${id}:signature`
    this.signedBaskets.set(sign, id)
    return sign
  }

  get basketItems() {
    return this.basket?.items.map(({ product, quantity }) => ({ product: product.id, quantity })) ?? []
  }

  get favoriteIds() {
    return this.sessionUserId === null ? this.sessionFavorites : this.favorites.get(this.sessionUserId) ?? []
  }

  // The session user's, the last added first
  get watches() {
    return this.priceWatches.filter(watch => watch.user === this.sessionUserId)
  }

  lastOrder() {
    return this.orders.at(-1)
  }

  // As if the code was sent that many seconds earlier
  ageLoginCode(phone: string, seconds: number) {
    this.findUser(phone)!.loginCode!.issued -= seconds * 1000
  }

  lastSmsCode(phone: string) {
    const normalized = normalizePhone(phone)
    return this.smsLog.findLast(sms => sms.phone === normalized)?.code
  }

  // The storefront page that the last confirmation link sent to the address opens
  lastEmailLink(email: string) {
    const token = this.emailLog.findLast(link => link.email === email)?.token
    return token === undefined ? undefined : `/confirm-email/?token=${token}`
  }

  requestsTo(method: string, path: string | RegExp) {
    return this.requests.filter(request => request.method === method &&
      (typeof path === 'string' ? request.path === path : path.test(request.path)))
  }

  // The next order is made, but its answer is aborted as if the connection dropped, so the checkout retries
  dropNextOrderResponse() {
    this.loseOrderResponse = true
  }

  // The next request to the path (as requestsTo() logs it) is answered from the state at its arrival, but the answer is
  // delivered only after the returned function is called, as a slow request's would be
  holdNextResponse(method: string, path: string) {
    let release!: () => void
    const released = new Promise<void>(resolve => { release = resolve })
    this.heldResponses.push({ method, path, released })
    return release
  }

  // The next requests to the path (as requestsTo() logs it) get the response instead, or with 'abort' fail as if the
  // connection dropped; times counts them. Nothing changes in the backend's state.
  failNext(method: string, path: string | RegExp, response: FakeResponse | 'abort', times = 1) {
    this.failures.push({ method, path, response, times })
  }

  // The session's basket is deleted, as an order or the cart in another tab does
  dropBasket() {
    this.basket = null
  }

  private async handle(route: Route) {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace(/^\/api\/v0\//, '')
    const segments = path.split('/').filter(Boolean).map(decodeURIComponent)
    let body: unknown = null
    try {
      body = request.postDataJSON()
    } catch {
      body = request.postData()
    }
    this.requests.push({ method: request.method(), path: decodeURIComponent(path), body })

    const failure = this.failures.find(({ method, path: failing }) => method === request.method() &&
      (typeof failing === 'string' ? failing === decodeURIComponent(path) : failing.test(decodeURIComponent(path))))
    if (failure !== undefined && --failure.times === 0)
      this.failures.splice(this.failures.indexOf(failure), 1)
    if (failure?.response === 'abort')
      return route.abort()

    const response = failure?.response ??
      await this.respond(request.method(), segments, url.searchParams, (body ?? {}) as Body, request.headers())
    // unhandled requests go on to the routes added before: the blockApiWrites guard, then the network
    if (response === undefined)
      return route.fallback()
    const query = Object.fromEntries([...new Set(url.searchParams.keys())].map(key => {
      const values = url.searchParams.getAll(key)
      return [key, values.length === 1 ? values[0] : values]
    }))
    this.violations.push(...await checkContract({
      method: request.method(),
      path: decodeURIComponent(url.pathname),
      query,
      headers: request.headers(),
      body: body ?? undefined,
    }, response))
    if (this.loseOrderResponse && request.method() === 'POST' && path === 'orders/' && response.status === 200) {
      this.loseOrderResponse = false
      return route.abort()
    }
    const held = this.heldResponses.findIndex(hold => hold.method === request.method() && hold.path === decodeURIComponent(path))
    if (held >= 0) {
      const [{ released }] = this.heldResponses.splice(held, 1)
      await released
    }
    if (response.status === 204)
      return route.fulfill({ status: 204 })
    return route.fulfill({ status: response.status, json: response.body })
  }

  private async respond(method: string, segments: string[], query: URLSearchParams, body: Body, headers: Record<string, string>) {
    const [resource, ...rest] = segments
    switch (resource) {
      case 'users':
        return this.respondUsers(method, rest, body)
      case 'baskets':
        return this.respondBaskets(method, rest, body)
      case 'orders':
        return this.respondOrders(method, rest, query, body, headers['idempotency-key'])
      case 'favorites':
        return this.respondFavorites(method, rest, body)
      case 'pricewatches':
        return this.respondPriceWatches(method, rest, body)
      case 'serials':
        return this.respondSerials(method, rest, body)
    }
    return undefined
  }

  private respondUsers(method: string, [key, action]: string[], body: Body) {
    if (method === 'GET' && key === 'current')
      return ok(this.user ? this.userJson(this.user) : { id: null, is_anonymous: true } as AnonymousUser)
    if (method === 'POST' && key === 'logout') {
      // the backend keeps the basket of the session, and flushes the rest
      this.sessionUserId = null
      this.sessionFavorites = []
      return noContent()
    }
    if (method === 'POST' && key === undefined)
      return this.register(body)
    if (method === 'POST' && key === 'login')
      return this.login(body)
    if (method === 'POST' && action === 'check')
      return this.check(key, body)
    if (method === 'POST' && key === 'confirm-email')
      return this.confirmEmail(body)
    if (/^\d+$/.test(key ?? '') && (action === undefined || action === 'email-link')) {
      if (this.user?.id !== +key)
        return { status: 403, body: { detail: PERMISSION_DENIED } }
      if (method === 'GET' && action === undefined)
        return ok(this.userJson(this.user))
      if (method === 'PUT' && action === undefined)
        return this.updateUser(this.user, body)
      if (method === 'POST' && action === 'email-link') {
        if (!this.user.email || this.user.email_verified)
          return { status: 400, body: { email: [NOTHING_TO_CONFIRM] } }
        return this.sendEmailLink(this.user) ? noContent() : throttled()
      }
    }
    // users/form/ and the like are the same for everybody, so they come from the backend
    return undefined
  }

  // Follows UserViewSet.create: the data, then the same data with the code sent to the phone
  private register(body: Body) {
    const phone = normalizePhone(String(body.phone ?? ''))
    const email = String(body.email ?? '')
    const username = String(body.username ?? '')
    const password = String(body.password ?? '')
    // a taken address is told only with the code, which is kept for the corrected one
    const { email: emailTaken, ...errors } = {
      ...this.uniqueErrors(undefined, phone, email, username),
      ...phoneErrors(phone),
      ...passwordErrors('password', password),
    }
    if (Object.keys(errors).length > 0)
      return { status: 400, body: errors }
    if (!body.code)
      return this.sendPhoneCode(phone)
    if (emailTaken !== undefined) {
      if (!this.verifyPhoneCode(phone, undefined, String(body.code), true))
        return { status: 400, body: { code: [WRONG_CODE] } }
      return { status: 400, body: { email: emailTaken } }
    }
    if (!this.verifyPhoneCode(phone, undefined, String(body.code)))
      return { status: 400, body: { code: [WRONG_CODE] } }
    const user = this.addUser({
      phone, email, username, name: String(body.name ?? ''),
      email_verified: false, phone_verified: true,
      permanent_password: password.length > 0, password: password || undefined,
    })
    this.startSession(user)
    if (email)
      this.sendEmailLink(user)
    return { status: 201, body: this.userJson(user) }
  }

  // Follows send_phone_code_once: a code sent recently is kept, and codes count against the phone's limit
  private sendPhoneCode(phone: string, user?: FakeUser) {
    const key = `${phone}:${user?.id ?? ''}`
    let phoneCode = this.phoneCodes.get(key)
    if (phoneCode === undefined || retryAfter(phoneCode) === 0) {
      if (this.smsLog.filter(sms => sms.phone === phone).length >= CODES_PER_PHONE)
        return throttled()
      const code = newCode()
      phoneCode = { code, attempts: 0, issued: Date.now() }
      this.phoneCodes.set(key, phoneCode)
      this.smsLog.push({ phone, code })
    }
    return { status: 202, body: { phone, retry_after: retryAfter(phoneCode), attempts_left: CODE_MAX_ATTEMPTS - phoneCode.attempts } }
  }

  // A kept code has the attempt counted all the same
  private verifyPhoneCode(phone: string, user: FakeUser | undefined, code: string, keep = false) {
    const key = `${phone}:${user?.id ?? ''}`
    const phoneCode = this.phoneCodes.get(key)
    if (phoneCode === undefined)
      return false
    phoneCode.attempts++
    if ((code === phoneCode.code && !keep) || phoneCode.attempts >= CODE_MAX_ATTEMPTS)
      this.phoneCodes.delete(key)
    return code === phoneCode.code
  }

  // Follows queue_email_confirmation, the link is in emailLog instead
  private sendEmailLink(user: FakeUser) {
    if (this.emailLog.filter(link => link.user === user.id).length >= EMAIL_LINKS_PER_USER)
      return false
    this.emailLog.push({ user: user.id, email: user.email, token: `${user.id}-${Math.random().toString(36).slice(2)}` })
    return true
  }

  private confirmEmail(body: Body) {
    const link = this.emailLog.find(link => link.token === body.token)
    const user = this.users.find(user => user.id === link?.user && user.email === link.email)
    if (user === undefined)
      return { status: 400, body: { token: [BAD_EMAIL_LINK] } }
    user.email_verified = true
    return ok({ email: user.email })
  }

  // Starts an SMS login, the code is in smsLog instead. Follows UserViewSet.check
  private check(phone: string, body: Body) {
    if (Object.keys(phoneErrors(normalizePhone(phone))).length > 0)
      return { status: 400, body: phoneErrors(normalizePhone(phone)) }
    const user = this.findUser(phone)
    if (user === undefined)
      return notFound()
    const permanent = user.permanent_password
    const reset = Boolean(body.reset)
    let loginCode: LoginCode | undefined
    if (!permanent || reset) {
      loginCode = user.loginCode
      if (loginCode === undefined || retryAfter(loginCode) === 0) {
        if (this.smsLog.filter(sms => sms.phone === user.phone).length >= CODES_PER_PHONE)
          return throttled()
        const code = newCode()
        loginCode = user.loginCode = { code, attempts: 0, issued: Date.now() }
        this.smsLog.push({ phone: user.phone, code })
      }
    }
    return ok({
      phone: user.phone,
      permanent_password: permanent && !reset,
      retry_after: loginCode ? retryAfter(loginCode) : 0,
      attempts_left: loginCode ? CODE_MAX_ATTEMPTS - loginCode.attempts : 0,
    })
  }

  private login(body: Body) {
    const phone = normalizePhone(String(body.phone ?? ''))
    // field errors come first, so a code sent with a short password is not used up
    const tooShort = passwordErrors('permanent_password', String(body.permanent_password ?? ''))
    if (Object.keys(tooShort).length > 0)
      return { status: 400, body: tooShort }
    if (Object.keys(phoneErrors(phone)).length > 0)
      return notAuthenticated()
    let user = this.findUser(phone)
    if (user === undefined && ['order', 'preorder', 'warranty'].includes(String(body.ctx))) {
      // the backend silently registers a buyer, without sending a code or taking a permanent password
      user = this.addUser({ phone, name: '', username: '', phone_verified: false })
      this.startSession(user)
      return ok({ id: user.id, registered: true })
    }
    if (user === undefined || !body.password)
      return notAuthenticated()
    const checked = this.checkCredentials(user, String(body.password))
    if (checked === 'throttled')
      return { status: 429, body: { detail: TOO_MANY_PASSWORDS } }
    if (!checked)
      return notAuthenticated()
    if (typeof body.permanent_password === 'string' && body.permanent_password.length > 0) {
      user.password = body.permanent_password
      user.permanent_password = true
    }
    this.startSession(user)
    return ok({ id: user.id, registered: false })
  }

  // Follows LoginSerializer.check_credentials and LoginCode.verify, except that codes don't expire here.
  // Wrong permanent passwords are limited per phone, codes are not.
  private checkCredentials(user: FakeUser, password: string): boolean | 'throttled' {
    const loginCode = user.loginCode
    if (loginCode !== undefined) {
      loginCode.attempts++
      if (password === loginCode.code) {
        user.loginCode = undefined
        user.password = undefined
        user.permanent_password = false
        if (!user.phone_verified) {
          // proven for the first time: an address confirmed before may be a stranger's
          user.phone_verified = true
          user.email_verified = false
        }
        return true
      }
      if (loginCode.attempts >= CODE_MAX_ATTEMPTS)
        user.loginCode = undefined
    }
    if (!user.permanent_password)
      return false
    const failures = this.passwordFailures.get(user.phone) ?? 0
    if (failures >= PASSWORD_FAILURES_PER_PHONE)
      return 'throttled'
    if (password === user.password)
      return true
    this.passwordFailures.set(user.phone, failures + 1)
    return false
  }

  // Follows UserViewSet.update: a new phone is saved only with the code sent to it
  private updateUser(user: FakeUser, body: Body) {
    const phone = normalizePhone(String(body.phone ?? user.phone))
    const email = String(body.email ?? user.email)
    const username = String(body.username ?? user.username)
    const errors = { ...this.uniqueErrors(user, phone, email, username), ...phoneErrors(phone) }
    if (Object.keys(errors).length > 0)
      return { status: 400, body: errors }
    if (phone !== user.phone) {
      if (!body.code)
        return this.sendPhoneCode(phone, user)
      if (!this.verifyPhoneCode(phone, user, String(body.code)))
        return { status: 400, body: { code: [WRONG_CODE] } }
      user.phone_verified = true
    }
    const emailChanged = email !== user.email
    const name = String(body.name ?? user.name)
    Object.assign(user, { name, full_name: name, phone, email, username, address: String(body.address ?? user.address) })
    if (emailChanged) {
      user.email_verified = false
      if (email)
        this.sendEmailLink(user)
    }
    return ok(this.userJson(user))
  }

  private uniqueErrors(user: FakeUser | undefined, phone: string, email: string, username: string) {
    const others = this.users.filter(other => other !== user)
    const errors: Record<string, string[]> = {}
    if (others.some(other => other.phone === phone))
      errors.phone = [PHONE_TAKEN]
    if (email && others.some(other => other.email === email))
      errors.email = [EMAIL_TAKEN]
    if (username && others.some(other => other.username === username))
      errors.username = [USERNAME_TAKEN]
    return errors
  }

  private async respondBaskets(method: string, [id, action]: string[], body: Body) {
    if (method === 'GET' && id === undefined)
      return ok(this.basket ? [this.basketJson()] : [])
    if (method === 'POST' && id === undefined) {
      this.basket ??= { id: this.nextId.basket++, items: [] }
      return { status: 201, body: this.basketJson() }
    }
    if (method === 'POST' && id === 'restore')
      return this.restoreBasket(body)
    if (method === 'POST' && id === 'clear') {
      // follows BasketViewSet.clear: whichever session has the basket
      const basketId = this.signedBaskets.get(String(body.sign ?? ''))
      if (basketId === undefined)
        return { status: 400, body: { sign: [BAD_BASKET_LINK] } }
      this.signedBaskets.delete(String(body.sign))
      if (this.basket?.id === basketId)
        this.basket = null
      return noContent()
    }
    if (method !== 'POST' || !['add', 'update', 'remove'].includes(action))
      return undefined
    const basket = this.basket
    if (basket === null || basket.id !== +id)
      return notFound()

    const product = await this.product(Number(body.product))
    if (product === undefined)
      return { status: 400, body: { product: [NO_PRODUCT] } }
    const item = basket.items.find(item => item.product.id === product.id)
    const quantity = typeof body.quantity === 'number' ? body.quantity : undefined

    if (action === 'add') {
      if (item)
        item.quantity = this.wholePacks(item.product, item.quantity + (quantity ?? 1))
      else
        basket.items.push({ id: this.nextId.item++, product, quantity: this.wholePacks(product, quantity ?? 1) })
    } else if (action === 'update') {
      // without a quantity, a product in the basket keeps its own
      const updated = Math.max(quantity ?? item?.quantity ?? 1, 0)
      if (updated === 0)
        basket.items = basket.items.filter(other => other !== item)
      else if (!item)
        basket.items.push({ id: this.nextId.item++, product, quantity: this.wholePacks(product, updated) })
      else if (quantity !== undefined)
        item.quantity = this.wholePacks(item.product, updated)
    } else {
      basket.items = basket.items.filter(other => other !== item)
    }
    if (action !== 'add' && basket.items.length === 0)
      this.basket = null
    return noContent()
  }

  // Follows BasketViewSet.restore and Basket.parse_link_contents: a session that has a basket keeps it
  private async restoreBasket(body: Body) {
    if (this.basket !== null)
      return noContent()
    const items = []
    for (const part of String(body.contents ?? '').split(',')) {
      const match = /^(\d{1,9})\*(\d{1,5})$/.exec(part.trim())
      const quantity = Number(match?.[2])
      const product = match && quantity > 0 && quantity <= MAX_QUANTITY ? await this.product(Number(match[1])) : undefined
      if (product !== undefined)
        items.push({ id: this.nextId.item++, product, quantity: this.wholePacks(product, quantity) })
    }
    if (items.length > 0)
      this.basket = { id: this.nextId.basket++, items }
    return noContent()
  }

  private respondOrders(method: string, [id, action, ...more]: string[], query: URLSearchParams, body: Body, key?: string) {
    const user = this.user
    const orders = this.orders.filter(order => order.user === user?.id).toSorted((a, b) => b.id - a.id)

    if (/^\d+$/.test(id ?? '') && (action === 'delivery' || action === 'complete')) {
      if (!user)
        return notAuthenticated()
      const { order, response } = this.checkoutOrder(orders, id)
      return response ?? this.respondCheckout(method, order!, [action, ...more].join('/'), query, body)
    }

    if (method === 'POST' && id === undefined)
      return user ? this.createOrder(user.id, key) : notAuthenticated()
    if (method === 'GET' && id === undefined)
      return user ? ok(this.orderList(orders, query)) : notAuthenticated()
    if (method === 'POST' && id === 'last')
      return user ? ok({ id: orders[0]?.id ?? null }) : notAuthenticated()
    // follows OrderViewSet.unpaid: the latest order that can be paid online, which the topbar offers to pay
    if (method === 'POST' && id === 'unpaid') {
      const unpaid = orders.find(payable)
      return user ? ok({ id: unpaid?.id ?? null }) : notAuthenticated()
    }
    if (/^\d+$/.test(id ?? '') && action === undefined && ['GET', 'PUT'].includes(method)) {
      if (!user)
        return notAuthenticated()
      const order = orders.find(order => order.id === +id)
      if (order === undefined)
        return notFound()
      if (method === 'PUT') {
        if (order.status !== STATUS_NEW)
          return { status: 409, body: { detail: ORDER_IN_WORK } }
        const postcode = typeof body.postcode === 'string' ? body.postcode.trim() : ''
        if (postcode && !/^[0-9]{6}$/.test(postcode))
          return { status: 400, body: { postcode: [POSTCODE_INVALID] } }
        for (const field of ['name', 'email', 'city', 'address', 'comment'] as const)
          if (typeof body[field] === 'string')
            order[field] = body[field]
        if (typeof body.postcode === 'string')
          order.postcode = postcode
        // adopt_order_email: a buyer without an address gets the order's one, to confirm
        const email = order.email.toLowerCase()
        if (email && !user.email && !this.users.some(other => other.email.toLowerCase() === email)) {
          Object.assign(user, { email: order.email, email_verified: false })
          this.sendEmailLink(user)
        }
      }
      return ok(this.orderJson(order))
    }
    // follows OrderViewSet.pay, with a bank that sends the buyer straight back; the payment itself comes later, see
    // setOrderPaid(). The page is kept on this server, as return_url starts with the site profile's url_prefix, which
    // names the real storefront.
    if (method === 'POST' && /^\d+$/.test(id ?? '') && action === 'pay') {
      if (!user)
        return notAuthenticated()
      const order = orders.find(order => order.id === +id)
      if (order === undefined)
        return notFound()
      const refused = refusal(order)
      if (refused !== null)
        return { status: 409, body: { detail: refused } }
      const back = new URL(String(body.return_url ?? ''))
      return ok({ location: back.pathname + back.search })
    }
    // follows OrderViewSet.receipt: a paid order's receipt_url, or what YooKassa has
    if (method === 'GET' && /^\d+$/.test(id ?? '') && action === 'receipt') {
      if (!user)
        return notAuthenticated()
      const order = orders.find(order => order.id === +id)
      if (order === undefined)
        return notFound()
      return ok({ url: order.paid ? order.receipt_url ?? this.receiptLookups.get(order.id) ?? null : null })
    }
    if (id === 'reserve' && action === undefined && ['GET', 'POST'].includes(method)) {
      if (!user)
        return notAuthenticated()
      if (!user.store_assistant)
        return { status: 403, body: { detail: PERMISSION_DENIED } }
      return method === 'GET' ? this.reserveAvailabilityOf(query) : this.reserve(body)
    }
    if (id === 'reservations' && action === undefined && method === 'GET') {
      if (!user)
        return notAuthenticated()
      if (!user.store_assistant)
        return { status: 403, body: { detail: PERMISSION_DENIED } }
      return ok(this.reservations())
    }
    if (/^\d+$/.test(id ?? '') && action === 'reservation' && method === 'POST') {
      if (!user)
        return notAuthenticated()
      if (!user.store_assistant)
        return { status: 403, body: { detail: PERMISSION_DENIED } }
      return this.closeReservation(+id, body)
    }
    // preorders are not faked
    return undefined
  }

  // Follows OrderViewSet.reservations: the reserved orders of each of the assistant's stores, by collection date
  private reservations(): StoreReservations[] {
    return this.assistantStores.map(store => ({
      store,
      orders: this.orders
        .filter(order => order.status === STATUS_RESERVED && order.store?.id === store.id)
        .toSorted((a, b) => (a.delivery_handing_date ?? '9999').localeCompare(b.delivery_handing_date ?? '9999') || a.id - b.id)
        .map((order): Reservation => ({
          id: order.id,
          created: order.created,
          name: order.name,
          phone: order.phone,
          total: order.total,
          delivery_handing_date: order.delivery_handing_date,
          items: order.items.map(item => ({
            // ReservedProductSerializer leaves out empty fields
            product: {
              id: item.product.id,
              code: item.product.code,
              title: item.product.title,
              ...(item.product.whatis && { whatis: item.product.whatis }),
              ...(item.product.article && { article: item.product.article }),
            },
            product_price: item.product_price,
            quantity: item.quantity,
            discount: item.discount,
            discount_text: item.discount_text,
            price: item.price,
          })),
        })),
    }))
  }

  // Follows OrderViewSet.reservation: an order reserved at one of the assistant's stores is done or canceled
  private closeReservation(id: number, body: Body) {
    const statuses: Record<string, number> = { done: STATUS_DONE, canceled: STATUS_CANCELED }
    const status = statuses[String(body.status)]
    if (status === undefined)
      return { status: 400, body: { detail: RESERVATION_OUTCOME } }
    const order = this.orders.find(order => order.id === id && this.assistantStores.some(store => store.id === order.store?.id))
    if (order === undefined)
      return notFound()
    if (order.status !== STATUS_RESERVED)
      return { status: 400, body: { detail: RESERVATION_CLOSED } }
    Object.assign(order, { status, status_text: STATUS_TEXTS[status] ?? '' })
    return noContent()
  }

  // Follows OrderViewSet.reserve: GET, what the assistant's stores have of the product
  private reserveAvailabilityOf(query: URLSearchParams) {
    const rows = this.reserveAvailability.get(Number(query.get('product')))
    if (rows === undefined)
      return { status: 400, body: { product: [NO_PRODUCT] } }
    return ok(rows)
  }

  // Follows OrderViewSet.reserve and ReserveSerializer: an order in the reserved status for the customer's account,
  // found by phone or created silently
  private reserve(body: Body) {
    const errors: Record<string, string[]> = {}
    const rows = this.reserveAvailability.get(Number(body.product))
    if (rows === undefined)
      errors.product = [NO_PRODUCT]
    const quantity = Number(body.quantity)
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > 1000)
      errors.quantity = ['Убедитесь, что это значение больше либо равно 1.']
    const name = String(body.name ?? '').trim()
    if (!name)
      errors.name = ['Это поле не может быть пустым.']
    const phone = normalizePhone(String(body.phone ?? ''))
    Object.assign(errors, body.phone ? phoneErrors(phone) : { phone: [REQUIRED] })
    const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Moscow' }).format(new Date())
    const date = String(body.date ?? '')
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date))
      errors.date = [REQUIRED]
    else if (date < today)
      errors.date = [PAST_DATE]
    if (Object.keys(errors).length > 0)
      return { status: 400, body: errors }

    const stores = body.store === undefined ? rows! : rows!.filter(row => row.store.id === body.store)
    if (stores.length === 0)
      return { status: 400, body: { store: [NOT_YOUR_STORE] } }
    if (stores.length > 1)
      return { status: 400, body: { store: [STORE_NEEDED] } }
    const [row] = stores
    if (row.available < quantity)
      return { status: 400, body: { quantity: [NOT_ENOUGH_IN_STORE] } }
    row.available -= quantity

    const customer = this.findUser(phone) ?? this.addUser({ phone, name, username: '', phone_verified: false })
    const product = this.products.get(Number(body.product))
    return ok(this.addOrder({
      status: STATUS_RESERVED,
      delivery: DELIVERY_SELF,
      delivery_handing_date: date,
      store: row.store,
      name,
      phone,
      items: product ? [{ product, quantity }] : [],
    }, customer))
  }

  // Follows OrderViewSet.create: a repeat with the same key gets the order that key already made
  private createOrder(userId: number, key?: string) {
    if (key !== undefined && !/^[1-9][0-9]{0,18}$/.test(key))
      return { status: 400, body: { detail: 'Invalid idempotency key' } }
    if (key !== undefined) {
      const orderId = this.checkoutOrders.get(key)
      const previousOrder = this.orders.find(order => order.id === orderId && order.user === userId)
      if (previousOrder !== undefined)
        return ok(this.orderJson(previousOrder))
    }
    if (this.basket === null || (key !== undefined && key !== String(this.basket.id)))
      return { status: 400, body: { detail: BASKET_GONE } }
    if (this.basket.items.length === 0)
      return { status: 400, body: { detail: BASKET_EMPTY } }
    // Order.register: the gifts follow the product they come with, at a discount of 100 %
    const items = this.basket.items.flatMap(({ product, quantity }) =>
      [{ product, quantity }, ...(this.gifts.get(product.id) ?? []).map(gift => ({ product: { ...gift, cost: 0 }, quantity }))])
    const order = this.addOrder({ items, in_checkout: true })
    this.checkoutOrders.set(String(this.basket.id), order.id)
    this.endPriceWatches(userId, this.basket.items.map(({ product }) => product.id))
    this.basket = null
    return ok(order)
  }

  private orderList(orders: FakeOrder[], query: URLSearchParams): PaginatedResult<OrderInfo> {
    const filter = query.get('filter')
    const filtered = orders.filter(order =>
      filter === 'done' ? [STATUS_DONE, STATUS_FINISHED].includes(order.status) :
        filter === 'canceled' ? order.status === STATUS_CANCELED :
          filter === 'active' ? ![STATUS_DONE, STATUS_FINISHED, STATUS_CANCELED].includes(order.status) :
            true)
    const page = Number(query.get('page') ?? 1)
    const results = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
    return {
      next: null,
      previous: null,
      count: filtered.length,
      totalPages: Math.max(Math.ceil(filtered.length / PAGE_SIZE), 1),
      currentPage: page,
      pageSize: PAGE_SIZE,
      results: results.map(order => {
        const { id, total, created, status, status_text, payment, paid, receipt_url } = order
        return { id, total, created, status, status_text, payment, paid, payable: payable(order), receipt_url, in_checkout: inCheckout(order) }
      }),
    }
  }

  // An anonymous visitor's favorites are kept in the session
  private respondFavorites(method: string, [action]: string[], body: Body) {
    if (method === 'GET' && action === undefined)
      return ok(this.favoriteIds)
    if (method !== 'POST' || !['add', 'remove'].includes(action))
      return undefined
    const product = Number(body.product)
    const ids = this.favoriteIds
    const favorites = action === 'remove' ? ids.filter(id => id !== product) : ids.includes(product) ? ids : [...ids, product]
    if (this.user)
      this.favorites.set(this.user.id, favorites)
    else
      this.sessionFavorites = favorites
    return noContent()
  }

  // Follows PriceWatchViewSet
  private async respondPriceWatches(method: string, [action]: string[], body: Body): Promise<FakeResponse | undefined> {
    if (!this.user)
      return notAuthenticated()
    if (method === 'GET' && action === undefined)
      return ok(this.watches.map(({ product, cost, created, expires }): PriceWatch =>
        ({ product: { ...this.withPack(product), enabled: true }, cost, created, expires })))
    if (method !== 'POST')
      return undefined
    const product = await this.product(Number(body.product))
    if (product === undefined)
      return { status: 400, body: { product: [NO_PRODUCT] } }
    const watch = this.watches.find(watch => watch.product.id === product.id)
    const days = WATCH_DAYS[body.period as PriceWatchPeriod]
    if (action === 'add') {
      if (!this.user.phone_verified)
        return { status: 400, body: { non_field_errors: [PHONE_NOT_VERIFIED] } }
      if (watch === undefined)
        this.addPriceWatch(product, { days })
      else if (watch.expires < inDays(days))
        watch.expires = inDays(days)
      return noContent()
    }
    if (action === 'prolong') {
      if (watch === undefined)
        return { status: 404, body: { detail: NOT_WATCHED } }
      watch.expires = inDays(days, Date.parse(watch.expires))
      return noContent()
    }
    if (action === 'remove') {
      this.endPriceWatches(this.user.id, [product.id])
      return noContent()
    }
    return undefined
  }

  // Follows order_item_saved(): what the customer orders is no longer watched
  private endPriceWatches(user: number, products: number[]) {
    this.priceWatches = this.priceWatches.filter(watch => watch.user !== user || !products.includes(watch.product.id))
  }

  // Answers like Serial.register for a number the backend has no orders with, so it waits for approval
  private respondSerials(method: string, [id]: string[], body: Body) {
    if (method !== 'POST' || id !== undefined)
      return undefined
    if (!this.user)
      return notAuthenticated()
    return { status: 201, body: { number: String(body.number), purchase_date: null, approved: false, product: null, order: null } }
  }

  // Products the test did not seed are read from the backend, so any existing product can go in the basket
  private async product(id: number) {
    if (!this.products.has(id)) {
      const response = await this.request.get(`/api/v0/products/?id=${id}`)
      const { results } = await response.json() as PaginatedResult<ProductInfo>
      if (results.length > 0)
        this.addProducts(results[0])
    }
    return this.products.get(id)
  }

  // Product.pack
  private pack(product: FakeProduct) {
    return this.wholesale && product.ws_pack_only ? Math.max(1, product.pack_factor) : 1
  }

  private withPack(product: FakeProduct): BasketItemProduct {
    return { ...product, pack: this.pack(product) }
  }

  // Product.whole_packs: the quantity rounded up to whole packs, none more than the basket takes
  private wholePacks(product: FakeProduct, quantity: number) {
    const pack = this.pack(product)
    return Math.min(Math.ceil(quantity / pack), Math.floor(MAX_QUANTITY / pack)) * pack
  }

  private orderItem(product: FakeProduct, quantity: number): OrderItem {
    const prices = itemPrices(product, quantity)
    return { product: this.withPack(product), product_price: product.price, quantity, total: prices.price, ...prices }
  }

  private basketJson(): Basket {
    const items: BasketItem[] = this.basket!.items.map(({ id, product, quantity }) =>
      ({
        id, product: this.withPack(product), quantity, ...itemPrices(product, quantity),
        gifts: (this.gifts.get(product.id) ?? []).map(gift => ({ product: this.withPack(gift), quantity })),
      }))
    return {
      id: this.basket!.id,
      items,
      total: items.reduce((total, item) => total + item.price, 0),
      quantity: items.reduce((quantity, item) => quantity + item.quantity, 0),
      phone: '',
    }
  }

  private userJson(user: FakeUser): User {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { password, loginCode, ...json } = user
    return json
  }

  private orderJson(order: FakeOrder): Order {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { user, unpayable, ...json } = order
    return { ...json, payable: payable(order), in_checkout: inCheckout(order) }
  }

  // Follows CheckoutMixin: the steps work on a new order placed from the cart, otherwise 409
  private checkoutOrder(orders: FakeOrder[], id: string) {
    const order = orders.find(order => order.id === +id)
    if (order === undefined)
      return { response: notFound() }
    if (!inCheckout(order) && order.checkout_completed === null)
      return { response: { status: 409, body: { detail: ORDER_IN_WORK } } }
    return { order }
  }

  private respondCheckout(method: string, order: FakeOrder, path: string, query: URLSearchParams, body: Body): FakeResponse | undefined {
    const inWork = { status: 409, body: { detail: ORDER_IN_WORK } }
    const offered = this.deliveryOptions.filter(option =>
      (option.delivery !== DELIVERY_SELF || option.stores.length > 0))
    if (path === 'complete' && method === 'POST') {
      if (order.checkout_completed !== null)
        return ok(this.orderJson(order))
      if (!inCheckout(order))
        return inWork
      const errors: Record<string, string[]> = {}
      if (!order.name.trim())
        errors.name = [NAME_NEEDED]
      if (!order.city.trim())
        errors.city = [CITY_NEEDED]
      if (order.delivery === DELIVERY_UNKNOWN && offered.length > 0)
        errors.delivery = [DELIVERY_NEEDED]
      else if (order.delivery === DELIVERY_CDEK && order.shipment === null)
        errors.delivery = [CDEK_NEEDED]
      if ((TO_ADDRESS.includes(order.delivery) || order.shipment?.mode === 'door') && !order.address.trim())
        errors.address = [ADDRESS_NEEDED]
      if (Object.keys(errors).length > 0)
        return { status: 400, body: errors }
      Object.assign(order, { checkout_completed: new Date().toISOString(), in_checkout: false })
      return ok(this.orderJson(order))
    }
    if (!inCheckout(order))
      return inWork
    if (path === 'delivery' && method === 'GET')
      return ok(offered)
    if (path === 'delivery' && method === 'PUT')
      return this.chooseDelivery(order, offered, body as FakeChoice)
    if (path === 'delivery/cdek/cities' && method === 'GET') {
      const name = (query.get('q') ?? '').trim().toLowerCase()
      if (name.length < 2)
        return { status: 400, body: { q: [QUERY_TOO_SHORT] } }
      return ok(this.cdekPlaces.cities.filter(city => city.name.toLowerCase().startsWith(name)))
    }
    if (path === 'delivery/cdek/points' && method === 'GET') {
      const city = Number(query.get('city'))
      if (!city || (query.get('mode') ?? 'office') !== 'office')
        return { status: 400, body: { detail: 'Неверное значение' } }
      return ok(this.cdekPlaces.points.filter(point => point.city_code === city))
    }
    if (path === 'delivery/cdek/quotes' && method === 'GET') {
      if (!query.get('mode') || !query.get('city_code'))
        return { status: 400, body: { mode: [CDEK_NEEDED] } }
      if (this.cdekQuotes === null)
        return { status: 503, body: { detail: 'СДЭК не отвечает. Попробуйте ещё раз или выберите другой способ доставки.' } }
      return ok(this.cdekQuotes)
    }
    return undefined
  }

  // Follows chosen_offer() and void_price(): the price is the backend's, and that of another place is void
  private choosePrice(order: FakeOrder, shipment: NonNullable<FakeOrder['shipment']>, choice: FakeChoice) {
    if (choice.tariff_code === undefined && choice.payment === undefined) {
      const { mode, city_code, point_code, tariff_code, period_min, period_max } = order.shipment ?? shipment
      if (tariff_code !== null && mode === shipment.mode && city_code === shipment.city_code && point_code === shipment.point_code)
        return { fields: { shipment: { ...shipment, tariff_code, period_min, period_max }, delivery_price: order.delivery_price, payment: order.payment } }
      return { fields: {} }
    }
    if (choice.tariff_code === undefined)
      return { errors: { tariff_code: [TARIFF_NEEDED] } }
    if (choice.payment === undefined)
      return { errors: { payment: [PAYMENT_NEEDED] } }
    const tariff = this.cdekQuotes?.tariffs.find(tariff => tariff.tariff_code === choice.tariff_code)
    if (tariff === undefined)
      return { errors: { tariff_code: [TARIFF_GONE] } }
    const price = choice.payment === PAYMENT_CARD ? tariff.price_card : choice.payment === PAYMENT_COD ? tariff.price_cod : null
    if (price === null)
      return { errors: { payment: [PAYMENT_NOT_OFFERED] } }
    const { tariff_code, period_min, period_max } = tariff
    return { fields: { shipment: { ...shipment, tariff_code, period_min, period_max }, delivery_price: price, payment: choice.payment as number } }
  }

  // Follows CheckoutMixin.delivery's PUT: the point is CDEK's, never the buyer's text
  private chooseDelivery(order: FakeOrder, offered: DeliveryOption[], choice: FakeChoice) {
    const option = offered.find(option => option.delivery === choice.delivery)
    if (option === undefined)
      return { status: 400, body: { delivery: [NOT_OFFERED] } }
    const fields: Partial<FakeOrder> = { delivery: option.delivery, store: null, delivery_info: '', shipment: null }
    const priced: Partial<FakeOrder> = {}
    if (option.delivery === DELIVERY_SELF) {
      const store = option.stores.find(store => store.id === choice.store)
      if (store === undefined)
        return { status: 400, body: { store: [STORE_NOT_OFFERED] } }
      fields.store = store
    } else if (option.cdek) {
      const errors: Record<string, string[]> = {}
      for (const name of ['mode', 'city_code'] as const)
        if (!choice[name])
          errors[name] = [CDEK_NEEDED]
      if (choice.mode && choice.mode !== 'office' && choice.mode !== 'door')
        errors.mode = [`Значения ${choice.mode} нет среди допустимых вариантов.`]
      if (choice.mode === 'office' && !choice.point_code)
        errors.point_code = [CDEK_NEEDED]
      if (Object.keys(errors).length > 0)
        return { status: 400, body: errors }
      if (choice.mode === 'door') {
        const city = this.cdekPlaces.cities.find(city => city.code === choice.city_code)
        if (city === undefined)
          return { status: 400, body: { city_code: [CITY_UNKNOWN] } }
        const name = city.name.split(',')[0]
        Object.assign(fields, {
          city: name, delivery_info: `СДЭК до двери, ${name}`,
          shipment: { mode: 'door', point_code: '', point_address: '', city_code: city.code, city: name, ...UNPRICED },
        })
      } else {
        const point = this.cdekPlaces.points.find(point => point.code === choice.point_code)
        if (point === undefined)
          return { status: 400, body: { point_code: [POINT_GONE] } }
        const address = `${point.city}, ${point.address}`
        Object.assign(fields, {
          delivery_info: `СДЭК, пункт выдачи ${point.code}: ${address}`,
          shipment: { mode: point.mode, point_code: point.code, point_address: address, city_code: point.city_code, city: point.city, ...UNPRICED },
        })
      }
      const price = this.choosePrice(order, fields.shipment!, choice)
      if (price.errors)
        return { status: 400, body: price.errors }
      Object.assign(priced, price.fields)
    }
    // the price of the choice before is void with it, and the payment chosen with it
    if (order.shipment !== null && order.shipment.tariff_code !== null)
      Object.assign(fields, { delivery_price: 0, payment: PAYMENT_UNKNOWN })
    Object.assign(order, fields, priced)
    order.payment_text = PAYMENT_TEXTS[order.payment] ?? order.payment_text
    order.delivery_text = DELIVERY_TEXTS[order.delivery] ?? order.delivery_text
    order.total = order.items.reduce((total, item) => total + item.price, 0) + order.delivery_price
    return ok(this.orderJson(order))
  }
}
