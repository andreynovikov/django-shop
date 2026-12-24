'use client'

import { useEffect } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'

import { PAYMENT_CARD } from '@/components/order/status-badge'

import { CheckoutFrame } from './frame'
import { checkoutPath, useCheckoutOrder } from './order'
import { pricedDelivery } from './price'

// The end of the checkout, once it is completed or the managers have taken the order up
export function CheckoutComplete() {
  const router = useRouter()
  const { order, user, error, refetch } = useCheckoutOrder('complete')

  // the steps aren't done yet
  const unfinished = order?.in_checkout === true
  useEffect(() => {
    if (unfinished)
      router.replace(checkoutPath('review', order!.id))
  }, [unfinished, order, router])

  return (
    <CheckoutFrame step="complete" order={unfinished ? undefined : order} error={error} retry={() => refetch()}>
      {(order) => (
        <>
          <h2 className="mb-3 text-h3">Спасибо за заказ!</h2>
          <p className="mb-4">
            Регистрационный номер Вашего заказа: <b>{order.id}</b>.
          </p>
          {pricedDelivery(order) ? (
            <p className="mb-4">
              Наш менеджер проверит заказ и свяжется с Вами, если понадобится что-то уточнить.
              {order.payment === PAYMENT_CARD && ' Когда заказ можно будет оплатить картой, мы Вам сообщим.'}
            </p>
          ) : (
            <p className="mb-4">
              Наш менеджер свяжется с Вами, уточнит состав заказа, согласует способ оплаты,
              стоимость и время доставки.
            </p>
          )}
          {order.email && user && (
            user.email.toLowerCase() !== order.email.toLowerCase() ? (
              <p className="mb-4">
                Уведомления о заказе приходят только на подтверждённый адрес эл.почты
                из <Link href="/user/profile/">профиля</Link>.
              </p>
            ) : !user.email_verified && (
              <p className="mb-4">
                Мы отправили на {order.email} письмо со ссылкой для подтверждения адреса.
                Уведомления о заказе придут на него, когда Вы его подтвердите.
              </p>
            )
          )}
          <p className="mb-4">
            Узнать о состоянии заказа Вы можете на <Link href={`/user/orders/${order.id}/`}>странице заказа</Link> или
            по ссылке <Link href="/user/orders?track">&laquo;Отслеживание заказа&raquo;</Link> вверху страницы.
          </p>
        </>
      )}
    </CheckoutFrame>
  )
}
