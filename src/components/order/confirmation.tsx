'use client'

import { useEffect } from 'react'
import { useRouter } from 'next/navigation'

import { PageLoading } from '@/components/loading'

import { useSession } from '@/lib/session'
import { getSessionItem } from '@/lib/session-storage'

// The old address of the page after placing an order: the checkout steps (components/checkout/) took its place. It
// opens them with the order that useCreateOrder (lib/order.ts) keeps in the tab's storage, or the buyer's orders,
// and sends an anonymous visitor to the cart, as the page did.
export default function OrderConfirmation() {
  const router = useRouter()
  const { status } = useSession({
    onUnauthenticated: () => router.replace('/cart/')
  })

  useEffect(() => {
    if (status !== 'authenticated')
      return
    const id = Number(getSessionItem('lastOrder'))
    router.replace(id > 0 ? `/checkout/details/?order=${id}` : '/user/orders/')
  }, [status, router])

  return (
    <section className="min-w-0 lg:col-span-2">
      <PageLoading />
    </section>
  )
}
