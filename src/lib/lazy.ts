import { lazy, type ComponentType } from 'react'

import { getSessionItem, setSessionItem } from '@/lib/session-storage'

const RELOAD_KEY = 'lazyReloadAt'
const RELOAD_INTERVAL = 60_000

/**
 * Whether an error is a failed load of the site's own code: in a tab opened before a deploy, a file of the previous
 * build that the deploy has since deleted. Webpack and Turbopack both name the error so.
 */
export function isChunkLoadError(error: unknown) {
  return error instanceof Error && error.name === 'ChunkLoadError'
}

/**
 * Reloads the page to get the current build after its code failed to load, and returns whether it does. It doesn't
 * when the page was already reloaded so within the last minute, so a file that is really broken doesn't reload the
 * page over and over. Without session storage there is no such guard, so there is no reload either.
 */
export function reloadForNewBuild() {
  if (Date.now() - Number(getSessionItem(RELOAD_KEY)) < RELOAD_INTERVAL || !setSessionItem(RELOAD_KEY, String(Date.now())))
    return false
  window.location.reload()
  return true
}

/**
 * `React.lazy()` that reloads the page when the component's code fails to load.
 *
 * A deploy keeps the previous builds' files for a while, but not forever, see startup.sh. In a tab opened before it,
 * client navigation recovers by itself (the router reloads the page when the server's build differs), but
 * a component loaded later, when it is first shown, may ask for a file that no longer exists. The reload brings the
 * new build. If the code fails again within a minute of a reload, the error goes to the error boundary instead.
 */
export function lazyWithReload<P extends object>(load: () => Promise<{ default: ComponentType<P> }>) {
  return lazy(() => load().catch((error: unknown) => {
    if (!reloadForNewBuild())
      throw error
    return new Promise<never>(() => {}) // keep showing the Suspense fallback until the page unloads
  }))
}
