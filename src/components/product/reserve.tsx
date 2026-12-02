'use client'

import { SubmitEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import moment from 'moment'

import { Dialog } from '@base-ui/react/dialog'
import { IconCalendarCheck, IconCircleCheck, IconMinus, IconPlus } from '@tabler/icons-react'

import { ButtonLoading } from '@/components/loading'
import ReserveCalendar, { moscowToday } from '@/components/product/reserve-calendar'
import { buttonClass } from '@/components/ui/button'
import { checkClass, checkInputClass, checkLabelClass, feedbackClass, inputClass, labelClass } from '@/components/ui/form'
import { Modal, ModalBody, ModalHeader } from '@/components/ui/modal'

import { isValidPhone, usePhoneInput } from '@/lib/phone-input'
import { createReservation, HttpError, loadReserveAvailability, normalizePhone, orderKeys, productKeys } from '@/lib/queries'
import { Order, ReserveAvailability } from '@/lib/types'

type FieldErrors = Record<string, string[]>

// Fields shown under their controls; the others (store, product, non_field_errors, detail) above the button
const FORM_FIELDS = ['quantity', 'name', 'phone', 'date']
const PHONE_FORMAT = 'Укажите мобильный номер в формате +7 (999) 111-22-33'

async function getErrors(error: unknown): Promise<FieldErrors> {
  if (error instanceof HttpError) {
    if (error.response.headers.get('content-type')?.toLowerCase().includes('application/json')) {
      const errors = await error.response.json()
      if (typeof errors?.detail === 'string')  // 403: not logged in or not an assistant any more
        return { non_field_errors: [errors.detail] }
      return errors as FieldErrors
    }
    return { non_field_errors: [`Ошибка сервера: ${error.status} ${error.statusText}`] }
  }
  return { non_field_errors: [error instanceof Error ? error.message : 'Неизвестная ошибка'] }
}

// A store assistant reserves the product at their store for a customer: the button, what their store has under it,
// and the dialog with the form. Rendered only for an assistant, see ProductReserveWrapper.
export default function ProductReserve({ id, isSet }: { id: number, isSet: boolean }) {
  const [show, setShow] = useState(false)

  const { data: stores, isSuccess, isError } = useQuery({
    queryKey: orderKeys.reserve(id),
    queryFn: () => loadReserveAvailability(id),
    enabled: !isSet,  // the backend refuses sets
  })

  const available = stores?.filter((row) => row.available > 0) ?? []

  let note
  if (isSet)
    note = 'Зарезервировать комплект невозможно'
  else if (isError)
    note = 'Не удалось узнать наличие в вашем магазине'
  else if (isSuccess && stores.length === 0)
    note = 'Ваш магазин не связан со складом'

  return (
    <>
      <button type="button" className={buttonClass({ variant: 'amaranth', size: 'sm', block: true })}
        onClick={() => setShow(true)} disabled={available.length === 0}>
        <IconCalendarCheck size={20} stroke={1.5} className="me-2" />Зарезервировать
      </button>
      <div className="mt-1.5 text-center text-sm text-amaranth" aria-live="polite">
        {note}
        {isSuccess && stores.map((row) => (
          <StockLine key={row.store.id} row={row} several={stores.length > 1} />
        ))}
      </div>
      <Modal show={show} onHide={() => setShow(false)} dismissible={false}>
        <ModalHeader>
          <Dialog.Title className="text-h5 font-medium text-heading">Резерв товара</Dialog.Title>
        </ModalHeader>
        <ModalBody>
          <ReserveForm id={id} stores={available} />
        </ModalBody>
      </Modal>
    </>
  )
}

// What one of the assistant's stores has, by its address only when there are several: an assistant works in one city
function StockLine({ row, several }: { row: ReserveAvailability, several: boolean }) {
  const store = several ? `магазине ${row.store.address}` : 'вашем магазине'
  if (row.available <= 0)
    return <div>Нет в наличии в {store}</div>
  return <div>В наличии в {store}: <b>{row.available} шт.</b></div>
}

// Mounted while the dialog is open, so that it starts afresh each time
function ReserveForm({ id, stores }: { id: number, stores: ReserveAvailability[] }) {
  const [storeId, setStoreId] = useState(stores[0]?.store.id)
  const [quantity, setQuantity] = useState(1)
  const [date, setDate] = useState(moscowToday)
  const [errors, setErrors] = useState<FieldErrors>({})
  const [order, setOrder] = useState<Order>()

  const phoneRef = usePhoneInput()
  const queryClient = useQueryClient()

  const max = stores.find((row) => row.store.id === storeId)?.available ?? 0
  const clamp = (value: number) => Math.max(1, Math.min(max, Number.isFinite(value) ? Math.trunc(value) : 1))

  const { mutate: reserve, isPending } = useMutation({
    mutationFn: createReservation,
    onSuccess: (order) => {
      setOrder(order)
      queryClient.invalidateQueries({ queryKey: orderKeys.reserve(id) })
      queryClient.invalidateQueries({ queryKey: productKeys.stock(id) })
    },
    onError: async (error) => {
      setErrors(await getErrors(error))
    },
  })

  const clearError = (field: string) => {
    if (field in errors) {
      const { [field]: _, ...rest } = errors  // eslint-disable-line @typescript-eslint/no-unused-vars
      setErrors(rest)
    }
  }

  const handleSubmit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const name = String(data.get('name') ?? '').trim()
    const phone = String(data.get('phone') ?? '')
    const found: FieldErrors = {}
    if (!name)
      found.name = ['Укажите имя покупателя']
    if (!isValidPhone(phone))
      found.phone = [PHONE_FORMAT]
    if (!date)
      found.date = ['Выберите дату получения']
    setErrors(found)
    if (Object.keys(found).length > 0)
      return
    reserve({
      product: id,
      quantity,
      name,
      phone: normalizePhone(phone),
      date,
      ...(stores.length > 1 && { store: storeId }),
    })
  }

  if (order) {
    const store = order.store ?? stores.find((row) => row.store.id === storeId)?.store
    return (
      <div className="text-center">
        <IconCircleCheck size={48} stroke={1.5} className="mx-auto mb-3 text-success" />
        <p className="mb-2 text-lg">Заказ <b>№{order.id}</b> зарезервирован</p>
        {order.delivery_handing_date && (
          <p className="mb-2">Дата получения: <b>{moment(order.delivery_handing_date).format('D MMMM YYYY')}</b></p>
        )}
        {store && <p className="mb-2 text-sm text-muted">{store.address}</p>}
        <p className="mb-5 text-sm text-muted">Покупатель получит смс о том, что заказ готов к получению в магазине.</p>
        <Dialog.Close className={buttonClass({ variant: 'secondary' })}>Закрыть</Dialog.Close>
      </div>
    )
  }

  const general = Object.entries(errors).filter(([field]) => !FORM_FIELDS.includes(field)).flatMap(([, messages]) => messages)

  return (
    <form onSubmit={handleSubmit} noValidate>
      {stores.length > 1 && (
        <fieldset className="mb-4">
          <legend className={labelClass}>Магазин</legend>
          {stores.map((row) => (
            <div className={checkClass()} key={row.store.id}>
              <input type="radio" name="store" className={checkInputClass()} id={`reserve-store-${row.store.id}`}
                checked={row.store.id === storeId}
                onChange={() => {
                  setStoreId(row.store.id)
                  setQuantity((quantity) => Math.max(1, Math.min(row.available, quantity)))
                }} />
              <label className={checkLabelClass} htmlFor={`reserve-store-${row.store.id}`}>
                {row.store.address} <span className="text-muted">({row.available} шт.)</span>
              </label>
            </div>
          ))}
        </fieldset>
      )}

      <div className="mb-4">
        <label className={labelClass} htmlFor="reserve-quantity">Количество</label>
        <div className="flex items-stretch gap-2">
          <button type="button" className={buttonClass({ variant: 'outline-secondary', size: 'icon' })}
            onClick={() => setQuantity(clamp(quantity - 1))} disabled={quantity <= 1} aria-label="Убрать одну штуку">
            <IconMinus size={18} stroke={1.5} />
          </button>
          <input type="number" inputMode="numeric" id="reserve-quantity" name="quantity" min={1} max={max}
            className={`${inputClass({ full: false, invalid: 'quantity' in errors })} w-20 text-center`}
            value={quantity}
            onFocus={(event) => event.target.select()}
            onChange={(event) => {
              setQuantity(clamp(parseInt(event.target.value)))
              clearError('quantity')
            }} />
          <button type="button" className={buttonClass({ variant: 'outline-secondary', size: 'icon' })}
            onClick={() => setQuantity(clamp(quantity + 1))} disabled={quantity >= max} aria-label="Добавить ещё одну">
            <IconPlus size={18} stroke={1.5} />
          </button>
          <span className="ms-1 self-center text-sm text-muted">из {max} шт.</span>
        </div>
        {errors.quantity?.map((message) => <div className={feedbackClass} key={message}>{message}</div>)}
      </div>

      <div className="mb-4">
        <label className={labelClass} htmlFor="reserve-name">Имя покупателя</label>
        <input type="text" id="reserve-name" name="name" maxLength={100} autoComplete="off" required
          className={inputClass({ invalid: 'name' in errors })}
          onChange={() => clearError('name')} />
        {errors.name?.map((message) => <div className={feedbackClass} key={message}>{message}</div>)}
      </div>

      <div className="mb-4">
        <label className={labelClass} htmlFor="reserve-phone">Телефон покупателя</label>
        <input type="tel" id="reserve-phone" name="phone" ref={phoneRef} autoComplete="off" required
          placeholder="+7 (999) 111-22-33"
          className={inputClass({ invalid: 'phone' in errors })}
          onInput={() => clearError('phone')} />
        {errors.phone?.map((message) => <div className={feedbackClass} key={message}>{message}</div>)}
      </div>

      <div className="mb-5">
        <div className={labelClass} aria-hidden="true">Дата получения</div>
        <ReserveCalendar id="reserve-date" value={date} invalid={'date' in errors}
          onChange={(value) => {
            setDate(value)
            clearError('date')
          }} />
        {errors.date?.map((message) => <div className={feedbackClass} key={message}>{message}</div>)}
      </div>

      {general.map((message) => (
        <div className="mb-3 text-sm text-danger" role="alert" key={message}>{message}</div>
      ))}

      <button type="submit" className={buttonClass({ variant: 'amaranth', block: true, shadow: true })} disabled={isPending || max === 0}>
        <IconCalendarCheck size={18} stroke={1.5} className="me-2" />Зарезервировать
        {isPending && <ButtonLoading />}
      </button>
    </form>
  )
}
