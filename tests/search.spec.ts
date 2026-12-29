import { Page } from '@playwright/test'

import { NETWORK_ERROR } from '@/lib/errors'

import { test, expect, openFilters } from './fixtures'

import type { FoundPages, PaginatedResult, ProductInfo, ProductList, ProductSuggestions } from '@/lib/types'

import { findSewingMachines } from './api'
import { checkContract } from './contract'

// The product lists that the page asks the backend for with a text
const searchUrl = (url: URL) => url.pathname === '/api/v0/products/' && url.searchParams.has('text')
// What a text finds besides products
const kazanStore = { id: 94, name: 'Швейный Мир', city: 'Казань', address: 'ул. Рихарда Зорге, д.37', address2: 'м. "Проспект Победы"', hours: 'пн-вс: 10.00-19.00' }
const foundPages: FoundPages = {
  categories: [
    { id: 1, name: 'Оверлоки', path: 'overlocks', parents: [] },
    { id: 2, name: 'Ножи оверлоков', path: 'parts/knives', parents: ['Запчасти'] },
  ],
  stores: { count: 2, results: [kazanStore], city: { id: 10, name: 'Казань' } },
  entries: [{ id: 3, title: 'Как выбрать оверлок', url: '/blog/2016/07/23/kak-vybrat-overlok/' }],
}
const productTitles = (page: Page) => page.locator('[itemtype="http://schema.org/Offer"] h3')

test('search price filter updates query', async ({ page, isMobile }) => {
  await page.goto('/search/?text=janome')
  await openFilters(page, isMobile)
  const widget = page.getByRole('heading', { name: 'Цена' }).locator('..')
  const thumbs = widget.getByRole('slider')
  await expect(thumbs).toHaveCount(2)

  await thumbs.last().focus()
  await page.keyboard.press('PageDown')
  await expect(page).toHaveURL(/[?&]cost=\d+-\d+/)
})

// The query client retries a search that got no answer for about 30 s (lib/query-client.ts), which the page's clock
// skips; then the page says what happened and offers to search again
test('failed search says so and offers to search again', async ({ page }) => {
  let failing = true
  await page.route(searchUrl, route => failing ? route.abort() : route.fallback())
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

test('search lists what the backend finds, best first, with the products off the catalog', async ({ page, request }) => {
  const response = await request.get('/api/v0/products/?text=janome&enabled=true&page_size=15')
  const found = await response.json() as PaginatedResult<ProductInfo>
  expect(found.results.length).toBeGreaterThan(1)
  const searched = page.waitForRequest(request => searchUrl(new URL(request.url())))

  await page.goto('/search/?text=janome')
  await expect(productTitles(page)).toHaveText(found.results.map(product => product.title))
  await expect(page.getByText(new RegExp(`Найден[ыо]? ${found.count} товар`))).toBeVisible()
  const params = new URL((await searched).url()).searchParams
  expect(params.get('text')).toBe('janome')
  expect(params.get('enabled')).toBe('true')
  expect(params.has('show_on_sw')).toBe(false)
  // an ordering would replace the backend's
  expect(params.get('ordering') ?? '').toBe('')
})

test('search filters by manufacturer and stock', async ({ page, isMobile, request }) => {
  // a manufacturer without products in stock is no longer offered once only those are listed
  const response = await request.get(`/api/v0/products/?${new URLSearchParams({ text: 'иглы', enabled: 'true', instock: '1' })}`)
  const [[id, name]] = (await response.json() as ProductList).filters!.manufacturer.choices!

  await page.goto('/search/?text=иглы')
  await openFilters(page, isMobile)
  await page.getByRole('checkbox', { name: 'Доступно к покупке' }).check()
  await expect(page).toHaveURL(/[?&]instock=1/)
  const brands = page.getByRole('heading', { name: 'Производитель' }).locator('..')
  await brands.getByRole('checkbox', { name, exact: true }).check()
  await expect(page).toHaveURL(new RegExp(`[?&]manufacturer=${id}\\b`))
  await expect(productTitles(page).first()).toBeVisible()
  // the other manufacturers stay offered
  expect(await brands.getByRole('checkbox').count()).toBeGreaterThan(1)
})

for (const { name, answer, notice } of [
  { name: 'a corrected text', answer: { correction: 'janome' }, notice: 'Показаны результаты по запросу «janome»' },
  { name: 'only similar products', answer: { partial: true }, notice: 'Точно таких товаров не нашлось, показаны похожие' },
]) {
  test(`search tells about ${name}`, async ({ page, request }) => {
    const response = await request.get('/api/v0/products/?text=janome&enabled=true&page_size=15')
    const json = { ...await response.json() as ProductList, ...answer }
    await page.route(searchUrl, route => route.fulfill({ json }))
    await page.goto('/search/?text=janome')
    await expect(page.getByRole('status').filter({ hasText: notice })).toBeVisible()
  })
}

test('search lists the stores, categories and blog entries it finds above the products', async ({ page, request }) => {
  const response = await request.get('/api/v0/products/?text=janome&enabled=true&page_size=15')
  const json = { ...await response.json() as ProductList, pages: foundPages }
  await page.route(searchUrl, route => route.fulfill({ json }))
  await page.goto('/search/?text=janome')
  await expect(page).toHaveTitle('Поиск - Швейный Мир')
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Поиск: janome')
  const section = (name: string) => page.getByRole('heading', { name, exact: true }).locator('..')
  const store = section('Магазины').getByRole('link', { name: 'Казань, ул. Рихарда Зорге, д.37' })
  await expect(store).toHaveAttribute('href', '/stores/94/')
  await expect(store).toContainText('пн-вс: 10.00-19.00')
  await expect(section('Магазины').getByRole('link', { name: 'Все магазины в городе Казань (2)' })).toHaveAttribute('href', '/stores/?city=10')
  await expect(section('Категории').getByRole('link')).toHaveText(['Оверлоки', 'Ножи оверлоков'])
  await expect(section('Категории').getByRole('link').last()).toHaveAttribute('href', '/catalog/parts/knives/')
  await expect(section('В блоге').getByRole('link', { name: 'Как выбрать оверлок' })).toHaveAttribute('href', foundPages.entries[0].url)
  await expect(productTitles(page).first()).toBeVisible()
})

test('search that finds only stores says that there are no products', async ({ page, request }) => {
  const response = await request.get('/api/v0/products/?text=щщщщщщ&enabled=true&page_size=15')
  const empty = await response.json() as ProductList
  let pages: FoundPages = { categories: [], entries: [], stores: { count: 1, results: [kazanStore] } }
  await page.route(searchUrl, route => route.fulfill({ json: { ...empty, pages } }))
  await page.goto('/search/?text=казань')
  await expect(page.getByRole('link', { name: 'Казань, ул. Рихарда Зорге, д.37' })).toBeVisible()
  await expect(page.getByRole('main').getByRole('link', { name: /^Все магазины/ })).toHaveCount(0)
  await expect(page.getByText('Товаров по этому запросу не нашлось.')).toBeVisible()
  await expect(page.getByText('По вашему запросу ничего не найдено.')).toHaveCount(0)

  pages = { categories: [], entries: [], stores: { count: 0, results: [], city: { name: 'Суздаль' } } }
  await page.goto('/search/?text=магазин+суздаль')
  await expect(page.getByRole('heading', { name: 'В городе Суздаль наших магазинов нет' })).toBeVisible()
  await expect(page.getByRole('main').getByRole('link', { name: 'Все магазины' })).toHaveAttribute('href', '/stores/')
})

test('search that finds nothing says so', async ({ page }) => {
  await page.goto('/search/?text=щщщщщщ')
  await expect(page.getByText('По вашему запросу ничего не найдено.')).toBeVisible()
  await expect(productTitles(page)).toHaveCount(0)
})

test.describe('search input', () => {
  let product: ProductInfo
  let suggestionRequests: string[]

  test.beforeEach(async ({ page, request }) => {
    [product] = await findSewingMachines(request)
    suggestionRequests = []
    // popular queries change with what customers search for, fixed ones keep the tests stable
    await page.route(url => url.pathname === '/api/v0/products/suggestions/', async route => {
      const url = new URL(route.request().url())
      const text = url.searchParams.get('text') ?? ''
      suggestionRequests.push(text)
      const { id, code, title, image } = product
      const answers: Record<string, ProductSuggestions> = {
        zzz: { queries: [], products: [] },
        many: { queries: ['many 1', 'many 2', 'many 3', 'many 4', 'many 5'], products: [{ id, code, title, image, cost: 25000 }] },
        jna: { correction: 'janome', queries: [], products: [] },
        'швейные для джаноме': {
          matched: ['швейная', 'janome'],
          queries: [],
          products: [{ id, code, title: 'Швейная машина Janome для дома, швейный набор', image, cost: 25000 }],
        },
        jnaome: { correction: 'janome', queries: ['швейная машина janome'], products: [] },
        similar: { partial: true, queries: [], products: [{ id, code, title, image, cost: 25000 }] },
        'в казани оверлок': { matched: ['казань'], queries: [], products: [{ id, code, title, image, cost: 25000 }], pages: foundPages },
        'магазин': { queries: [], products: [], pages: { categories: [], entries: [], stores: { count: 0, results: [] } } },
      }
      const answer = answers[text] ?? {
        queries: ['janome 1143', 'janome juno'],
        products: [{ id, code, title: `Janome ${title}`, image, cost: 25000 }],
      }
      const request = { method: 'GET', path: url.pathname, query: Object.fromEntries(url.searchParams), headers: {} }
      expect(await checkContract(request, { status: 200, body: answer })).toEqual([])
      return route.fulfill({ json: answer })
    })
    await page.goto('/cart/')
  })

  // there are separate desktop and mobile inputs; a filter's field is called the same, but isn't a combobox
  const searchInput = (page: Page) => page.getByRole('combobox', { name: 'Поиск', exact: true }).filter({ visible: true })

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
    const productOption = suggestions.getByRole('option', { name: product.title })
    await expect(productOption).toContainText('25 000')
    // the typed text is highlighted in suggestions
    await expect(suggestions.getByRole('option', { name: 'janome 1143' }).getByText('jan', { exact: true })).toBeVisible()
  })

  test('each word of the text is highlighted where a word begins so', async ({ page }) => {
    const suggestions = await search(page, '11 ano jan')
    await expect(suggestions.getByRole('option', { name: 'janome 1143' }).locator('mark')).toHaveText(['jan', '11'])
    await expect(suggestions.getByRole('option', { name: 'janome juno' }).locator('mark')).toHaveText(['jan'])
  })

  test('words matched by other forms and synonyms are highlighted', async ({ page }) => {
    const suggestions = await search(page, 'швейные для джаноме')
    await expect(suggestions.getByRole('option').locator('mark')).toHaveText(['Швейная', 'Janome'])
  })

  test('the corrected text is highlighted', async ({ page }) => {
    const suggestions = await search(page, 'jnaome')
    await expect(suggestions.getByRole('option', { name: 'швейная машина janome' }).locator('mark')).toHaveText(['janome'])
  })

  test('suggests stores, categories and blog entries too', async ({ page }) => {
    const suggestions = await search(page, 'в казани оверлок')
    await expect(suggestions.getByRole('option')).toHaveText([
      /^Казань, ул. Рихарда Зорге, д.37Швейный Мир, м. "Проспект Победы"$/, 'Все магазины в городе Казань (2)',
      'Оверлоки', /^Ножи оверлоковЗапчасти$/, /руб$/, 'Как выбрать оверлок',
    ])
    for (const title of ['Магазины', 'Категории', 'В блоге'])
      await expect(suggestions.getByText(title, { exact: true })).toBeVisible()
    await expect(suggestions.locator('mark')).toHaveText(['Казань', 'Оверлок', 'оверлок', 'оверлок'])
    await suggestions.getByRole('option', { name: 'Ножи оверлоков' }).click()
    await expect(page).toHaveURL('/catalog/parts/knives/')
  })

  test('choosing all stores opens their page', async ({ page }) => {
    const suggestions = await search(page, 'магазин')
    await suggestions.getByRole('option', { name: 'Все магазины' }).click()
    await expect(page).toHaveURL('/stores/')
  })

  test('products are in view below as many popular queries as there can be', async ({ page }) => {
    const suggestions = await search(page, 'many')
    await expect(suggestions.getByRole('option')).toHaveCount(6)
    await expect(suggestions.getByRole('option', { name: product.title })).toBeInViewport({ ratio: 1 })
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
    await suggestions.getByRole('option', { name: product.title }).click()
    await expect(page).toHaveURL(`/products/${product.code}/`)
  })

  test('choosing the corrected text opens its results', async ({ page }) => {
    const suggestions = await search(page, 'jna')
    await suggestions.getByRole('option', { name: 'janome' }).click()
    await expect(page).toHaveURL('/search/?text=janome')
  })

  test('products that are only similar are called so', async ({ page }) => {
    const suggestions = await search(page, 'similar')
    await expect(suggestions).toContainText('Похожие товары')
    await expect(suggestions).not.toContainText('Популярные товары')
  })

  // letters typed one after another ask once, for the whole text
  test('typing asks for suggestions once it pauses', async ({ page }) => {
    await search(page, 'jan')
    suggestionRequests = []
    await searchInput(page).pressSequentially('ome', { delay: 30 })
    await expect.poll(() => suggestionRequests).toEqual(['janome'])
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
