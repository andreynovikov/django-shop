import { environmentManager, MutationCache, QueryClient } from '@tanstack/react-query'

import { errorMessage, isTransient } from '@/lib/errors'
import { categoryKeys, productKeys, pageKeys, userKeys } from '@/lib/queries'
import { HttpError } from '@/lib/queries/fetch'
import { toastManager } from '@/lib/toast'

declare module '@tanstack/react-query' {
  interface Register {
    mutationMeta: {
      // what failed, the title of the toast that tells why
      errorTitle?: string
      // the component shows the error itself, no toast
      inlineError?: boolean
    }
  }
}

type QueryClientOptions = {
  staleTime?: number
}

export function makeQueryClient({ staleTime }: QueryClientOptions = {}) {
  const queryClient = new QueryClient({
    // Every failed change is reported: in a toast, unless the component shows it by the control
    mutationCache: new MutationCache({
      onError: (error, _variables, _result, mutation) => {
        // the session has ended, or another tab signed out: the user loaded again shows it
        if (error instanceof HttpError && error.status === 403)
          queryClient.invalidateQueries({ queryKey: userKeys.current() })
        if (!mutation.meta?.inlineError)
          toastManager.add({ title: mutation.meta?.errorTitle, description: errorMessage(error) })
      },
    }),
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: process.env.NODE_ENV !== 'development',
        // Over about 30 s with the default backoff, and only what may succeed then. Pages show an error with a button
        // that loads again, see components/load-error.tsx.
        retry: (failureCount, error) => failureCount < (process.env.NODE_ENV === 'development' ? 1 : 5) && isTransient(error),
        staleTime,
      },
    },
  })

  queryClient.setQueryDefaults(categoryKeys.all, { staleTime: Infinity }) // mark fresh forever
  queryClient.setQueryDefaults(productKeys.all, { staleTime: 1000 * 60 * 10 }) // mark fresh for ten minutes
  queryClient.setQueryDefaults(pageKeys.all, { staleTime: Infinity }) // mark fresh forever

  return queryClient
}

let browserQueryClient: QueryClient | undefined = undefined

// App router client: new instance per server request, singleton in browser
export function getQueryClient() {
  // With SSR, we usually want to set some default staleTime
  // above 0 to avoid refetching immediately on the client
  const options = { staleTime: 60 * 1000 }

  if (environmentManager.isServer()) {
    // Server: always make a new query client
    return makeQueryClient(options)
  } else {
    // Browser: make a new query client if we don't already have one
    // This is very important, so we don't re-make a new client if React
    // suspends during the initial render. This may not be needed if we
    // have a suspense boundary BELOW the creation of the query client
    if (!browserQueryClient) browserQueryClient = makeQueryClient(options)
    return browserQueryClient
  }
}
