import { useQuery } from '@tanstack/react-query'

import { priceWatchKeys, loadPriceWatches } from '@/lib/queries'
import { useSession } from '@/lib/session'
import { PriceWatchPeriod } from '@/lib/types'
import { storefront } from '@/storefront'

// How long a price can be watched, as the backend's PriceWatch.PERIODS
export const WATCH_PERIODS: { value: PriceWatchPeriod, label: string }[] = [
  { value: '2weeks', label: '2 недели' },
  { value: 'month', label: '1 месяц' },
  { value: '3months', label: '3 месяца' },
  { value: 'halfyear', label: 'полгода' },
]

// The day a watch ends, e.g. "23 января 2027 г."
export function watchEnd({ expires }: { expires: string }) {
  return new Date(expires).toLocaleDateString('ru', { day: 'numeric', month: 'long', year: 'numeric' })
}

// The products whose price the signed-in user watches («Хочу дешевле»), undefined until they are loaded: the backend
// sends an SMS, and a mail to a confirmed address, when one gets cheaper. A storefront without them doesn't ask for them.
export default function usePriceWatches() {
  const { status } = useSession()

  const { data: watches, isLoading, error, refetch } = useQuery({
    queryKey: priceWatchKeys.lists(),
    queryFn: loadPriceWatches,
    enabled: storefront.priceWatches && status === 'authenticated',
  })

  return { watches, isLoading, error, refetch }
}
