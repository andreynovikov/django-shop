'use client'

import { useEffect } from 'react'

import { isChunkLoadError, reloadForNewBuild } from '@/lib/lazy'

// Shown instead of the root layout when the layout itself fails, so it has its own <html> and <body> and counts on
// none of the layout's styles and fonts: inline styles only. Otherwise as error.tsx.
export default function GlobalError({ error }: { error: unknown }) {
  // A tab opened before a deploy asked for code that the deploy has deleted: the new build is a reload away
  const outdated = isChunkLoadError(error)

  useEffect(() => {
    if (outdated && reloadForNewBuild())
      return
    console.error(error)
  }, [error, outdated])

  const title = outdated ? 'Сайт обновился' : 'К сожалению, что-то пошло не так'
  return <html lang="ru">
    <body style={{ margin: 0, fontFamily: 'system-ui, sans-serif', color: '#333', textAlign: 'center' }}>
      <title>{title}</title>
      <main style={{ margin: '3rem' }}>
        <h1 style={{ margin: 0, fontSize: '1.875rem', fontWeight: 400 }}>{title}</h1>
        <p style={{ margin: '.25rem 0 0', fontSize: '1.25rem', fontWeight: 300 }}>
          {outdated ? 'Обновите страницу, чтобы продолжить' : 'Мы постараемся исправить это как можно скорее'}
        </p>
        <button type="button" onClick={() => window.location.reload()} style={{
          marginTop: '2rem', padding: '.625em 1.25em', font: 'inherit', color: 'inherit', background: 'none',
          border: '1px solid currentColor', borderRadius: '.5em', cursor: 'pointer',
        }}>
          Обновить страницу
        </button>
      </main>
    </body>
  </html>
}
