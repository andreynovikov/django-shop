'use client'

import { useQuery } from '@tanstack/react-query'

import { Alert } from '@/components/ui/alert'
import { checkClass, checkInputClass, checkLabelClass, feedbackClass, formTextClass, labelClass } from '@/components/ui/form'
import { LoadError } from '@/components/load-error'
import { Spinner } from '@/components/loading'
import { PAYMENT_CARD, PAYMENT_COD } from '@/components/order/status-badge'

import { FieldErrors, isTransient } from '@/lib/errors'
import { orderKeys, loadCdekQuotes } from '@/lib/queries'
import { CdekPlace, CdekTariff, Order } from '@/lib/types'

import { daysText, priceText } from './price'

const PAYMENTS = [
  {
    payment: PAYMENT_CARD, price: 'price_card', label: 'Банковской картой на сайте',
    text: 'Когда менеджер подтвердит заказ, мы сообщим Вам, что его можно оплатить',
  },
  { payment: PAYMENT_COD, price: 'price_cod', label: 'При получении', text: 'За товар и доставку Вы заплатите СДЭК' },
] as const

// The prices of CDEK's delivery to the place, null until the buyer has chosen it, or while only a manager can price
// the order
export function useCdekQuotes(order: Order, place: CdekPlace | null) {
  return useQuery({
    queryKey: orderKeys.cdekQuotes(order.id, place),
    queryFn: () => loadCdekQuotes(order.id, place!),
    enabled: place !== null,
    staleTime: 10 * 60 * 1000,
    // the buyer may go on without a price, so CDEK isn't waited for long
    retry: (failureCount, error) => failureCount < 1 && isTransient(error),
  })
}

export type CdekQuotesQuery = ReturnType<typeof useCdekQuotes>

// What of the prices is chosen: the cheapest tariff unless the buyer chose another, and the only payment there is
export function chosenPrice(tariffs: CdekTariff[] | undefined, chosen: { tariff: number | null, payment: number | null }) {
  if (tariffs === undefined || tariffs.length === 0)
    return null
  const tariff = tariffs.find(tariff => tariff.tariff_code === chosen.tariff) ?? tariffs[0]
  const payments = PAYMENTS.filter(({ price }) => tariff[price] !== null)
  const payment = payments.length === 1 ? payments[0] : payments.find(({ payment }) => payment === chosen.payment)
  return { tariff, payments, payment: payment?.payment }
}

// The price of the tariff: by the payment when it makes a difference
function tariffPrice({ price_card, price_cod }: CdekTariff) {
  if (price_card !== null && price_cod !== null && price_card !== price_cod)
    return `${priceText(price_card)} при оплате картой, ${priceText(price_cod)} при оплате при получении`
  return priceText(price_card ?? price_cod ?? 0)
}

function Feedback({ messages }: { messages?: string[] }) {
  return messages?.map((message, index) => <div className={feedbackClass} key={index}>{message}</div>)
}

// The delivery's price and time, among two when the fastest isn't the cheapest, and the payment. Without prices, what a
// manager will do instead.
export function CdekPrices({ quotes, value, onChange, errors }: {
  quotes: CdekQuotesQuery,
  value: { tariff: number | null, payment: number | null },
  onChange: (value: { tariff?: number, payment?: number }) => void,
  errors: FieldErrors,
}) {
  if (quotes.data === undefined) {
    if (quotes.error)
      return (
        <div className="mt-4 text-sm">
          <LoadError error={quotes.error} retry={() => quotes.refetch()} />
          <p className="mt-3 mb-0">Вы можете продолжить оформление: стоимость доставки сообщит менеджер.</p>
        </div>
      )
    return (
      <div className="mt-4 text-sm text-muted" role="status">
        <Spinner size="sm" className="me-2" />Узнаём стоимость доставки
      </div>
    )
  }

  const { tariffs, notice } = quotes.data
  const chosen = chosenPrice(tariffs, value)
  if (chosen === null)
    return <Alert variant="info" className="mt-4 text-sm">{notice}</Alert>

  return (
    <div className="mt-5 grid gap-5 sm:grid-cols-2">
      <div role={tariffs.length > 1 ? 'radiogroup' : undefined} aria-labelledby="cdek-tariffs-label">
        <div className={labelClass} id="cdek-tariffs-label">Стоимость и срок доставки:</div>
        {tariffs.length > 1 ? tariffs.map(tariff => (
          <label key={tariff.tariff_code} className={`mb-2 ${checkClass()}`}>
            <input type="radio" name="cdek-tariff" className={checkInputClass()} value={tariff.tariff_code}
              checked={tariff === chosen.tariff} onChange={() => onChange({ tariff: tariff.tariff_code })} />
            <span className={checkLabelClass}>{tariffPrice(tariff)}, {daysText(tariff)}</span>
          </label>
        )) : (
          <p className="mb-0 text-sm first-letter:uppercase">{tariffPrice(tariffs[0])}, {daysText(tariffs[0])}</p>
        )}
        <Feedback messages={errors.tariff_code} />
      </div>
      <div role="radiogroup" aria-labelledby="cdek-payments-label">
        <div className={labelClass} id="cdek-payments-label">Оплата заказа:</div>
        {chosen.payments.map(({ payment, label, text }) => (
          <label key={payment} className={`mb-2 ${checkClass()}`}>
            <input type="radio" name="cdek-payment" className={checkInputClass()} value={payment}
              checked={payment === chosen.payment} onChange={() => onChange({ payment })} />
            <span className={checkLabelClass}>{label}</span>
            <span className={`${formTextClass} mt-0`}>{text}</span>
          </label>
        ))}
        <Feedback messages={errors.payment} />
      </div>
    </div>
  )
}
