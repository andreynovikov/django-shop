import { ReactNode } from 'react'

import { LoadError } from '@/components/load-error'
import { PageLoading } from '@/components/loading'

import { Order } from '@/lib/types'

import { CheckoutStep } from './order'
import { CheckoutSteps } from './steps'
import { OrderSummary } from './summary'

// A checkout step's page: the steps, the step's own part once the order is loaded, and the order beside it
export function CheckoutFrame({ step, order, error, retry, children }: {
  step: CheckoutStep,
  order: Order | undefined,
  error: Error | null,
  retry: () => void,
  children: (order: Order) => ReactNode,
}) {
  return (
    <>
      <section className="min-w-0 lg:col-span-2">
        <CheckoutSteps step={step} order={order} />
        {order !== undefined ? (
          children(order)
        ) : error ? (
          <LoadError error={error} retry={retry} />
        ) : (
          <PageLoading />
        )}
      </section>
      {order !== undefined && <OrderSummary step={step} order={order} />}
    </>
  )
}

// The step's page before it has read the order from its address
export function CheckoutFallback({ step }: { step: CheckoutStep }) {
  return (
    <section className="min-w-0 lg:col-span-2">
      <CheckoutSteps step={step} order={undefined} />
      <PageLoading />
    </section>
  )
}
