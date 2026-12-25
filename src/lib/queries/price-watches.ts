import { PriceWatch, PriceWatchPeriod } from '@/lib/types'

import { apiFetch } from './fetch'

export const priceWatchKeys = {
  all: ['pricewatches'],
  lists: () => [...priceWatchKeys.all, 'list'],
}

export async function loadPriceWatches() {
  return await apiFetch<PriceWatch[]>('pricewatches/')
}

export async function addPriceWatch(product: number, period: PriceWatchPeriod) {
  return await apiFetch<void>('pricewatches/add/', {
    body: { product, period }
  })
}

export async function prolongPriceWatch(product: number, period: PriceWatchPeriod) {
  return await apiFetch<void>('pricewatches/prolong/', {
    body: { product, period }
  })
}

export async function removePriceWatch(product: number) {
  return await apiFetch<void>('pricewatches/remove/', {
    body: { product }
  })
}
