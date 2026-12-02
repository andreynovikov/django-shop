'use client'

import { Suspense } from 'react'

import { lazyWithReload } from '@/lib/lazy'
import { useSession } from '@/lib/session'
import { User } from '@/lib/types'

const ProductReserve = lazyWithReload(() => import('@/components/product/reserve'))

// Store assistants reserve the product at their store. Anyone else gets nothing: neither the code nor a request.
export default function ProductReserveWrapper({ id, isSet, className = '' }: { id: number, isSet: boolean, className?: string }) {
  const { user, status } = useSession()

  if (status !== 'authenticated' || !(user as User).store_assistant)
    return null

  return (
    <div className={className}>
      <Suspense fallback={null}>
        <ProductReserve id={id} isSet={isSet} />
      </Suspense>
    </div>
  )
}
