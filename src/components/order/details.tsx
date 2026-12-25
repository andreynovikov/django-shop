'use client'

import { useMemo } from 'react'
import Link from 'next/link'
import { useQuery } from '@tanstack/react-query'

import { useSite } from '@/lib/site'
import { useSession } from '@/lib/session'
import { orderKeys, loadOrder } from '@/lib/queries'
import { formatPhone } from '@/lib/format'
import { productImageAlt } from '@/lib/product-image'
import { Order } from '@/lib/types'

import { LoadError } from '@/components/load-error'
import { Loading } from '@/components/loading'
import NoImage from '@/components/product/no-image'
import SizedImage from '@/components/product/sized-image'
import ProductLink from '@/components/product/product-link'
import UserTopbar from '@/components/user/topbar'
import OrderPaymentButton from '@/components/order/payment-button'
import { OrderReceiptItem } from '@/components/order/receipt-link'
import OrderStatusBadge from '@/components/order/status-badge'
import Tooltip from '@/components/ui/tooltip'
import { Alert } from '@/components/ui/alert'
import { buttonClass } from '@/components/ui/button'
import { IconAlertCircle, IconBell, IconPaperclip } from '@tabler/icons-react'
import {
  STATUS_NEW,
  STATUS_ACCEPTED,
  STATUS_WAITING,
  STATUS_RESERVED,
  STATUS_COLLECTING,
  STATUS_FROZEN,
  STATUS_COLLECTED,
  STATUS_DELIVERED_STORE,
  DELIVERY_COURIER,
  DELIVERY_CONSULTANT,
  DELIVERY_SELF,
  DELIVERY_YANDEX,
  DELIVERY_TRANSPORT,
  DELIVERY_POST,
  DELIVERY_CDEK,
  DELIVERY_PICKPOINT,
  DELIVERY_EXPRESS,
  DELIVERY_UNKNOWN,
  PAYMENT_CARD,
  PAYMENT_CREDIT,
  PAYMENT_TRANSFER,
  PAYMENT_UNKNOWN
} from '@/components/order/status-badge'

import moment from '@/lib/moment'

// The information blocks: delivery, payment and the recipient
const infoTitleClass = 'mb-3 text-h6'
const infoListClass = 'mb-4 text-sm *:mb-[.4rem]'

// The ways of delivery that bring the order to its address, by the title they have on the page
const TO_ADDRESS: Record<number, string> = {
  [DELIVERY_COURIER]: 'Доставка курьером по адресу:',
  [DELIVERY_CONSULTANT]: 'Доставка курьером по адресу:',
  [DELIVERY_EXPRESS]: 'Экспресс-доставка по адресу:',
  [DELIVERY_YANDEX]: 'Доставка службой доставки по адресу:',
  [DELIVERY_TRANSPORT]: 'Доставка транспортной компанией по адресу:',
  [DELIVERY_PICKPOINT]: 'Доставка транспортной компанией по адресу:',
  [DELIVERY_CDEK]: 'Доставка СДЭК по адресу:',
  [DELIVERY_POST]: 'Доставка Почтой России по адресу:',
}

// The ways of delivery without a carrier that the buyer could track
const UNTRACKED = [DELIVERY_UNKNOWN, DELIVERY_SELF, DELIVERY_COURIER, DELIVERY_CONSULTANT]

// Where the order goes and by whom. The other carriers bring it to a pickup point or to the door, which delivery_info
// tells, so they are only named.
function Destination({ order }: { order: Order }) {
  const { delivery, shipment } = order

  if (delivery === DELIVERY_UNKNOWN)
    return <li>Способ доставки уточняется</li>
  if (delivery === DELIVERY_SELF)
    return (
      <li>
        <span className="text-muted">Магазин самовывоза:</span>
        {" "}
        {order.store ? (
          <>
            <a className="text-heading" href={`/stores/${order.store.id}/`}><u>{order.store.city.name}, {order.store.address}</u></a>
            {order.store.hours && (
              <> (часы работы: {order.store.hours})</>
            )}
          </>
        ) : (
          <>уточняется</>
        )}
      </li>
    )
  // the CDEK point or parcel locker the buyer chose at checkout
  if (delivery === DELIVERY_CDEK && shipment?.point_address)
    return (
      <li>
        <span className="text-muted">{shipment.mode === 'postamat' ? 'Постамат СДЭК:' : 'Пункт выдачи СДЭК:'}</span>
        {" "}{shipment.point_address}
      </li>
    )

  // staff often write the city in the address as well
  const city = order.address.toLowerCase().includes(order.city.toLowerCase()) ? '' : order.city
  const address = [order.postcode, city, order.address].filter(Boolean).join(', ')
  if (delivery in TO_ADDRESS && address !== '')
    return <li><span className="text-muted">{TO_ADDRESS[delivery]}</span> {address}</li>
  return <li><span className="text-muted">Способ доставки:</span> {order.delivery_text}</li>
}

// delivery_info without the line that only names what Destination shows of CDEK, as the backend writes it
// (integrations/cdek/places.py in django-shop); staff's own lines stay
function deliveryInfo({ delivery_info, shipment }: Order) {
  if (!shipment)
    return delivery_info
  const { point_address, city } = shipment
  return delivery_info.split('\n')
    .filter(line => point_address ? !line.includes(point_address) : line.trim() !== `СДЭК до двери, ${city}`)
    .join('\n').trim()
}

// An order in these is still to be collected: its page tells when it can be paid
const BEFORE_COLLECTION = [STATUS_NEW, STATUS_ACCEPTED, STATUS_WAITING, STATUS_RESERVED, STATUS_COLLECTING, STATUS_FROZEN]

export default function OrderDetails({ id }: { id: number }) {
  const { site } = useSite()
  const { status } = useSession()

  // A failed load keeps the order loaded before
  const { data: order, error, refetch } = useQuery({
    queryKey: orderKeys.detail(id),
    queryFn: () => loadOrder(id),
    enabled: status === 'authenticated',
    refetchInterval: (query) => {
      const orderStatus = query.state.data?.status
      return orderStatus === STATUS_NEW || orderStatus === STATUS_ACCEPTED ? 60 * 1000 : false // check for updates every minute
    }
  })

  const created = useMemo(() => {
    if (order !== undefined) {
      const c = moment(order.created)
      const n = moment()  // TODO: test time zones
      const d = n.diff(c, 'days')
      if (d < 3)
        return c.calendar(n)
      else if (d < 7)
        return c.format('D MMMM, HH:mm')
      else
        return c.format('LL')
    } else {
      return null
    }
  },
    [order]
  )

  if (order === undefined)
    return (
      <div className="mb-2 pb-12 md:mb-6">
        <section>
          <div className="pt-2 pb-6 sm:pb-overlap">
            <div className="pb-4">
              &nbsp;
            </div>
          </div>
          {error ? (
            <LoadError error={error} retry={() => refetch()} />
          ) : (
            <Loading className="my-4 py-4 text-center" mega />
          )}
        </section>
      </div>
    )

  const info = deliveryInfo(order)

  return (
    <>
      { /* From lg up, the box below shows the same on smaller screens */}
      <UserTopbar>
        <div className="me-4 hidden w-full text-center text-overlap lg:flex">
          <div className="px-4 text-ms">
            <div className="font-medium">Дата оформления</div>
            <div className="text-lg opacity-60">
              <Tooltip side="bottom" content={moment(order.created).format('LLL')}>
                <span>{created}</span>
              </Tooltip>
            </div>
          </div>
          <div className="px-4 text-ms">
            <div className="font-medium">Статус</div>
            <div className="text-lg"><OrderStatusBadge status={order.status} text={order.status_text} /></div>
          </div>
          <div className="px-4 text-ms">
            <div className="font-medium">{order.paid ? "Стоимость заказа" : "Всего к оплате"}</div>
            <div className="text-lg opacity-60">{order.total.toLocaleString('ru')}<small>&nbsp;руб</small></div>
          </div>
        </div>
      </UserTopbar>
      { /* Below lg, in place of the topbar */}
      <div className="mb-6 flex flex-wrap rounded-lg bg-gray-100 px-6 pt-6 pb-1 text-center lg:hidden">
        <div className="px-4 pb-4 text-sm">
          <div className="font-medium">Дата оформления</div>
          <div className="text-lg text-muted">{created}</div>
        </div>
        <div className="px-4 pb-4 text-sm">
          <div className="font-medium">Статус</div>
          <div className="text-lg text-muted"><OrderStatusBadge status={order.status} text={order.status_text} /></div>
        </div>
        <div className="px-4 pb-4 text-sm">
          <div className="font-medium">{order.paid ? "Стоимость заказа" : "Всего к оплате"}</div>
          <div className="text-lg text-muted">{order.total.toLocaleString('ru')}<small>&nbsp;руб</small></div>
        </div>
      </div>

      {/* placed from the cart, and the buyer left the checkout steps before the end */}
      {order.in_checkout && (
        <Alert variant="warning" className="mb-6">
          <div className="mb-2">Оформление заказа не завершено: выберите способ доставки и проверьте заказ.</div>
          <Link className={buttonClass({ variant: 'outline-alert', size: 'sm' })} href={`/checkout/details/?order=${order.id}`}>
            Завершить оформление
          </Link>
        </Alert>
      )}

      <div className="mb-6 rounded-lg bg-gray-100 px-6 pt-6 pb-2">
        <div className="grid gap-x-7.5 sm:grid-cols-2">
          <div>
            <h4 className={infoTitleClass}>Информация о доставке:</h4>
            <ul className={infoListClass}>
              {order.delivery_price > 0 && (
                <li>
                  <span className="text-muted">Стоимость доставки:</span>
                  {" "}{order.delivery_price}<small>&nbsp;руб</small>
                </li>
              )}
              <Destination order={order} />
              {order.delivery === DELIVERY_YANDEX && order.status === STATUS_DELIVERED_STORE && (
                <li>Заказ передан в службу доставки</li>
              )}
              {order.delivery_tracking_number && !UNTRACKED.includes(order.delivery) && (
                <li>
                  <span className="text-muted">Трек-код:</span>
                  {" "}{order.delivery_tracking_number}
                </li>
              )}
              {info && (
                <li className="whitespace-pre-line">{info}</li>
              )}
              {order.delivery_dispatch_date && (
                <li>
                  <span className="text-muted">Дата отправки:</span>
                  {" "}{moment(order.delivery_dispatch_date).format('D MMMM')}
                </li>
              )}
              {order.delivery_handing_date && (
                (order.delivery === DELIVERY_COURIER || order.delivery === DELIVERY_CONSULTANT) ? (
                  <li>
                    <span className="text-muted">Дата доставки:</span>
                    {" "}{moment(order.delivery_handing_date).format('D MMMM')}
                    {order.delivery_time_from && <> с {moment(order.delivery_time_from, moment.HTML5_FMT.TIME_SECONDS).format('HH:mm')}</>}
                    {order.delivery_time_till && <> до {moment(order.delivery_time_till, moment.HTML5_FMT.TIME_SECONDS).format('HH:mm')}</>}
                  </li>
                ) : order.delivery === DELIVERY_SELF ? (
                  <li>
                    <span className="text-muted">Дата получения:</span>
                    {" "}{moment(order.delivery_handing_date).format('D MMMM')}
                    {order.delivery_time_from && <> после {moment(order.delivery_time_from, moment.HTML5_FMT.TIME_SECONDS).format('HH:mm')}</>}
                  </li>
                ) : (
                  <li>
                    <span className="text-muted">Расчётная дата получения:</span>
                    {" "}{moment(order.delivery_handing_date).format('D MMMM')}
                  </li>
                )
              )}
            </ul>
          </div>
          <div>
            <h4 className={infoTitleClass}>Оплата заказа:</h4>
            {/* An order can be paid once it is collected: online when the backend's payable says so, a transfer by its bill as well */}
            <ul className={infoListClass}>
              {order.payment === PAYMENT_UNKNOWN ? (
                <li>Способ оплаты уточняется</li>
              ) : (
                <>
                  <li><span className="text-muted">Способ оплаты:</span> {order.payment_text}</li>
                  {order.paid ? (
                    <>
                      <li><span className="text-muted">Статус:</span> оплачен</li>
                      <OrderReceiptItem order={order} />
                    </>
                  ) : (
                    <>
                      {order.status === STATUS_COLLECTED && order.payment === PAYMENT_TRANSFER && (
                        <li>
                          {/* The backend renders the bill, an HTML page to print, through the API proxy */}
                          <a href={`/api/v0/orders/${order.id}/bill/`} target="_blank">
                            <IconPaperclip size={14} stroke={1.5} className="me-1" />Скачать счёт для оплаты в любом банке
                          </a>
                        </li>
                      )}
                      {/* The backend decides whether the order can be paid online, a bank transfer by card too */}
                      {order.payable && (
                        <li className="pt-2">
                          <OrderPaymentButton orderId={order.id} />
                        </li>
                      )}
                      {/* Collected, and still it can't be paid online, as without a seller that takes online payments: the
                          backend tells the managers, but the customer may know first */}
                      {!order.payable && order.status === STATUS_COLLECTED && order.total > 0 &&
                        (order.payment === PAYMENT_CARD || order.payment === PAYMENT_CREDIT) && (
                        <li>
                          <Alert variant="accent" icon={<IconAlertCircle size={18} stroke={1.5} />} className="mt-4 mb-4">
                            <div className="mb-2">Оплатить этот заказ онлайн пока нельзя.</div>
                            <div>Пожалуйста, свяжитесь с нами, чтобы оплатить его.</div>
                          </Alert>
                        </li>
                      )}
                      {/* The customer is told of the collection of card and transfer orders, not of credit ones */}
                      {BEFORE_COLLECTION.includes(order.status) &&
                        (order.payment === PAYMENT_CARD || order.payment === PAYMENT_CREDIT || order.payment === PAYMENT_TRANSFER) && (
                        <li>
                          <Alert variant="accent" icon={<IconAlertCircle size={18} stroke={1.5} />} className="mt-4 mb-4">
                            <div className="mb-2">Возможность оплатить заказ онлайн или распечатать счёт
                              появится тут после согласования и завершения комплектования заказа.</div>
                            <div>
                              {order.payment !== PAYMENT_CREDIT && 'Вы получите сообщение об этом. '}
                              Пожалуйста, посетите эту страницу позже.
                            </div>
                          </Alert>
                        </li>
                      )}
                    </>
                  )}
                </>
              )}
            </ul>
          </div>
          {order.is_firm && (
            <div>
              <h4 className={infoTitleClass}>Получатель:</h4>
              <ul className={infoListClass}>
                <li><span className="text-muted">Название организации:</span> {order.firm_name}</li>
                <li><span className="text-muted">Юридический адрес:</span> {order.firm_address}</li>
                <li><span className="text-muted">Сведения об организации:</span> {order.firm_details}</li>
                <li><span className="text-muted">Контактное лицо:</span> {order.name}</li>
                <li><span className="text-muted">Телефон:</span>&nbsp;{formatPhone(order.phone)}</li>
              </ul>
            </div>
          )}
        </div>
      </div>
      {/* by index: a product may be in the order twice, given as a gift and bought */}
      {order.items.map((item, index) => (
        <div className={`pb-4 sm:flex sm:justify-between sm:pb-2 ${index === 0 ? "mb-4" : "my-4"} ${index < order.items.length - 1 ? "border-b" : ""}`} key={index}>
          <div className="text-center sm:flex sm:text-start">
            <ProductLink className="relative mx-auto inline-block size-40 shrink-0" code={item.product.code}>
              {item.product.image ? (
                <SizedImage image={item.product.image} sizes="10rem" alt={productImageAlt(item.product)} />
              ) : (
                <NoImage size={160} />
              )}
            </ProductLink>
            <div className="pt-2 sm:ps-6">
              <h3 className="mb-2 text-base leading-[1.2] font-medium">
                <ProductLink className="text-heading hover:text-primary" code={item.product.code}>
                  {item.product.title}
                </ProductLink>
              </h3>
              {item.product.partnumber && (
                <div className="text-sm">
                  <span className="me-2 text-muted">Артикул:</span>{item.product.partnumber}
                </div>
              )}
              {item.product.article && (
                <div className="text-sm">
                  <span className="me-2 text-muted">Код товара:</span>{item.product.article}
                </div>
              )}
              <div className="text-sm">
                <span className="me-2 text-muted">Цена:</span>{item.product_price.toLocaleString('ru')}<small>&nbsp;руб</small>
              </div>
              {item.discount > 0 && (
                <div className="text-sm">
                  <span className="me-2 text-muted">Скидка:</span>{item.discount_text}
                </div>
              )}
              <div className="pt-2 text-lg text-accent">{item.price.toLocaleString('ru')}<small>&nbsp;руб</small></div>
            </div>
          </div>
          <div className="mx-auto max-w-36 pt-2 text-center sm:mx-0 sm:ps-4">
            <div className="mb-2 text-muted">Количество:</div>
            {item.quantity}
          </div>
        </div>
      ))}
      {site.phone && [STATUS_NEW, STATUS_ACCEPTED, STATUS_COLLECTING, STATUS_FROZEN, STATUS_COLLECTED].includes(order.status) && (
        <Alert variant="info" icon={<IconBell size={18} stroke={1.5} />} className="mt-12 mb-4">
          Если Вы хотите внести изменения в заказ, позвоните по телефону{" "}
          <a className="whitespace-nowrap" href={"tel:" + site.phone}>{formatPhone(site.phone)}</a>
        </Alert>
      )}
    </>
  )
}
