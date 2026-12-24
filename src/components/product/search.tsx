'use client'

import { useSyncExternalStore } from 'react'

import BackendSearchInput from './search-input'
import BackendSearchResults from './search-results'
import DigineticaSearchInput from './diginetica/search-input'
import DigineticaSearchResults from './diginetica/search-results'

// Staff try the backend's search on stage while sewing-world.ru itself still searches with Diginetica. Both run the same
// image, so the browser tells them apart by the address. To switch the site over, delete this file, ./diginetica,
// lib/diginetica.ts and tests/search-diginetica.spec.ts, and import ./search-input and ./search-results instead.
const DIGINETICA_HOSTS = ['www.sewing-world.ru', 'sewing-world.ru']

const subscribeNothing = () => () => {}

// Static pages are the same for both, they are rendered as the site itself needs them
function useDiginetica() {
  return useSyncExternalStore(subscribeNothing, () => DIGINETICA_HOSTS.includes(window.location.hostname), () => true)
}

export function ProductSearchInput(props: { mobile?: boolean }) {
  return useDiginetica() ? <DigineticaSearchInput {...props} /> : <BackendSearchInput {...props} />
}

export function SearchResults() {
  return useDiginetica() ? <DigineticaSearchResults /> : <BackendSearchResults />
}
