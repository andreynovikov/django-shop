'use client'

import { SubmitEvent, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { IconArrowLeft, IconArrowRight } from '@tabler/icons-react'

import { buttonClass } from '@/components/ui/button'
import { Alert } from '@/components/ui/alert'
import { checkClass, checkInputClass, checkLabelClass, feedbackClass, labelClass, selectClass } from '@/components/ui/form'
import { LoadError } from '@/components/load-error'
import { ButtonLoading, Loading } from '@/components/loading'
import { DELIVERY_CDEK, DELIVERY_SELF } from '@/components/order/status-badge'

import { fieldErrors, formErrors } from '@/lib/errors'
import { orderKeys, chooseDelivery, loadDeliveryOptions } from '@/lib/queries'
import { DeliveryChoice, DeliveryOption, Order, StoreInfo } from '@/lib/types'

import { CdekChoice, cdekPlace, CdekPointsMap, CdekState, initialCdekState } from './cdek'
import { chosenPrice, useCdekQuotes } from './cdek-prices'
import { CheckoutFrame } from './frame'
import { checkoutPath, useCheckoutOrder } from './order'

const CHOICE_FIELDS = ['delivery', 'store', 'mode', 'city_code', 'point_code', 'tariff_code', 'payment']

// The store to pick the order up at, by its city
function StoreChoice({ stores, value, onChange, errors }: {
  stores: StoreInfo[],
  value: number | undefined,
  onChange: (store: number) => void,
  errors?: string[],
}) {
  // in their order, which is by the city (pickup_stores() in django-shop)
  const cities: [string, StoreInfo[]][] = []
  for (const store of stores) {
    const last = cities.at(-1)
    if (last?.[0] === store.city.name)
      last[1].push(store)
    else
      cities.push([store.city.name, [store]])
  }
  const store = stores.find(store => store.id === value)

  return (
    <div className="mt-4">
      <label className={labelClass} htmlFor="checkout-store-select">Магазин:</label>
      <select className={selectClass({ invalid: errors !== undefined })} id="checkout-store-select" value={value ?? ''}
        onChange={(e) => onChange(Number(e.target.value))}>
        <option value="" disabled>Выберите магазин</option>
        {cities.map(([city, stores]) => (
          <optgroup key={city} label={city}>
            {stores.map(store => <option key={store.id} value={store.id}>{store.address}</option>)}
          </optgroup>
        ))}
      </select>
      {errors?.map((message, index) => <div className={feedbackClass} key={index}>{message}</div>)}
      {store && (
        <div className="mt-2 text-sm text-muted">
          {store.city.name}, {store.address}{store.address2 && <>, {store.address2}</>}
          {store.hours && <><br />Часы работы: {store.hours}</>}
          {store.phone && <><br />Телефон: {store.phone}</>}
        </div>
      )}
    </div>
  )
}

function ShippingForm({ order, options, map }: { order: Order, options: DeliveryOption[], map?: CdekPointsMap }) {
  const router = useRouter()
  const queryClient = useQueryClient()

  // the order's choice, while the site still offers it
  const [delivery, setDelivery] = useState(options.some(option => option.delivery === order.delivery) ? order.delivery : undefined)
  const [store, setStore] = useState(order.store?.id)
  const [cdek, setCdek] = useState<CdekState>(() => initialCdekState(order))
  const notice = options.find(option => option.cdek)?.notice ?? ''
  const quotes = useCdekQuotes(order, delivery === DELIVERY_CDEK && !notice ? cdekPlace(cdek) : null)

  const mutation = useMutation({
    mutationFn: (choice: DeliveryChoice) => chooseDelivery(order.id, choice),
    onSuccess: (data) => {
      queryClient.setQueryData(orderKeys.detail(order.id), data)
      router.push(checkoutPath('review', order.id))
    },
    meta: { inlineError: true },
  })
  const errors = fieldErrors(mutation.error)

  const handleSubmit = (e: SubmitEvent<HTMLFormElement>) => {
    e.preventDefault()
    e.stopPropagation()
    if (delivery === undefined)
      return
    const choice: DeliveryChoice = { delivery }
    if (delivery === DELIVERY_SELF && store !== undefined)
      choice.store = store
    if (delivery === DELIVERY_CDEK) {
      choice.mode = cdek.mode
      if (cdek.city !== null)
        choice.city_code = cdek.city.code
      if (cdek.mode !== 'door' && cdek.point)
        choice.point_code = cdek.point
      // without a price the managers agree on it; a payment not chosen yet gets the backend's message
      const price = chosenPrice(quotes.data?.tariffs, cdek)
      if (price !== null) {
        choice.tariff_code = price.tariff.tariff_code
        choice.payment = price.payment
      }
    }
    mutation.mutate(choice)
  }

  return (
    <form onSubmit={handleSubmit}>
      <fieldset>
        <legend className="mb-4 text-h6">Способ доставки</legend>
        {options.map(option => {
          const checked = option.delivery === delivery
          return (
            <div key={option.delivery} className={`mb-3 rounded-lg border p-4 ${checked ? 'border-primary' : 'border-gray-300'}`}>
              <div className={checkClass()}>
                <input type="radio" name="delivery" className={checkInputClass()} value={option.delivery} checked={checked}
                  id={`delivery-${option.delivery}`} onChange={() => setDelivery(option.delivery)}
                  aria-describedby={option.description ? `delivery-${option.delivery}-text` : undefined} />
                <label className={`${checkLabelClass} cursor-pointer font-medium`} htmlFor={`delivery-${option.delivery}`}>{option.title}</label>
                {option.description && <div className="text-sm text-muted" id={`delivery-${option.delivery}-text`}>{option.description}</div>}
              </div>
              {checked && option.delivery === DELIVERY_SELF && (
                <StoreChoice stores={option.stores ?? []} value={store} onChange={setStore} errors={errors.store} />
              )}
              {checked && option.cdek && (
                <CdekChoice order={order} notice={notice} quotes={quotes} value={cdek} onChange={setCdek} errors={errors} map={map} />
              )}
            </div>
          )
        })}
        {errors.delivery?.map((message, index) => <div className={feedbackClass} key={index}>{message}</div>)}
      </fieldset>
      {formErrors(mutation.error, CHOICE_FIELDS).map((message, index) => (
        <Alert variant="danger" className="mt-4 text-sm" key={index}>{message}</Alert>
      ))}
      <div className="flex flex-wrap justify-between gap-3 pt-6">
        <Link className={buttonClass({ variant: 'outline-primary', size: 'lg' })} href={checkoutPath('details', order.id)}>
          <IconArrowLeft size={18} stroke={1.5} className="me-2 size-[1.125rem] self-center" />Назад
        </Link>
        <button type="submit" className={buttonClass({ size: 'lg' })} disabled={delivery === undefined || quotes.isLoading || mutation.isPending}>
          Проверить заказ<IconArrowRight size={18} stroke={1.5} className="ms-2 size-[1.125rem] self-center" />
          {mutation.isPending && <ButtonLoading />}
        </button>
      </div>
    </form>
  )
}

function ShippingOptions({ order, map }: { order: Order, map?: CdekPointsMap }) {
  const { data: options, error, refetch } = useQuery({
    queryKey: orderKeys.delivery(order.id),
    queryFn: () => loadDeliveryOptions(order.id),
  })

  if (options !== undefined)
    return options.length > 0 ? (
      <ShippingForm order={order} options={options} map={map} />
    ) : (
      <>
        <p>Способ доставки согласует менеджер.</p>
        <div className="text-end">
          <Link className={buttonClass({ size: 'lg' })} href={checkoutPath('review', order.id)}>Проверить заказ</Link>
        </div>
      </>
    )
  if (error)
    return <LoadError error={error} retry={() => refetch()} />
  return <Loading className="my-4 py-4 text-center" />
}

// The second step: the way of delivery among the site's, with the store of pickup, or where CDEK brings the order, what
// that costs and how the order is paid; the managers agree on the prices of the other ways. A storefront with maps passes one for CDEK's points.
export function CheckoutShipping({ map }: { map?: CdekPointsMap }) {
  const { order, error, refetch } = useCheckoutOrder('shipping')

  return (
    <CheckoutFrame step="shipping" order={order} error={error} retry={() => refetch()}>
      {(order) => <ShippingOptions order={order} map={map} />}
    </CheckoutFrame>
  )
}
