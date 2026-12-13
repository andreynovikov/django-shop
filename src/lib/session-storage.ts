// The tab's sessionStorage, where the browser allows it. With the site's data blocked, or in a WebView without DOM
// storage, even reading window.sessionStorage throws; then nothing is kept and the callers go on without it. Keep
// anything that must happen anyway, such as navigation, out of the code that depends on these.

export function getSessionItem(key: string): string | null {
  try {
    return window.sessionStorage.getItem(key)
  } catch {
    return null
  }
}

// Whether the value was kept: setting it also fails when the storage is full
export function setSessionItem(key: string, value: string): boolean {
  try {
    window.sessionStorage.setItem(key, value)
    return true
  } catch {
    return false
  }
}

export function removeSessionItem(key: string) {
  try {
    window.sessionStorage.removeItem(key)
  } catch {
    // nothing was kept
  }
}
