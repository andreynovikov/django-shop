import { Suspense } from 'react'

import { CheckoutReview } from '@/components/checkout/review'
import { CheckoutFallback } from '@/components/checkout/frame'

// The order is in the address, which only the browser reads
export default function CheckoutReviewPage() {
  return (
    <Suspense fallback={<CheckoutFallback step="review" />}>
      <CheckoutReview />
    </Suspense>
  )
}
