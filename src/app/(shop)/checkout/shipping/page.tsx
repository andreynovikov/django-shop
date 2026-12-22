import { Suspense } from 'react'

import { CheckoutShipping } from '@/components/checkout/shipping'
import { CheckoutFallback } from '@/components/checkout/frame'

// The order is in the address, which only the browser reads
export default function CheckoutShippingPage() {
  return (
    <Suspense fallback={<CheckoutFallback step="shipping" />}>
      <CheckoutShipping />
    </Suspense>
  )
}
