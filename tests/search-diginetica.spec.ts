import { Page } from '@playwright/test'

import { test, expect, gotoHydrated } from './fixtures'

import { findSewingMachines } from './api'

import type { ProductInfo } from '@/lib/types'

// sewing-world.ru itself still searches with Diginetica (components/product/search.tsx). The tests open its address, but
// the pages come from the tested server: nothing reaches the real site.
const site = 'https://www.sewing-world.ru'
const hits = (products: ProductInfo[]) => products.map(product => ({
  id: String(product.id),
  available: true,
  name: `Найдено ${product.id}`,
  brand: '',
  price: '25000',
  score: 1,
  categories: [],
  attributes: {},
  link_url: `/products/${product.code}.html`,
  image_url: '',
  image_urls: [],
}))

let products: ProductInfo[]
let backendSearches: string[]

test.beforeEach(async ({ page, request, baseURL }) => {
  products = (await findSewingMachines(request)).slice(0, 3)
  expect(products).toHaveLength(3)
  backendSearches = []
  await page.route(`${site}/**`, async route => {
    const url = new URL(route.request().url())
    if (route.request().method() !== 'GET' || url.pathname.startsWith('/media/') || url.pathname.startsWith('/_next/image'))
      return route.fallback()
    if (url.pathname.startsWith('/api/v0/products/') && url.searchParams.has('text'))
      backendSearches.push(url.href)
    return route.fulfill({ response: await route.fetch({ url: baseURL + url.pathname + url.search }) })
  })
  await page.route('https://sort.diginetica.net/search**', route => route.fulfill({
    json: { query: '', correction: '', totalHits: 3, zeroQueries: false, products: hits([...products].reverse()), facets: [], selectedFacets: [] }
  }))
  await page.route('https://autocomplete.diginetica.net/autocomplete**', route => route.fulfill({
    json: { query: '', sts: [{ st: 'janome juno', amount: '5' }], taps: [], products: hits(products), categories: [], brands: [], contents: [] }
  }))
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('the site shows what Diginetica finds, with the data of the backend', async ({ page }) => {
  await page.goto(`${site}/search/?text=janome`)
  await expect(page.locator('[itemtype="http://schema.org/Offer"] h3')).toHaveText([...products].reverse().map(product => product.title))
  await expect(page.getByText('Найдены 3 товара')).toBeVisible()
  expect(backendSearches).toEqual([])
})

test('the site suggests what Diginetica does', async ({ page }) => {
  await gotoHydrated(page, `${site}/cart/`)
  const input = (page: Page) => page.getByPlaceholder('Поиск товаров').filter({ visible: true })
  await input(page).pressSequentially('jan')
  const suggestions = page.getByRole('listbox')
  await expect(suggestions.getByRole('option')).toHaveText(['janome juno', ...products.map(product => new RegExp(`^Найдено ${product.id}`))])
  await suggestions.getByRole('option').first().click()
  await expect(page).toHaveURL(`${site}/search/?text=janome+juno`)
  expect(backendSearches).toEqual([])
})
