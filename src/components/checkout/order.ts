'use client'

import { useEffect } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useQuery } from '@tanstack/react-query'

import { orderKeys, loadOrder } from '@/lib/queries'
import { useSession } from '@/lib/session'
import { User } from '@/lib/types'

// The checkout's steps after the cart, which placed the order: each is a page of its own, /checkout/<step>?order=<id>
export type CheckoutStep = 'details' | 'shipping' | 'review' | 'complete'

export function checkoutPath(step: CheckoutStep, id: number) {
  return `/checkout/${step}/?order=${id}`
}

// The order of the step's page. The steps change the order only while it is in checkout (the backend's in_checkout):
// a completed order, or one the managers have taken up, shows the last step instead. Without a session the buyer goes
// back to the cart, and without an order in the address to their orders.
export function useCheckoutOrder(step: CheckoutStep) {
  const router = useRouter()
  const searchParams = useSearchParams()
  const param = searchParams.get('order') ?? ''
  const id = /^[0-9]{1,15}$/.test(param) ? Number(param) : 0

  const { user: sessionUser, status } = useSession({
    onUnauthenticated: () => router.replace('/cart/')
  })
  const user = status === 'authenticated' ? sessionUser as User : undefined

  // an anonymous visitor goes to the cart instead
  useEffect(() => {
    if (id === 0 && status === 'authenticated')
      router.replace('/user/orders/')
  }, [id, status, router])

  // A failed load keeps the order loaded before
  const query = useQuery({
    queryKey: orderKeys.detail(id),
    queryFn: () => loadOrder(id),
    enabled: id > 0 && status === 'authenticated',
  })

  const finished = query.data !== undefined && !query.data.in_checkout
  useEffect(() => {
    if (finished && step !== 'complete')
      router.replace(checkoutPath('complete', id))
  }, [finished, step, id, router])

  return {
    id,
    user,
    order: finished && step !== 'complete' ? undefined : query.data,
    error: query.error,
    refetch: query.refetch,
  }
}
