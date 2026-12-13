import { MouseEvent, useEffect } from 'react'
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"

import { apiFetch, HttpError, loadOrder, orderKeys } from "@/lib/queries"
import { getSessionItem, removeSessionItem, setSessionItem } from '@/lib/session-storage'
import { useSite } from '@/lib/site'

import { IconCreditCard, IconMoneybag } from '@tabler/icons-react'

import { PAYMENT_CREDIT, PAYMENT_TRANSFER } from '@/components/order/status-badge'
import { buttonClass, rowIconClass } from '@/components/ui/button'
import Tooltip from '@/components/ui/tooltip'

// YooKassa sends the buyer back to the page they paid from at once, but the payment reaches the order through its
// callback and a Celery task, so the page usually loads before the order is paid. The button marks the trip to the bank
// in the tab's sessionStorage, and the page that comes back polls the order for a while.
const PAYMENT_RETURN_KEY = 'paymentReturn'
const PAYMENT_TRIP = 30 * 60 * 1000 // longest time at the bank, from the click
const PAYMENT_WAIT = 2 * 60 * 1000 // how long a page waits for the payment, from its load
const PAYMENT_POLL = 3000

function paymentReturn(): { id: number, at: number } | null {
  try {
    const marker = JSON.parse(getSessionItem(PAYMENT_RETURN_KEY) ?? 'null')
    return typeof marker?.id === 'number' && typeof marker?.at === 'number' ? marker : null
  } catch {
    return null
  }
}

function forgetPaymentReturn() {
  removeSessionItem(PAYMENT_RETURN_KEY)
}

// Whether the page came back from paying the order a moment ago. performance.now() counts from the page's load, which
// coming back from the bank is.
function awaitingPayment(orderId: number) {
  if (typeof window === 'undefined')
    return false
  const marker = paymentReturn()
  if (marker === null)
    return false
  if (Date.now() - marker.at > PAYMENT_TRIP || performance.now() > PAYMENT_WAIT) {
    forgetPaymentReturn()
    return false
  }
  return marker.id === orderId
}

export default function OrderPaymentButton({ orderId, iconOnly = false }: { orderId: number, iconOnly?: boolean }) {

  const { site } = useSite()

  const queryClient = useQueryClient()

  // Hidden tabs aren't polled
  const { data: order, isSuccess } = useQuery({
    queryKey: orderKeys.detail(orderId),
    queryFn: () => loadOrder(orderId),
    refetchInterval: (query) => !query.state.data?.paid && awaitingPayment(orderId) ? PAYMENT_POLL : false,
  })

  // The order lists decide where the button is shown: the orders list's rows and the topbar's unpaid order. On the
  // order's page the button goes as soon as it is paid, so this may not run there, but the page needs no list.
  const paid = order?.paid === true
  useEffect(() => {
    if (paid && paymentReturn()?.id === orderId) {
      forgetPaymentReturn()
      queryClient.invalidateQueries({ queryKey: orderKeys.lists() })
    }
  }, [paid, orderId, queryClient])

  // A failure is told in a toast without a title, as the backend's message says the payment failed, and the button
  // may be an icon in the order list
  const { mutate: pay, isPending } = useMutation({
    mutationFn: (returnUrl: string) => apiFetch<{ location: string }>(`orders/${orderId}/pay/`, {
      body: { 'return_url': returnUrl }
    }),
    // The API returns the payment URL in JSON so the browser can navigate there.
    onSuccess: (result) => {
      setSessionItem(PAYMENT_RETURN_KEY, JSON.stringify({ id: orderId, at: Date.now() }))
      window.location.assign(result.location)
    },
    // The order can't be paid online now, as when it was paid in another tab: the order and the lists that offer it
    // are loaded again, and the button goes
    onError: (error) => {
      if (error instanceof HttpError && error.status === 409) {
        queryClient.invalidateQueries({ queryKey: orderKeys.detail(orderId) })
        queryClient.invalidateQueries({ queryKey: orderKeys.lists() })
      }
    },
  })

  // The backend decides whether the order can be paid online: a paid one is no longer offered for payment, also
  // before the list that shows the button learns it
  if (!isSuccess || !order.payable || site?.url_prefix === undefined)
    return null

  const handlePayment = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    // The payment page sends the buyer back here; url_prefix is the storefront's address, from the site profile
    pay(site.url_prefix + window.location.pathname + window.location.search)
  }

  // a bank transfer is paid by the bill as well, its page shows both
  const label = order.payment === PAYMENT_CREDIT ? 'Оформить кредит' : order.payment === PAYMENT_TRANSFER ? 'Оплатить картой' : 'Оплатить заказ'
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