import Link from 'next/link'
import { ComponentType } from 'react'

import { IconCheck, IconListCheck, IconShoppingCart, IconTruckDelivery, IconUserCircle } from '@tabler/icons-react'

import { DELIVERY_UNKNOWN } from '@/components/order/status-badge'

import { Order } from '@/lib/types'

import { CheckoutStep, checkoutPath } from './order'

const STEPS: { step: CheckoutStep | 'cart', label: string, Icon: ComponentType<{ size?: number, stroke?: number, className?: string }> }[] = [
  { step: 'cart', label: 'Корзина', Icon: IconShoppingCart },
  { step: 'details', label: 'Данные', Icon: IconUserCircle },
  { step: 'shipping', label: 'Доставка', Icon: IconTruckDelivery },
  { step: 'review', label: 'Проверка', Icon: IconListCheck },
]

// Whether the order has what the step needs from the steps before it
function reachable(step: CheckoutStep | 'cart', order: Order | undefined) {
  if (step === 'details')
    return order !== undefined
  if (step === 'shipping')
    return order !== undefined && order.city !== ''
  if (step === 'review')
    return order !== undefined && order.city !== '' && order.delivery !== DELIVERY_UNKNOWN
  return false
}

// Cartzilla's checkout steps, over the page header like the titles of the other overlapped pages: the steps up to the
// current one are marked, and a step links to its page once the order has what it needs. The cart is done: the order
// has taken its basket.
export function CheckoutSteps({ step, order }: { step: CheckoutStep, order: Order | undefined }) {
  const current = step === 'complete' ? STEPS.length : STEPS.findIndex(item => item.step === step)

  return (
    <nav aria-label="Этапы оформления заказа" className="flex w-full pt-2 pb-overlap text-overlap">
      {STEPS.map(({ step: itemStep, label, Icon }, index) => {
        const done = index <= current
        const content = (
          <>
            <span className={`relative block h-1 w-full ${done ? 'bg-primary' : 'bg-current/25'} ${index === 0 ? 'rounded-s-sm' : ''} ${index === STEPS.length - 1 ? 'rounded-e-sm' : ''}`}>
              <span className={`absolute -top-3 left-1/2 -ms-[.8125rem] flex size-[1.625rem] items-center justify-center rounded-full text-sm leading-none ${done ? 'bg-primary text-white' : 'bg-current/25'}`}>
                {index < current ? <IconCheck size={16} stroke={2} className="size-4" /> : index + 1}
              </span>
            </span>
            <span className="block pt-[1.5625rem] text-xs sm:text-sm">
              <Icon size={20} stroke={1.5} className="me-1.5 hidden size-5 align-[-.3em] min-[500px]:inline-block" />
              {label}
            </span>
          </>
        )
        // the steps ahead differ by their translucent bar and circle only: the header's text color is all the contrast
        // some storefronts' headers have
        const itemClass = `min-w-0 flex-1 basis-0 text-center transition-colors ${index === current ? 'font-medium' : ''}`
        return index !== current && order !== undefined && reachable(itemStep, order) ? (
          <Link key={itemStep} href={checkoutPath(itemStep as CheckoutStep, order.id)} className={`${itemClass} text-inherit no-underline hover:text-inherit hover:opacity-80`}>
            {content}
          </Link>
        ) : (
          <span key={itemStep} className={itemClass} aria-current={index === current ? 'step' : undefined}>
            {content}
          </span>
        )
      })}
    </nav>
  )
}
