'use client'

import { Suspense } from 'react'

import { CheckoutShipping } from '@/components/checkout/shipping'
import { CheckoutFallback } from '@/components/checkout/frame'
import { CdekMap } from '@/components/checkout/points-map'

// The order is in the address, which only the browser reads. A client page, to give the step the map component.
export default function CheckoutShippingPage() {
  return (
    <Suspense fallback={<CheckoutFallback step="shipping" />}>
      <CheckoutShipping map={CdekMap} />
    </Suspense>
  )
}
