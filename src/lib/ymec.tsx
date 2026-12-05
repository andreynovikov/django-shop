'use client'

import Script from 'next/script'

export type YMParams = {
  ymId: number
  trackHash?: boolean,
  trackLinks?: boolean,
  accurateTrackBounce?: boolean,
  clickmap?: boolean,
  webvisor?: boolean,
  ecommerce?: string
}

declare global {
  interface Window {
    dataLayer?: object[]
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    [key: string]: any
  }
}

export function YandexMetrika(props: YMParams) {
  const { ymId, ...config } = props

  return (
    <>
      {/* Metrika's stub: ym() calls are queued until tag.js has loaded */}
      <Script
        id="_sw-ym-init"
        dangerouslySetInnerHTML={{
          __html: `
            window['dataLayer'] = window['dataLayer'] || [];
            window['ym'] = window['ym'] || function(){(window['ym'].a=window['ym'].a||[]).push(arguments)};
            window['ym'].l = 1*new Date();
          `,
        }}
      />
      <Script
        id="_sw-ym"
        src="https://mc.yandex.ru/metrika/tag.js"
        onReady={() => {
          window['ym'](ymId, "init", config)
        }}
      />
    </>
  )
}

// Metrika's e-commerce reads these pushes from the container it was given as `ecommerce`, see app/layout.tsx
export function eCommerce(payload: Record<string, unknown>) {
  // No Metrika on this site: its profile in the backend has no counter, see app/layout.tsx
  if (window['dataLayer'] === undefined)
    return

  window['dataLayer'].push({
    ecommerce: {
      currencyCode: "RUB",
    ...payload
    }
  })
}