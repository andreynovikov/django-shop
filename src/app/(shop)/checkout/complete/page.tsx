import { Suspense } from 'react'

import { CheckoutComplete } from '@/components/checkout/complete'
import { CheckoutFallback } from '@/components/checkout/frame'

// The order is in the address, which only the browser reads
export default function CheckoutCompletePage() {
  return (
    <Suspense fallback={<CheckoutFallback step="complete" />}>
      <CheckoutComplete />
    </Suspense>
  )
}
