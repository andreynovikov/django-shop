import { Metadata } from 'next'
import { ReactNode } from 'react'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'

// The steps after the cart, which has placed the order: static pages, the order is loaded in the browser
export const metadata: Metadata = {
  title: 'Оформление заказа',
  robots: { index: false },
}

export default function CheckoutLayout({ children }: { children: ReactNode }) {
  return pageContentWrapper({
    title: 'Оформление заказа',
    dark: true,
    overlapped: true,
    children: (
      <div className="container mb-2 pb-12 md:mb-6">
        <div className="grid gap-x-7.5 lg:grid-cols-3">
          {children}
        </div>
      </div>
    ),
  })
}
