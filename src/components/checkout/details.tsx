'use client'

import { SubmitEvent, useEffect } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { IconArrowRight } from '@tabler/icons-react'

import { buttonClass } from '@/components/ui/button'
import { Alert } from '@/components/ui/alert'
import { feedbackClass, formTextClass, inputClass, labelClass } from '@/components/ui/form'
import { ButtonLoading } from '@/components/loading'

import { fieldErrors, formErrors } from '@/lib/errors'
import { basketKeys, orderKeys, userKeys, updateOrder, FormDataJson } from '@/lib/queries'
import { Order, User } from '@/lib/types'

import { CheckoutFrame } from './frame'
import { checkoutPath, useCheckoutOrder } from './order'

// The fields of the order the buyer fills in, the backend's messages about them are shown under them
const ORDER_FIELDS = ['name', 'email', 'city', 'postcode', 'address', 'comment']

function DetailsForm({ order, user }: { order: Order, user: User | undefined }) {
  const router = useRouter()
  const queryClient = useQueryClient()

  const mutation = useMutation({
    mutationFn: (data: FormDataJson) => updateOrder(order.id, data),
    onSuccess: (data) => {
      queryClient.setQueryData(orderKeys.detail(order.id), data)
      // a buyer without an address gets the order's one, to confirm
      queryClient.invalidateQueries({ queryKey: userKeys.details() })
      router.push(checkoutPath('shipping', order.id))
    },
    meta: { inlineError: true },
  })
  const errors = fieldErrors(mutation.error)
  const fieldFeedback = (field: string) => errors[field]?.map((message, index) => (
    <div className={feedbackClass} key={index}>{message}</div>
  ))

  const handleSubmit = (e: SubmitEvent<HTMLFormElement>) => {
    e.preventDefault()
    e.stopPropagation()
    mutation.mutate(Object.fromEntries(new FormData(e.currentTarget).entries()))
  }

  // An order placed before has its own details; a new one takes the profile's
  const value = (field: 'name' | 'email' | 'city' | 'postcode' | 'address') => order[field] || user?.[field] || ''

  return (
    <form onSubmit={handleSubmit} noValidate>
      <h2 className="mb-4 text-h6">Получатель и адрес</h2>
      <div className="mb-4">
        <label className={labelClass} htmlFor="checkout-name-input">Фамилия Имя Отчество:</label>
        <input type="text" name="name" className={inputClass({ size: 'lg', invalid: 'name' in errors })} id="checkout-name-input"
          defaultValue={value('name')} autoComplete="name" required />
        {fieldFeedback('name')}
      </div>
      <div className="mb-4">
        <label className={labelClass} htmlFor="checkout-email-input">E-mail для уведомлений:</label>
        <input type="email" name="email" className={inputClass({ size: 'lg', invalid: 'email' in errors })} id="checkout-email-input"
          defaultValue={value('email')} autoComplete="email" />
        {fieldFeedback('email')}
      </div>
      <div className="grid gap-x-6 sm:grid-cols-3">
        <div className="mb-4 sm:col-span-2">
          <label className={labelClass} htmlFor="checkout-city-input">Город:</label>
          <input type="text" name="city" className={inputClass({ size: 'lg', invalid: 'city' in errors })} id="checkout-city-input"
            defaultValue={value('city')} autoComplete="address-level2" required />
          {fieldFeedback('city')}
        </div>
        <div className="mb-4">
          <label className={labelClass} htmlFor="checkout-postcode-input">Индекс:</label>
          <input type="text" name="postcode" className={inputClass({ size: 'lg', invalid: 'postcode' in errors })} id="checkout-postcode-input"
            defaultValue={value('postcode')} autoComplete="postal-code" inputMode="numeric" maxLength={6} />
          {fieldFeedback('postcode')}
        </div>
      </div>
      <div className="mb-4">
        <label className={labelClass} htmlFor="checkout-address-input">Адрес доставки:</label>
        <input type="text" name="address" className={inputClass({ size: 'lg', invalid: 'address' in errors })} id="checkout-address-input"
          defaultValue={value('address')} autoComplete="street-address" />
        <div className={formTextClass}>Улица, дом и квартира; не нужен для самовывоза и пунктов выдачи</div>
        {fieldFeedback('address')}
      </div>
      <div className="mb-4">
        <label className={labelClass} htmlFor="checkout-comment-input">Комментарии к заказу:</label>
        <textarea name="comment" className={inputClass({ size: 'lg', invalid: 'comment' in errors })} id="checkout-comment-input"
          defaultValue={order.comment} rows={3}></textarea>
        {fieldFeedback('comment')}
      </div>
      {formErrors(mutation.error, ORDER_FIELDS).map((message, index) => (
        <Alert variant="danger" className="mb-4 text-sm" key={index}>{message}</Alert>
      ))}
      <div className="flex justify-end pt-4">
        <button type="submit" className={buttonClass({ size: 'lg' })} disabled={mutation.isPending}>
          Выбрать доставку<IconArrowRight size={18} stroke={1.5} className="ms-2 size-[1.125rem] self-center" />
          {mutation.isPending && <ButtonLoading />}
        </button>
      </div>
      <p className="mt-4 mb-0 text-sm text-muted">
        Заказ уже оформлен под номером {order.id}: менеджер видит его, даже если Вы не пройдёте все шаги.
        Посмотреть заказ можно в <Link href="/user/orders/">списке заказов</Link>.
      </p>
    </form>
  )
}

// The first step after the cart: the buyer's name, contacts and address, which the order takes
export function CheckoutDetails() {
  const { order, user, error, refetch } = useCheckoutOrder('details')
  const queryClient = useQueryClient()

  useEffect(() => {
    // the cart's basket is now the order; done here, as the cart would flicker while placing it
    queryClient.invalidateQueries({ queryKey: basketKeys.all })
  }, [queryClient])

  return (
    <CheckoutFrame step="details" order={order} error={error} retry={() => refetch()}>
      {(order) => <DetailsForm order={order} user={user} />}
    </CheckoutFrame>
  )
}
