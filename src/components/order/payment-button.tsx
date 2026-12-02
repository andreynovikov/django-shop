import { MouseEvent } from 'react'
import { useMutation, useQuery } from "@tanstack/react-query"

import { apiFetch, loadOrder, orderKeys } from "@/lib/queries"
import { useSite } from '@/lib/site'

import { IconCreditCard, IconMoneybag } from '@tabler/icons-react'

import { PAYMENT_CREDIT } from '@/components/order/status-badge'
import { buttonClass, rowIconClass } from '@/components/ui/button'
import Tooltip from '@/components/ui/tooltip'

export default function OrderPaymentButton({ orderId, iconOnly = false }: { orderId: number, iconOnly?: boolean }) {

  const { site } = useSite()

  const { data: order, isSuccess } = useQuery({
    queryKey: orderKeys.detail(orderId),
    queryFn: () => loadOrder(orderId),
  })

  // A failure is told in a toast without a title, as the backend's message says the payment failed, and the button
  // may be an icon in the order list
  const { mutate: pay, isPending } = useMutation({
    mutationFn: (returnUrl: string) => apiFetch<{ location: string }>(`orders/${orderId}/pay/`, {
      body: { 'return_url': returnUrl }
    }),
    // The API returns the payment URL in JSON so the browser can navigate there.
    onSuccess: (result) => window.location.assign(result.location),
  })

  if (!isSuccess || site?.url_prefix === undefined)
    return null

  const handlePayment = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    // The payment page sends the buyer back here; url_prefix is the storefront's address, from the site profile
    pay(site.url_prefix + window.location.pathname + window.location.search)
  }

  const label = order.payment === PAYMENT_CREDIT ? 'Оформить кредит' : 'Оплатить заказ'
  const Icon = order.payment === PAYMENT_CREDIT ? IconMoneybag : IconCreditCard

  const button = (
    <button
      type="button"
      className={buttonClass({ variant: 'success', size: iconOnly ? 'icon-sm' : 'sm' })}
      onClick={handlePayment}
      disabled={isPending}
      aria-label={iconOnly ? label : undefined}>
      <Icon size={iconOnly ? 16 : 18} className={iconOnly ? rowIconClass : 'size-4.5'} stroke={1.5} />
      {!iconOnly && <span className="ms-2">{label}</span>}
    </button>
  )

  if (!iconOnly)
    return button

  return (
    <Tooltip content={label}>
      {button}
    </Tooltip>
  )
}