import type { StoreInfo } from '@/lib/types'

import { test, expect } from './fixtures'

test('store list expands one city at a time', async ({ page }) => {
  await page.goto('/stores/')
  // the big cities are listed twice, first as bold shortcuts
  const moscow = page.getByRole('button', { name: 'Москва', exact: true }).first()
  const spb = page.getByRole('button', { name: 'Санкт-Петербург', exact: true }).first()
  const moscowStores = moscow.locator('xpath=following-sibling::div[1]')
  const spbStores = spb.locator('xpath=following-sibling::div[1]')

  // collapsed stores stay in the page so crawlers can follow the links
  await expect(moscowStores).toBeHidden()
  await expect(moscowStores.locator('a[href^="/stores/"]')).not.toHaveCount(0)

  // the list is server rendered, retry until hydrated
  await expect(async () => {
    await moscow.click()
    await expect(moscowStores).toBeVisible({ timeout: 1000 })
  }).toPass()
  await expect(moscow).toHaveAttribute('aria-expanded', 'true')

  // clicking the open city keeps it open
  await moscow.click()
  await expect(moscowStores).toBeVisible()

  await spb.click()
  await expect(spbStores).toBeVisible()
  await expect(moscowStores).toBeHidden()
  await expect(moscow).toHaveAttribute('aria-expanded', 'false')
})

// the search links the stores of a city so
test('store list opens the city that the link names', async ({ page, request }) => {
  const response = await request.get('/api/v0/stores/')
  const stores = await response.json() as StoreInfo[]
  const { city } = stores.find(({ city }) => city.name === 'Казань') ?? stores[0]
  const cards = page.locator('section h6 a[href^="/stores/"]')

  await page.goto(`/stores/?city=${city.id}`)
  await expect(cards).toHaveCount(stores.filter(store => store.city.id === city.id).length)
  await expect(page.getByRole('button', { name: city.name, exact: true }).last()).toHaveAttribute('aria-expanded', 'true')

  await page.goto('/stores/?city=987654')  // no city with stores: all of them
  await expect(cards).toHaveCount(stores.length)
})

test('store cards link partner stores to their pages too', async ({ page, request }) => {
  const response = await request.get('/api/v0/stores/')
  expect(response.ok()).toBeTruthy()
  const partner = (await response.json() as StoreInfo[]).find(store => store.logo !== 'sewingworld')
  test.skip(partner === undefined, 'No partner stores')

  await page.goto('/stores/')
  const link = page.locator(`section h6 a[href="/stores/${partner!.id}/"]`)
  await expect(link).toHaveCount(1)
  await expect(link).toHaveText(`"${partner!.name}" (${partner!.city.name})`)
})

// Stands in for the Yandex Maps API: the module that the maps need fails to load the first time it is asked for, then
// gives components that only show where the map is
const failingOnceMapsApi = `
  let imports = 0
  window.ymaps3 = {
    ready: Promise.resolve(),
    import: () => ++imports === 1 ? Promise.reject(new Error('Unavailable')) : Promise.resolve({
      reactify: {
        bindTo: (React) => ({
          module: () => ({
            YMap: (props) => React.createElement('div', { 'data-testid': 'map' }, props.children),
            YMapDefaultSchemeLayer: () => null,
            YMapDefaultFeaturesLayer: () => null,
            YMapMarker: (props) => React.createElement('div', null, props.children),
          }),
        }),
      },
    }),
  }
`

test('a map that failed to load loads on the next page that shows one', async ({ page, request }) => {
  const response = await request.get('/api/v0/stores/')
  expect(response.ok()).toBeTruthy()
  const store = (await response.json() as StoreInfo[]).find(store => store.latitude && store.longitude)
  test.skip(store === undefined, 'No store has coordinates')

  await page.route('https://api-maps.yandex.ru/**', route => route.fulfill({ contentType: 'text/javascript', body: failingOnceMapsApi }))
  const failed = page.waitForEvent('console', message => message.text().startsWith('Could not load Yandex Maps'))
  await page.goto('/stores/')
  await failed
  await expect(page.getByTestId('map')).toHaveCount(0)

  // the store's page in the same document, where the script has loaded already
  await page.locator(`a[href="/stores/${store!.id}/"]`).filter({ visible: true }).first().click()
  await page.waitForURL(`/stores/${store!.id}/`)
  await expect(page.getByTestId('map')).toBeAttached()
})
