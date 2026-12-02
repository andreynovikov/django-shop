'use client'

import { useEffect } from 'react'

import { buttonClass } from '@/components/ui/button'
import { isChunkLoadError, reloadForNewBuild } from '@/lib/lazy'

export default function Error({ error }: { error: unknown }) {
  // A tab opened before a deploy asked for code that the deploy has deleted: the new build is a reload away
  const outdated = isChunkLoadError(error)

  useEffect(() => {
    if (outdated && reloadForNewBuild())
      return
    // Log the error to an error reporting service
    console.error(error)
  }, [error, outdated])

  return <div className="m-12 text-center">
    {outdated ? <>
      <div className="text-3xl">Сайт обновился</div>
      <div className="mt-1 text-lg font-light">Обновите страницу, чтобы продолжить</div>
    </> : <>
      <div className="text-3xl">К сожалению, что-то пошло не так</div>
      <div className="mt-1 text-lg font-light">Мы постараемся исправить это как можно скорее</div>
      <div className="mt-12 text-secondary" style={{ fontSize: "10rem" }}>500</div>
    </>}
    <button type="button" className={`${buttonClass()} mt-8`} onClick={() => window.location.reload()}>
      Обновить страницу
    </button>
  </div>
}
