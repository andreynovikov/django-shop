'use client'

import { IconRefresh } from '@tabler/icons-react'

import { buttonClass } from '@/components/ui/button'

import { errorMessage } from '@/lib/errors'

// What a page shows in place of data that didn't load: why, from the backend's answer or what happened to the request,
// and a button that asks again. The query client has retried what may succeed (lib/query-client.ts), so the error is
// final until the customer asks. A query with no data clears its error when it fetches again, so the page shows its
// loader meanwhile. The other storefronts share one with the same props, in their own alert box.
export function LoadError({ error, retry, className = '' }: {
  error: unknown,
  retry: () => void,
  className?: string,
}) {
  return (
    <div className={`border border-red-200 bg-red-50 p-4 text-red-800 ${className}`} role="alert">
      <p className="mb-3">{errorMessage(error)}</p>
      <button type="button" className={buttonClass({ variant: 'outline-secondary', size: 'sm' })} onClick={retry}>
        <IconRefresh size={16} stroke={1.5} className="me-2 size-4" />Повторить
      </button>
    </div>
  )
}
