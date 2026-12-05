import { cache, ReactNode } from 'react'
import { Metadata } from 'next/types'
import Script from 'next/script'
import localFont from 'next/font/local'

import 'swiper/css'
import 'swiper/css/free-mode'
import 'swiper/css/navigation'
import 'swiper/css/pagination'
import '../styles.css'

import '@/lib/moment'

import Catalog from '@/components/catalog'
import TopBar from '@/components/layout/topbar'
import BottomBar from '@/components/layout/bottombar'
import HandheldBottomBar from '@/components/layout/handheld-bottombar'
import ScrollTopButton from '@/components/layout/scroll-top-button'
import { loadCategories, loadCurrentSite } from '@/lib/queries'
import { YandexMetrika } from '@/lib/ymec'

import Providers from './providers'

const getSite = cache(loadCurrentSite)

const rubik = localFont({
  src: [
    {
      path: '../assets/fonts/Rubik/Rubik-VariableFont_wght.ttf',
      style: 'normal',
    }, {
      path: '../assets/fonts/Rubik/Rubik-Italic-VariableFont_wght.ttf',
      style: 'italic',
    }
  ],
  fallback: ['sans-serif'],
  variable: '--font-rubik',
})

export const metadata: Metadata = {
  title: {
    template: '%s - Швейный Мир',
    default: 'Швейный Мир',
  },
  description: 'Швейный Мир - швейные, вышивальные и вязальные машины, оверлоки и аксессуары',
  keywords: 'швейные машины, вышивальные и вязальные машины, оверлоки и аксессуары во всероссийской сети супермаркетов Швейный Мир, швейная, швейные, вышивальная, вышивальные, вязальная, вязальные, машинка, машина, машинки, машины, оверлок, оверлоки,  шитье, вышивка, вязание, купить, интернет, магазин, pfaff, brother, janome, bernina, husqvarna, huskystar, viking, оверлок, строчка, петля, челнок, стежок, ткань, рукав',
  verification: {
    google: process.env.NEXT_PUBLIC_GOOGLE_VERIFICATION,
    yandex: process.env.NEXT_PUBLIC_YANDEX_VERIFICATION,
  },
}

export default async function RootLayout({ children }: { children: ReactNode }) {
  const [categories, site] = await Promise.all([loadCategories(), getSite()])

  // While the full-screen image gallery (.sw-no-body-scroll) is open, the page under it doesn't scroll.
  // `isolate` makes the page its own stacking context, as Base UI advises, so the popups it portals into the body
  // always show above the page.
  return (
    <html lang="ru" className={`${rubik.variable} has-[.sw-no-body-scroll]:overflow-hidden`}>
      <body>
        <Providers>
          <div className="isolate">
            <div className="flex min-h-screen flex-col">
              <TopBar catalog={<Catalog categories={categories} />} />
              <main className="flex-auto">
                {children}
              </main>
              <BottomBar />
            </div>
            <HandheldBottomBar />
            <ScrollTopButton />
          </div>
        </Providers>
      </body>
      {/* The counter is in the site's profile in the backend */}
      {site.metrika_counter ? <YandexMetrika
        ymId={site.metrika_counter}
        trackHash
        trackLinks
        accurateTrackBounce
        webvisor
        clickmap
        ecommerce="dataLayer"
      /> : null}
      {process.env.NEXT_PUBLIC_JIVO_KEY && <Script src={"https://code.jivo.ru/widget/" + process.env.NEXT_PUBLIC_JIVO_KEY} strategy="lazyOnload" />}
    </html>
  )
}
