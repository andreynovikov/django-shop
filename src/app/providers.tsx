'use client'

import { ReactNode } from 'react'

import { NuqsAdapter } from 'nuqs/adapters/next/app'

import { QueryClientProvider } from '@tanstack/react-query'

import { Toast } from '@base-ui/react/toast'

import { ReactQueryDevtools } from '@tanstack/react-query-devtools'

import ToastList from '@/components/toast-list'

import { getQueryClient } from '@/lib/query-client'
import { toastManager } from '@/lib/toast'

// Fewer than cartzilla's: familysew has no login or cart, and no component here reads the site, session, topbar or
// toolbar contexts. The toasts tell why the comparison didn't change (lib/query-client.ts).
export default function Providers({ children }: { children: ReactNode }) {
  const queryClient = getQueryClient()

  return (
    <QueryClientProvider client={queryClient}>
      <NuqsAdapter>
        <Toast.Provider toastManager={toastManager}>
          {children}
          <Toast.Portal>
            <Toast.Viewport aria-label="Уведомления" className="fixed right-auto bottom-4 left-4 z-1 mx-auto w-[250px] min-[500px]:bottom-8 min-[500px]:left-8 min-[500px]:w-[300px]">
              <ToastList />
            </Toast.Viewport>
          </Toast.Portal>
        </Toast.Provider>
      </NuqsAdapter>
      <ReactQueryDevtools initialIsOpen={false} />
    </QueryClientProvider>
  )
}
