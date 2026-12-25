import { useTransition } from 'react'
import { useRouter } from 'next/navigation'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { basketScope } from '@/lib/basket'
import { basketKeys, orderKeys, priceWatchKeys, createOrder, HttpError } from '@/lib/queries'
import { getSessionItem, setSessionItem } from '@/lib/session-storage'
import { eCommerce } from '@/lib/ymec'

// The order waits for the basket changes made before it, such as a quantity sent when its field lost focus
// to the click on the order button. isPending covers the wait and the navigation to the checkout's first step.
// A failure is reported in a toast, or with inlineError by the component, from the mutation's error (lib/errors.ts).
export function useCreateOrder({ inlineError = false }: { inlineError?: boolean } = {}) {
  const router = useRouter()
  const queryClient = useQueryClient()
  const [isNavigating, startTransition] = useTransition()

  const mutation = useMutation({
    mutationFn: createOrder,
    // Retry a lost response or server error with the same basket ID, even if Django has deleted the basket.
    retry: (failureCount, error) => failureCount < 1 && (!(error instanceof HttpError) || error.status >= 500),
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: orderKeys.lists() })
      queryClient.invalidateQueries({ queryKey: priceWatchKeys.all }) // the backend ends those of the products ordered
      queryClient.setQueryData(orderKeys.detail(data.id), data)
      // Metrika counts each order once. The tab's storage keeps the order for the old confirmation page's address.
      if (getSessionItem('lastOrder') !== String(data.id)) {
        setSessionItem('lastOrder', String(data.id))
        eCommerce({
          purchase: {
            actionField: {
              id: data.id
            },
            products: data.items.map(item => ({
              id: item.product.id,
              name: item.product.title,
              price: item.price,
              quantity: item.quantity
            }))
          }
        })
      }
      startTransition(() => router.push(`/checkout/details?order=${data.id}`))
    },
    // The basket may have been ordered or emptied meanwhile, the page shows what it has
    onError: () => queryClient.invalidateQueries({ queryKey: basketKeys.all }),
    meta: { errorTitle: 'Заказ не оформлен', inlineError },
    scope: basketScope
  })

  return { ...mutation, isPending: mutation.isPending || isNavigating }
}
