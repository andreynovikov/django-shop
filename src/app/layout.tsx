import { cache, ReactNode } from 'react'
import { Metadata } from 'next/types'

import 'yet-another-react-lightbox/styles.css'
import '../styles.css'

import '@/lib/moment'

import Header from '@/components/layout/header'
import Footer from '@/components/layout/footer'
import { loadCurrentSite } from '@/lib/queries'
import { YandexMetrika } from '@/lib/ymec'

import Providers from './providers'

const getSite = cache(loadCurrentSite)

// Title and description come from the site settings on the backend
export async function generateMetadata(): Promise<Metadata> {
  const site = await getSite()

  return {
    title: {
      template: `%s - ${site.title}`,
      default: site.title,
    },
    description: site.description,
    robots: 'all,follow',
  }
}

export default async function RootLayout({ children }: { children: ReactNode }) {
  const site = await getSite()

  return (
    <html lang="ru">
      <body>
        <Providers>
          {/* Base UI popups are portalled after it, so they stack on top */}
          <div className="isolate">
            <Header />
            <main>
              {children}
            </main>
            <Footer />
          </div>
        </Providers>
      </body>
      {/* The counter is in the site's profile in the backend */}
      {site.metrika_counter ? <YandexMetrika
        ymId={site.metrika_counter}
        trackLinks
        accurateTrackBounce
        webvisor
        clickmap
        ecommerce="dataLayer"
      /> : null}
    </html>
  )
}
