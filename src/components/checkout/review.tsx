'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { IconArrowLeft, IconCheck } from '@tabler/icons-react'

import { buttonClass } from '@/components/ui/button'
import { Alert } from '@/components/ui/alert'
import { ButtonLoading } from '@/components/loading'
import { DELIVERY_CDEK, DELIVERY_SELF, DELIVERY_UNKNOWN, PAYMENT_COD } from '@/components/order/status-badge'

import { fieldErrors, formErrors } from '@/lib/errors'
import { formatPhone } from '@/lib/format'
import { orderKeys, completeCheckout, loadDeliveryOptions } from '@/lib/queries'
import { Order } from '@/lib/types'

import { CheckoutFrame } from './frame'
import { CheckoutStep, checkoutPath, useCheckoutOrder } from './order'
import { daysText, pricedDelivery, priceText } from './price'

// What the completion may lack, and the step that gives it
const MISSING: Record<string, CheckoutStep> = { name: 'details', city: 'details', address: 'details', delivery: 'shipping' }

const blockTitleClass = 'mb-2 text-h6'
const blockClass = 'mb-6 rounded-lg bg-gray-100 px-6 py-5 text-sm'

function ChangeLink({ order, step }: { order: Order, step: CheckoutStep }) {
  return <Link className="ms-3 text-sm font-normal" href={checkoutPath(step, order.id)}>Изменить</Link>
}

function Delivery({ order }: { order: Order }) {
  const { data: options } = useQuery({
    queryKey: orderKeys.delivery(order.id),
    queryFn: () => loadDeliveryOptions(order.id),
  })
  const title = options?.find(option => option.delivery === order.delivery)?.title
  const shipment = order.shipment
  const place = [order.postcode, order.city, order.address].filter(Boolean).join(', ')

  if (order.delivery === DELIVERY_UNKNOWN)
    return <p className="mb-0">Способ доставки согласует менеджер.</p>
  return (
    <>
      {title && <p className="mb-1 font-medium">{title}</p>}
      {order.delivery === DELIVERY_SELF && order.store ? (
        <p className="mb-0">
          Магазин: {order.store.city.name}, {order.store.address}
          {order.store.hours && <><br />Часы работы: {order.store.hours}</>}
        </p>
      ) : order.delivery === DELIVERY_CDEK && shipment?.mode ? (
        <p className="mb-0">
          {shipment.mode === 'door' ? (
            <>До двери: {shipment.city}, {order.address}</>
          ) : (
            <>{shipment.mode === 'office' ? 'Пункт выдачи' : 'Постамат'}: {shipment.point_address}</>
          )}
        </p>
      ) : (
        place && <p className="mb-0">Адрес: {place}</p>
      )}
    </>
  )
}

function ReviewBody({ order }: { order: Order }) {
  const router = useRouter()
  const queryClient = useQueryClient()

  const mutation = useMutation({
    mutationFn: () => completeCheckout(order.id),
    onSuccess: (data) => {
      queryClient.setQueryData(orderKeys.detail(order.id), data)
      queryClient.invalidateQueries({ queryKey: orderKeys.lists() })
      router.push(checkoutPath('complete', order.id))
    },
    meta: { inlineError: true },
  })
  const errors = fieldErrors(mutation.error)
  const priced = pricedDelivery(order)

  return (
    <>
      <div className={blockClass}>
        <h2 className={blockTitleClass}>Получатель<ChangeLink order={order} step="details" /></h2>
        <p className="mb-0">
          {order.name || <span className="text-muted">Имя не указано</span>}
          <br />{formatPhone(order.phone)}
          {order.email && <><br />{order.email}</>}
        </p>
      </div>
      <div className={blockClass}>
        <h2 className={blockTitleClass}>Доставка<ChangeLink order={order} step="shipping" /></h2>
        <Delivery order={order} />
        {priced && <p className="mt-1 mb-0">Стоимость и срок: {priceText(priced.price)}, {daysText(priced)}</p>}
      </div>
      {priced && (
        <div className={blockClass}>
          <h2 className={blockTitleClass}>Оплата<ChangeLink order={order} step="shipping" /></h2>
          <p className="mb-0">
            {order.payment === PAYMENT_COD ? (
              'При получении'
            ) : (
              'Банковской картой на сайте, когда менеджер подтвердит заказ: мы сообщим Вам об этом'
            )}
          </p>
        </div>
      )}
      {order.comment && (
        <div className={blockClass}>
          <h2 className={blockTitleClass}>Комментарий<ChangeLink order={order} step="details" /></h2>
          <p className="mb-0 whitespace-pre-line">{order.comment}</p>
        </div>
      )}
      <p className="mb-4 text-sm text-muted">
        {priced ? (
          'Менеджер проверит заказ и свяжется с Вами, если понадобится что-то уточнить.'
        ) : (
          'Стоимость доставки, способ оплаты и время доставки согласует менеджер, он свяжется с Вами после оформления.'
        )}
      </p>
      {Object.entries(MISSING).flatMap(([field, step]) => (errors[field] ?? []).map((message, index) => (
        <Alert variant="danger" className="mb-4 text-sm" key={`${field}-${index}`}>
          {message}. <Link href={checkoutPath(step, order.id)}>Исправить</Link>
        </Alert>
      )))}
      {formErrors(mutation.error, Object.keys(MISSING)).map((message, index) => (
        <Alert variant="danger" className="mb-4 text-sm" key={index}>{message}</Alert>
      ))}
      <div className="flex flex-wrap justify-between gap-3 pt-2">
        <Link className={buttonClass({ variant: 'outline-primary', size: 'lg' })} href={checkoutPath('shipping', order.id)}>
          <IconArrowLeft size={18} stroke={1.5} className="me-2 size-[1.125rem] self-center" />Назад
        </Link>
        <button type="button" className={buttonClass({ size: 'lg' })} disabled={mutation.isPending} onClick={() => mutation.mutate()}>
          <IconCheck size={18} stroke={1.5} className="me-2 size-[1.125rem] self-center" />Завершить оформление
          {mutation.isPending && <ButtonLoading />}
        </button>
      </div>
    </>
  )
}

// The third step: what the order has, with links to change it, and the button that completes the checkout
export function CheckoutReview() {
  const { order, error, refetch } = useCheckoutOrder('review')

  return (
    <CheckoutFrame step="review" order={order} error={error} retry={() => refetch()}>
      {(order) => <ReviewBody order={order} />}
    </CheckoutFrame>
  )
}
