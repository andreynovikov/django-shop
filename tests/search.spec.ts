import { Page } from '@playwright/test'

import { NETWORK_ERROR } from '@/lib/errors'

import { test, expect, openFilters } from './fixtures'

import { findSewingMachines } from './api'

test('search price filter updates query', async ({ page, isMobile }) => {
  await page.goto('/search/?text=janome')
  await openFilters(page, isMobile)
  const widget = page.getByRole('heading', { name: 'Цена' }).locator('..')
  const thumbs = widget.getByRole('slider')
  await expect(thumbs).toHaveCount(2)

  await thumbs.last().focus()
  await page.keyboard.press('PageDown')
  await expect(page).toHaveURL(/[?&]price=\d+-\d+/)
})

// The query client retries a search that got no answer for about 30 s (lib/query-client.ts), which the page's clock
// skips; then the page says what happened and offers to search again
test('failed search says so and offers to search again', async ({ page }) => {
  let failing = true
  await page.route('https://sort.diginetica.net/search**', route => failing ? route.abort() : route.fallback())
  await page.clock.install()
  await page.goto('/search/?text=janome')
  const error = page.getByRole('alert').filter({ hasText: NETWORK_ERROR })
  await expect(async () => {
    await page.clock.fastForward(20_000)
    await expect(error).toBeVisible({ timeout: 1000 })
  }).toPass()

  failing = false
  await error.getByRole('button', { name: 'Повторить' }).click()
  await expect(page.getByText(/Найден[ыо]? \d+ товар/)).toBeVisible()
  await expect(error).toHaveCount(0)
})

// Diginetica finds the products, the backend gives their current data: for the whole page in one request, shown in
// the order of the hits. A hit the backend doesn't have keeps Diginetica's data.
test('search results take the products of a page from one request', async ({ page, request }) => {
  const products = (await findSewingMachines(request)).slice(0, 3)
  expect(products).toHaveLength(3)
  const hits = [...products].reverse().map(product => ({ id: product.id, name: `Найдено ${product.id}`, code: product.code }))
  hits.push({ id: 999_999_999, name: 'Товар, которого нет на сайте', code: 'gone' })
  await page.route('https://sort.diginetica.net/search**', route => route.fulfill({
    json: {
      query: 'janome',
      correction: '',
      totalHits: hits.length,
      zeroQueries: false,
      products: hits.map(hit => ({
        id: String(hit.id),
        available: true,
        name: hit.name,
        brand: '',
        price: '1000',
        score: 1,
        categories: [],
        attributes: {},
        link_url: `/products/${hit.code}.html`,
        image_url: '',
        image_urls: [],
      })),
      facets: [],
      selectedFacets: [],
    }
  }))
  const productRequests: string[] = []
  page.on('request', request => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/v0/products/'))
      productRequests.push(url.pathname + url.search)
  })

  await page.goto('/search/?text=janome')
  const titles = page.locator('[itemtype="http://schema.org/Offer"] h3')
  await expect(titles).toHaveText([...products].reverse().map(product => product.title).concat(hits[3].name))
  expect(productRequests).toHaveLength(1)
  expect(productRequests[0]).toMatch(/^\/api\/v0\/products\/\?/)
})

test.describe('search input', () => {
  let product: { name: string, code: string }
  let suggestionRequests: string[]

  test.beforeEach(async ({ page, request }) => {
    const [found] = await findSewingMachines(request)
    product = { name: found.title, code: found.code }
    suggestionRequests = []
    // suggestions come straight from Diginetica, fixed ones keep the tests stable
    await page.route('https://autocomplete.diginetica.net/autocomplete**', route => {
      const text = new URL(route.request().url()).searchParams.get('st') ?? ''
      suggestionRequests.push(text)
      if (text === 'zzz')
        return route.fulfill({ json: { query: text, sts: [], taps: [], products: [], categories: [], brands: [], contents: [] } })
      return route.fulfill({
        json: {
          query: text,
          sts: [{ st: 'janome 1143', amount: '10' }, { st: 'janome juno', amount: '5' }],
          taps: [],
          products: [{
            id: '1',
            available: true,
            name: `Janome ${product.name}`,
            brand: 'Janome',
            price: '25000',
            score: 1,
            categories: [],
            attributes: {},
            // 'off' stands for a wrong index entry that names another host
            link_url: `${text === 'off' ? '//example.com' : ''}/products/${product.code}.html`,
            image_url: '',
            image_urls: []
          }],
          categories: [],
          brands: [],
          contents: []
        }
      })
    })
    await page.goto('/cart/')
  })

  // there are separate desktop and mobile inputs
  const searchInput = (page: Page) => page.getByPlaceholder('Поиск товаров').filter({ visible: true })

  async function search(page: Page, text: string) {
    const input = searchInput(page)
    // the input is server rendered, retry until hydrated and suggestions are requested
    await expect(async () => {
      await input.fill('')
      await input.fill(text)
      await expect.poll(() => suggestionRequests.includes(text), { timeout: 1500 }).toBe(true)
    }).toPass()
    return page.getByRole('listbox')
  }

  test('shows grouped suggestions with highlighted text', async ({ page }) => {
    const suggestions = await search(page, 'jan')
    await expect(suggestions).toContainText('Часто ищут')
    await expect(suggestions).toContainText('Популярные товары')
    await expect(suggestions.getByRole('option')).toHaveCount(3)
    const productOption = suggestions.getByRole('option', { name: product.name })
    await expect(productOption).toContainText('25 000')
    // the typed text is highlighted in suggestions
    await expect(suggestions.getByRole('option', { name: 'janome 1143' }).getByText('jan', { exact: true })).toBeVisible()
  })

  test('does not suggest for short text', async ({ page }) => {
    const input = searchInput(page)
    await input.fill('ja')
    await page.waitForTimeout(1000)
    await expect(page.getByRole('option')).toHaveCount(0)
    expect(suggestionRequests).toHaveLength(0)
  })

  test('shows when nothing is found', async ({ page }) => {
    await search(page, 'zzz')
    await expect(page.getByText('Ничего не найдено')).toBeVisible()
    await expect(page.getByRole('option')).toHaveCount(0)
  })

  test('Enter submits the search form', async ({ page }) => {
    await search(page, 'jan')
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/search\/\?text=jan$/)
  })

  test('choosing a product opens its page', async ({ page }) => {
    const suggestions = await search(page, 'jan')
    await suggestions.getByRole('option', { name: product.name }).click()
    await expect(page).toHaveURL(`/products/${product.code}/`)
  })

  test('a product link to another host is not followed', async ({ page }) => {
    await page.route(/^https?:\/\/example\.com\//, route => route.fulfill({ body: 'Another site' }))
    const suggestions = await search(page, 'off')
    await suggestions.getByRole('option', { name: product.name }).click()
    await expect(page.waitForURL(/example\.com/, { timeout: 2_000 })).rejects.toThrow()
    await expect(page).toHaveURL('/cart/')
  })

  test('choosing a frequent search opens its results', async ({ page }) => {
    const suggestions = await search(page, 'jan')
    await suggestions.getByRole('option', { name: 'janome juno' }).click()
    await expect(page).toHaveURL('/search/?text=janome+juno')
  })

  test('choosing a frequent search with keyboard opens its results', async ({ page }) => {
    const suggestions = await search(page, 'jan')
    // the first option is janome 1143, the keys are pressed once it is shown
    await expect(suggestions.getByRole('option').first()).toHaveText('janome 1143')
    await page.keyboard.press('ArrowDown')
    // the highlighted suggestion is put into the input
    await expect(searchInput(page)).toHaveValue('janome 1143')
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL('/search/?text=janome+1143')
  })

  test('Escape closes suggestions', async ({ page }) => {
    const suggestions = await search(page, 'jan')
    await page.keyboard.press('Escape')
    await expect(suggestions).toBeHidden()
    await expect(searchInput(page)).toHaveValue('jan')
  })
})
