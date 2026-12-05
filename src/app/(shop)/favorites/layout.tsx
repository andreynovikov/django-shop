import { ReactNode } from 'react'
import { Metadata } from 'next'

import { pageContentWrapper } from '@/components/layout/page-content-wrapper'

const title = 'Избранное'

export const metadata: Metadata = {
  title,
  robots: { index: false },
}

export default function FavoritesLayout({ children }: { children: ReactNode }) {
  return pageContentWrapper({
    title,
    dark: true,
    children: (
      <div className="container mb-2 py-12">
        {children}
      </div>
    ),
  })
}
