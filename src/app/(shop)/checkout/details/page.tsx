import { Suspense } from 'react'

import { CheckoutDetails } from '@/components/checkout/details'
import { CheckoutFallback } from '@/components/checkout/frame'

// The order is in the address, which only the browser reads
export default function CheckoutDetailsPage() {
  return (
    <Suspense fallback={<CheckoutFallback step="details" />}>
      <CheckoutDetails />
    </Suspense>
  )
}
