import { ReactNode } from 'react'
import { Metadata } from 'next'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'

export const basketLinkMetadata: Metadata = {
  title: 'Корзина',
  robots: { index: false },
}

// The pages at the paths of the links in the backend's abandoned basket email
export function BasketLinkPage({ children }: { children: ReactNode }) {
  return pageContentWrapper({
    title: 'Корзина',
    children: (
      <div className="container mb-6 py-4 lg:py-6">
        <div className="md:mx-auto md:w-1/2">
          {children}
        </div>
      </div>
    ),
  })
}
